# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Human-in-the-loop review for episodes graded by BenchmarkEnv's ``review`` primitive.

    python -m ext.runner.review export --out ext/out/bench [--dest sheet.csv] [--all]
    python -m ext.runner.review import --out ext/out/bench --verdicts sheet.csv

``export`` writes every ``pending_review`` trajectory to a review sheet: a CSV for
people (long cells truncated; cells that a spreadsheet would run as a formula are
prefixed with ``'`` so model-written text is shown, never executed) plus a JSONL
with the full text. Reviewers fill in ``verdict`` (pass / fail), ``reviewer``,
and optionally ``reward`` (default 1.0 for pass, 0.0 for fail) and ``notes``.

``import`` validates the whole sheet first and applies nothing if any row is bad.
Each reviewed trajectory is then APPENDED to the store (the last record per
scenario wins, so the original pending record stays as history), tiered
``reviewed_pass`` / ``reviewed_fail`` with ``meta.review`` recording who decided
what and when, and the ledger is rewritten. Blank verdicts are skipped and stay
pending; an already-reviewed episode can be re-reviewed (export ``--all``).
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from ext.core import ledger as ledger_mod
from ext.core.trajectory import Trajectory
from ext.runner.store import TrajectoryStore

PENDING = "pending_review"
REVIEWED = ("reviewed_pass", "reviewed_fail")
VERDICTS = {"pass": True, "fail": False}
SHEET_COLUMNS = ["scenario_id", "id", "benchmark", "workflow", "guidelines", "artifact", "patch", "report",
                 "advisory", "verdict", "reward", "reviewer", "notes"]
_CONTENT = ("guidelines", "artifact", "patch", "report", "advisory")
_CELL = 4000  # characters per long cell in the CSV; the JSONL keeps everything
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def _source(out: Path, given: str | None) -> Path:
    """The trajectories file to review: --input, else OUT/merged/, else OUT/."""
    if given:
        return Path(given)
    merged = out / "merged" / "trajectories.jsonl"
    return merged if merged.exists() else out / "trajectories.jsonl"


def _ledger_stem(source: Path) -> Path:
    """ledger path that sits next to a trajectories file (keeps a shard suffix)."""
    m = re.fullmatch(r"trajectories(.*)\.jsonl", source.name)
    return source.parent / (f"ledger{m.group(1)}" if m else f"{source.stem}_ledger")


def _safe_cell(text: str) -> str:
    """Keep spreadsheets from evaluating model-written text as a formula."""
    text = text[:_CELL]
    return "'" + text if text.startswith(_FORMULA_START) else text


def _sheet_row(rec: dict[str, Any]) -> dict[str, Any]:
    meta = rec.get("meta", {}) or {}
    detail = meta.get("grade_detail", {}) or {}
    advisory = "\n".join(
        f"[{a.get('name', '')}] rc={a.get('rc')}: {str(a.get('output', '')).strip()}" for a in detail.get("advisory", [])
    )
    return {
        "scenario_id": rec["scenario_id"], "id": rec.get("id", ""),
        "benchmark": meta.get("benchmark", ""), "workflow": meta.get("workflow", ""),
        "guidelines": detail.get("guidelines", ""),
        "artifact": meta.get("artifact", ""), "patch": meta.get("patch", ""), "report": meta.get("report", ""),
        "advisory": advisory, "verdict": "", "reward": "", "reviewer": "", "notes": "",
    }


def cmd_export(args: argparse.Namespace) -> int:
    out = Path(args.out)
    source = _source(out, args.input)
    if not source.exists():
        print(f"error: {source} not found (run generate first, or pass --input)", file=sys.stderr)
        return 1
    wanted = {PENDING, *REVIEWED} if args.all else {PENDING}
    rows = [_sheet_row(r) for r in TrajectoryStore(source).load().values() if r.get("tier") in wanted]
    dest = Path(args.dest) if args.dest else out / "review" / "review.csv"
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=SHEET_COLUMNS)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: (_safe_cell(str(v)) if k in _CONTENT else v) for k, v in row.items()})
    full = dest.with_suffix(".jsonl")
    full.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    print(f"{len(rows)} episode(s) to review -> {dest} (full text: {full})")
    return 0


def _read_sheet(path: Path) -> list[dict[str, Any]]:
    if path.suffix == ".jsonl":
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    with path.open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _validate(rows: list[dict[str, Any]], records: dict[str, dict[str, Any]]) -> tuple[list[tuple], list[str], int]:
    """Return (updates, errors, skipped). An update is (record, passed, reward, reviewer, notes)."""
    updates: list[tuple] = []
    errors: list[str] = []
    skipped = 0
    seen: set[str] = set()
    for n, row in enumerate(rows, start=2):  # line 1 of the sheet is the header
        sid = str(row.get("scenario_id", "") or "").strip()
        verdict = str(row.get("verdict", "") or "").strip().lower()
        if not verdict:
            skipped += 1
            continue
        where = f"row {n} ({sid or '?'})"
        rec = records.get(sid)
        if rec is None:
            errors.append(f"{where}: unknown scenario_id")
            continue
        if rec.get("tier") not in (PENDING, *REVIEWED):
            errors.append(f"{where}: tier {rec.get('tier')!r} is not awaiting review")
            continue
        if sid in seen:
            errors.append(f"{where}: more than one verdict for this scenario")
            continue
        seen.add(sid)
        if verdict not in VERDICTS:
            errors.append(f"{where}: verdict must be pass or fail, got {verdict!r}")
            continue
        passed = VERDICTS[verdict]
        reviewer = str(row.get("reviewer", "") or "").strip()
        if not reviewer:
            errors.append(f"{where}: reviewer is required")
            continue
        raw = str(row.get("reward", "") or "").strip()
        try:
            reward = float(raw) if raw else (1.0 if passed else 0.0)
        except ValueError:
            errors.append(f"{where}: reward {raw!r} is not a number")
            continue
        if not math.isfinite(reward) or not 0.0 <= reward <= 1.0:
            errors.append(f"{where}: reward must be within [0, 1], got {raw!r}")
            continue
        if passed and reward == 0.0:
            errors.append(f"{where}: a pass needs a reward above 0")
            continue
        if not passed and reward == 1.0:
            errors.append(f"{where}: a fail needs a reward below 1")
            continue
        updates.append((rec, passed, reward, reviewer, str(row.get("notes", "") or "").strip()))
    return updates, errors, skipped


def cmd_import(args: argparse.Namespace) -> int:
    out = Path(args.out)
    source = _source(out, args.input)
    if not source.exists():
        print(f"error: {source} not found (run generate first, or pass --input)", file=sys.stderr)
        return 1
    store = TrajectoryStore(source)
    updates, errors, skipped = _validate(_read_sheet(Path(args.verdicts)), store.load())
    if errors:
        print(f"error: {len(errors)} problem(s) in {args.verdicts}; nothing was applied:", file=sys.stderr)
        for e in errors:
            print(f"  {e}", file=sys.stderr)
        return 1

    now = datetime.now(timezone.utc).isoformat(timespec="seconds")  # noqa: UP017 -- datetime.UTC needs 3.11; the agent container runs 3.10
    for rec, passed, reward, reviewer, notes in updates:
        traj = Trajectory.from_dict(rec)
        traj.meta["review"] = {"verdict": "pass" if passed else "fail", "reward": reward, "reviewer": reviewer,
                               "notes": notes, "reviewed_at": now, "previous_tier": rec.get("tier")}
        traj.passed, traj.reward = passed, reward
        traj.tier = "reviewed_pass" if passed else "reviewed_fail"
        store.append(traj)

    plan = out / "plan.parquet"
    if plan.exists():
        trajectories = [Trajectory.from_dict(r) for r in store.load().values()]
        ledger_mod.write(ledger_mod.rollup(pd.read_parquet(plan), trajectories), _ledger_stem(source))
    n_pass = sum(1 for u in updates if u[1])
    print(f"applied {len(updates)} verdict(s): {n_pass} pass, {len(updates) - n_pass} fail; "
          f"{skipped} blank (still pending) -> {source}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="review", description="Human review of pending benchmark episodes.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("export", help="write pending_review episodes to a review sheet")
    e.add_argument("--out", required=True, help="a generate --out directory (holds plan.parquet)")
    e.add_argument("--input", default=None, help="trajectories file (default: OUT/merged or OUT/trajectories.jsonl)")
    e.add_argument("--dest", default=None, help="sheet path (default: OUT/review/review.csv)")
    e.add_argument("--all", action="store_true", help="also include reviewed episodes, to revise a verdict")
    i = sub.add_parser("import", help="apply a filled-in review sheet (all rows or none)")
    i.add_argument("--out", required=True, help="the same --out directory")
    i.add_argument("--input", default=None, help="trajectories file (default: OUT/merged or OUT/trajectories.jsonl)")
    i.add_argument("--verdicts", required=True, help="the filled-in sheet (.csv or .jsonl)")
    args = ap.parse_args(argv)
    return cmd_export(args) if args.cmd == "export" else cmd_import(args)


if __name__ == "__main__":
    sys.exit(main())
