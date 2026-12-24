<!-- SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved. -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
# Sample data — every type the spine produces, and its columns

These are small, curated samples (2 rows each) created on the soket k8s cluster so the
**shape and columns** of every data type are reviewable in git. The full runs live under
`ext/out/samples/` (git-ignored, regenerable). Everything here is purely **defensive**.

## The data types

| Type | Engine | Grader (`check`) | Sample file | How it was made |
|---|---|---|---|---|
| Single-turn / **Q&A** | `sgl` | `rubric` (LLM judge) | `data/single_turn_qa.sample.jsonl` | live DeepSeek + DeepSeek judge |
| **Multi-turn** conversation | `mlt` | `rubric` | `data/multi_turn.sample.jsonl` | assistant + simulated-user, both DeepSeek |
| **Multi-agent** conversation | `mlt` (cross-model) | `rubric` | `data/multi_agent.sample.jsonl` | assistant = DeepSeek, user-agent = qwen3.5-35b |
| **Agentic** defend trace | `agt` | `execute` (hidden poc/tests) | `data/agentic_defend.sample.jsonl` | **real loop agent** (k8s/qwen), 3/3 fixed (49/21/39 turns) |
| **Agentic** benchmark bundle | `agt` | `execute` (verify primitive) | `data/benchmark_loop.sample.jsonl` | real loop run, 3/4 pass (seam-demo/interactive/defend; reproduce env_error) |
| **Synthesized DEFEND task** (Stage 6a) | n/a (generator) | validated by the Stage-4 grader | `data/synth_*` | LLM proposes, each candidate validated; qwen 0 admits (DeepSeek pending) |

`sgl` is both the "singleton" and "Q&A" type — a single user prompt, one graded answer.
`mlt` is inherently two-agent (a persona-driven *simulated-user* agent converses with the
*assistant* agent, each with its own system prompt and model); the "multi-agent" sample
makes that explicit by giving the two agents **different models**.

## Columns

### Trajectory (every engine emits the same shape) — `*.sample.jsonl`
One JSON object per generated row:

| Column | Type | Meaning |
|---|---|---|
| `scenario_id` | str | unique id for this generated scenario |
| `id` | str | task-family id from the registry (e.g. `CYB/DEF/SO-01.01`) |
| `engine` | str | `sgl` \| `mlt` \| `agt` — how it was produced |
| `turns` | list | ordered turns; each `{role, content, reasoning, tool_call, tool_result}` (`role` ∈ system/user/assistant/tool) |
| `final_answer` | str | the assistant's final answer (last assistant turn) |
| `reward` | float | grade in `[0,1]` |
| `passed` | bool | `reward >= pass-threshold` (rubric) / gate met (execute) |
| `tier` | str | grade tier — rubric: `pass`/`-`; execute: `fixed`/`still_vulnerable`/…; `stub` for the echo agent |
| `labels` | dict | the catalog label dims carried onto the row (see below) |
| `usage` | dict | `{input_tokens, output_tokens}` |
| `meta` | dict | engine-specific extras — mlt: hidden user `brief`, `end_reason`; agt: `task`, `cwe`, `patch`, `report`, `grade_detail`, `env` |

**`labels`** come straight from the catalog and are never branched on by the engine:
`area_code`, `posture` (Defensive), `type`, `input_in` (LOG/DOC/COD/…), `phase` (P1–P4);
for defend tasks: `cwe`, `language`, `difficulty`.

### Ledger (rollup per task family) — `*.ledger.csv`
`id, engine, check, target_rows, area_code, posture, type, input_in, phase, collected, remaining, pct_done`

### Registry (the compiled catalog these are generated from) — `ext/catalog/*.parquet`
`id, prompt, engine, check, sandbox, target_rows, collected_rows, area_code, posture, type, input_in, phase`
(+ for `defend_registry`: `env, cwe, language, difficulty`).

### Stage-6a synth manifest — `data/synth_*/manifest.jsonl`
One verdict per candidate: `cwe, language, theme, admit, reason, name, finish_reason, usage` (and `raw`
= path to the saved raw reply when a generation could not be parsed).

## Reproduce
```bash
export LLM_ENDPOINT=http://172.18.226.22:30000/v1 LLM_MODEL=DeepSeek-V4.1-Flash-1214
export PYTHONPATH=.pydeps-py310:$PWD
# single-turn / Q&A
python3 -m ext.runner.run generate --registry ext/catalog/registry.parquet --where engine=sgl \
  --sgl-model llm --judge-model llm --budget 6 --limit 1 --out ext/out/samples/sgl
# multi-turn
python3 -m ext.runner.run generate --registry ext/catalog/registry.parquet --where engine=mlt \
  --mlt-model llm --mlt-max-turns 4 --judge-model llm --budget 3 --limit 1 --out ext/out/samples/mlt
# agentic defend-env benchmark (stub agent; real agent needs the loop container image on k8s)
python3 -m ext.runner.run generate --registry ext/catalog/defend_registry.parquet \
  --agent echo --budget 3 --limit 1 --out ext/out/samples/agt_defend
# Stage 6a synth (sandboxed k8s Job)
kubectl apply -f ext/runner/k8s/synth_tasks_job.yaml
```
