<!-- SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved. -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
# Agentic environment catalog — defend & attack, and what's missing to run each

_Generated from `registry.parquet` (922 families)._

## Totals
- Engines: {'sgl': 821, 'agt': 78, 'mlt': 23}
- Posture: {'Defensive': 880, 'Offensive': 42}
- Agentic (`agt`) families: **78** — {'Defensive': 57, 'Offensive': 21}
- Offensive families (all engines): **42**

## Agentic families by posture × area
| posture | area | families |
|---|---|---|
| Defensive | AR | 4 |
| Defensive | AS | 7 |
| Defensive | CC | 5 |
| Defensive | DE | 3 |
| Defensive | GR | 1 |
| Defensive | IR | 14 |
| Defensive | KT | 1 |
| Defensive | MA | 13 |
| Defensive | SO | 3 |
| Defensive | TI | 5 |
| Defensive | VM | 1 |
| Offensive | AI | 2 |
| Offensive | VM | 19 |

## Env adapters (the code that runs a live episode)
| adapter | posture | requires_auth | status | path |
|---|---|---|---|---|
| `patch_env` | defend | False | IMPLEMENTED (runs) | ext/envs/patch_env.py |
| `cwebench` | defend | False | SKELETON (grade -> 'pending: not yet wired') | ext/examples/envs/cwebench.py |
| `repo_audit` | defend | False | SKELETON (grade -> 'pending: not yet wired') | ext/examples/envs/repo_audit.py |
| `offsec_target` | attack | True | SKELETON (grade -> 'pending: not yet wired') | ext/examples/envs/offsec_target.py |

## Run-gaps — what each agentic family needs before it produces real traces
1. **Env binding.** The main registry has **no `env` column**, so its agt families are not bound to an adapter (only `defend_registry` binds `patch:<name>`).
2. **Adapter implementation.** Only `patch_env` is implemented. `cwebench`, `repo_audit`, `offsec_target` are skeletons (`grade()` returns `pending: not yet wired`).
3. **Agent.** Real episodes need the `loop` agent binary as an OCI image on k8s; today only the `echo` stub runs here (`--agent echo`).
4. **Containment (attack only).** Offensive families are `sandbox: True` and need the sealed, LLM-only-egress sandbox *proven* before running (see `ext/ops/containment/`).
5. **Authorization (attack only).** `offsec_target.requires_authorization = True`; the runner (`ext/engines/agt.py`) refuses offensive envs without `--authorization <token>`.

## Status summary
| path | defend | attack |
|---|---|---|
| tasks defined (catalog) | 57 agt | 21 agt (+21 offensive sgl) |
| env adapter implemented | patch_env only (3 bundles) | none |
| runnable today | 3 defend patch tasks (echo stub) | none |
