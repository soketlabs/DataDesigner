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
