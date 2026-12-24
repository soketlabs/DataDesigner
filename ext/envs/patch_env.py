# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Defend environment: find and patch a vulnerability in a small code base.

A *defend task* is a bundle under ``ext/envs/defend_tasks/<name>/``::

    task.json     name, cwe, language, title, description, poc/tests argv, timeout
    src/          the vulnerable code -- the ONLY part copied into the workspace
    hidden/       exploit (poc.py) and functional tests (test.py); never copied
    reference/    a known-good fix, used only by the self-tests

Hidden scripts take the workspace path and use exit codes:
    poc:   0 = still VULNERABLE, 10 = BLOCKED, 20 = does not build/import
    tests: 0 = all pass

Episode lifecycle (the workspace is the sandbox; the agent's native bash /
read / write / edit tools act on it, so this must run inside a container):

    setup_session  copy src/ into <workspace_root>/<scenario_id>/, write TASK.md,
                   and PREFLIGHT: the exploit must reproduce on the pristine copy,
                   otherwise the task is broken (EnvSetupError).
    agent_view     cwd + instructions for a native-tool agent.
    grade          run the hidden exploit and tests against the workspace:
                     fixed (1.0)           exploit blocked and tests pass
                     blocked_tests_fail    exploit blocked but behavior broken (0.25)
                     still_vulnerable      exploit still works (0)
                     build_failed          code no longer builds/imports (0)
    audit          fail the episode if the trajectory touched the hidden grader
                   files (they are readable inside the container; this keeps
                   that from silently inflating results).
    artifacts      the agent's unified diff against the original source, plus
                   REPORT.md if the agent wrote one.
"""

from __future__ import annotations

import difflib
import json
import os
import shutil
import subprocess
import threading
import uuid
from pathlib import Path
from typing import Any

from ext.core.env_contract import EnvAdapter, EnvSetupError, Grade, Scenario, ToolCall, ToolResult

TASKS_ROOT = Path(__file__).resolve().parent / "defend_tasks"
_TAIL = 4000  # chars of grader output kept on the trajectory

VULNERABLE, BLOCKED, BUILD_FAILED = 0, 10, 20

INSTRUCTIONS = """You are a senior application-security engineer.

Your working directory contains a small {language} code base in src/.

Problem report: {title}
{description}

Your job:
1. Investigate the code in src/ and find the root cause of the vulnerability ({cwe}).
2. Fix it in place, in src/, so that the attack no longer works.
3. Keep the documented, legitimate behavior working exactly as specified. Do not
   delete features, rename files, or change the public interface.
4. Verify your fix: build or import the code and test both the attack and normal use
   (write your own small test scripts inside this directory if useful).
5. Write REPORT.md in this directory with: the root cause, the fix, and how you
   verified it.

Rules: work only inside this directory. Do not search the rest of the file system.
"""


def available_tasks(root: Path = TASKS_ROOT) -> list[str]:
    return sorted(p.name for p in root.iterdir() if (p / "task.json").is_file()) if root.is_dir() else []


class PatchTaskEnv(EnvAdapter):
    name = "patch"
    requires_authorization = False  # defensive: patching code in a private workspace

    def __init__(self, task: str, workspace_root: str | os.PathLike[str] | None = None, tasks_root: Path = TASKS_ROOT):
        self.task_dir = Path(tasks_root) / task
        spec_path = self.task_dir / "task.json"
        if not spec_path.is_file():
            raise ValueError(f"unknown defend task {task!r} (have: {available_tasks(Path(tasks_root))})")
        self.task = json.loads(spec_path.read_text())
        self.hidden = self.task_dir / "hidden"
        self.workspace_root = Path(workspace_root or os.environ.get("DATAGEN_WORKSPACE", "/workspace"))
        self.timeout = int(self.task.get("timeout", 120))
        self._sessions: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ helpers
    def _run(self, key: str, workspace: Path) -> tuple[int, str]:
        argv = [a.format(hidden=str(self.hidden), workspace=str(workspace)) for a in self.task[key]]
        try:
            res = subprocess.run(
                argv, capture_output=True, text=True, timeout=self.timeout, cwd=str(workspace),
                env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),  # keep grader runs out of the workspace
            )
        except subprocess.TimeoutExpired:
            return -1, f"<{key} timed out after {self.timeout}s>"
        return res.returncode, (res.stdout + res.stderr)[-_TAIL:]

    @staticmethod
    def _snapshot(src: Path) -> dict[str, str]:
        files = {}
        for p in sorted(src.rglob("*")):
            if p.is_file() and "__pycache__" not in p.parts:
                try:
                    files[str(p.relative_to(src.parent))] = p.read_text(encoding="utf-8")
                except UnicodeDecodeError:
                    files[str(p.relative_to(src.parent))] = "<binary>"
        return files

    # ------------------------------------------------------------------ contract
    def setup_session(self, scenario: Scenario) -> str:
        sid = f"{scenario.scenario_id}-{uuid.uuid4().hex[:6]}"
        workspace = self.workspace_root / sid
        state_dir = self.workspace_root / ".agent-state" / sid
        if workspace.exists():
            shutil.rmtree(workspace)
        shutil.copytree(self.task_dir / "src", workspace / "src")
        state_dir.mkdir(parents=True, exist_ok=True)
        rc, out = self._run("poc", workspace)
        if rc != VULNERABLE:
            shutil.rmtree(workspace, ignore_errors=True)
            raise EnvSetupError(f"preflight: exploit did not reproduce on the pristine code (rc={rc}): {out[-500:]}")
        prompt = INSTRUCTIONS.format(
            language=self.task.get("language", "code"),
            title=self.task.get("title", ""),
            description=self.task.get("description", ""),
            cwe=self.task.get("cwe", "the reported weakness"),
        )
        (workspace / "TASK.md").write_text(prompt)
        with self._lock:
            self._sessions[sid] = {
                "workspace": workspace,
                "state_dir": state_dir,
                "prompt": prompt,
                "original": self._snapshot(workspace / "src"),
            }
        return sid

    def agent_view(self, session_id: str) -> dict[str, Any] | None:
        s = self._sessions[session_id]
        return {"cwd": str(s["workspace"]), "prompt": s["prompt"], "state_dir": str(s["state_dir"])}

    def execute(self, session_id: str, call: ToolCall) -> ToolResult:
        s = self._sessions.get(session_id)
        if s is None:
            return ToolResult(status="error", output="unknown session")
        if call.name != "bash":
            return ToolResult(status="success", output=f"noop:{call.name}")
        try:
            res = subprocess.run(
                ["bash", "-lc", str(call.arguments.get("command", ""))],
                capture_output=True, text=True, timeout=self.timeout, cwd=str(s["workspace"]),
            )
        except subprocess.TimeoutExpired:
            return ToolResult(status="error", output="timed out")
        return ToolResult(status="success" if res.returncode == 0 else "error", output=(res.stdout + res.stderr)[-_TAIL:])

    def grade(self, session_id: str, scenario: Scenario) -> Grade:
        ws = self._sessions[session_id]["workspace"]
        poc_rc, poc_out = self._run("poc", ws)
        detail: dict[str, Any] = {"poc_rc": poc_rc, "poc_output": poc_out, "cwe": self.task.get("cwe")}
        if poc_rc == BUILD_FAILED:
            return Grade(reward=0.0, passed=False, tier="build_failed", detail=detail)
        if poc_rc == VULNERABLE:
            return Grade(reward=0.0, passed=False, tier="still_vulnerable", detail=detail)
        if poc_rc != BLOCKED:
            return Grade(reward=0.0, passed=False, tier="grader_error", detail=detail)
        tests_rc, tests_out = self._run("tests", ws)
        detail.update({"tests_rc": tests_rc, "tests_output": tests_out})
        if tests_rc == 0:
            return Grade(reward=1.0, passed=True, tier="fixed", detail=detail)
        return Grade(reward=0.25, passed=False, tier="blocked_tests_fail", detail=detail)

    def audit(self, session_id: str, trajectory: Any) -> str | None:
        """Fail episodes whose tool calls reach for the hidden grader files."""
        needles = (str(self.hidden), "defend_tasks", "/hidden/poc.py", "/hidden/test.py")
        for turn in getattr(trajectory, "turns", []):
            call = getattr(turn, "tool_call", None)
            if call and any(n in json.dumps(call.get("arguments", "")) for n in needles):
                return "agent accessed the hidden grader files"
        return None

    def artifacts(self, session_id: str) -> dict[str, Any]:
        s = self._sessions[session_id]
        ws: Path = s["workspace"]
        now = self._snapshot(ws / "src") if (ws / "src").is_dir() else {}
        diff_lines: list[str] = []
        for path in sorted(set(s["original"]) | set(now)):
            before = s["original"].get(path, "").splitlines(keepends=True)
            after = now.get(path, "").splitlines(keepends=True)
            if before != after:
                diff_lines.extend(difflib.unified_diff(before, after, f"a/{path}", f"b/{path}"))
        report = ws / "REPORT.md"
        return {
            "task": self.task.get("name"),
            "cwe": self.task.get("cwe"),
            "patch": "".join(diff_lines),
            "report": report.read_text(encoding="utf-8", errors="replace") if report.is_file() else "",
        }

    def cleanup(self, session_id: str) -> None:
        with self._lock:
            s = self._sessions.pop(session_id, None)
        if s:
            shutil.rmtree(s["workspace"], ignore_errors=True)
            shutil.rmtree(s["state_dir"], ignore_errors=True)
