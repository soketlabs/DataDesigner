# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Propose new task families from an existing taxonomy, behind a human review gate.

The sampler only makes *variants* of task families already in the catalog. This
module grows the catalog itself: for each group of the taxonomy (e.g. each area),
an LLM sees the existing tasks and the allowed label values and proposes K new
task families that fit the group but are not yet covered.

Every proposal is validated before a human sees it:
  * the objective is a non-trivial, single task (length bounds);
  * ``engine`` / ``check`` are valid codes;
  * every label uses a value that already exists in the taxonomy (no invented
    categories), and the grouping label is pinned to the group;
  * it is not a near-copy of an existing task in the group or of another
    proposal (word 3-gram Jaccard).

Proposals are written to a CSV with an empty ``approved`` column. Nothing touches
the registry until ``accept`` is run on the reviewed file. Accepted rows get ids
``GEN/<group>/<hash>``, so generated tasks are always distinguishable.

Domain-agnostic: it reads whatever label columns the registry declares.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pandas as pd

from ext.catalog.compile import REGISTRY_COLUMNS
from ext.catalog.schema import Check, Engine
from ext.core.dedup import jaccard, shingles
from ext.core.rubric import parse_judge_output as extract_json_object

PROPOSER_SYSTEM = (
    "You design task taxonomies for synthetic training data. You propose new, concrete, "
    "realistic tasks that fill genuine gaps, never rephrasings of existing ones. "
    "Reply with a single JSON object and nothing else."
)

MIN_PROMPT_CHARS = 20
MAX_PROMPT_CHARS = 1200
DEFAULT_SIMILARITY = 0.5
_APPROVED = {"y", "yes", "true", "1", "approve", "approved"}

ModelFn = Callable[[str], Any]


def label_columns(registry: pd.DataFrame) -> list[str]:
    return [c for c in registry.columns if c not in REGISTRY_COLUMNS]


def allowed_values(registry: pd.DataFrame, labels: list[str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for col in labels:
        vals = registry[col].astype(str).str.strip()
        out[col] = sorted(v for v in vals.unique() if v and v != "nan")
    return out


def _one_line(text: str) -> str:
    return " | ".join(part.strip() for part in str(text).splitlines() if part.strip())


def build_prompt(
    group_col: str,
    group_val: str,
    siblings: list[str],
    allowed: dict[str, list[str]],
    k: int,
    max_siblings: int = 80,
) -> str:
    shown = siblings[:max_siblings]
    existing = "\n".join(f"- {_one_line(s)}" for s in shown)
    more = f"\n(... and {len(siblings) - len(shown)} more)" if len(siblings) > len(shown) else ""
    dims = "\n".join(
        f'- "{col}": one of {vals}' for col, vals in allowed.items() if col != group_col
    )
    label_keys = ", ".join(f'"{c}": "<value>"' for c in allowed if c != group_col)
    return (
        f"TAXONOMY GROUP: {group_col} = {group_val}\n\n"
        f"EXISTING TASKS IN THIS GROUP (do not repeat or paraphrase any of these):\n{existing}{more}\n\n"
        f"LABELS (use only the listed values):\n{dims}\n"
        f'- "engine": "sgl" (single answer), "mlt" (multi-turn conversation) or "agt" (agentic, uses tools in an environment)\n'
        f'- "check": "exact" (one correct answer), "rubric" (judged against criteria), "execute" (verified by running it) or "expert" (human review)\n\n'
        f"Propose {k} NEW tasks that belong in this group and are not covered above. Each must be one "
        f"concrete, self-contained objective written in the same style and granularity as the existing "
        f"tasks, with labels that genuinely fit it.\n\n"
        f'Return exactly: {{"tasks": [{{"prompt": "<objective>", "labels": {{{label_keys}}}, '
        f'"engine": "<engine>", "check": "<check>"}}]}}'
    )


def _gen_id(group_val: str, prompt: str) -> str:
    return f"GEN/{group_val}/{hashlib.sha1(prompt.encode()).hexdigest()[:8]}"


def _inherit_sandbox(registry: pd.DataFrame, labels: dict[str, str], engine: str) -> bool:
    """Isolated sandbox if an existing task with the same engine and labels uses one."""
    if "sandbox" not in registry.columns:
        return False
    mask = registry["engine"].astype(str) == engine
    for col, val in labels.items():
        mask &= registry[col].astype(str).str.strip() == val
    return bool(registry.loc[mask, "sandbox"].astype(bool).any())


def validate(
    proposal: Any,
    group_col: str,
    group_val: str,
    allowed: dict[str, list[str]],
    seen: list[tuple[str, frozenset[int]]],
    registry: pd.DataFrame,
    similarity: float = DEFAULT_SIMILARITY,
) -> tuple[dict[str, Any], str]:
    """Return (row, reason). ``reason`` is empty when the proposal is valid."""
    if not isinstance(proposal, dict):
        return {}, "not an object"
    prompt = str(proposal.get("prompt", "")).strip()
    engine = str(proposal.get("engine", "")).strip().lower()
    check = str(proposal.get("check", "")).strip().lower()
    raw_labels = proposal.get("labels") if isinstance(proposal.get("labels"), dict) else {}
    row: dict[str, Any] = {"prompt": prompt, "engine": engine, "check": check}

    labels: dict[str, str] = {}
    for col in allowed:
        labels[col] = group_val if col == group_col else str(raw_labels.get(col, "")).strip()
    row.update(labels)

    if not MIN_PROMPT_CHARS <= len(prompt) <= MAX_PROMPT_CHARS:
        return row, f"prompt length {len(prompt)} outside {MIN_PROMPT_CHARS}-{MAX_PROMPT_CHARS}"
    if engine not in {e.value for e in Engine}:
        return row, f"invalid engine {engine!r}"
    if check not in {c.value for c in Check}:
        return row, f"invalid check {check!r}"
    for col, val in labels.items():
        if val not in allowed[col]:
            return row, f"label {col}={val!r} is not an existing taxonomy value"

    sh = shingles(prompt, n=3)
    for other_id, other_sh in seen:
        sim = jaccard(sh, other_sh)
        if sim >= similarity:
            return row, f"too similar to {other_id} (similarity {sim:.2f})"

    row["id"] = _gen_id(group_val, prompt)
    row["sandbox"] = _inherit_sandbox(registry, {c: v for c, v in labels.items()}, engine)
    seen.append((row["id"], sh))
    return row, ""


def propose_for_group(
    registry: pd.DataFrame,
    group_col: str,
    group_val: str,
    k: int,
    model_fn: ModelFn,
    similarity: float = DEFAULT_SIMILARITY,
) -> list[dict[str, Any]]:
    labels = label_columns(registry)
    allowed = allowed_values(registry, labels)
    group = registry[registry[group_col].astype(str).str.strip() == group_val]
    siblings = group["prompt"].astype(str).tolist()
    seen = [(str(r["id"]), shingles(str(r["prompt"]), n=3)) for r in group.to_dict("records")]

    try:
        reply = model_fn(build_prompt(group_col, group_val, siblings, allowed, k))
        text = getattr(reply, "content", reply)
        tasks = extract_json_object(str(text)).get("tasks", [])
        if not isinstance(tasks, list):
            raise ValueError("'tasks' is not a list")
    except Exception as exc:
        return [{"group": group_val, "status": "error", "reason": f"proposer failed: {exc}"}]

    results = []
    for proposal in tasks:
        row, reason = validate(proposal, group_col, group_val, allowed, seen, registry, similarity)
        row.update({"group": group_val, "status": "rejected" if reason else "proposed", "reason": reason})
        results.append(row)
    return results


def propose(
    registry: pd.DataFrame,
    group_col: str,
    k: int,
    model_fn: ModelFn,
    groups: list[str] | None = None,
    concurrency: int = 4,
    similarity: float = DEFAULT_SIMILARITY,
) -> pd.DataFrame:
    if group_col not in registry.columns:
        raise ValueError(f"--group-by {group_col!r} is not a registry column")
    all_groups = sorted(v for v in registry[group_col].astype(str).str.strip().unique() if v and v != "nan")
    targets = [g for g in all_groups if groups is None or g in groups]
    with ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
        batches = list(pool.map(lambda g: propose_for_group(registry, group_col, g, k, model_fn, similarity), targets))
    rows = [r for batch in batches for r in batch]
    labels = label_columns(registry)
    cols = ["approved", "status", "reason", "group", "id", "prompt", "engine", "check", "sandbox", *labels]
    df = pd.DataFrame(rows)
    for c in cols:
        if c not in df.columns:
            df[c] = ""
    df["approved"] = ""
    return df[cols]


def accept(registry: pd.DataFrame, reviewed: pd.DataFrame, accept_all: bool = False) -> tuple[pd.DataFrame, int]:
    """Append approved proposals to the registry; returns (new_registry, n_added)."""
    ok = reviewed["status"].astype(str) == "proposed"
    if not accept_all:
        ok &= reviewed["approved"].astype(str).str.strip().str.lower().isin(_APPROVED)
    chosen = reviewed[ok].copy()
    chosen = chosen[~chosen["id"].isin(registry["id"])]
    if chosen.empty:
        return registry, 0
    chosen["sandbox"] = chosen["sandbox"].astype(str).str.strip().str.lower().isin({"true", "1", "yes"})
    chosen["target_rows"] = 0
    chosen["collected_rows"] = 0
    new_rows = chosen[[c for c in registry.columns if c in chosen.columns]]
    out = pd.concat([registry, new_rows], ignore_index=True)
    for col in registry.columns:
        out[col] = out[col].astype(registry[col].dtype)
    return out, len(new_rows)
