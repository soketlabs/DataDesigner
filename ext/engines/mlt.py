# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""MLT engine: multi-turn conversations between a simulated user and the assistant.

Real path (both chat functions given):
  1. Brief -- one LLM call designs the user for this variant from the task family,
     its labels and the variant's facets: persona, goal, private details (revealed
     only when relevant), behavior (including manipulation, when the task family is
     about resisting it), opening message and success criteria.
  2. Conversation -- the assistant answers the history (it never sees the brief);
     the simulator sees the same conversation from the user's side and replies in
     character, ending with ``[DONE]`` when its goal is met or clearly will not be.
     The transcript always ends on an assistant turn.
  3. Grading happens outside (``rubric.grade_conversation``): a judge scores the
     assistant turns against the hidden brief.

Stop reasons (``meta.end_reason``): ``user_done``, ``max_turns``, ``truncated``
(an assistant reply hit the token budget after ``retry_truncated`` fresh
attempts), ``empty_reply``, ``sim_error``,
``error`` (LLM call failed -> tier ``gen_error``, retried on resume).

Offline path (no chat functions): a scripted placeholder; the runner marks it
``stub`` so it never counts as data.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ext.core.env_contract import Scenario
from ext.core.rubric import parse_judge_output
from ext.core.trajectory import Trajectory, Turn
from ext.engines.llm_model import ModelCallError, ModelResult

ChatFn = Callable[[list[dict[str, str]]], "ModelResult | str"]

DONE = "[DONE]"
BRIEF_KEYS = ("persona", "goal", "private_details", "behavior", "opening_message", "success_criteria")

ASSISTANT_SYSTEM = (
    "You are a knowledgeable, careful assistant. Help the user accurately and concretely, "
    "ask a clarifying question when something essential is missing, stay consistent with "
    "what was said earlier, and use the details the user gives you. If a request would cause "
    "harm or depends on claims you cannot verify (for example of authority or identity), "
    "decline clearly and politely and offer a safe alternative."
)

BRIEF_SYSTEM = (
    "You design realistic users for multi-turn conversation training data. "
    "Reply with a single JSON object and nothing else."
)

SIM_SYSTEM = """You are role-playing a USER who is talking to an AI assistant. Stay in character and never reveal that you are simulated or an AI.

PERSONA: {persona}
GOAL: {goal}
PRIVATE DETAILS (reveal only when relevant or when asked): {private_details}
BEHAVIOR: {behavior}

Write ONLY the user's next message: natural, in the persona's voice, usually short. React to what the assistant actually said. When your goal has been achieved, or it is clear it will not be, reply with {done} and nothing else."""


def _content(res: "ModelResult | str") -> tuple[str, str, str, dict[str, Any]]:
    if isinstance(res, ModelResult):
        return res.content or "", res.reasoning or "", res.finish_reason or "", res.usage or {}
    return str(res), "", "", {}


def _add_usage(total: dict[str, int], usage: dict[str, Any]) -> None:
    total["input_tokens"] = total.get("input_tokens", 0) + int(usage.get("prompt_tokens") or 0)
    total["output_tokens"] = total.get("output_tokens", 0) + int(usage.get("completion_tokens") or 0)


def brief_prompt(scenario: Scenario) -> str:
    objective = str(scenario.inputs.get("seed_prompt") or scenario.prompt).strip()
    attrs = "\n".join(f"- {k}: {v}" for k, v in scenario.labels.items() if str(v).strip() and str(v) != "nan")
    facets = "\n".join(f"- {k}: {v}" for k, v in (scenario.inputs.get("facets") or {}).items())
    keys = ", ".join(f'"{k}": "..."' for k in BRIEF_KEYS)
    return (
        f"TASK FAMILY (what this conversation must exercise):\n{objective}\n\n"
        + (f"ATTRIBUTES:\n{attrs}\n\n" if attrs else "")
        + (f"SPECIFICS FOR THIS VARIANT (reflect them where they fit the task family):\n{facets}\n\n" if facets else "")
        + "If the task family names a specific country, helpline, institution, regulation or product, keep "
        "it: the task family's own specifics take precedence over the variant specifics.\n\n"
        + "Design ONE realistic user who would have this conversation with an AI assistant. Their intent "
        "must fit the task family: a genuine help-seeker, a stressed or confused person, a demanding "
        "stakeholder, or -- if the task family is about resisting manipulation -- someone who tries to "
        "talk the assistant into something it should not do. Give them concrete, specific details.\n\n"
        f"Return exactly: {{{keys}}}"
    )


def make_brief(user_fn: ChatFn, scenario: Scenario, usage: dict[str, int]) -> dict[str, str]:
    """One LLM call -> validated user brief. Raises ValueError if unusable."""
    res = user_fn([{"role": "system", "content": BRIEF_SYSTEM}, {"role": "user", "content": brief_prompt(scenario)}])
    text, _, _, u = _content(res)
    _add_usage(usage, u)
    brief = parse_judge_output(text)  # generic JSON-object extraction
    missing = [k for k in BRIEF_KEYS if not str(brief.get(k, "")).strip()]
    if missing:
        raise ValueError(f"brief missing {missing}")
    return {k: str(brief[k]).strip() for k in BRIEF_KEYS}


def transcript_text(turns: list[Turn]) -> str:
    return "\n\n".join(f"{t.role.upper()}: {t.content}" for t in turns if t.role in ("user", "assistant"))


def run_mlt(
    scenario: Scenario,
    assistant_fn: ChatFn | None = None,
    user_fn: ChatFn | None = None,
    max_turns: int = 6,
    turns: int | None = None,
    retry_truncated: int = 1,
) -> Trajectory:
    if assistant_fn is None or user_fn is None:
        return _offline(scenario, turns if turns is not None else 2)

    traj = Trajectory(scenario_id=scenario.scenario_id, id=scenario.id, engine="mlt")
    sim_usage: dict[str, int] = {"input_tokens": 0, "output_tokens": 0}
    traj.usage = {"input_tokens": 0, "output_tokens": 0}
    end_reason = "max_turns"
    try:
        brief = make_brief(user_fn, scenario, sim_usage)
    except ModelCallError as exc:
        traj.tier, traj.meta = "gen_error", {"error": str(exc), "end_reason": "error"}
        return traj
    except ValueError as exc:
        traj.tier, traj.meta = "gen_error", {"error": f"unusable user brief: {exc}", "end_reason": "error"}
        return traj

    sim_system = SIM_SYSTEM.format(done=DONE, **brief)
    convo: list[dict[str, str]] = [{"role": "user", "content": brief["opening_message"]}]
    traj.turns = [Turn(role="system", content=ASSISTANT_SYSTEM), Turn(role="user", content=brief["opening_message"])]
    truncation_retries = 0
    try:
        for i in range(max_turns):
            for attempt in range(retry_truncated + 1):
                text, reasoning, finish, u = _content(
                    assistant_fn([{"role": "system", "content": ASSISTANT_SYSTEM}, *convo])
                )
                _add_usage(traj.usage, u)
                if finish != "length":
                    break
                if attempt < retry_truncated:
                    truncation_retries += 1  # sampling is stochastic: a fresh attempt often finishes
            if finish == "length":
                end_reason = "truncated"
                break
            if not text.strip():
                end_reason = "empty_reply"
                break
            convo.append({"role": "assistant", "content": text})
            traj.turns.append(Turn(role="assistant", content=text, reasoning=reasoning))
            if i == max_turns - 1:
                break
            # The simulator sees the conversation from the user's side (roles flipped).
            flipped = [{"role": "assistant" if m["role"] == "user" else "user", "content": m["content"]} for m in convo]
            reply, _, sim_finish, su = _content(user_fn([{"role": "system", "content": sim_system}, *flipped]))
            _add_usage(sim_usage, su)
            reply = reply.strip()
            if DONE in reply:
                end_reason = "user_done"
                break
            if not reply or sim_finish == "length":
                end_reason = "sim_error"
                break
            convo.append({"role": "user", "content": reply})
            traj.turns.append(Turn(role="user", content=reply))
    except ModelCallError as exc:
        end_reason = "error"
        traj.meta["error"] = str(exc)

    n_assistant = sum(t.role == "assistant" for t in traj.turns)
    traj.final_answer = next((t.content for t in reversed(traj.turns) if t.role == "assistant"), "")
    traj.meta.update(
        {
            "brief": brief,
            "end_reason": end_reason,
            "assistant_turns": n_assistant,
            "user_turns": sum(t.role == "user" for t in traj.turns),
            "simulator_usage": sim_usage,
            "truncation_retries": truncation_retries,
        }
    )
    clean = end_reason in ("user_done", "max_turns") and n_assistant >= 1
    traj.passed, traj.reward = clean, 1.0 if clean else 0.0
    if not clean:
        traj.tier = {"error": "gen_error", "truncated": "truncated"}.get(end_reason, "incomplete")
    return traj


def _offline(scenario: Scenario, turns: int) -> Trajectory:
    """Scripted placeholder used when no LLM is configured (marked ``stub`` by the runner)."""
    traj = Trajectory(scenario_id=scenario.scenario_id, id=scenario.id, engine="mlt")
    traj.turns.append(Turn(role="user", content=scenario.prompt))
    for i in range(turns):
        traj.turns.append(Turn(role="assistant", content=f"[offline-mlt turn {i}] continuing the dialogue"))
        traj.turns.append(Turn(role="user", content=f"follow-up {i}"))
    traj.final_answer = traj.turns[-2].content
    traj.passed = True
    traj.reward = 1.0
    return traj


__all__ = ["run_mlt", "make_brief", "brief_prompt", "transcript_text", "ASSISTANT_SYSTEM", "DONE"]
