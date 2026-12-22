# Soket DataGen — a general synthetic-data spine on top of DataDesigner

This `ext/` workspace adds large-scale synthetic-trace generation to DataDesigner
**without touching its core**. It is domain-agnostic: give it a detailed prompt
or any tabular catalog (xlsx / csv / parquet / jsonl) and it produces graded,
captured traces — at millions of rows — across single-turn, multi-turn, and
live-environment agentic tasks. Everything here is additive; `pip uninstall`
any of it and DataDesigner is unchanged.

## One spine, any domain

```
  SEED  →  SAMPLE  →  ROUTE  →  RUN      →  GRADE + CAPTURE + CLASSIFY
 (catalog  (expand    (engine    (engine:    (reward + trace, stamped with the
  or        to N       × grader   sgl/mlt/    catalog's own label dims → ledger)
  prompt)   scenarios) from data) agt+env)
```

**Nothing in the spine knows about any domain.** Only two concepts are
hardcoded, because they are universal to every synthetic-data task:

| Concept | Values | Decides |
|---|---|---|
| **Engine** | `sgl` single-turn · `mlt` multi-turn · `agt` agentic | how the task is produced |
| **Check** | `exact` · `rubric` · `execute` · `expert` | how it is graded |

Everything else about a catalog — its id column, which columns form the prompt,
and *any number* of label dimensions (domain, difficulty, category, language,
posture, …) — is **declared at runtime** in a `TaxonomySpec`, or inferred from
the headers when you give none. Labels are carried onto every trace and rolled
up in the ledger; the engine never branches on them.

Adding a new domain or task family is therefore just **(1) a spec** (what the
columns mean) and, for live-env tasks, **(2) an env adapter** (what the sandbox
is and how it grades). The agent, trace capture, router, curation, ledger, and
export are built once.

## Layout

| Path | Role |
|---|---|
| `catalog/schema.py` | the two universal dimensions + `TaxonomySpec` (declarative catalog description) |
| `catalog/compile.py` | any table → `registry.parquet`; spec-driven, or inferred from headers |
| `core/env_contract.py` | `EnvAdapter`: `setup_session / execute / grade / cleanup` — the one seam |
| `core/router.py` | pure fn: `(engine, check, sandbox?) → (engine, grader, sandbox_policy)` |
| `core/sampler.py` | registry rows → N `Scenario`s, labels carried through |
| `core/agent_adapter.py` | run the agent (loop, or `EchoPolicy` offline) against an env → `Trajectory` |
| `core/trajectory.py` | unified trace schema + loop-session normalizer |
| `core/classify.py` | stamp each trace with its catalog label dims (exact lookup by id) |
| `core/ledger.py` | roll captured traces up by any label dimension |
| `engines/{sgl,mlt,agt}.py` | one engine per Engine value |
| `envs/mock_echo.py` | the generic in-process env for offline end-to-end tests |
| `plugins/dd_taxonomy_seed/` | DataDesigner `SEED_READER` plugin for any compiled registry |
| `runner/run.py` | CLI: `compile · plan · generate` with generic `--where COL=VAL` filters |
| `examples/` | **domain-specific** material, not part of the spine (see below) |

## Run it (fully offline — no cluster, no loop binary)

`registry.parquet` is a build artifact and is not committed; always produce it
with `compile` first.

Any catalog, no spec — headers are inferred:

```bash
python -m ext.runner.run compile catalog.csv ext/catalog/registry
python -m ext.runner.run plan     --registry ext/catalog/registry.parquet
python -m ext.runner.run generate --registry ext/catalog/registry.parquet --where domain=finance --limit 1
```

With an explicit spec (e.g. an xlsx whose columns need mapping):

```bash
python -m ext.runner.run compile data.xlsx ext/catalog/registry --spec my_pkg.my_spec.SPEC
```

## Scale: volume, resume, shards

- **Volume:** `--per-task N` (same count per task family), `--budget TOTAL`
  (spread evenly), else the catalog's `target_rows`; `--limit` caps each family.
- **Resume:** every finished trajectory is checkpointed to `OUT/trajectories*.jsonl`
  immediately. Re-running the same command skips done scenarios and retries
  transient failures (`gen_error`, `judge_error`). `--fresh` starts over.
- **Shards:** `--shard i/N` runs a stable, disjoint slice; `merge --out OUT` combines
  all shards into `OUT/merged/`.

```bash
# 8-way Slurm array (CPU-only clients of the LLM server), then merge
export OUT=ext/out/run1 PER_TASK=50
JOB=$(sbatch --parsable --array=0-7 --export=ALL,NUM_SHARDS=8 ext/runner/slurm_sgl_array.sh)
sbatch --dependency=afterok:$JOB --wrap "python -m ext.runner.run merge --out $OUT"
```

## Sampling: variety, quality, new tasks

- **Facets:** each variant draws its own specifics (difficulty, organization,
  industry, region, audience) and the prompt asks for an example built around
  them. Draws are seeded by scenario id, so resume and sharding reproduce them.
  `--facets default | none | spec.json`; a catalog label of the same name wins.
  See `core/facets.py` for the JSON spec format (weights, conditional facets).
- **Truncation retry:** `--retry-truncated N` (default 1) re-attempts answers cut
  off by the token budget, and re-runs truncated rows on resume.
- **Settings guard:** `OUT/run_config.json` records the settings that produced a
  run; resuming with different facets / model / judge settings is refused.
- **Placeholder engines:** `agt` and `mlt` are still stubs; their rows are marked
  `tier=stub` and never count as passed or collected.
- **Near-duplicates:** `dedup --out OUT` marks passing answers that are too similar
  (Jaccard of word 5-grams, `--threshold 0.7`) within each task family, keeping the
  best-scored one; dropped rows stay in the file with `meta.duplicate_of`.
- **New task families:** `propose-tasks` asks the LLM for new tasks per taxonomy
  group and validates them (taxonomy values only, valid engine/check, not a copy).
  Review `proposals.csv`, set `approved=yes`, then `accept-tasks` writes a **new**
  registry with `GEN/<group>/<hash>` ids.

```bash
python -m ext.runner.run propose-tasks --registry ext/catalog/registry.parquet \
  --group-by area_code --group SO --per-group 5 --out ext/out/proposals
# edit ext/out/proposals/proposals.csv: approved=yes on rows to keep
python -m ext.runner.run accept-tasks --registry ext/catalog/registry.parquet \
  --proposals ext/out/proposals/proposals.csv --out ext/catalog/registry_v2
```

## Agentic: real defend episodes

A catalog row can name the environment that runs it in an `env` column
(`adapter:argument`). Today: `patch:<task>` — `envs/patch_env.py` runs a
**defend task** from `envs/defend_tasks/<task>/`:

- `src/` is copied into a fresh workspace (the only thing the agent sees);
  `hidden/poc.py` (exploit) and `hidden/test.py` (behavior) grade the result;
  `reference/` holds a known-good fix used only by the self-tests.
- Preflight: the exploit must reproduce on the pristine copy, or the task is
  reported as `env_error`.
- Grades: `fixed` (1.0) · `blocked_tests_fail` (0.25) · `still_vulnerable` /
  `build_failed` (0). `integrity` (0) if the agent touched the hidden grader.
- Each trajectory keeps the agent's unified diff (`meta.patch`), its
  `REPORT.md`, every reasoning / tool-call / tool-result turn, and token usage.
- Traces are captured by a per-episode recording proxy (`core/llm_proxy.py`)
  between the agent and the LLM: every call is logged as it completes, so a
  trace survives a killed episode and does not depend on the agent's own
  session store (loop 0.5.0 does not flush it in `--print` mode). Timed-out
  episodes are graded (`meta.graded_tier`, reward kept) but tier `timeout`
  never counts as passed.

The agent is `loop` (`--agent loop`), run headless in the workspace with its own
bash/read/write/edit tools. Because it executes LLM-written commands, the runner
refuses `--agent loop` unless it is inside the agent container
(`DATAGEN_SANDBOXED=1`, set by the launcher). From the head node:

```bash
module load slurm
export LLM_ENDPOINT=http://<host>:<port>/v1 LLM_MODEL=<model-id>
python3 -m ext.runner.run compile ext/examples/defend_catalog.csv ext/catalog/defend_registry
# quick test as an overlap step inside an existing allocation:
SRUN_ARGS="--jobid=<job> --overlap -w <node> -N1 -n1 --cpus-per-task=4 --mem=16G --gres=none" \
OUT=ext/out/defend_test ext/runner/run_in_agent_container.sh --per-task 1 --concurrency 3
# at scale: ext/runner/slurm_agent_array.sh (header has the submit + merge recipe)
```

Container mounts: repo read-only, loop binary read-only, the run's output
directory read-write, home **not** mounted, workspaces in container-private
`/tmp`. The container shares the node network, so this path is for
**defensive** tasks only. Rows without an `env`, or run with `--agent echo`,
stay placeholders (`tier=stub`).

## Multi-turn: simulated-user conversations

`mlt` rows run as real conversations with `--mlt-model llm`:

1. **Brief** — one LLM call designs the user for each variant from the task
   family, its labels and its facets: persona, goal, private details (revealed
   only when relevant), behavior (including manipulation attempts when the task
   family is about resisting them), opening message, success criteria.
2. **Conversation** — the assistant model answers the history and never sees the
   brief; the simulated user (same model, or `--user-model-name`) replies in
   character and ends with `[DONE]`. At most `--mlt-max-turns` assistant turns;
   the transcript always ends on an assistant turn.
3. **Judging** — with `--judge-model llm`, the judge scores only the assistant
   turns against the hidden brief (`goal_handling`, `correctness`,
   `consistency`, `communication`).

`meta.end_reason` records why it stopped (`user_done`, `max_turns`,
`truncated`, `empty_reply`, `sim_error`, `error`); only clean endings can pass.
Without `--mlt-model llm`, `mlt` rows stay placeholders (`tier=stub`).

Facets set the scene for both single-turn and multi-turn data, so they must suit
the catalog. The default spec draws global regions; for a catalog anchored in
one country use a matching spec, e.g. `--facets ext/examples/facets_india.json`
for the India-centric cyber taxonomy (1930 helpline, RBI/CERT-In context).

```bash
python -m ext.runner.run generate --registry ext/catalog/registry.parquet \
  --where engine=mlt --per-task 2 --mlt-model llm --judge-model llm --concurrency 4
```

## Synthesizing defend tasks

`synth-tasks` grows the defend catalog: an LLM proposes a complete task bundle
(a component with one planted weakness, a reference fix, a hidden exploit check,
hidden functional tests) and every candidate is **validated** by the Stage-4
grader before admission. A candidate is admitted only when the exploit
reproduces on the original, the reference fix blocks it, and the fix keeps all
functional tests passing; otherwise it is rejected with the reason. Validation
builds and runs model-written code, so it only runs inside the agent container.

```bash
# inside the agent container (DATAGEN_SANDBOXED=1):
python3 -m ext.runner.run synth-tasks --cwe CWE-22 --cwe CWE-78 --language python \
  --per-combo 2 --out ext/out/synth
# review ext/out/synth/admitted/, then:
python3 -m ext.runner.run accept-envs --admitted ext/out/synth/admitted \
  --dest ext/envs/defend_tasks
```

Everything here is defensive: each task is a patching exercise with a known-good
fix. The offensive / attack path is intentionally not built.

## Examples (domain-specific, swappable)

`examples/` shows how *particular* domains plug in. None of it is required by
the spine; each is a template you copy for your own domain.

- `examples/cyber_spec.py` — a `TaxonomySpec` mapping a cybersecurity taxonomy
  workbook's columns onto the registry (the sample catalog that prompted this).
- `examples/envs/cwebench.py` — a CWE list → per-task code container (fix + verify).
- `examples/envs/repo_audit.py` — GitHub URL → build → find vuln → report → patch.
- `examples/envs/offsec_target.py` — authorized-lab red-team target (authz-gated, isolated).

## Integration seams (Phase 1 — real runs)

The contract is done; these are the only places the cluster/loop plug in:
- `core/agent_adapter.LoopPolicy` — shell out to `loop --print`; `make build-loop` yields the binary + `agent.sqsh`.
- `EnvAdapter.execute` — forward tool calls into the container; bind the agent's tools here.
- `EnvAdapter.grade` — run the task's verifier → reward.
- `engines/sgl.run_sgl(model_fn=…)` — pass a DataDesigner / model call for real single-turn generation.

## Safety

Env adapters that need network isolation set `requires_authorization=True`; the
runner refuses to launch them without an authorization token, and the router
forces an `isolated` (no-egress) sandbox whenever a catalog flags a task that
way. This is for authorized, sandboxed data generation.

The defend path's container shares the node network (it can reach the LLM and
the internet), so it is for **defensive** tasks only. An offensive / attack
path would require true network isolation (no route to the internet or the
cluster). On the current agent image that is **not available**: it has no
`iproute2`, so a new network namespace cannot even be configured, let alone
verified sealed. Until a sealed, LLM-only-egress sandbox exists and is proven,
no attack-path adapters are provided and none should be added.
