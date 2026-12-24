# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Run an agent policy against an EnvAdapter and capture a Trajectory.

Two policies:
  * LoopPolicy -- the real agent: the ``loop`` binary (Soket AI) in headless
                  ``--print`` mode. It works with its own native bash / read /
                  write / edit tools in the environment's working directory, so
                  the *container that runs this code* is the sandbox. Config is
                  written to a throwaway ``LOOP_CODING_AGENT_DIR`` per episode and
                  the full trajectory is read back from that episode's
                  ``sessions.db`` (same pattern as cybergym's loop_integration).
  * EchoPolicy -- a scripted placeholder (one no-op tool call) for testing the
                  spine without the agent or a cluster. Never training data.
"""

from __future__ import annotations

import abc
import json
import os
import subprocess
import tempfile
import uuid
from pathlib import Path

from ext.core.env_contract import EnvAdapter, EnvSetupError, Grade, Scenario, ToolCall
from ext.core.llm_proxy import RecordingProxy
from ext.core.trajectory import (
    Trajectory,
    Turn,
    from_chat_log,
    from_loop_entries,
    read_chat_log,
    read_loop_session,
)


class Policy(abc.ABC):
    engine = "agt"
    name = "base"

    @abc.abstractmethod
    def run(self, scenario: Scenario, env: EnvAdapter, session_id: str, max_steps: int) -> Trajectory: ...


class EchoPolicy(Policy):
    """A minimal scripted agent: one no-op tool call, then answers. Not a real agent."""

    name = "echo"

    def run(self, scenario: Scenario, env: EnvAdapter, session_id: str, max_steps: int = 4) -> Trajectory:
        traj = Trajectory(scenario_id=scenario.scenario_id, id=scenario.id, engine=self.engine)
        traj.turns.append(Turn(role="user", content=scenario.prompt))
        probe = ToolCall(name="noop", arguments={"probe": scenario.scenario_id})
        result = env.execute(session_id, probe)
        traj.turns.append(Turn(role="assistant", tool_call={"name": probe.name, "arguments": probe.arguments}))
        traj.turns.append(Turn(role="tool", tool_result={"status": result.status, "output": result.output}))
        traj.final_answer = result.output
        traj.turns.append(Turn(role="assistant", content=traj.final_answer))
        traj.meta["agent"] = self.name
        return traj


class LoopPolicy(Policy):
    """Drive the real ``loop`` agent headlessly in the environment's working directory."""

    name = "loop"
    provider_id = "llm"

    def __init__(
        self,
        loop_bin: str | None = None,
        endpoint: str | None = None,
        model: str | None = None,
        api_key: str | None = None,
        timeout: int = 1800,
        context_window: int | None = None,
        max_tokens: int | None = None,
        ttfb_ms: int | None = None,
    ):
        self.loop_bin = loop_bin or os.environ.get("LOOP_BIN", "loop")
        self.endpoint = endpoint or os.environ.get("LLM_ENDPOINT", "")
        self.model = model or os.environ.get("LLM_MODEL", "")
        self.api_key = api_key if api_key is not None else os.environ.get("LLM_API_KEY", "")
        self.timeout = int(timeout)
        self.context_window = int(context_window or os.environ.get("LOOP_CONTEXT_WINDOW", 131072))
        self.max_tokens = int(max_tokens or os.environ.get("LOOP_MAX_TOKENS", 16384))
        # loop aborts a turn if the model sends no response headers within this time
        # (its default is 60 s, too short for a reasoning model on a busy server).
        self.ttfb_ms = int(ttfb_ms if ttfb_ms is not None else os.environ.get("LOOP_TTFB_MS", 600_000))
        if not self.endpoint or not self.model:
            raise ValueError("LoopPolicy needs an LLM: set LLM_ENDPOINT and LLM_MODEL")

    def write_agent_dir(self, agent_dir: Path, base_url: str | None = None) -> Path:
        """Self-contained loop config (settings / models / auth), isolated from ~/.loop."""
        agent_dir.mkdir(parents=True, exist_ok=True)
        provider = {"id": self.provider_id, "name": self.provider_id, "baseUrl": base_url or self.endpoint}
        settings = {
            # loop only treats a custom provider as connected when it is listed here.
            "providers": [provider],
            "defaultProvider": self.provider_id,
            "defaultModel": self.model,
            "permissionMode": "full-access",  # headless: nobody to approve tool calls
            "responseHeaderTimeoutMs": self.ttfb_ms,
            "toolPermissions": {
                "bash": "allow", "write": "allow", "edit": "allow", "read": "allow",
                "web_fetch": "deny", "web_search": "deny",
            },
        }
        models = {
            "providers": [
                {
                    **provider,
                    "models": [
                        {
                            "id": self.model,
                            "name": self.model,
                            "contextWindow": self.context_window,
                            "maxTokens": self.max_tokens,
                            "reasoning": True,
                        }
                    ],
                }
            ]
        }
        (agent_dir / "settings.json").write_text(json.dumps(settings, indent=2))
        (agent_dir / "models.json").write_text(json.dumps(models, indent=2))
        if self.api_key and self.api_key.strip().upper() != "EMPTY":
            auth = agent_dir / "auth.json"
            auth.write_text(json.dumps({"providers": {self.provider_id: {"type": "apiKey", "key": self.api_key}}}))
            os.chmod(auth, 0o600)
        return agent_dir

    def argv(self, prompt: str, cwd: str) -> list[str]:
        return [
            self.loop_bin,
            "--print", prompt,
            "--cwd", cwd,
            "--provider", self.provider_id,
            "--model", self.model,
            "--permission-mode", "full-access",
            "--no-web",
            "--no-context-files",
        ]

    def run(self, scenario: Scenario, env: EnvAdapter, session_id: str, max_steps: int = 40) -> Trajectory:
        view = env.agent_view(session_id)
        if not view:
            raise ValueError(f"LoopPolicy needs an environment with a working directory; {env.name!r} has none")
        state = Path(view.get("state_dir") or tempfile.mkdtemp(prefix="loop-state-"))
        session_dir = state / "session"
        session_dir.mkdir(parents=True, exist_ok=True)
        call_log = state / "llm_calls.jsonl"
        # Record every LLM call at the network boundary: loop's own session store is not
        # flushed in --print mode and is discarded when a run is killed.
        proxy = RecordingProxy(self.endpoint, call_log, timeout=max(self.timeout, self.ttfb_ms / 1000 + 60))
        base_url = proxy.start()
        agent_dir = self.write_agent_dir(state / "agent", base_url=base_url)
        run_env = dict(os.environ, LOOP_CODING_AGENT_DIR=str(agent_dir), LOOP_CODING_AGENT_SESSION_DIR=str(session_dir))

        rc, stdout, stderr, timed_out = -1, "", "", False
        try:
            proc = subprocess.run(
                self.argv(view["prompt"], view["cwd"]),
                env=run_env, capture_output=True, text=True, timeout=self.timeout,
            )
            rc, stdout, stderr = proc.returncode, proc.stdout, proc.stderr
        except subprocess.TimeoutExpired as exc:
            timed_out, rc = True, 124
            stdout = exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            stderr = exc.stderr.decode("utf-8", "replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        except OSError as exc:  # binary missing / not executable
            stderr = f"could not start loop: {exc}"
        finally:
            proxy.stop()

        turns, usage, stats, tools = from_chat_log(read_chat_log(call_log))
        trace_source = "proxy" if turns else "none"
        if not turns:  # fall back to loop's own store (works when loop does flush it)
            turns, usage, session_stats = from_loop_entries(read_loop_session(session_dir))
            stats = {**stats, **session_stats}
            trace_source = "sessions" if turns else "none"
        traj = Trajectory(scenario_id=scenario.scenario_id, id=scenario.id, engine=self.engine)
        traj.turns = turns or [Turn(role="user", content=view["prompt"])]
        traj.usage = usage
        last_text = next((t.content for t in reversed(traj.turns) if t.role == "assistant" and t.content), "")
        traj.final_answer = last_text or stdout.strip()
        traj.meta.update(
            {
                "agent": self.name,
                "model": self.model,
                "loop_returncode": rc,
                "timed_out": timed_out,
                "loop_stderr_tail": stderr[-2000:],
                "trace_source": trace_source,
                "tools": tools,
                **stats,
            }
        )
        if stats["assistant_turns"] == 0 and rc != 0 and not timed_out:
            traj.tier = "agent_error"  # loop failed before doing anything (LLM unreachable, bad config)
        if stats["assistant_turns"] == 0 and (rc == 0 or timed_out):
            traj.meta["trace_missing"] = True  # loop ran but its session store was empty/unreadable
        return traj


def run_episode(scenario: Scenario, env: EnvAdapter, policy: Policy, max_steps: int = 40) -> Trajectory:
    """Guarded lifecycle: setup -> policy.run -> artifacts -> grade -> audit -> cleanup."""
    try:
        session_id = env.setup_session(scenario)
    except EnvSetupError as exc:
        traj = Trajectory(scenario_id=scenario.scenario_id, id=scenario.id, engine=policy.engine, tier="env_error")
        traj.meta["error"] = str(exc)
        return traj
    try:
        traj = policy.run(scenario, env, session_id, max_steps=max_steps)
        traj.meta.update(env.artifacts(session_id))
        if traj.tier == "agent_error":
            traj.reward, traj.passed = 0.0, False
            return traj
        grade: Grade = env.grade(session_id, scenario)
        problem = env.audit(session_id, traj)
        if problem:
            grade = Grade(reward=0.0, passed=False, tier="integrity", detail={**grade.detail, "integrity": problem})
        traj.reward, traj.passed, traj.tier = grade.reward, grade.passed, grade.tier
        traj.meta["grade_detail"] = grade.detail
        if traj.meta.get("timed_out"):
            # The workspace is graded (its reward is kept), but an episode cut off by the
            # time limit has an incomplete trajectory: it never counts as passed.
            traj.meta["graded_tier"] = grade.tier
            traj.tier, traj.passed = "timeout", False
        return traj
    finally:
        env.cleanup(session_id)


def new_scenario_id() -> str:
    return uuid.uuid4().hex[:12]
