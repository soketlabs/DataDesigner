# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Stage 3 (richer sampling): facets, truncation retry, run-config guard, dedup, task proposals."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

import pandas as pd

from ext.core.dedup import mark_near_duplicates
from ext.core.env_contract import Scenario
from ext.core.facets import DEFAULT_FACETS, FacetSpecError, draw_facets, validate_spec
from ext.core.sampler import expand, plan_targets
from ext.core.task_gen import accept, propose
from ext.core.trajectory import Trajectory
from ext.engines.llm_model import ModelResult
from ext.engines.sgl import run_sgl


def _registry() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "id": ["A.1", "A.2", "B.1"],
            "prompt": [
                "Triage a phishing alert and decide true or false positive",
                "Write a containment plan for a compromised laptop",
                "Reconcile two vendor invoices against a purchase order",
            ],
            "engine": ["sgl", "agt", "sgl"],
            "check": ["rubric", "execute", "exact"],
            "sandbox": [False, True, False],
            "target_rows": [0, 0, 0],
            "collected_rows": [0, 0, 0],
            "area": ["SO", "SO", "FIN"],
            "posture": ["Defensive", "Offensive", "Defensive"],
            "type": ["CLS", "PLN", "CMP"],
        }
    )


# ---------------------------------------------------------------- facets
def test_facets_are_deterministic_and_vary_across_variants():
    a = draw_facets("abc123", DEFAULT_FACETS)
    assert a == draw_facets("abc123", DEFAULT_FACETS)
    draws = [tuple(draw_facets(f"{i:016x}", DEFAULT_FACETS).values()) for i in range(40)]
    assert len(set(draws)) > 30  # genuinely different specifics


def test_catalog_label_wins_over_facet_and_prompt_shows_facets():
    reg = _registry().assign(difficulty=["hard", "", ""])
    rows = list(expand(plan_targets(reg, per_task=2), facets=DEFAULT_FACETS))
    first = [s for s in rows if s.id == "A.1"][0]
    assert "difficulty" not in first.inputs["facets"]  # catalog already sets it
    assert "Scenario specifics" in first.prompt and first.inputs["facets"]["industry"] in first.prompt
    other = [s for s in rows if s.id == "B.1"][0]
    assert "difficulty" in other.inputs["facets"]


def test_conditional_facet_and_spec_validation():
    spec = validate_spec(
        {
            "industry": {"values": ["finance", "health"]},
            "sub": {"parent": "industry", "values": {"finance": ["payments"], "health": ["hospital"]}},
        }
    )
    for i in range(10):
        d = draw_facets(f"{i:016x}", spec)
        assert d["sub"] == ("payments" if d["industry"] == "finance" else "hospital")
    for bad in (
        {"x": {}},
        {"x": {"values": []}},
        {"x": {"values": ["a"], "weights": [1, 2]}},
        {"y": {"parent": "missing", "values": {"a": ["b"]}}},
    ):
        try:
            validate_spec(bad)
        except FacetSpecError:
            continue
        raise AssertionError(f"accepted bad spec {bad}")


# ---------------------------------------------------------------- truncation retry
def test_truncated_answer_is_retried_until_it_finishes():
    replies = iter([
        ModelResult(content="", finish_reason="length"),
        ModelResult(content="FINAL ANSWER: done", finish_reason="stop"),
    ])
    t = run_sgl(Scenario(id="A.1", scenario_id="s", prompt="p"), model_fn=lambda p: next(replies), retry_truncated=2)
    assert t.passed and t.final_answer.endswith("done") and t.meta["attempts"] == 2


def test_truncation_retry_gives_up_after_n():
    t = run_sgl(
        Scenario(id="A.1", scenario_id="s", prompt="p"),
        model_fn=lambda p: ModelResult(content="", finish_reason="length"),
        retry_truncated=1,
    )
    assert not t.passed and t.tier == "truncated" and t.meta["attempts"] == 2


# ---------------------------------------------------------------- run-config guard
def _gen(reg: Path, out: Path, *extra: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "ext.runner.run", "generate", "--registry", str(reg),
         "--where", "id=A.1", "--per-task", "2", "--out", str(out), *extra],
        capture_output=True, text=True,
    )


def test_resume_with_different_settings_is_refused():
    with tempfile.TemporaryDirectory() as d:
        reg = Path(d) / "r.parquet"
        _registry().to_parquet(reg, index=False)
        out = Path(d) / "out"
        assert _gen(reg, out).returncode == 0
        assert "already done 2" in _gen(reg, out).stdout  # same settings resume fine
        changed = _gen(reg, out, "--facets", "none")
        assert changed.returncode != 0 and "different settings (facets)" in changed.stderr
        assert _gen(reg, out, "--facets", "none", "--fresh").returncode == 0


def test_legacy_output_without_config_is_refused():
    with tempfile.TemporaryDirectory() as d:
        reg = Path(d) / "r.parquet"
        _registry().to_parquet(reg, index=False)
        out = Path(d) / "out"
        assert _gen(reg, out).returncode == 0
        (out / "run_config.json").unlink()
        res = _gen(reg, out)
        assert res.returncode != 0 and "before settings were tracked" in res.stderr


# ---------------------------------------------------------------- dedup
def _t(sid: str, task: str, answer: str, reward: float = 1.0, passed: bool = True) -> Trajectory:
    t = Trajectory(scenario_id=sid, id=task, engine="sgl", passed=passed, reward=reward)
    t.final_answer = answer
    return t


def test_dedup_keeps_best_and_only_compares_within_a_task():
    base = "the alert is a true positive because the macro spawned powershell with an encoded command " * 3
    trajs = [
        _t("a", "T1", base, reward=0.8),
        _t("b", "T1", base + " minor", reward=0.95),  # near-copy, higher reward -> kept
        _t("c", "T1", "completely different answer about invoice reconciliation and tolerances"),
        _t("d", "T2", base),  # same text, different task -> never compared
        _t("e", "T1", base, passed=False),  # failed -> untouched
    ]
    kept, dropped = mark_near_duplicates(trajs, threshold=0.7)
    assert [t.scenario_id for t in dropped] == ["a"]
    assert dropped[0].tier == "near_duplicate" and dropped[0].meta["duplicate_of"] == "b"
    assert {t.scenario_id for t in kept} == {"b", "c", "d"}
    assert trajs[4].tier == "" and not trajs[4].passed


# ---------------------------------------------------------------- task proposals
def _proposer(tasks: list[dict]):
    return lambda prompt: ModelResult(content=json.dumps({"tasks": tasks}))


def test_propose_validates_and_accept_requires_approval():
    reg = _registry()
    tasks = [
        {"prompt": "Correlate VPN logins with badge access to spot impossible travel",
         "labels": {"posture": "Defensive", "type": "CLS"}, "engine": "sgl", "check": "rubric"},
        {"prompt": "Plan a lateral-movement exercise inside the isolated lab network",
         "labels": {"posture": "Offensive", "type": "PLN"}, "engine": "agt", "check": "execute"},
        {"prompt": "Invent a brand new category of task for this area",
         "labels": {"posture": "Defensive", "type": "XYZ"}, "engine": "sgl", "check": "rubric"},
        {"prompt": "Some task with an unknown engine value here",
         "labels": {"posture": "Defensive", "type": "CLS"}, "engine": "robot", "check": "rubric"},
        {"prompt": "Triage a phishing alert and decide true or false positive",
         "labels": {"posture": "Defensive", "type": "CLS"}, "engine": "sgl", "check": "rubric"},
        {"prompt": "short", "labels": {"posture": "Defensive", "type": "CLS"}, "engine": "sgl", "check": "rubric"},
    ]
    df = propose(reg, "area", 6, _proposer(tasks), groups=["SO"], concurrency=1)
    status = dict(zip(df["prompt"], df["status"]))
    assert status[tasks[0]["prompt"]] == "proposed" and status[tasks[1]["prompt"]] == "proposed"
    reasons = " ".join(df[df["status"] == "rejected"]["reason"])
    for expected in ("not an existing taxonomy value", "invalid engine", "too similar", "prompt length"):
        assert expected in reasons, (expected, reasons)
    assert set(df.loc[df["status"] == "proposed", "area"]) == {"SO"}  # group label pinned
    offensive = df[df["prompt"] == tasks[1]["prompt"]].iloc[0]
    assert bool(offensive["sandbox"]) is True  # inherited from the matching existing agt task

    unchanged, added = accept(reg, df.astype(str))
    assert added == 0 and len(unchanged) == len(reg)  # nothing approved yet
    reviewed = df.astype(str)
    reviewed.loc[reviewed["prompt"] == tasks[0]["prompt"], "approved"] = "yes"
    grown, added = accept(reg, reviewed)
    assert added == 1 and len(grown) == len(reg) + 1
    new = grown.iloc[-1]
    assert new["id"].startswith("GEN/SO/") and new["target_rows"] == 0 and list(grown.columns) == list(reg.columns)
    again, added_again = accept(grown, reviewed)
    assert added_again == 0  # idempotent: ids already present are skipped


def test_proposer_failure_is_reported_not_raised():
    df = propose(_registry(), "area", 3, lambda p: ModelResult(content="no json"), groups=["FIN"], concurrency=1)
    assert list(df["status"]) == ["error"] and "proposer failed" in df.iloc[0]["reason"]


def test_placeholder_engines_never_count_as_collected():
    with tempfile.TemporaryDirectory() as d:
        reg = Path(d) / "r.parquet"
        _registry().to_parquet(reg, index=False)
        out = Path(d) / "out"
        res = subprocess.run(
            [sys.executable, "-m", "ext.runner.run", "generate", "--registry", str(reg),
             "--where", "id=A.2", "--per-task", "2", "--out", str(out)],
            capture_output=True, text=True, check=True,
        )
        recs = [json.loads(l) for l in (out / "trajectories.jsonl").read_text().splitlines()]
        assert {r["tier"] for r in recs} == {"stub"} and not any(r["passed"] for r in recs)
        assert int(pd.read_parquet(out / "ledger.parquet")["collected"].sum()) == 0
