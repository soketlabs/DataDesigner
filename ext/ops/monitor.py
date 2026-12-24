# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Monitor DataDesigner generation runs and emit a status snapshot + dashboard.

Read-only. For each run directory under ``--root`` (default ext/out/samples) it reports:
what data type (engine), how it is graded (check), the model, how many scenarios are
planned / completed / pending, pass-fail by tier, elapsed time and a crude ETA, and
the live state of the Stage-6a synth k8s Job. Writes ``status.json`` and a
self-contained ``dashboard.html`` (data embedded, auto-refreshing) into ``--out``.

    python3 -m ext.ops.monitor                 # one snapshot
    python3 -m ext.ops.monitor --watch 30       # refresh every 30s
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# engine -> human data-type label the user asked to see
DATA_TYPE = {
    "sgl": "single-turn / Q&A",
    "mlt": "multi-turn / multi-agent conversation",
    "agt": "agentic env trace",
}
REPO = Path(__file__).resolve().parents[2]


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def _fmt_dur(s: float | None) -> str:
    if s is None:
        return "-"
    s = int(s)
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return (f"{h}h{m:02d}m" if h else f"{m}m{sec:02d}s") if (h or m) else f"{sec}s"


def _plan_total(run: Path) -> int | None:
    """Planned scenario count from plan.parquet (sum of target_rows), if present."""
    pq = run / "plan.parquet"
    if not pq.is_file():
        return None
    try:
        import pandas as pd  # noqa: PLC0415  (optional; only needed for parquet)

        df = pd.read_parquet(pq)
        for col in ("target_rows", "n", "count"):
            if col in df.columns:
                return int(df[col].astype(int).sum())
        return int(len(df))
    except Exception:
        return None


def _scan_trajectories(run: Path) -> dict[str, Any]:
    """Count completed trajectories + pass/fail/tier from trajectories.jsonl (streamed)."""
    jl = run / "trajectories.jsonl"
    out: dict[str, Any] = {"completed": 0, "passed": 0, "failed": 0, "by_tier": {},
                           "engines": {}, "checks": {}, "models": set()}
    if not jl.is_file():
        return out
    with jl.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            out["completed"] += 1
            if row.get("passed"):
                out["passed"] += 1
            else:
                out["failed"] += 1
            tier = str(row.get("tier") or "-")
            out["by_tier"][tier] = out["by_tier"].get(tier, 0) + 1
            eng = str(row.get("engine") or "?")
            out["engines"][eng] = out["engines"].get(eng, 0) + 1
    return out


def _run_config(run: Path) -> dict[str, Any]:
    rc = run / "run_config.json"
    if rc.is_file():
        try:
            return json.loads(rc.read_text())
        except Exception:
            return {}
    return {}


def _synth_manifest(run: Path) -> dict[str, Any] | None:
    """Stage-6a synth run: candidates, admits, and reject reasons from manifest.jsonl."""
    m = run / "manifest.jsonl"
    if not m.is_file():
        return None
    total = admitted = 0
    reasons: dict[str, int] = {}
    for line in m.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            v = json.loads(line)
        except json.JSONDecodeError:
            continue
        total += 1
        if v.get("admit"):
            admitted += 1
        else:
            r = str(v.get("reason") or "?")[:60]
            reasons[r] = reasons.get(r, 0) + 1
    return {"candidates": total, "admitted": admitted, "reasons": reasons}


def _mtimes(run: Path) -> tuple[float | None, float | None]:
    """(started, updated) from the earliest/latest run file mtimes."""
    files = [p for p in run.rglob("*") if p.is_file()]
    if not files:
        return None, None
    ts = [p.stat().st_mtime for p in files]
    return min(ts), max(ts)


def _k8s_job(name: str, namespace: str = "default") -> dict[str, Any] | None:
    """Best-effort status of a k8s Job (returns None if kubectl unavailable)."""
    try:
        raw = subprocess.run(
            ["kubectl", "-n", namespace, "get", "job", name, "-o", "json"],
            capture_output=True, text=True, timeout=15,
        )
        if raw.returncode != 0:
            return {"exists": False}
        j = json.loads(raw.stdout)
        st = j.get("status", {})
        active = int(st.get("active", 0) or 0)
        succeeded = int(st.get("succeeded", 0) or 0)
        failed = int(st.get("failed", 0) or 0)
        phase = "running" if active else ("succeeded" if succeeded else ("failed" if failed else "pending"))
        return {"exists": True, "active": active, "succeeded": succeeded, "failed": failed, "phase": phase}
    except Exception:
        return None


def collect(root: Path, synth_job: str) -> dict[str, Any]:
    now = time.time()
    stages: list[dict[str, Any]] = []
    run_dirs = sorted(p for p in root.iterdir() if p.is_dir() and p.name != "logs") if root.is_dir() else []
    for run in run_dirs:
        cfg = _run_config(run)
        started, updated = _mtimes(run)
        elapsed = (updated - started) if (started and updated) else None
        synth = _synth_manifest(run)
        if synth is not None:
            jobst = _k8s_job(synth_job)
            running = bool(jobst and jobst.get("phase") == "running")
            stages.append({
                "stage": run.name, "data_type": "synthesized DEFEND task (validated)",
                "engine": "synth", "check": "execute (Stage-4 grader)",
                "model": cfg.get("sgl_model_name") or "(see k8s job env: DeepSeek)",
                "planned": None, "completed": synth["candidates"],
                "admitted": synth["admitted"], "pending": None,
                "pct": None, "reasons": synth["reasons"],
                "started": _iso(started) if started else None,
                "updated": _iso(updated) if updated else None,
                "elapsed_s": elapsed, "k8s_job": jobst,
                "status": "running" if running else ("done" if synth["candidates"] else "idle"),
            })
            continue
        scan = _scan_trajectories(run)
        if scan["completed"] == 0 and not (run / "plan.parquet").is_file():
            continue  # not a generation run
        planned = _plan_total(run)
        done = scan["completed"]
        pending = (planned - done) if (planned is not None) else None
        pct = round(100.0 * done / planned, 1) if planned else None
        eng = max(scan["engines"], key=scan["engines"].get) if scan["engines"] else cfg.get("primary_engine", "?")
        rate = (done / elapsed) if (elapsed and elapsed > 0 and done) else None
        eta = (pending / rate) if (rate and pending and pending > 0) else None
        recently = updated and (now - updated) < 90
        status = "running" if (recently and pending) else ("done" if (planned and done >= planned) or done else "idle")
        stages.append({
            "stage": run.name, "data_type": DATA_TYPE.get(eng, eng),
            "engine": eng, "check": cfg.get("judge_model", "rubric") if eng != "agt" else "execute",
            "model": cfg.get("sgl_model_name") or cfg.get("judge_model_name") or "offline",
            "planned": planned, "completed": done, "pending": pending, "pct": pct,
            "passed": scan["passed"], "failed": scan["failed"], "by_tier": scan["by_tier"],
            "started": _iso(started) if started else None,
            "updated": _iso(updated) if updated else None,
            "elapsed_s": elapsed, "eta_s": eta, "status": status,
        })
    return {"generated_at": _iso(now), "host": os.uname().nodename, "root": str(root), "stages": stages}


def render_console(snap: dict[str, Any]) -> str:
    lines = [f"DataDesigner monitor @ {snap['generated_at']}  host={snap['host']}", "=" * 96]
    hdr = f"{'stage':<14}{'data type':<34}{'done/plan':>12}{'pass':>6}{'status':>9}{'elapsed':>9}{'eta':>8}"
    lines.append(hdr)
    lines.append("-" * 96)
    for s in snap["stages"]:
        if s["engine"] == "synth":
            dp = f"{s['admitted']}/{s['completed']} adm"
            passc = "-"
            eta = "-"
        else:
            dp = f"{s['completed']}/{s['planned'] if s['planned'] is not None else '?'}"
            passc = str(s.get("passed", "-"))
            eta = _fmt_dur(s.get("eta_s"))
        lines.append(f"{s['stage']:<14}{s['data_type'][:33]:<34}{dp:>12}{passc:>6}"
                     f"{s['status']:>9}{_fmt_dur(s.get('elapsed_s')):>9}{eta:>8}")
    return "\n".join(lines)


DASHBOARD_TMPL = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="{refresh}">
<title>DataDesigner Run Monitor</title>
<style>
:root{{--bg:#0f1420;--card:#19202e;--ink:#e7ecf3;--mut:#95a3b8;--line:#2a3443;--ok:#3fb950;--run:#d29922;--bad:#f85149;--acc:#58a6ff}}
@media(prefers-color-scheme:light){{:root:not([data-theme=dark]){{--bg:#f6f8fa;--card:#fff;--ink:#1f2328;--mut:#636c76;--line:#d0d7de;--ok:#1a7f37;--run:#9a6700;--bad:#cf222e;--acc:#0969da}}}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--ink);font:14px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;padding:16px}}
h1{{font-size:18px;margin:0 0 2px}}.sub{{color:var(--mut);font-size:12px;margin-bottom:16px}}
.grid{{display:grid;gap:12px;grid-template-columns:repeat(auto-fill,minmax(300px,1fr))}}
.card{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px}}
.row{{display:flex;justify-content:space-between;gap:8px;margin:3px 0}}.k{{color:var(--mut)}}
.name{{font-weight:600;font-size:15px}}.type{{color:var(--acc);font-size:12px;margin-bottom:8px}}
.badge{{font-size:11px;padding:2px 8px;border-radius:999px;font-weight:600}}
.s-running{{background:rgba(210,153,34,.18);color:var(--run)}}.s-done{{background:rgba(63,185,80,.16);color:var(--ok)}}
.s-idle{{background:rgba(149,163,184,.16);color:var(--mut)}}.s-failed{{background:rgba(248,81,73,.16);color:var(--bad)}}
.bar{{height:7px;background:var(--line);border-radius:999px;overflow:hidden;margin:8px 0}}.bar>i{{display:block;height:100%;background:var(--acc)}}
.mono{{font-family:ui-monospace,Menlo,Consolas,monospace;font-size:12px}}.reasons{{font-size:11px;color:var(--mut);margin-top:6px}}
</style></head><body>
<h1>DataDesigner Run Monitor</h1><div class="sub">snapshot {generated_at} · host {host} · auto-refresh {refresh}s</div>
<div class="grid" id="g"></div>
<script>
const DATA = {data_json};
const dur=s=>{{if(s==null)return'-';s=Math.round(s);const h=~~(s/3600),m=~~(s%3600/60),x=s%60;return h?`${{h}}h${{m}}m`:(m?`${{m}}m${{x}}s`:`${{x}}s`)}};
const g=document.getElementById('g');
for(const s of DATA.stages){{
  const c=document.createElement('div');c.className='card';
  let body=`<div class="row"><span class="name">${{s.stage}}</span><span class="badge s-${{s.status}}">${{s.status}}</span></div>`;
  body+=`<div class="type">${{s.data_type}} · grader: ${{s.check}}</div>`;
  if(s.engine==='synth'){{
    const tot=s.completed||0,adm=s.admitted||0,pct=tot?Math.round(100*adm/tot):0;
    body+=`<div class="bar"><i style="width:${{pct}}%"></i></div>`;
    body+=`<div class="row"><span class="k">candidates</span><span class="mono">${{tot}}</span></div>`;
    body+=`<div class="row"><span class="k">admitted</span><span class="mono">${{adm}}</span></div>`;
    if(s.k8s_job)body+=`<div class="row"><span class="k">k8s job</span><span class="mono">${{s.k8s_job.phase||'-'}}</span></div>`;
    const rs=Object.entries(s.reasons||{{}});if(rs.length)body+=`<div class="reasons">`+rs.map(([k,v])=>`${{v}}× ${{k}}`).join('<br>')+`</div>`;
  }}else{{
    const pct=s.pct==null?0:s.pct;
    body+=`<div class="bar"><i style="width:${{pct}}%"></i></div>`;
    body+=`<div class="row"><span class="k">done / planned</span><span class="mono">${{s.completed}} / ${{s.planned??'?'}} (${{s.pct??'-'}}%)</span></div>`;
    body+=`<div class="row"><span class="k">pass / fail</span><span class="mono">${{s.passed??'-'}} / ${{s.failed??'-'}}</span></div>`;
    body+=`<div class="row"><span class="k">model</span><span class="mono">${{s.model||'-'}}</span></div>`;
    body+=`<div class="row"><span class="k">elapsed / eta</span><span class="mono">${{dur(s.elapsed_s)}} / ${{dur(s.eta_s)}}</span></div>`;
  }}
  c.innerHTML=body;g.appendChild(c);
}}
if(!DATA.stages.length)g.innerHTML='<div class="card">No runs found yet.</div>';
</script></body></html>
"""


def write_outputs(snap: dict[str, Any], out: Path, refresh: int) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / "status.json").write_text(json.dumps(snap, indent=2), encoding="utf-8")
    html = DASHBOARD_TMPL.format(
        refresh=refresh, generated_at=snap["generated_at"], host=snap["host"],
        data_json=json.dumps(snap),
    )
    (out / "dashboard.html").write_text(html, encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser(description="Monitor DataDesigner generation runs.")
    ap.add_argument("--root", default=str(REPO / "ext/out/samples"), help="directory of run subdirs")
    ap.add_argument("--out", default=None, help="where to write status.json + dashboard.html (default: --root)")
    ap.add_argument("--synth-job", default="dd-stage6-synth", help="k8s Job name for the synth stage")
    ap.add_argument("--watch", type=int, default=0, help="refresh every N seconds (0 = one shot)")
    args = ap.parse_args()
    root = Path(args.root)
    out = Path(args.out) if args.out else root
    refresh = args.watch or 30
    while True:
        snap = collect(root, args.synth_job)
        write_outputs(snap, out, refresh)
        print("\033[2J\033[H" if args.watch else "", end="")
        print(render_console(snap))
        print(f"\n-> {out/'status.json'}\n-> {out/'dashboard.html'}")
        if not args.watch:
            return
        time.sleep(args.watch)


if __name__ == "__main__":
    main()
