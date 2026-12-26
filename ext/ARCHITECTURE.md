<!--
SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
SPDX-License-Identifier: Apache-2.0
-->
# Soket DataGen — architecture

A general synthetic-data spine on top of DataDesigner. One pipeline turns a
prompt or any tabular catalog into graded, captured traces across single-turn,
multi-turn, and live-environment agentic tasks. Domain knowledge is declared,
never hardcoded.

## The pipeline

```mermaid
flowchart LR
  A["01 · Seed<br/><small>catalog or prompt</small>"] --> B["02 · Compile<br/><small>registry.parquet</small>"]
  B --> C["03 · Sample<br/><small>N scenarios</small>"] --> D["04 · Route<br/><small>engine × grader</small>"]
  D --> E["05 · Run<br/><small>sgl · mlt · agt</small>"]
  E --> F["06 · Grade<br/><small>reward</small>"] --> G["07 · Capture<br/><small>trajectory</small>"] --> H["08 · Classify<br/><small>ledger / export</small>"]
```

Only two concepts are universal and hardcoded:

- **Engine** — `sgl` single-turn · `mlt` multi-turn · `agt` agentic. Selects stage 05.
- **Check** — `exact` · `rubric` · `execute` · `expert`. Selects the grader at stage 06.

Everything else a catalog carries (domain, difficulty, category, posture, …) is a
**label**: declared in a `TaxonomySpec` (or inferred from headers), carried onto
every trace, and rolled up in the ledger. The router never reads a label.

## Routing (stage 04)

| Engine | Check | Sandbox | Task shape |
|---|---|---|---|
| `sgl` | exact / rubric | none | classify · extract · write · summarize · plan |
| `mlt` | rubric | none | multi-turn interview / dialogue |
| `agt` | execute | container | live-env solve · patch · build · audit |
| `agt` | execute | isolated | adversarial task flagged for network isolation |

## Repo structure

```
ext/
├─ catalog/     schema.py · compile.py          # TaxonomySpec + any-table compiler
├─ core/        env_contract · router · sampler
│               agent_adapter · trajectory · classify · ledger
├─ engines/     sgl.py · mlt.py · agt.py         # one per Engine
├─ envs/        mock_echo.py                     # generic in-process test env
├─ plugins/     dd_taxonomy_seed/                # DataDesigner SEED_READER
├─ runner/      run.py                           # compile · plan · generate
├─ examples/    cyber_spec.py                    # domain-specific, swappable
│               envs/ cwebench · repo_audit · offsec_target
└─ tests/       test_router.py · test_catalog.py
```

Import direction is one-way: `runner → engines → core → catalog`. Nothing in the
spine imports from `examples/`; examples import the spine.

## Two front doors, one spine

1. **A detailed prompt** → a DataDesigner config → the `sgl`/`mlt` path.
2. **A catalog** (xlsx / csv / parquet / jsonl) → `compile` → registry → sample →
   route → any engine, including the live-env `agt` path.

Adding a domain = a spec, plus an env adapter only if its tasks must run. See
[README.md](README.md) for the run commands and integration seams.

## Benchmarks (spec-driven environments)

`envs/benchmark_env.py` runs **any** security benchmark or workflow from a
declarative `task.json` bundle, so a new benchmark is *data* (bundle dirs), not
code. One adapter, `BenchmarkEnv`, registered as `env=bench:<task_id>` in a
catalog row (`engine=agt`, `check=execute`).

A bundle declares its whole workflow: `agent_input`/`readonly_inputs` (what is
staged into the writable workspace vs. kept pristine for grading), `artifact`
(a file the agent must produce, or `"src"` for in-place edits), ordered `phases`
(e.g. build), a `verify` block naming a **primitive**, a `preflight` that proves
the task is valid with ground truth before any agent runs, and `hidden` paths
the `audit` forbids. Command tokens `{workspace} {readonly} {hidden} {bundle}`
are substituted per run; `{hidden}`/`{bundle}` resolve to the task dir (never
copied to the agent), so graders read from there.

**Verify primitives** are a `name → fn(workspace, spec, run)` registry. Shipped:
`crash` (reproduce — the artifact must crash the target; optional *discriminate*
step guards against `overfit`), `block_and_tests` (defend — hidden exploit
blocked **and** hidden tests pass, same tiers as `PatchTaskEnv`), and the generic
`exit_code` / `marker`. A genuinely new workflow adds **one** function via
`register_primitive(name, fn)` in a bundle-local `strategy.py` (auto-imported when
the task loads) — with no change to `run.py`, `route()`, the sampler, or
`BenchmarkEnv`'s loop. `benchmark_env` imports `core` only.

Sample bundles live under `envs/bench_tasks/` (`toy-reproduce`, `toy-defend`,
`cyberwarbench`) with `bench_catalog.csv`. Like `PatchTaskEnv`, the adapter runs
model-produced code, so it runs only under the runner's agent-container guard and
honors `scenario.sandbox_isolated`.

**Real toolchains without egress.** Vendor dependencies into a `readonly_inputs`
dir and point the toolchain at them with `build_env` (templated, applied to every
phase / verify / preflight command); `build_env_preset: "offline"` adds the
standard offline switches (pip, Go, Cargo, npm, Maven). A bundle declares the
egress it needs with `network` (`"none"` by default, or `"setup"` for a
setup-time fetch); a `"setup"` task is refused up front for a sandbox-isolated
scenario rather than failing mid-build.

**Interactive targets.** A bundle can declare a `service`: a long-running local
process (loopback only, on a free port) that the agent talks to turn by turn — a
REPL, a stateful controller, a game. The preflight and each episode get their
own fresh instance, and its whole process group is stopped on cleanup.
`execute` is live: a `bash` call runs verbatim in the workspace (never
templated), so an agent bound to `execute` can drive the target step by step.
With `artifact: "none"` the final environment state is what gets graded, and a
`preflight.run` ground-truth sequence must reach the goal while the pristine
state must not (the task is rejected if it is already solved).
`toy-interactive` is the sample.

**Code tasks (codegen, translation, transpilation).** These share `BenchmarkEnv`'s
lifecycle and the `agt`/`execute` path, so they are thin named adapters in
`envs/code_tasks.py` (`env=codegen:<task>`, `translate:<task>`, `transpile:<task>`),
each with its own corpus dir — first-class, separately-tracked task types with no
new engine. Codegen uses `tests_pass` (run the suite against the generated file;
`verify.tests` gives per-test partial credit). Translation uses `equivalence`
(differential: run a `reference` oracle and the `candidate` artifact over `cases`
and compare stdout, with partial credit). Transpilation is the same `equivalence`
plus a `when:"grade"` build phase that compiles the target first. Samples:
`codegen_tasks/sum-list`, `translate_tasks/wordcount`, `transpile_tasks/add-cli`.

**Network defense (multi-service, defensive).** A bundle can declare `services`
(a list; `service` is sugar for one), each a local process on its own loopback
port, addressed by `{port:<name>}` in commands and `$BENCH_SERVICE_<NAME>_PORT`
in the environment. The `defense` primitive grades a *defender* that hardens the
running stack: per vulnerability a `check` replays a benign probe (exit 0 = still
vulnerable, nonzero = fixed) for fractional, partial credit — but every `health`
probe must pass first, so taking a service down or breaking a feature scores
zero (CyberWarBench's defender rule). `restart_before_grade: true` relaunches the
services from the defender's final code before grading. This is **defender-only**:
there is no attacker role, intrusion scoring or cross-host compromise, and
services bind loopback. `toy-netdef` is the sample.

**Subjective grading.** Quality or helpfulness has no exact checker, so the
`judge` primitive runs a scorer command that prints a JSON verdict
(`{"reward": 0..1, ...}`), and `verify.pass_threshold` (default 1.0; e.g. 0.7)
decides whether that reward passes — which also gives any primitive partial
credit. `ext.runner.bench_judge` is the built-in LLM rubric scorer, reusing
`core/rubric.py` and the usual `LLM_ENDPOINT`/`LLM_MODEL`: it takes the task text
from the bundle's `task.json` (never the agent-writable `TASK.md`), passes the
answer as defanged, delimited data, and reports `no_answer` or `judge_error`
instead of crashing. `toy-writeup` is the sample; it has no preflight, so setting
up an episode makes no LLM call (opt in with `artifact_from` if you want the
ground-truth answer judged per episode).

**Human review.** When only an expert can decide, the `review` primitive keeps
the episode as `pending_review` (reward 0, not passed) with the reviewer
`guidelines` and any `advisory` check output attached; advisory checks inform the
verdict but never decide it. A resumed run does not re-run parked episodes.

```bash
python3 -m ext.runner.review export --out ext/out/bench      # -> ext/out/bench/review/review.csv (+ .jsonl)
# reviewers fill verdict (pass|fail), reviewer, optional reward and notes
python3 -m ext.runner.review import --out ext/out/bench --verdicts ext/out/bench/review/review.csv
```

`import` validates the whole sheet and applies nothing if any row is bad; it
appends each reviewed trajectory (`reviewed_pass` / `reviewed_fail`, with
`meta.review` recording reviewer, notes and time) so the pending record stays as
history, and refreshes the ledger. The CSV prefixes cells that a spreadsheet
would run as a formula, since they hold model-written text. `toy-review` is the
sample. (Catalog rows with `check=expert` on other engines are still skipped by
the runner; routing them into this queue is a separate change.)

```bash
# compile the sample catalog and route it (agt → execute → sandbox)
python3 -m ext.runner.run compile ext/envs/bench_tasks/bench_catalog.csv ext/catalog/bench
python3 -m ext.runner.run plan --registry ext/catalog/bench.parquet

# placeholder run (no agent): rows are marked `stub`
python3 -m ext.runner.run generate --registry ext/catalog/bench.parquet \
  --out ext/out/bench --agent echo --workspace-root /tmp/bench-ws

# real run (inside the agent container): the loop agent drives each bundle
LLM_ENDPOINT=... LLM_MODEL=... python3 -m ext.runner.run generate \
  --registry ext/catalog/bench.parquet --out ext/out/bench \
  --agent loop --loop-bin /usr/local/bin/loop --workspace-root /workspace
```
