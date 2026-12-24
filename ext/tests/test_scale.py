# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Stage 2 (scale): volume planning, deterministic ids, sharding, checkpoint/resume, merge."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

import pandas as pd

from ext.core.sampler import expand, plan_targets, scenario_key, shard_of
from ext.core.trajectory import Trajectory, Turn
from ext.runner.store import TrajectoryStore


def _registry(n: int = 5) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "id": [f"T.{i}" for i in range(n)],
            "prompt": [f"task {i}" for i in range(n)],
            "engine": ["sgl"] * n,
            "check": ["rubric"] * n,
            "sandbox": [False] * n,
            "target_rows": [0] * n,
            "collected_rows": [0] * n,
            "domain": ["a", "b", "a", "b", "a"][:n],
        }
    )


def test_plan_per_task_budget_and_limit():
    reg = _registry()
    assert plan_targets(reg, per_task=3)["target_rows"].tolist() == [3] * 5
    budgeted = plan_targets(reg, budget=12)["target_rows"].tolist()
    assert sum(budgeted) == 12 and budgeted == [3, 3, 2, 2, 2]
    assert plan_targets(reg, per_task=10, limit=4)["target_rows"].max() == 4


def test_scenario_ids_are_deterministic_and_distinct():
    assert scenario_key("T.1", 0) == scenario_key("T.1", 0)
    ids = [s.scenario_id for s in expand(plan_targets(_registry(), per_task=4))]
    assert len(ids) == len(set(ids)) == 20
    assert ids == [s.scenario_id for s in expand(plan_targets(_registry(), per_task=4))]


def test_shards_are_disjoint_and_cover_everything():
    ids = [s.scenario_id for s in expand(plan_targets(_registry(), per_task=20))]
    parts = [{i for i in ids if shard_of(i, 4) == k} for k in range(4)]
    assert set().union(*parts) == set(ids)
    assert sum(len(p) for p in parts) == len(ids)
    assert all(parts)  # every shard gets work


def _traj(sid: str, tier: str = "", passed: bool = True) -> Trajectory:
    t = Trajectory(scenario_id=sid, id="T.0", engine="sgl", passed=passed, tier=tier)
    t.turns = [Turn(role="user", content="q"), Turn(role="assistant", content="a", reasoning="r")]
    return t


def test_store_last_wins_skips_corrupt_and_retries_errors():
    with tempfile.TemporaryDirectory() as d:
        store = TrajectoryStore(Path(d) / "t.jsonl")
        store.append(_traj("a"))
        store.append(_traj("b", tier="gen_error", passed=False))
        with store.path.open("a") as fh:
            fh.write('{"scenario_id": "c", "trunc')  # simulated crash mid-write
        assert set(store.load()) == {"a", "b"}
        assert store.done_ids() == {"a"}  # b is a transient error -> re-run on resume
        store.append(_traj("b", tier="pass"))  # the retry succeeds
        assert store.done_ids() == {"a", "b"}
        out = store.compact()
        assert sorted(t.scenario_id for t in out) == ["a", "b"]
        assert len(store.path.read_text().splitlines()) == 2
        assert out[0].turns[1].reasoning == "r"  # round-trips through from_dict


def _run(*argv: str) -> str:
    res = subprocess.run(
        [sys.executable, "-m", "ext.runner.run", *argv], capture_output=True, text=True, check=True
    )
    return res.stdout


def test_resume_and_shard_merge_end_to_end_offline():
    with tempfile.TemporaryDirectory() as d:
        reg_path = Path(d) / "registry.parquet"
        _registry().to_parquet(reg_path, index=False)
        out = Path(d) / "out"

        # 1) full run, then simulate a kill by dropping half the checkpoint.
        _run("generate", "--registry", str(reg_path), "--per-task", "4", "--out", str(out))
        ckpt = out / "trajectories.jsonl"
        lines = ckpt.read_text().splitlines()
        assert len(lines) == 20
        ckpt.write_text("\n".join(lines[:8]) + "\n")
        resumed = _run("generate", "--registry", str(reg_path), "--per-task", "4", "--out", str(out))
        assert "already done 8; to run 12" in resumed
        assert len(ckpt.read_text().splitlines()) == 20
        again = _run("generate", "--registry", str(reg_path), "--per-task", "4", "--out", str(out))
        assert "already done 20; to run 0" in again

        # 2) the same work split over 3 shards, then merged.
        sout = Path(d) / "sharded"
        for k in range(3):
            _run("generate", "--registry", str(reg_path), "--per-task", "4", "--out", str(sout), "--shard", f"{k}/3")
        merged = _run("merge", "--out", str(sout))
        assert "20 trajectories" in merged
        ids = {json.loads(l)["scenario_id"] for l in (sout / "merged" / "trajectories.jsonl").read_text().splitlines()}
        assert ids == {json.loads(l)["scenario_id"] for l in ckpt.read_text().splitlines()}
        led = pd.read_parquet(sout / "merged" / "ledger.parquet")
        assert int(led["collected"].sum()) == 20 and int(led["target_rows"].sum()) == 20
