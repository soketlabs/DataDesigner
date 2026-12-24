# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""A trivial in-process EnvAdapter for end-to-end spine tests (no containers)."""

from __future__ import annotations

import uuid

from ext.core.env_contract import EnvAdapter, Grade, Scenario, ToolCall, ToolResult


class MockEchoEnv(EnvAdapter):
    name = "mock_echo"

    def __init__(self) -> None:
        self._sessions: dict[str, Scenario] = {}

    def setup_session(self, scenario: Scenario) -> str:
        sid = uuid.uuid4().hex
        self._sessions[sid] = scenario
        return sid

    def execute(self, session_id: str, call: ToolCall) -> ToolResult:
        return ToolResult(status="success", output=f"echo:{call.name}:{call.arguments}")

    def grade(self, session_id: str, scenario: Scenario) -> Grade:
        return Grade(reward=1.0, passed=True, tier="T1", detail={"note": "mock always passes"})

    def cleanup(self, session_id: str) -> None:
        self._sessions.pop(session_id, None)
