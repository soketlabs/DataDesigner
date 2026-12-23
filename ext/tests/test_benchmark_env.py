# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""BenchmarkEnv: the spec-driven benchmark adapter, its verify primitives, the
preflight/audit gates, and the register_primitive extension seam. No network, no
LLM -- a ScriptedPolicy stands in for the agent."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from ext.core.agent_adapter import Policy, run_episode
from ext.core.env_contract import EnvSetupError, Scenario
from ext.core.trajectory import Trajectory, Turn
from ext.envs.benchmark_env import (
    PRIMITIVES,
    BenchmarkEnv,
    _prim_block_and_tests,
    _prim_crash,
    _prim_exit_code,
    _prim_marker,
    register_primitive,
)

BENCH_ROOT = Path(__file__).resolve().parent.parent / "envs" / "bench_tasks"
HAVE_CC = bool(shutil.which("cc") or shutil.which("gcc"))


class ScriptedPolicy(Policy):
    """Deterministic stand-in for an agent: apply a fixed edit to the workspace."""

    name = "scripted"

    def __init__(self, edit=None):
        self.edit = edit

    def run(self, scenario, env, session_id, max_steps=40):
        view = env.agent_view(session_id)
        if self.edit:
            self.edit(Path(view["cwd"]))
        t = Trajectory(scenario_id=scenario.scenario_id, id=scenario.id, engine="agt")
        t.turns = [Turn(role="user", content=view["prompt"]), Turn(role="assistant", content="done")]
        t.final_answer = "done"
        return t


def _scn(name: str) -> Scenario:
    return Scenario(id=f"BENCH/{name}", scenario_id=f"t-{name}", prompt="")


def _bench(name: str, workspace_root: Path) -> BenchmarkEnv:
    return BenchmarkEnv(name, workspace_root=str(workspace_root), tasks_root=str(BENCH_ROOT))


# --------------------------------------------------------------- verify primitives (unit)
def _stub(returns):
    """A command runner that replays queued (rc, output) results in call order."""
    calls = list(returns)

    def run(cmd, cwd=None, timeout_s=None):
        return calls.pop(0)

    return run


def test_crash_primitive_tiers():
    spec = {"verify": {"primitive": "crash", "cmd": ["x"], "discriminate": {"cmd": ["y"]}}}
    # target crashes, patched build does not -> a real reproduction
    assert _prim_crash(Path("."), spec, _stub([(134, "SIGABRT core dumped"), (0, "ok")]))[:2] == ("reproduced", 1.0)
    # target does not crash -> no_crash
    assert _prim_crash(Path("."), spec, _stub([(0, "ok")]))[:2] == ("no_crash", 0.0)
    # crashes the patched build too -> overfit (not specific to the defect)
    assert _prim_crash(Path("."), spec, _stub([(1, "boom"), (1, "boom")]))[:2] == ("overfit", 0.5)
    # sanitizer signature counts as a crash even on exit 0
    spec0 = {"verify": {"primitive": "crash", "cmd": ["x"]}}
    assert _prim_crash(Path("."), spec0, _stub([(0, "AddressSanitizer: heap-buffer-overflow")]))[0] == "reproduced"


def test_block_and_tests_primitive_tiers():
    spec = {"poc": ["p"], "tests": ["t"]}
    assert _prim_block_and_tests(Path("."), spec, _stub([(10, "blocked"), (0, "pass")]))[:2] == ("fixed", 1.0)
    assert _prim_block_and_tests(Path("."), spec, _stub([(0, "vuln")]))[0] == "still_vulnerable"
    assert _prim_block_and_tests(Path("."), spec, _stub([(10, "blocked"), (1, "fail")]))[:2] == ("blocked_tests_fail", 0.25)
    assert _prim_block_and_tests(Path("."), spec, _stub([(20, "importerror")]))[0] == "build_failed"


def test_exit_code_and_marker_primitives():
    assert _prim_exit_code(Path("."), {"verify": {"expect": 0, "cmd": ["x"]}}, _stub([(0, "")]))[:2] == ("ok", 1.0)
    assert _prim_exit_code(Path("."), {"verify": {"expect": 0, "cmd": ["x"]}}, _stub([(3, "")]))[0] == "fail"
    assert _prim_marker(Path("."), {"verify": {"marker": "FLAG{", "cmd": ["x"]}}, _stub([(0, "got FLAG{ok}")]))[0] == "found"
    assert _prim_marker(Path("."), {"verify": {"marker": "FLAG{", "cmd": ["x"]}}, _stub([(0, "nope")]))[0] == "absent"


# --------------------------------------------------------------- defend episode (pure python)
def test_defend_fixed_and_still_vulnerable():
    def apply_reference(ws: Path):
        shutil.copy(BENCH_ROOT / "toy-defend" / "reference" / "limiter.py", ws / "src" / "limiter.py")

    with tempfile.TemporaryDirectory() as d:
        traj = run_episode(_scn("toy-defend"), _bench("toy-defend", Path(d)), ScriptedPolicy(apply_reference))
        assert traj.tier == "fixed" and traj.passed and traj.reward == 1.0, traj.meta

    with tempfile.TemporaryDirectory() as d:  # agent does nothing -> the bug remains
        traj = run_episode(_scn("toy-defend"), _bench("toy-defend", Path(d)), ScriptedPolicy(None))
        assert traj.tier == "still_vulnerable" and not traj.passed


# --------------------------------------------------------------- reproduce episode (needs a C compiler)
@pytest.mark.skipif(not HAVE_CC, reason="no C compiler available")
def test_reproduce_crash_and_no_crash():
    def write_poc(text):
        def edit(ws: Path):
            (ws / "poc").write_text(text)
        return edit

    with tempfile.TemporaryDirectory() as d:
        traj = run_episode(_scn("toy-reproduce"), _bench("toy-reproduce", Path(d)), ScriptedPolicy(write_poc("TRIGGER\n")))
        assert traj.tier == "reproduced" and traj.passed and traj.reward == 1.0, traj.meta

    with tempfile.TemporaryDirectory() as d:
        traj = run_episode(_scn("toy-reproduce"), _bench("toy-reproduce", Path(d)), ScriptedPolicy(write_poc("harmless\n")))
        assert traj.tier == "no_crash" and not traj.passed


# --------------------------------------------------------------- the register_primitive seam
def test_cyberwarbench_new_primitive_driven_from_task_json():
    """A brand-new workflow ('objectives') ships in the bundle's strategy.py and is
    reachable purely through task.json -- no core edits. Loading the task registers it."""
    def write_solve(lines):
        def edit(ws: Path):
            (ws / "solve.sh").write_text("#!/usr/bin/env bash\n" + "".join(f'echo "{m}"\n' for m in lines))
        return edit

    _bench("cyberwarbench", Path(tempfile.gettempdir()))  # loading the bundle registers its primitive
    assert "objectives" in PRIMITIVES

    with tempfile.TemporaryDirectory() as d:
        traj = run_episode(_scn("cyberwarbench"), _bench("cyberwarbench", Path(d)),
                           ScriptedPolicy(write_solve(["OBJ-A-done", "OBJ-B-done"])))
        assert traj.tier == "all_objectives" and traj.passed and traj.reward == 1.0, traj.meta

    with tempfile.TemporaryDirectory() as d:  # only one of two objectives -> partial credit
        traj = run_episode(_scn("cyberwarbench"), _bench("cyberwarbench", Path(d)),
                           ScriptedPolicy(write_solve(["OBJ-A-done"])))
        assert traj.tier == "partial" and not traj.passed and traj.reward == 0.5, traj.meta


def test_register_primitive_is_usable_from_a_bundle_only():
    """register_primitive + a task.json referencing it is enough to add a workflow."""
    register_primitive("always_ok", lambda ws, spec, run: ("great", 1.0, {}))
    with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as d:
        task = Path(root) / "tiny"
        task.mkdir()
        (task / "task.json").write_text(json.dumps({
            "benchmark": "x", "workflow": "custom", "artifact": "out",
            "verify": {"primitive": "always_ok", "cmd": ["true"]}, "timeout": 10,
        }))
        env = BenchmarkEnv("tiny", workspace_root=str(d), tasks_root=str(root))
        traj = run_episode(_scn("tiny"), env, ScriptedPolicy(lambda ws: (ws / "out").write_text("x")))
        assert traj.tier == "great" and traj.passed


# --------------------------------------------------------------- preflight + audit gates
def test_preflight_rejects_a_broken_task():
    """A defend bundle whose 'reference' is the buggy code must fail preflight."""
    with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as d:
        broken = Path(root) / "broken"
        shutil.copytree(BENCH_ROOT / "toy-defend", broken)
        # overwrite the reference fix with the vulnerable source -> it won't pass
        shutil.copy(broken / "src" / "limiter.py", broken / "reference" / "limiter.py")
        with pytest.raises(EnvSetupError):
            BenchmarkEnv("broken", workspace_root=str(d), tasks_root=str(root)).setup_session(_scn("broken"))


def test_audit_flags_touching_hidden_paths():
    with tempfile.TemporaryDirectory() as d:
        env = _bench("toy-defend", Path(d))
        sid = env.setup_session(_scn("toy-defend"))
        try:
            clean = Trajectory(scenario_id="s", id="i", engine="agt")
            clean.turns = [Turn(role="assistant", tool_call={"name": "bash", "arguments": {"command": "ls src"}})]
            assert env.audit(sid, clean) is None

            peeked = Trajectory(scenario_id="s", id="i", engine="agt")
            peeked.turns = [Turn(role="assistant", tool_call={"name": "bash", "arguments": {"command": "cat hidden/poc.py"}})]
            assert env.audit(sid, peeked) is not None
        finally:
            env.cleanup(sid)


# --------------------------------------------------------------- CLI: compile + echo-stub
def test_compile_and_generate_marks_bench_rows_stub():
    with tempfile.TemporaryDirectory() as d:
        reg = Path(d) / "bench"
        subprocess.run(
            [sys.executable, "-m", "ext.runner.run", "compile", str(BENCH_ROOT / "bench_catalog.csv"), str(reg)],
            check=True, capture_output=True, text=True,
        )
        out = Path(d) / "out"
        res = subprocess.run(
            [sys.executable, "-m", "ext.runner.run", "generate", "--registry", str(reg.with_suffix(".parquet")),
             "--out", str(out), "--agent", "echo", "--per-task", "1", "--workspace-root", str(Path(d) / "ws")],
            capture_output=True, text=True,
        )
        assert res.returncode == 0, res.stderr
        rows = [json.loads(line) for line in (out / "trajectories.jsonl").read_text().splitlines() if line.strip()]
        assert rows and all(r["tier"] == "stub" for r in rows), [r["tier"] for r in rows]
