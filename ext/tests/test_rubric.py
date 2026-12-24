# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import json

from ext.core.rubric import DEFAULT_RUBRIC, grade_rubric, normalize, parse_judge_output
from ext.core.trajectory import Trajectory
from ext.engines.llm_model import ModelResult


def _traj(answer: str) -> Trajectory:
    t = Trajectory(scenario_id="s1", id="T.1", engine="sgl")
    t.final_answer = answer
    return t


def _judge(scores: dict, wrap: str = "{}") -> callable:
    payload = json.dumps({"scores": scores, "rationale": "ok"})
    return lambda prompt: ModelResult(content=wrap.format(payload) if wrap != "{}" else payload)


def test_parse_tolerates_fences_and_noise():
    assert parse_judge_output('```json\n{"scores": {"a": 1}}\n```')["scores"] == {"a": 1}
    assert parse_judge_output('Here you go: {"scores": {"a": 2}} done')["scores"] == {"a": 2}


def test_normalize_maps_option_range_to_unit_interval():
    top = {s.name: max(int(k) for k in s.options) for s in DEFAULT_RUBRIC}
    low = {s.name: min(int(k) for k in s.options) for s in DEFAULT_RUBRIC}
    assert normalize(top, DEFAULT_RUBRIC)[0] == 1.0
    assert normalize(low, DEFAULT_RUBRIC)[0] == 0.0


def test_missing_criteria_count_as_zero():
    reward, _ = normalize({"correctness": 5}, DEFAULT_RUBRIC)
    assert reward == 1.0 / len(DEFAULT_RUBRIC)


def test_grade_pass_and_fail_by_threshold():
    good = grade_rubric(_traj("answer"), "task", _judge({"correctness": 5, "grounding": 5, "completeness": 5, "format": 5}))
    bad = grade_rubric(_traj("answer"), "task", _judge({"correctness": 1, "grounding": 1, "completeness": 3, "format": 3}))
    assert good.passed and good.reward == 1.0 and good.tier == "pass"
    assert not bad.passed and bad.tier == "fail"


def test_empty_answer_fails_without_calling_judge():
    def boom(prompt):
        raise AssertionError("judge should not be called")

    g = grade_rubric(_traj("   "), "task", boom)
    assert not g.passed and g.tier == "empty"


def test_judge_error_is_a_failed_grade_not_a_crash():
    g = grade_rubric(_traj("answer"), "task", lambda p: ModelResult(content="not json at all"))
    assert not g.passed and g.tier == "judge_error"


def test_sgl_generation_error_is_a_failed_trajectory_not_a_crash():
    from ext.core.env_contract import Scenario
    from ext.engines.llm_model import ModelCallError
    from ext.engines.sgl import run_sgl

    def down(prompt):
        raise ModelCallError("timed out")

    t = run_sgl(Scenario(id="T.1", scenario_id="s1", prompt="p"), model_fn=down)
    assert not t.passed and t.tier == "gen_error" and "timed out" in t.meta["error"]


def test_truncated_answer_is_rejected():
    from ext.core.env_contract import Scenario
    from ext.engines.sgl import run_sgl

    cut = lambda p: ModelResult(content="INPUT: partial log ...", finish_reason="length")
    t = run_sgl(Scenario(id="T.1", scenario_id="s1", prompt="p"), model_fn=cut)
    assert not t.passed and t.tier == "truncated"
