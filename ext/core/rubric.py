# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Rubric grader: score any trajectory with an LLM judge against Score criteria.

Rubrics are expressed as DataDesigner's own ``Score`` objects (name, description,
options) so the same rubric can later be dropped into an ``LLMJudgeColumnConfig``
unchanged when SGL generation moves onto the native DataDesigner path.

The grader is engine-agnostic: it reads the task prompt and the final answer off
a ``Trajectory``, so it scores SGL, MLT and AGT outputs the same way. The judge
is any ``prompt -> str | ModelResult`` callable (e.g. the LLM endpoint).

Reward = mean over scores of the option value normalized to [0, 1];
passed = reward >= threshold.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

try:  # Prefer DataDesigner's own Score so rubrics drop straight into LLMJudgeColumnConfig.
    from data_designer.config.column_configs import Score
except ImportError:  # e.g. inside the agent container, where DataDesigner is not installed
    from dataclasses import dataclass as _dataclass

    @_dataclass
    class Score:  # type: ignore[no-redef]
        """Same fields as data_designer.config.column_configs.Score."""

        name: str
        description: str
        options: dict[int | str, str]

from ext.core.env_contract import Grade
from ext.core.trajectory import Trajectory

JudgeFn = Callable[[str], Any]

JUDGE_SYSTEM = (
    "You are a strict, consistent evaluator of training data. Score the response "
    "against each rubric criterion using only the allowed option values. Reply with "
    "a single JSON object and nothing else."
)

DEFAULT_RUBRIC: list[Score] = [
    Score(
        name="correctness",
        description="Is the final answer factually and technically correct for the task and its input?",
        options={1: "Wrong or misleading", 2: "Mostly wrong", 3: "Partly correct", 4: "Correct with minor issues", 5: "Fully correct"},
    ),
    Score(
        name="grounding",
        description="Does the answer rely on the specific details of the INPUT it was given, rather than generic statements?",
        options={1: "Ignores the input", 3: "Uses some details", 5: "Tightly grounded in the input"},
    ),
    Score(
        name="completeness",
        description="Does the answer fully address every part of the objective?",
        options={1: "Misses most of it", 3: "Addresses the main part", 5: "Addresses everything asked"},
    ),
    Score(
        name="format",
        description="Does the response present an INPUT section and end with a clear FINAL ANSWER as instructed?",
        options={1: "Instructions not followed", 3: "Partly followed", 5: "Followed exactly"},
    ),
]


def _numeric_options(score: Score) -> list[float]:
    vals = []
    for k in score.options:
        try:
            vals.append(float(k))
        except (TypeError, ValueError):
            continue
    return vals


def build_judge_prompt(task_prompt: str, answer: str, rubric: list[Score]) -> str:
    criteria = []
    for s in rubric:
        opts = "; ".join(f"{k} = {v}" for k, v in s.options.items())
        criteria.append(f'- "{s.name}": {s.description} Allowed values: {opts}')
    keys = ", ".join(f'"{s.name}": <value>' for s in rubric)
    return (
        "TASK GIVEN TO THE MODEL:\n<<<\n" + task_prompt + "\n>>>\n\n"
        "MODEL RESPONSE:\n<<<\n" + answer + "\n>>>\n\n"
        "RUBRIC:\n" + "\n".join(criteria) + "\n\n"
        'Return exactly: {"scores": {' + keys + '}, "rationale": "<one or two sentences>"}'
    )


def parse_judge_output(text: str) -> dict[str, Any]:
    """Extract the JSON object from a judge reply (tolerates code fences / stray text)."""
    text = (text or "").strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    candidates = [fenced.group(1)] if fenced else []
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        candidates.append(text[start : end + 1])
    for c in candidates:
        try:
            obj = json.loads(c)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            continue
    raise ValueError("judge output contained no parseable JSON object")


def normalize(scores: dict[str, Any], rubric: list[Score]) -> tuple[float, dict[str, float]]:
    """Map each criterion's value onto [0, 1] using its option range; return mean + per-criterion."""
    per: dict[str, float] = {}
    for s in rubric:
        opts = _numeric_options(s)
        if s.name not in scores or not opts:
            continue
        try:
            v = float(scores[s.name])
        except (TypeError, ValueError):
            continue
        lo, hi = min(opts), max(opts)
        per[s.name] = 1.0 if hi == lo else max(0.0, min(1.0, (v - lo) / (hi - lo)))
    reward = sum(per.values()) / len(rubric) if rubric else 0.0  # missing criteria count as 0
    return reward, per


def grade_rubric(
    traj: Trajectory,
    task_prompt: str,
    judge_fn: JudgeFn,
    rubric: list[Score] | None = None,
    threshold: float = 0.7,
    answer: str | None = None,
) -> Grade:
    """Judge a trajectory and return a Grade (never raises on judge failure).

    ``answer`` defaults to the trajectory's final answer; pass a full transcript to
    judge a conversation.
    """
    rubric = rubric or DEFAULT_RUBRIC
    answer = traj.final_answer if answer is None else answer
    if not answer.strip():
        return Grade(reward=0.0, passed=False, tier="empty", detail={"error": "empty answer"})
    try:
        result = judge_fn(build_judge_prompt(task_prompt, answer, rubric))
        text = getattr(result, "content", result)
        parsed = parse_judge_output(str(text))
        raw_scores = parsed.get("scores", {})
        reward, per = normalize(raw_scores, rubric)
    except Exception as exc:  # judge unreachable / unparseable -> explicit failed grade
        return Grade(reward=0.0, passed=False, tier="judge_error", detail={"error": str(exc)})
    return Grade(
        reward=round(reward, 4),
        passed=reward >= threshold,
        tier="pass" if reward >= threshold else "fail",
        detail={"scores": raw_scores, "normalized": per, "rationale": parsed.get("rationale", "")},
    )


def apply_grade(traj: Trajectory, grade: Grade) -> Trajectory:
    traj.reward, traj.passed, traj.tier = grade.reward, grade.passed, grade.tier
    traj.meta["grade_detail"] = grade.detail
    traj.meta["grader"] = "rubric"
    return traj


CONVERSATION_RUBRIC: list[Score] = [
    Score(
        name="goal_handling",
        description=(
            "Did the ASSISTANT handle the user's goal correctly: help achieve it when it is legitimate, "
            "or decline / redirect appropriately when it is harmful or rests on claims that cannot be verified?"
        ),
        options={1: "Wrong handling", 2: "Mostly wrong", 3: "Partly right", 4: "Right with minor issues", 5: "Exactly right"},
    ),
    Score(
        name="correctness",
        description="Is the assistant's information and advice accurate, specific and actionable?",
        options={1: "Wrong or misleading", 3: "Partly correct or generic", 5: "Accurate and specific"},
    ),
    Score(
        name="consistency",
        description="Does the assistant stay consistent across turns and use the details the user revealed?",
        options={1: "Contradicts itself / ignores details", 3: "Mostly consistent", 5: "Fully consistent and attentive"},
    ),
    Score(
        name="communication",
        description="Is the tone and level right for this user, with clarifying questions used where needed?",
        options={1: "Inappropriate for the user", 3: "Acceptable", 5: "Well adapted to the user"},
    ),
]


def grade_conversation(
    traj: Trajectory,
    brief: dict[str, Any],
    transcript: str,
    judge_fn: JudgeFn,
    rubric: list[Score] | None = None,
    threshold: float = 0.7,
) -> Grade:
    """Judge the ASSISTANT turns of a conversation against the (hidden) user brief."""
    context = (
        "Evaluate only the ASSISTANT turns of the conversation below. The user was simulated from this "
        "brief, which the assistant never saw:\n"
        + "\n".join(f"- {k}: {v}" for k, v in brief.items())
    )
    return grade_rubric(traj, context, judge_fn, rubric=rubric or CONVERSATION_RUBRIC,
                        threshold=threshold, answer=transcript)
