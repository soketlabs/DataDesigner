# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Run the agent policy against an EnvAdapter and capture a Trajectory.

``loop`` (the Rust ReAct agent, forked at feat/defensive-rust) is the default
policy. Its tools are bound to the env's ``execute``, so the agent acts inside
the benchmark container — the container is the sandbox, not loop's own microVM.

Two policies are provided:
  * LoopPolicy   -- shells out to the built `loop --print` binary (the real path).
  * EchoPolicy   -- a dependency-free policy used for local end-to-end testing
                    of the whole spine without the cluster or loop binary.

Swapping the policy is a one-line config change; everything downstream
(trajectory, grading, classify, ledger, export) is identical.
"""

from __future__ import annotations

import abc
import os
import subprocess
import tempfile
import uuid
from pathlib import Path

from ext.core.env_contract import EnvAdapter, Grade, Scenario, ToolCall
from ext.core.trajectory import Trajectory, Turn, from_loop_session


class Policy(abc.ABC):
    engine = "agt"

    @abc.abstractmethod
    def run(self, scenario: Scenario, env: EnvAdapter, session_id: str, max_steps: int) -> Trajectory: ...


class EchoPolicy(Policy):
    """A minimal agent: issues one scripted tool call then answers.

    Enough to exercise setup -> execute -> grade -> cleanup end to end and to
    validate the trajectory/ledger plumbing offline. Not a real agent.
    """

    def run(self, scenario: Scenario, env: EnvAdapter, session_id: str, max_steps: int = 4) -> Trajectory:
        traj = Trajectory(scenario_id=scenario.scenario_id, id=scenario.id, engine=self.engine)
        traj.turns.append(Turn(role="user", content=scenario.prompt))
        probe = ToolCall(name="noop", arguments={"probe": scenario.scenario_id})
        result = env.execute(session_id, probe)
        traj.turns.append(Turn(role="assistant", tool_call={"name": probe.name, "arguments": probe.arguments}))
        traj.turns.append(Turn(role="tool", tool_result={"status": result.status, "output": result.output}))
        traj.final_answer = result.output
        traj.turns.append(Turn(role="assistant", content=traj.final_answer))
        return traj


class LoopPolicy(Policy):
    """Drive the real loop binary headlessly and read back its session trace.

    Integration seam (requires `make build-loop`): loop is invoked with its
    tool backend pointed at a local shim that forwards every tool call to
    ``env.execute(session_id, ...)``. We reuse the loop_config pattern from
    cybergym_synthetic/loop_integration to write the tool config.
    """

    def __init__(self, loop_bin: str | None = None, model_endpoint: str | None = None, model: str | None = None):
        self.loop_bin = loop_bin or os.environ.get("LOOP_BIN", "loop")
        self.model_endpoint = model_endpoint or os.environ.get("LLM_ENDPOINT", "")
        self.model = model or os.environ.get("LLM_MODEL", "")

    def run(self, scenario: Scenario, env: EnvAdapter, session_id: str, max_steps: int = 40) -> Trajectory:
        workdir = Path(tempfile.mkdtemp(prefix=f"loop-{scenario.scenario_id}-"))
        session_file = workdir / "session.jsonl"
        # NOTE: the tool-forwarding shim (loop tool -> env.execute) and loop_config
        # emission are the concrete integration step wired in Phase 1. We invoke
        # loop in headless print mode and capture its session store.
        cmd = [
            self.loop_bin, "--print",
            "--session-file", str(session_file),
            "--max-steps", str(max_steps),
        ]
        if self.model:
            cmd += ["--model", self.model]
        if self.model_endpoint:
            cmd += ["--base-url", self.model_endpoint]
        traj = Trajectory(scenario_id=scenario.scenario_id, id=scenario.id, engine=self.engine)
        try:
            subprocess.run(cmd, input=scenario.prompt, text=True, cwd=workdir, timeout=max_steps * 60, check=False)
        except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
            traj.meta["loop_error"] = str(exc)
        traj.turns = from_loop_session(session_file) or [Turn(role="user", content=scenario.prompt)]
        if traj.turns and traj.turns[-1].role == "assistant":
            traj.final_answer = traj.turns[-1].content
        return traj


def run_episode(scenario: Scenario, env: EnvAdapter, policy: Policy, max_steps: int = 40) -> Trajectory:
    """Full guarded lifecycle: setup -> policy.run -> grade -> cleanup."""
    session_id = env.setup_session(scenario)
    try:
        traj = policy.run(scenario, env, session_id, max_steps=max_steps)
        grade: Grade = env.grade(session_id, scenario)
        traj.reward, traj.passed, traj.tier = grade.reward, grade.passed, grade.tier
        traj.meta["grade_detail"] = grade.detail
        return traj
    finally:
        env.cleanup(session_id)


def new_scenario_id() -> str:
    return uuid.uuid4().hex[:12]
