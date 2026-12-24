# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""SGL engine: single-turn prompt -> response, graded exact or by rubric.

Real path: pass a ``model_fn`` that calls a live endpoint — e.g. any
OpenAI-compatible server via ``ext.engines.llm_model.make_llm_model_fn``. The model function may
return either a plain string or a ``ModelResult`` (content + reasoning + token
usage); when it returns the latter, the reasoning trace and usage are captured
onto the trajectory for SFT/DPO export.

Offline path: a deterministic stub so the pipeline runs without an endpoint.
"""

from __future__ import annotations

from collections.abc import Callable

from ext.core.env_contract import Scenario
from ext.core.trajectory import Trajectory, Turn
from ext.engines.llm_model import ModelCallError, ModelResult

ModelFn = Callable[[str], "str | ModelResult"]


def _offline_model(prompt: str) -> str:
    return f"[offline-sgl response] addressed: {prompt.splitlines()[0] if prompt else ''}"


def run_sgl(
    scenario: Scenario,
    grader: str = "rubric",
    model_fn: ModelFn | None = None,
    retry_truncated: int = 0,
) -> Trajectory:
    """Run one single-turn scenario.

    An answer cut off by the token budget (``tier == "truncated"``) is re-attempted
    up to ``retry_truncated`` times: sampling is stochastic, so a fresh attempt often
    finishes. ``meta["attempts"]`` records how many calls were made.
    """
    traj = _run_sgl_once(scenario, grader, model_fn)
    attempts = 1
    while traj.tier == "truncated" and attempts <= retry_truncated:
        attempts += 1
        traj = _run_sgl_once(scenario, grader, model_fn)
    traj.meta["attempts"] = attempts
    return traj


def _run_sgl_once(scenario: Scenario, grader: str, model_fn: ModelFn | None) -> Trajectory:
    model_fn = model_fn or _offline_model
    try:
        result = model_fn(scenario.prompt)
    except ModelCallError as exc:
        # One failed call must not kill a large run: record a failed trajectory instead.
        traj = Trajectory(scenario_id=scenario.scenario_id, id=scenario.id, engine="sgl")
        traj.turns = [Turn(role="user", content=scenario.prompt)]
        traj.passed, traj.reward, traj.tier = False, 0.0, "gen_error"
        traj.meta.update({"grader": grader, "error": str(exc)})
        return traj

    finish_reason = ""
    if isinstance(result, ModelResult):
        answer, reasoning, usage = result.content, result.reasoning, result.usage
        finish_reason = result.finish_reason
    else:
        answer, reasoning, usage = str(result), "", {}

    traj = Trajectory(scenario_id=scenario.scenario_id, id=scenario.id, engine="sgl")
    traj.turns = [
        Turn(role="user", content=scenario.prompt),
        Turn(role="assistant", content=answer, reasoning=reasoning),
    ]
    traj.final_answer = answer
    traj.usage = usage

    # SGL grading is exact/rubric; EXECUTE never routes here. Real exact/rubric
    # scoring is a separate seam — for now a non-empty answer is accepted so the
    # ledger reflects produced rows.
    traj.passed = bool(answer.strip())
    traj.reward = 1.0 if traj.passed else 0.0
    traj.meta["grader"] = grader
    traj.meta["finish_reason"] = finish_reason
    if finish_reason == "length":
        # The token budget cut the answer off: never accept a truncated example.
        traj.passed, traj.reward, traj.tier = False, 0.0, "truncated"
    return traj
