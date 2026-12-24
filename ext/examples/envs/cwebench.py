# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""CWE-bench EnvAdapter — the first concrete adapter.

Input: a CWE workbook / list (one row per CWE task). Each scenario is a code
container seeded with a known-vulnerable snippet for that CWE. The agent must
locate + fix it; ``grade`` re-runs the verifier (the vuln no longer triggers,
tests still pass). This reuses the cybergym per-task Docker + MCP setup/exec/grade
pattern — CWE-bench is "just another benchmark adapter".

The container wiring (build image, bind loop tools -> execute) is the Phase 1
integration step; the methods below define the exact contract that step fills.
"""

from __future__ import annotations

import uuid

from ext.core.env_contract import EnvAdapter, Grade, Scenario, ToolCall, ToolResult


class CweBenchEnv(EnvAdapter):
    name = "cwebench"
    requires_authorization = False

    def __init__(self, image_registry: str | None = None, runtime: str = "podman"):
        self.image_registry = image_registry
        self.runtime = runtime
        self._sessions: dict[str, dict] = {}

    def setup_session(self, scenario: Scenario) -> str:
        # Phase 1: `podman run` the per-CWE image; record container id here.
        sid = uuid.uuid4().hex
        self._sessions[sid] = {"scenario": scenario, "container": None}
        return sid

    def execute(self, session_id: str, call: ToolCall) -> ToolResult:
        # Phase 1: forward call into the container (exec bash / read / write / run-tests).
        if session_id not in self._sessions:
            return ToolResult(status="error", output="unknown session")
        return ToolResult(status="success", output=f"[cwebench:{self.runtime}] would exec {call.name}", extra={"pending_container": True})

    def grade(self, session_id: str, scenario: Scenario) -> Grade:
        # Phase 1: run the CWE verifier (vuln suppressed + tests pass) -> tiered reward.
        return Grade(reward=0.0, passed=False, tier="", detail={"pending": "verifier not yet wired"})

    def cleanup(self, session_id: str) -> None:
        self._sessions.pop(session_id, None)
