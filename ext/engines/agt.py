# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""AGT engine: an agentic episode inside an EnvAdapter, graded by execution.

This is the live-env path (CWE-bench, repo audit/patch, offensive red-team).
loop is the policy (bound to env.execute); the env owns the sandbox and grade.
All three of the user's examples land here, differing only by which EnvAdapter
is passed in.
"""

from __future__ import annotations

from ext.core.agent_adapter import EchoPolicy, Policy, run_episode
from ext.core.env_contract import EnvAdapter, Scenario
from ext.core.trajectory import Trajectory


def run_agt(
    scenario: Scenario,
    env: EnvAdapter,
    policy: Policy | None = None,
    max_steps: int = 40,
    authorization: str | None = None,
) -> Trajectory:
    if env.requires_authorization and not authorization:
        raise PermissionError(
            f"env {env.name!r} requires authorization (engagement id / token) before running "
            f"scenario {scenario.scenario_id} (sandbox_isolated={scenario.sandbox_isolated})."
        )
    policy = policy or EchoPolicy()
    return run_episode(scenario, env, policy, max_steps=max_steps)
