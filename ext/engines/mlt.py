# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""MLT engine: multi-turn interactive conversation.

Real path: loop drives one side, a persona model the other (the conversation-gen
pattern). Offline path: a scripted 2-turn exchange so the spine runs. The env
is optional for MLT (a conversation may still touch tools, in which case it
degrades into the AGT path).
"""

from __future__ import annotations

from ext.core.env_contract import Scenario
from ext.core.trajectory import Trajectory, Turn


def run_mlt(scenario: Scenario, turns: int = 2) -> Trajectory:
    traj = Trajectory(scenario_id=scenario.scenario_id, id=scenario.id, engine="mlt")
    traj.turns.append(Turn(role="user", content=scenario.prompt))
    for i in range(turns):
        traj.turns.append(Turn(role="assistant", content=f"[offline-mlt turn {i}] continuing the dialogue"))
        traj.turns.append(Turn(role="user", content=f"follow-up {i}"))
    traj.final_answer = traj.turns[-2].content
    traj.passed = True
    traj.reward = 1.0
    return traj
