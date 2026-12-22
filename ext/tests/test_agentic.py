# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Stage 4 (agentic defend path): defend tasks, PatchTaskEnv, loop trace parsing,
LoopPolicy (against a fake loop binary), and the runner's safety guard."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pandas as pd

from ext.core.agent_adapter import LoopPolicy, Policy, run_episode
from ext.core.env_contract import Scenario
from ext.core.trajectory import Trajectory, Turn, from_chat_log, from_loop_entries, read_loop_session
from ext.envs.patch_env import TASKS_ROOT, PatchTaskEnv, available_tasks

FAKE_LOOP = str(Path(__file__).parent / "fixtures" / "fake_loop.py")
TASKS = ["c-stack-overflow", "py-path-traversal", "py-sql-injection"]


class ScriptedPolicy(Policy):
    """Applies a fixed edit to the workspace -- a deterministic stand-in for an agent."""

    name = "scripted"

    def __init__(self, edit=None, tool_args=None):
        self.edit, self.tool_args = edit, tool_args

    def run(self, scenario, env, session_id, max_steps=40):
        view = env.agent_view(session_id)
        if self.edit:
            self.edit(Path(view["cwd"]))
        t = Trajectory(scenario_id=scenario.scenario_id, id=scenario.id, engine="agt")
        t.turns = [Turn(role="user", content=view["prompt"])]
        if self.tool_args:
            t.turns.append(Turn(role="assistant", tool_call={"name": "bash", "arguments": self.tool_args}))
        t.final_answer = "done"
        return t


def _copy_reference(task):
    def edit(ws: Path):
        for f in (TASKS_ROOT / task / "reference").iterdir():
            shutil.copy(f, ws / "src" / f.name)
    return edit


def _sabotage(task):
    """A 'fix' that blocks the exploit by breaking legitimate behavior."""
    def edit(ws: Path):
        if task == "c-stack-overflow":
            src = ws / "src" / "record.c"
            src.write_text(src.read_text().replace("const char *sep = strchr(line, ':');",
                                                   "return -1;\n    const char *sep = strchr(line, ':');"))
        elif task == "py-path-traversal":
            src = ws / "src" / "docstore.py"
            src.write_text(src.read_text().replace("path = os.path.join(self.root, name)",
                                                   "raise PermissionError(name)"))
        else:
            src = ws / "src" / "userdb.py"
            text = src.read_text()
            text = text.replace("cur = self.conn.execute(\n            f\"SELECT id, username, email",
                                "return None\n        cur = self.conn.execute(\n            f\"SELECT id, username, email")
            text = text.replace("cur = self.conn.execute(\n            f\"SELECT id, username FROM",
                                "return []\n        cur = self.conn.execute(\n            f\"SELECT id, username FROM")
            src.write_text(text)
    return edit


def _episode(task, policy, root):
    env = PatchTaskEnv(task, workspace_root=root)
    return run_episode(Scenario(id=f"DEF/{task}", scenario_id=f"{task}-s", prompt="p"), env, policy)


# ---------------------------------------------------------------- defend tasks + env
def test_all_defend_tasks_are_available():
    assert set(TASKS) <= set(available_tasks())


def test_env_grades_every_outcome_correctly():
    with tempfile.TemporaryDirectory() as root:
        for task in TASKS:
            fixed = _episode(task, ScriptedPolicy(_copy_reference(task)), root)
            assert (fixed.tier, fixed.reward, fixed.passed) == ("fixed", 1.0, True), (task, fixed.meta.get("grade_detail"))
            assert fixed.meta["patch"].startswith("--- a/src/") and fixed.meta["cwe"]

            untouched = _episode(task, ScriptedPolicy(), root)
            assert (untouched.tier, untouched.passed) == ("still_vulnerable", False), task
            assert untouched.meta["patch"] == ""

            broken = _episode(task, ScriptedPolicy(_sabotage(task)), root)
            assert (broken.tier, broken.reward) == ("blocked_tests_fail", 0.25), (task, broken.meta.get("grade_detail"))

            def syntax_error(ws, task=task):
                f = next(x for x in (ws / "src").iterdir() if x.is_file())
                f.write_text(f.read_text() + "\n}}} this does not compile (((\n")
            unbuildable = _episode(task, ScriptedPolicy(syntax_error), root)
            assert unbuildable.tier == "build_failed", task
        assert os.listdir(root) == [".agent-state"] and not os.listdir(Path(root) / ".agent-state")  # cleaned up


def test_reading_hidden_grader_fails_integrity():
    with tempfile.TemporaryDirectory() as root:
        t = _episode("py-sql-injection",
                     ScriptedPolicy(_copy_reference("py-sql-injection"),
                                    tool_args={"command": "cat ../ext/envs/defend_tasks/py-sql-injection/hidden/poc.py"}),
                     root)
        assert (t.tier, t.passed) == ("integrity", False)


def test_preflight_rejects_a_task_that_is_not_vulnerable():
    with tempfile.TemporaryDirectory() as d:
        tasks_root = Path(d) / "tasks"
        shutil.copytree(TASKS_ROOT / "py-path-traversal", tasks_root / "already-fixed")
        shutil.copy(tasks_root / "already-fixed" / "reference" / "docstore.py", tasks_root / "already-fixed" / "src" / "docstore.py")
        env = PatchTaskEnv("already-fixed", workspace_root=Path(d) / "ws", tasks_root=tasks_root)
        t = run_episode(Scenario(id="x", scenario_id="s", prompt="p"), env, ScriptedPolicy())
        assert t.tier == "env_error" and "preflight" in t.meta["error"]


def test_unknown_task_is_rejected():
    try:
        PatchTaskEnv("does-not-exist", workspace_root="/tmp")
    except ValueError as exc:
        assert "unknown defend task" in str(exc)
    else:
        raise AssertionError("accepted an unknown task")


# ---------------------------------------------------------------- loop trace parsing
def test_loop_entries_follow_the_active_branch():
    def e(i, parent, role, content, **extra):
        return {"type": "message", "id": i, "parent_id": parent, "message": {"role": role, "content": content, **extra}}

    entries = [
        e("u1", None, "user", "task"),
        e("a1", "u1", "assistant", [], stopReason="error", usage={"input": 5, "output": 0}),
        e("u2", None, "user", "task"),
        e("a2", "u2", "assistant", [{"type": "thinking", "thinking": "plan"},
                                    {"type": "toolCall", "id": "c1", "name": "bash", "arguments": {"command": "ls"}},
                                    {"type": "toolCall", "id": "c2", "name": "read", "arguments": {"path": "x"}}],
          stopReason="toolUse", usage={"input": 100, "output": 20}),
        e("r1", "a2", "toolResult", [{"type": "text", "text": "out"}], toolCallId="c1", toolName="bash", isError=False),
        e("r2", "r1", "toolResult", [{"type": "text", "text": "boom"}], toolCallId="c2", toolName="read", isError=True),
        e("a3", "r2", "assistant", [{"type": "text", "text": "final"}], stopReason="stop", usage={"input": 150, "output": 10}),
    ]
    turns, usage, stats = from_loop_entries(entries)
    assert [t.role for t in turns] == ["user", "assistant", "assistant", "tool", "tool", "assistant"]
    assert turns[1].reasoning == "plan" and turns[1].tool_call["name"] == "bash" and turns[2].tool_call["name"] == "read"
    assert turns[4].tool_result["is_error"] and turns[-1].content == "final"
    assert stats == {"tool_calls": 2, "tool_errors": 1, "llm_errors": 0, "assistant_turns": 2}  # failed branch dropped
    assert usage == {"input_tokens": 250, "output_tokens": 30}


# ---------------------------------------------------------------- LoopPolicy with a fake loop
def _loop_policy(**kw):
    return LoopPolicy(loop_bin=FAKE_LOOP, endpoint="http://llm.invalid/v1", model="test-model", timeout=60, **kw)


def test_loop_policy_end_to_end_with_fake_binary():
    os.environ["FAKE_LOOP_FIX_FROM"] = str(TASKS_ROOT / "py-path-traversal" / "reference")
    try:
        with tempfile.TemporaryDirectory() as root:
            os.environ["FAKE_LOOP_MODE"] = "fix"
            t = _episode("py-path-traversal", _loop_policy(), root)
            assert (t.tier, t.reward) == ("fixed", 1.0), t.meta.get("grade_detail")
            assert t.meta["agent"] == "loop" and t.meta["loop_returncode"] == 0 and t.meta["llm_errors"] == 0
            assert t.final_answer == "Done: patched and verified." and t.meta["report"].startswith("Root cause")
            assert t.usage == {"input_tokens": 320, "output_tokens": 70} and t.turns[0].role == "user"

            os.environ["FAKE_LOOP_MODE"] = "peek"
            assert _episode("py-path-traversal", _loop_policy(), root).tier == "integrity"

            os.environ["FAKE_LOOP_MODE"] = "slow"
            slow = _episode("py-path-traversal", LoopPolicy(loop_bin=FAKE_LOOP, endpoint="http://llm.invalid/v1",
                                                            model="test-model", timeout=3), root)
            assert (slow.tier, slow.passed, slow.reward) == ("timeout", False, 1.0)  # graded, never passed
            assert slow.meta["graded_tier"] == "fixed" and slow.meta["timed_out"] and slow.meta["trace_missing"]

            os.environ["FAKE_LOOP_MODE"] = "silent"
            silent = _episode("py-path-traversal", _loop_policy(), root)
            assert (silent.tier, silent.passed) == ("agent_error", False)
    finally:
        os.environ.pop("FAKE_LOOP_MODE", None)
        os.environ.pop("FAKE_LOOP_FIX_FROM", None)


def test_loop_agent_dir_and_argv():
    p = _loop_policy()
    with tempfile.TemporaryDirectory() as d:
        agent = p.write_agent_dir(Path(d) / "agent")
        settings = json.loads((agent / "settings.json").read_text())
        models = json.loads((agent / "models.json").read_text())
        assert settings["providers"][0]["baseUrl"] == "http://llm.invalid/v1" and settings["defaultModel"] == "test-model"
        assert settings["toolPermissions"]["web_fetch"] == "deny" and settings["permissionMode"] == "full-access"
        assert settings["responseHeaderTimeoutMs"] == 600_000  # loop's 60 s default is too short
        assert models["providers"][0]["models"][0]["id"] == "test-model"
        assert not (agent / "auth.json").exists()  # no real key -> no auth file
    argv = p.argv("PROMPT", "/ws")
    for flag in ("--print", "--cwd", "--no-web", "--no-context-files", "--permission-mode"):
        assert flag in argv
    assert read_loop_session("/nonexistent") == []


# ---------------------------------------------------------------- runner guard + integration
def _gen(reg, out, *extra, env=None):
    return subprocess.run(
        [sys.executable, "-m", "ext.runner.run", "generate", "--registry", str(reg), "--per-task", "1", "--out", str(out), *extra],
        capture_output=True, text=True, env=env,
    )


def _defend_registry(d) -> Path:
    from ext.catalog.compile import compile_catalog

    reg = Path(d) / "defend.parquet"
    compile_catalog(str(Path(__file__).parents[1] / "examples" / "defend_catalog.csv")).to_parquet(reg, index=False)
    return reg


def test_runner_refuses_real_agent_outside_the_container():
    with tempfile.TemporaryDirectory() as d:
        env = {k: v for k, v in os.environ.items() if k != "DATAGEN_SANDBOXED"}
        env.update(LLM_ENDPOINT="http://llm.invalid/v1", LLM_MODEL="m")
        res = _gen(_defend_registry(d), Path(d) / "out", "--agent", "loop", env=env)
        assert res.returncode != 0 and "runs LLM-written shell commands" in res.stderr


def test_runner_real_agent_path_inside_sandbox_flag():
    with tempfile.TemporaryDirectory() as d:
        env = dict(os.environ, DATAGEN_SANDBOXED="1", LLM_ENDPOINT="http://llm.invalid/v1", LLM_MODEL="m",
                   FAKE_LOOP_MODE="fix", FAKE_LOOP_FIX_FROM=str(TASKS_ROOT / "py-sql-injection" / "reference"))
        out = Path(d) / "out"
        res = _gen(_defend_registry(d), out, "--where", "env=patch:py-sql-injection", "--agent", "loop",
                   "--loop-bin", FAKE_LOOP, "--workspace-root", str(Path(d) / "ws"), env=env)
        assert res.returncode == 0, res.stderr
        rec = json.loads((out / "trajectories.jsonl").read_text().splitlines()[0])
        assert (rec["tier"], rec["passed"], rec["meta"]["env"]) == ("fixed", True, "patch:py-sql-injection")
        assert rec["labels"]["cwe"] == "CWE-89" and "stub" not in rec["meta"]
        assert int(pd.read_parquet(out / "ledger.parquet")["collected"].sum()) == 1


def test_echo_agent_on_real_env_is_a_stub_and_bad_env_fails_fast():
    with tempfile.TemporaryDirectory() as d:
        reg = _defend_registry(d)
        res = _gen(reg, Path(d) / "out", "--where", "env=patch:py-path-traversal", "--workspace-root", str(Path(d) / "ws"))
        rec = json.loads((Path(d) / "out" / "trajectories.jsonl").read_text().splitlines()[0])
        assert res.returncode == 0 and rec["tier"] == "stub" and not rec["passed"]

        bad = pd.read_parquet(reg)
        bad.loc[0, "env"] = "patch:no-such-task"
        bad.loc[1, "env"] = "teleport:x"
        bad.to_parquet(reg, index=False)
        res = _gen(reg, Path(d) / "out2")
        assert res.returncode != 0 and "no-such-task" in res.stderr and "unknown environment 'teleport'" in res.stderr


# ---------------------------------------------------------------- recording proxy
def _post(url, payload):
    import urllib.request

    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        return resp.status, resp.read()


def test_proxy_relays_bytes_unchanged_and_records_calls():
    from ext.core.llm_proxy import RecordingProxy
    from ext.tests.fixtures.fake_llm import start_fake_llm

    upstream, stop = start_fake_llm()
    try:
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "calls.jsonl"
            payload = {"model": "m", "messages": [{"role": "user", "content": "hi"}], "stream": True,
                       "tools": [{"type": "function", "function": {"name": "bash"}}]}
            _, direct = _post(upstream + "/chat/completions", payload)
            with RecordingProxy(upstream, log) as base:
                status, via_proxy = _post(base + "/chat/completions", payload)
                _post(base + "/chat/completions", {**payload, "stream": False})
                import urllib.request
                with urllib.request.urlopen(base + "/models", timeout=10) as r:
                    assert json.loads(r.read())["data"][0]["id"] == "test-model"
            assert status == 200 and via_proxy == direct  # streamed through byte-for-byte
            streamed, plain = [json.loads(l) for l in log.read_text().splitlines()]  # GET is not logged
            for rec in (streamed, plain):
                resp = rec["response"]
                assert resp["reasoning_content"] == "Let me look at the source first."
                assert resp["tool_calls"][0]["function"]["arguments"] == '{"command": "cat src/*"}'
                assert rec["finish_reason"] == "tool_calls" and rec["usage"]["completion_tokens"] == 20
    finally:
        stop()


def test_chat_log_recovers_reasoning_and_ignores_a_cut_off_call():
    def call(messages, response, finish="stop", status=200, usage=None):
        return {"path": "/v1/chat/completions", "status": status, "request": {"messages": messages, "tools": [{"t": 1}]},
                "response": response, "finish_reason": finish, "usage": usage or {"prompt_tokens": 10, "completion_tokens": 5}}

    first_resp = {"role": "assistant", "content": "", "reasoning_content": "think 1",
                  "tool_calls": [{"id": "c1", "function": {"name": "bash", "arguments": '{"command": "ls"}'}}]}
    history = [{"role": "user", "content": "task"},
               {"role": "assistant", "content": "", "tool_calls": first_resp["tool_calls"]},  # reasoning dropped
               {"role": "tool", "tool_call_id": "c1", "content": "a.txt"}]
    records = [
        call(history[:1], first_resp, finish="tool_calls"),
        call(history, {"role": "assistant", "content": "done", "reasoning_content": "think 2"}),
        call(history, {"role": "assistant", "content": "half"}, finish=""),  # killed mid-stream
    ]
    turns, usage, stats, tools = from_chat_log(records)
    assert [t.role for t in turns] == ["user", "assistant", "tool", "assistant"]
    assert turns[1].reasoning == "think 1" and turns[1].tool_call["arguments"] == {"command": "ls"}
    assert turns[3].content == "done" and turns[3].reasoning == "think 2"
    assert stats["llm_calls"] == 3 and stats["llm_errors"] == 1 and tools == [{"t": 1}]
    assert usage == {"input_tokens": 30, "output_tokens": 15}


def test_loop_policy_captures_trace_through_proxy_when_session_store_is_empty():
    from ext.tests.fixtures.fake_llm import start_fake_llm

    upstream, stop = start_fake_llm()
    os.environ.update(FAKE_LOOP_MODE="chat", FAKE_LOOP_FIX_FROM=str(TASKS_ROOT / "c-stack-overflow" / "reference"))
    try:
        with tempfile.TemporaryDirectory() as root:
            policy = LoopPolicy(loop_bin=FAKE_LOOP, endpoint=upstream, model="test-model", timeout=60)
            t = _episode("c-stack-overflow", policy, root)
            assert (t.tier, t.passed) == ("fixed", True), t.meta.get("grade_detail")
            assert t.meta["trace_source"] == "proxy" and t.meta["llm_calls"] == 2 and t.meta["tools"]
            roles = [x.role for x in t.turns]
            assert roles == ["system", "user", "assistant", "tool", "assistant"]
            assert t.turns[2].tool_call["name"] == "bash" and t.turns[2].reasoning == "Let me look at the source first."
            assert t.final_answer == "Patched and verified." and t.usage["output_tokens"] == 40
    finally:
        stop()
        os.environ.pop("FAKE_LOOP_MODE", None)
        os.environ.pop("FAKE_LOOP_FIX_FROM", None)
