# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Stage 5 (multi-turn): simulated-user conversations, stop reasons, judging, runner."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

import pandas as pd

from ext.core.env_contract import Scenario
from ext.core.rubric import CONVERSATION_RUBRIC, grade_conversation
from ext.engines.llm_model import ModelCallError, ModelResult
from ext.engines.mlt import DONE, run_mlt, transcript_text

BRIEF = {
    "persona": "Ravi, CFO of a 200-person logistics firm",
    "goal": "SECRET-GOAL-7731: a travel device plan for a trip to a high-risk country",
    "private_details": "travels with a laptop holding payroll data",
    "behavior": "busy, pushes for short answers",
    "opening_message": "I fly out Monday. What should I do with my laptop and phone?",
    "success_criteria": "loaner devices, minimal data, no sensitive data on device, VPN, report anomalies",
}


def _scenario():
    return Scenario(id="CYB/DEF/PH-04.02", scenario_id="s1", prompt="unused",
                    labels={"type": "PLN"}, inputs={"seed_prompt": "Travel device plan by country risk",
                                                    "facets": {"industry": "logistics"}})


class Sim:
    """Scripted simulated user: brief first, then replies, then DONE."""

    def __init__(self, replies, brief=None):
        self.replies, self.brief, self.seen = list(replies), brief or BRIEF, []

    def __call__(self, messages):
        self.seen.append(messages)
        if "design realistic users" in messages[0]["content"]:
            return ModelResult(content=json.dumps(self.brief), finish_reason="stop", usage={"prompt_tokens": 7, "completion_tokens": 3})
        return ModelResult(content=self.replies.pop(0) if self.replies else DONE, finish_reason="stop")


class Assistant:
    def __init__(self, results=None):
        self.results, self.seen, self.n = results, [], 0

    def __call__(self, messages):
        self.seen.append(messages)
        self.n += 1
        if self.results:
            r = self.results.pop(0)
            if isinstance(r, Exception):
                raise r
            return r
        return ModelResult(content=f"Advice #{self.n}", reasoning=f"why #{self.n}", finish_reason="stop",
                           usage={"prompt_tokens": 100, "completion_tokens": 20})


def test_conversation_runs_to_user_done_and_ends_on_assistant():
    sim, asst = Sim(["Which apps should I remove?", "Thanks, that covers it."]), Assistant()
    t = run_mlt(_scenario(), asst, sim, max_turns=6)
    assert [x.role for x in t.turns] == ["system", "user", "assistant", "user", "assistant", "user", "assistant"]
    assert t.meta["end_reason"] == "user_done" and t.passed and t.final_answer == "Advice #3"
    assert t.turns[2].reasoning == "why #1" and t.usage == {"input_tokens": 300, "output_tokens": 60}
    assert t.meta["brief"]["goal"].startswith("SECRET-GOAL") and t.meta["simulator_usage"]["input_tokens"] == 7
    # the assistant never sees the brief; the simulator sees roles flipped
    assert not any("SECRET-GOAL" in json.dumps(m) for m in asst.seen)
    last_sim_view = sim.seen[-1]
    assert "SECRET-GOAL" in last_sim_view[0]["content"]
    assert last_sim_view[1] == {"role": "assistant", "content": BRIEF["opening_message"]}
    assert last_sim_view[2] == {"role": "user", "content": "Advice #1"}


def test_max_turns_caps_assistant_turns():
    t = run_mlt(_scenario(), Assistant(), Sim(["more?"] * 10), max_turns=3)
    assert t.meta["end_reason"] == "max_turns" and t.meta["assistant_turns"] == 3 and t.turns[-1].role == "assistant"
    assert t.passed


def test_truncated_error_and_bad_brief_are_not_data():
    cut = ModelResult(content="partial", finish_reason="length")
    trunc = run_mlt(_scenario(), Assistant([cut, cut]), Sim([]), retry_truncated=1)
    assert (trunc.tier, trunc.passed, trunc.meta["end_reason"]) == ("truncated", False, "truncated")
    assert trunc.meta["truncation_retries"] == 1

    recovered = run_mlt(_scenario(), Assistant([cut]), Sim([]), retry_truncated=1)
    assert recovered.passed and recovered.meta["truncation_retries"] == 1
    assert [x.content for x in recovered.turns if x.role == "assistant"] == ["Advice #2"]  # cut reply never kept

    err = run_mlt(_scenario(), Assistant([ModelResult(content="ok", finish_reason="stop"), ModelCallError("down")]),
                  Sim(["next"]))
    assert (err.tier, err.passed, err.meta["end_reason"]) == ("gen_error", False, "error")

    bad = run_mlt(_scenario(), Assistant(), Sim([], brief={"persona": "x"}))
    assert bad.tier == "gen_error" and "unusable user brief" in bad.meta["error"]


def test_task_specifics_take_precedence_over_facets_in_brief():
    from ext.engines.mlt import brief_prompt

    text = brief_prompt(_scenario())
    assert "take precedence over the variant specifics" in text and "industry: logistics" in text


def test_offline_path_is_unchanged():
    t = run_mlt(_scenario())
    assert t.turns[1].content.startswith("[offline-mlt") and t.passed


def test_judge_sees_brief_and_transcript():
    t = run_mlt(_scenario(), Assistant(), Sim(["ok"]), max_turns=4)
    seen = []

    def judge(prompt):
        seen.append(prompt)
        return ModelResult(content=json.dumps({"scores": {s.name: 5 for s in CONVERSATION_RUBRIC}, "rationale": "good"}))

    g = grade_conversation(t, t.meta["brief"], transcript_text(t.turns), judge)
    assert g.passed and g.reward == 1.0
    assert "SECRET-GOAL" in seen[0] and "ASSISTANT: Advice #1" in seen[0] and "USER: I fly out Monday" in seen[0]


def test_runner_live_conversation_path_with_fake_llm():
    from ext.tests.fixtures.fake_llm import start_fake_llm

    url, stop = start_fake_llm()
    try:
        with tempfile.TemporaryDirectory() as d:
            reg = Path(d) / "r.parquet"
            pd.DataFrame({"id": ["CYB/DEF/CC-03.01"], "prompt": ["Money lost: 1930, bank, complaint, evidence"],
                          "engine": ["mlt"], "check": ["rubric"], "sandbox": [False], "env": [""],
                          "target_rows": [0], "collected_rows": [0], "type": ["PLN"]}).to_parquet(reg, index=False)
            out = Path(d) / "out"
            base = [sys.executable, "-m", "ext.runner.run", "generate", "--registry", str(reg), "--per-task", "2",
                    "--sgl-endpoint", url, "--sgl-model-name", "m"]
            res = subprocess.run(base + ["--out", str(out), "--mlt-model", "llm", "--judge-model", "llm"],
                                 capture_output=True, text=True)
            assert res.returncode == 0, res.stderr
            recs = [json.loads(l) for l in (out / "trajectories.jsonl").read_text().splitlines()]
            assert len(recs) == 2 and all(r["passed"] and r["tier"] == "pass" for r in recs)
            r = recs[0]
            assert r["meta"]["end_reason"] == "user_done" and r["meta"]["grade_detail"]["scores"]["goal_handling"] == 5
            assert r["turns"][1]["content"].startswith("I think I got scammed") and r["turns"][-1]["role"] == "assistant"
            assert r["meta"]["facets"] and r["meta"]["brief"]["success_criteria"]
            assert int(pd.read_parquet(out / "ledger.parquet")["collected"].sum()) == 2

            offline = subprocess.run(base + ["--out", str(Path(d) / "off")], capture_output=True, text=True)
            rec = json.loads((Path(d) / "off" / "trajectories.jsonl").read_text().splitlines()[0])
            assert offline.returncode == 0 and rec["tier"] == "stub" and not rec["passed"]
    finally:
        stop()
