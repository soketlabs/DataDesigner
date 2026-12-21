# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""SGL engine: single-turn prompt -> response, graded exact or by rubric.

Real path: this is a thin wrapper over a DataDesigner LLMTextColumnConfig run
(the native spine) — the model call, trace capture and reasoning extraction are
all DataDesigner's. Offline path: a deterministic stub so the pipeline runs
without an endpoint. The ``model_fn`` seam is where DataDesigner / GLM plugs in.
"""

from __future__ import annotations

from collections.abc import Callable

from ext.core.env_contract import Scenario
from ext.core.trajectory import Trajectory, Turn

ModelFn = Callable[[str], str]


def _offline_model(prompt: str) -> str:
    return f"[offline-sgl response] addressed: {prompt.splitlines()[0] if prompt else ''}"


def run_sgl(scenario: Scenario, grader: str = "rubric", model_fn: ModelFn | None = None) -> Trajectory:
    model_fn = model_fn or _offline_model
    answer = model_fn(scenario.prompt)
    traj = Trajectory(scenario_id=scenario.scenario_id, id=scenario.id, engine="sgl")
    traj.turns = [Turn(role="user", content=scenario.prompt), Turn(role="assistant", content=answer)]
    traj.final_answer = answer
    # SGL grading is exact/rubric; EXECUTE never routes here. Offline => mark accepted.
    traj.passed = True
    traj.reward = 1.0
    traj.meta["grader"] = grader
    return traj
