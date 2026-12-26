# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Repo-audit EnvAdapter: clone a GitHub repo, build it, find+report+patch a vuln.

Input: a list of (repo_url, ref, objective) rows. One scenario == one repo.
The episode is multi-phase (DET -> WRT -> COD): audit the source, write a
finding report, patch it; ``grade`` rebuilds and re-runs the verifier.

The hard part is building an *arbitrary* repo. We make the build itself the
agent's first phase: loop builds the env, and a failed build is captured as a
trajectory (training signal) rather than a dropped row. This reuses cvepatch's
locate/reproduce/patch/verify flow and live-range's stateful container.
"""

from __future__ import annotations

import uuid

from ext.core.env_contract import EnvAdapter, Grade, Scenario, ToolCall, ToolResult


class RepoAuditEnv(EnvAdapter):
    name = "repo_audit"
    requires_authorization = False  # auditing code you control/are authorized to test

    def __init__(self, runtime: str = "podman", build_as_first_phase: bool = True):
        self.runtime = runtime
        self.build_as_first_phase = build_as_first_phase
        self._sessions: dict[str, dict] = {}

    def setup_session(self, scenario: Scenario) -> str:
        # Phase: fresh container, `git clone <repo_url>@<ref>` from scenario.inputs.
        sid = uuid.uuid4().hex
        self._sessions[sid] = {"scenario": scenario, "built": False}
        return sid

    def execute(self, session_id: str, call: ToolCall) -> ToolResult:
        if session_id not in self._sessions:
            return ToolResult(status="error", output="unknown session")
        # Tools: shell, read_file, write_file, build, run_tests, static_scan.
        return ToolResult(status="success", output=f"[repo_audit] would run {call.name} in cloned repo")

    def grade(self, session_id: str, scenario: Scenario) -> Grade:
        # Rebuild + verifier: finding matches ground-truth vuln AND patch builds + tests pass.
        return Grade(reward=0.0, passed=False, detail={"pending": "build+verifier not yet wired"})

    def cleanup(self, session_id: str) -> None:
        self._sessions.pop(session_id, None)
