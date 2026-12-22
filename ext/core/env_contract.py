# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""The one contract every environment adapter implements.

An *environment* is the sandbox a task runs in: a CWE code container, a cloned
GitHub repo built from source, a vulnerable target service for red-teaming.
Adapters differ only in how they build and grade; the agent, trace capture,
router and export never change. This is the single seam that makes "can it do
X?" answerable with "yes, if X is expressible as an EnvAdapter".

Lifecycle (mirrors NeMo Gym's resources server):
    setup_session -> (execute)* -> grade -> cleanup

``execute`` is what the agent's tools are bound to: the benchmark container is
the sandbox, not the agent's own microVM. So whatever tool the agent calls
(bash/read/write) is routed through ``execute`` into this environment.
"""

from __future__ import annotations

import abc
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Scenario:
    """One concrete, graded task instance produced by the sampler from a catalog row."""

    id: str                            # id of the source task family
    scenario_id: str                   # unique per generated instance
    prompt: str                        # the instruction given to the agent/model
    sandbox_isolated: bool = False     # generic: this task needs a no-egress sandbox
    labels: dict[str, Any] = field(default_factory=dict)   # arbitrary catalog dimensions
    inputs: dict[str, Any] = field(default_factory=dict)   # synthesized/attached artifacts
    ground_truth: dict[str, Any] = field(default_factory=dict)  # hidden from the agent; used by grade()
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class ToolCall:
    name: str
    arguments: dict[str, Any]


@dataclass
class ToolResult:
    status: str              # "success" | "error"
    output: str
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class Grade:
    reward: float            # normalized [0,1]
    passed: bool
    tier: str = ""           # optional label e.g. T1..T4
    detail: dict[str, Any] = field(default_factory=dict)


class EnvAdapter(abc.ABC):
    """Implement these four methods for any new task family. Nothing else changes."""

    #: short slug, e.g. "cwebench", "repo_audit", "offsec_target"
    name: str = "base"

    #: if True, the runner refuses to run this adapter unless an authorization
    #: token / engagement id is supplied (used for OFF / offensive adapters).
    requires_authorization: bool = False

    @abc.abstractmethod
    def setup_session(self, scenario: Scenario) -> str:
        """Build/boot the sandbox for one scenario. Return an opaque session id."""

    @abc.abstractmethod
    def execute(self, session_id: str, call: ToolCall) -> ToolResult:
        """Run one tool call inside the sandbox. The agent's tools bind here."""

    @abc.abstractmethod
    def grade(self, session_id: str, scenario: Scenario) -> Grade:
        """Score the final state against hidden ground truth."""

    @abc.abstractmethod
    def cleanup(self, session_id: str) -> None:
        """Tear the sandbox down. Always called, even on failure."""

    # ---- optional hooks (safe defaults; override when the environment has them) ----

    def agent_view(self, session_id: str) -> dict[str, Any] | None:
        """What a native-tool agent sees: ``{"cwd": ..., "prompt": ..., "state_dir": ...}``.

        Environments whose sandbox is a working directory (the agent's own bash /
        read / write / edit tools act on it) return it here; ``None`` means the
        agent should use the scenario prompt and the ``execute`` binding.
        """
        return None

    def audit(self, session_id: str, trajectory: Any) -> str | None:
        """Integrity check on the finished trajectory; a non-empty reason fails it."""
        return None

    def artifacts(self, session_id: str) -> dict[str, Any]:
        """Extra outputs to keep on the trajectory (e.g. the final patch, a report)."""
        return {}


class EnvSetupError(RuntimeError):
    """The environment could not be prepared (broken task, failed preflight)."""
