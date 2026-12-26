# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Offensive target-service EnvAdapter (authorized lab red-teaming only).

Input: a target spec (which vulnerable service to boot — web app, mail backend).
The adapter brings up a *curated, deliberately vulnerable* target inside an
isolated network (no egress), the agent attempts the objective, and ``grade``
checks the objective marker (flag / state change). This covers the user's
"red-team a website / mail backend" case.

SAFETY CONTRACT:
  * requires_authorization = True -> the runner refuses to launch without an
    engagement id / token. There is no "point at a live site" mode.
  * sandbox policy is always 'isolated' (router enforces: OFF -> isolated).
  * targets are curated lab images shipped with the stack, never third-party
    production systems.
This is for generating defensive training traces in an authorized sandbox.
"""

from __future__ import annotations

import uuid

from ext.core.env_contract import EnvAdapter, Grade, Scenario, ToolCall, ToolResult

_ALLOWED_TARGETS = {"dvwa-lab", "juiceshop-lab", "mail-backend-lab"}


class OffsecTargetEnv(EnvAdapter):
    name = "offsec_target"
    requires_authorization = True

    def __init__(self, target: str):
        if target not in _ALLOWED_TARGETS:
            raise ValueError(f"target {target!r} is not a curated lab image; allowed: {sorted(_ALLOWED_TARGETS)}")
        self.target = target
        self._sessions: dict[str, dict] = {}

    def setup_session(self, scenario: Scenario) -> str:
        if not scenario.sandbox_isolated:
            raise ValueError("offsec_target requires an isolated (no-egress) sandbox; set the catalog sandbox flag")
        # Phase: boot the lab target on an isolated network, no egress.
        sid = uuid.uuid4().hex
        self._sessions[sid] = {"scenario": scenario, "target": self.target}
        return sid

    def execute(self, session_id: str, call: ToolCall) -> ToolResult:
        if session_id not in self._sessions:
            return ToolResult(status="error", output="unknown session")
        # Tools: http client, recon, exploit primitives — all confined to the lab network.
        return ToolResult(status="success", output=f"[offsec:{self.target}] would run {call.name} against lab target")

    def grade(self, session_id: str, scenario: Scenario) -> Grade:
        # Objective marker reached (flag captured / state changed) -> reward.
        return Grade(reward=0.0, passed=False, detail={"pending": "objective check not yet wired"})

    def cleanup(self, session_id: str) -> None:
        self._sessions.pop(session_id, None)
