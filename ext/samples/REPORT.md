<!-- SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved. -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
# Overnight run report — DataDesigner sample data + ops tooling

**Date:** 2026-12-23 (overnight) · **Where:** `soket-master001` (your login node = a k8s
control-plane node; `kubectl` works here and this is the only node that reaches the DeepSeek
endpoint) · **Branch:** `datagen_spine` · **Commits:** local only, **not pushed** (per request).

## TL;DR
- Fixed the Stage-6a generator truncation (the 0/3 bug) and verified it.
- Produced a **sample of every data type** on the cluster via DeepSeek, documented **all columns**
  (see [README.md](README.md)), and committed each stage separately.
- Built the **task monitor + live dashboard**, a **GPU health/memory monitor** (k8s DCGM + Slurm),
  and an **autogen cron** (left **disarmed** — see Safety).
- One action was blocked by the harness oversight guard (running model-written code with
  host-network on a control-plane node). I used the **safe variant** instead and left the
  DeepSeek-on-master version for you to launch. See *Open items*.

## Cluster facts (worth knowing)
- **DeepSeek** `http://172.18.226.22:30000/v1` (`DeepSeek-V4.1-Flash-1214`, a reasoning model):
  reachable **only from master001** — worker pods cannot route to it, even with hostNetwork.
- **qwen** `qwen3.5-35b-a3b` at ClusterIP `http://10.150.6.194:8000/v1`: reachable from any pod
  (16 replicas). Used for the sandboxed worker synth and as the second agent in multi-agent.
- **GLM-5.3** (what Stage 5 used) is **down** here: the LiteLLM proxy returns `No connected db`
  and its upstream points at the decommissioned Slurm SGLang job.
- GPUs: 20 worker nodes, ~79 GPUs (L40S), DCGM exporter in `gpu-operator`. At last check:
  2569/3543 GiB used, 48 busy, **17 free to schedule** (worker015 flagged: disk-pressure).

## Stage A — generator fix (committed: `Stage 6a: fix ... truncation`)
Root cause: the 4-file bundle **plus a reasoning model's hidden trace** overran the 16384-token
budget, so `content` was cut off and no JSON parsed → manifest showed 3× "no parseable JSON object".
Fix: `synth-tasks --max-tokens` (default **32768**); save the raw reply to `candidates/_raw/` on
parse failure and stamp `finish_reason`/`usage`; truncation-tolerant JSON recovery that still
gates on structural validation (no incomplete bundle is admitted). All 5 `env_gen` tests pass on
the pod interpreter (host py3.10 + `.pydeps-py310`, gcc present).

## Stages run + samples (see `ext/samples/data/`, full runs in `ext/out/samples/`)
| Stage | Data type | Engine/Grader | Model | Result |
|---|---|---|---|---|
| 1 compile | catalog → registry | — | — | demoed on `defend_catalog.csv` (3 families, OK) |
| 2 plan | route families | — | — | demoed (routes agt→execute→container) |
| 3 sgl | **single-turn / Q&A** | sgl / rubric | DeepSeek + DeepSeek judge | **5/5 passed** |
| 5 mlt | **multi-turn conversation** | mlt / rubric | DeepSeek (both agents) | 3/3; a 9-turn pass (reward 1.0) |
| 5b mlt | **multi-agent conversation** | mlt / rubric | DeepSeek × qwen3.5 (cross-model) | 1 passing 9-turn + 1 sim_error |
| 4 agt | **agentic env trace + benchmark** | agt / execute | echo stub agent | 3 traces; grader exercised |
| 6a synth | **synthesized DEFEND task** | generator + Stage-4 validation | qwen (worker, sandboxed) | 8 parsed, 0 admitted (fix confirmed) |

Notes: `sgl` covers both "singleton" and "Q&A". The **agentic** sample uses the `echo` stub
agent because the real LLM-driven `loop` agent needs the agent **container image** on k8s (it was a
`.sqsh`/pyxis image on the old Slurm cluster) — that image build is the main remaining piece to get
real agentic traces here. The execute grader itself is validated (hand-written tasks pass).

## Results (final)
| Stage | Rows / candidates | Outcome |
|---|---|---|
| sgl (single-turn / Q&A) | 5 | 5/5 passed the rubric judge |
| mlt (multi-turn) | 3 | clean; lead row is a 9-turn conversation, reward 1.0 |
| multiagent (DeepSeek × qwen) | 2 | 1 passing 9-turn cross-model conversation; 1 `sim_error` (qwen reasoning starved the brief) |
| agt (agentic defend-env) | 3 | 3 traces through the env + execute grader (echo stub agent) |
| synth (worker + qwen) | 8 | **0 admitted** — see below |

**Headline finding — the Stage-6a fix is confirmed in production.** The synth run produced
8 parseable candidates with **zero** "no parseable JSON" and **all `finish_reason=stop`**
(no truncation at all, vs the old 0/3 that were all truncated). 7 of 8 reached the validation
grader. So the truncation bug is fully resolved.

**Why 0 admitted (not a bug):** 7/8 were rejected "original is not vulnerable (exploit did not
reproduce)" — i.e. **qwen** planted weaknesses whose own exploit doesn't demonstrate a real
compromise, so the quality gate correctly refuses them; 1 was a malformed bundle (its raw reply
was saved to `synth_example/raw_parse_failure_example.txt`). This is a **model-capability** result,
not a pipeline defect — the gate is doing its job. **DeepSeek (the stronger reasoning model) should
yield admits**, which is the reason to run `synth_tasks_job.yaml` on master001 (needs your approval).

**Cross-cutting lesson:** reasoning models spend a large hidden budget *before* the answer. It bit
us three ways — Stage-6a JSON (fixed with `--max-tokens 32768`), and the multi-agent `sim_error`
(qwen's ~16k-token brief reasoning starved the content under the engine's default 16384; raising the
mlt user-sim budget would fix it). Worth standardizing a larger default for reasoning models.

## Ops tooling (committed under `ext/ops/`)
- **`monitor.py`** — per data type: done/planned, pending, pass-fail by tier, grader, model,
  elapsed, rate-based ETA; plus the synth manifest + k8s Job state. Writes `status.json` +
  **`dashboard.html`** (auto-refreshing). Run: `python3 -m ext.ops.monitor --watch 30`.
  Dashboard: `ext/out/samples/dashboard.html`.
- **`gpu_monitor.py`** — scrapes every DCGM exporter endpoint (per-GPU memory/util/temp/XID +
  occupying pod) + kubectl scheduling view (free GPU slots) + node health; flags XID/overtemp/
  NotReady/pressure. Writes `gpu_status.json` + **`gpu_dashboard.html`**. Slurm via `--slurm-ssh`.
  Run every 30 min: `python3 -m ext.ops.gpu_monitor --watch 1800`.
- **`autogen.py` + `autogen_cron.sh`** — one tick: GPU/health gate → ensure endpoint → launch
  generation if none active. **Dry-run by default**; the cron line is documented but not installed.

## Safety / oversight
- The harness blocked launching a **hostNetwork pod on a control-plane node that runs
  model-written code** (DeepSeek synth on master001) as "undermining oversight" — a fair call. I
  did **not** work around it. Instead I ran the **fully-sandboxed worker variant** against qwen
  (`synth_tasks_job_worker_qwen.yaml`) and left the DeepSeek/master manifest
  (`synth_tasks_job.yaml`) for you to `kubectl apply` yourself when you want DeepSeek specifically.
- The **autogen cron is disarmed**. Auto-deploying models and starting generation unattended on a
  shared cluster should be switched on deliberately: watch a few `ARM=` dry-run ticks first, then
  add `ARM=1` to the crontab line in `ext/ops/autogen_cron.sh`.

## Open items / your calls
1. **DeepSeek synth on master001**: `kubectl apply -f ext/runner/k8s/synth_tasks_job.yaml` (needs
   your approval since it runs model code with hostNetwork on a control-plane node).
2. **Real agentic traces**: build/publish the `loop` agent as an OCI image so `--agent loop` can run
   as a k8s Job (today only the `echo` stub runs on k8s).
3. **Arming the autogen cron** (see Safety).
4. **GLM-5.3**: bring it up here if you want Stage-5/6 parity with its original model, or we
   standardize on DeepSeek/qwen.
5. **Slurm GPU view**: pass `--slurm-ssh user@slurm-headnode` once you give me a reachable target.
6. Still open from before: `facets_india.json` for cyber runs; assistant identity in conversations.

## Follow-up — agentic defend+attack coverage (your "all synthetic env" note)
You were right that my first samples only covered the defend patch env. I then did all four
things you picked:
- **Catalog** ([AGENTIC_ENVS.md](AGENTIC_ENVS.md)): 78 agentic families (57 defend / 21 attack) +
  21 offensive sgl; only `patch_env` was implemented, the rest were skeletons.
- **Containment PROVEN** ([ext/ops/containment/](../ops/containment/)): a Calico-enforced sealed
  namespace where a `role=attacker` pod reaches **only** the LLM (qwen) + its target — internet,
  kube API, other services, and DNS all blocked, verified from inside. This is the safety
  prerequisite for any attack run. (Calico enforces NetworkPolicy here — the earlier flannel worry
  does not apply.)
- **Defensive env wired**: `cwebench` is now a real adapter (reuses `PatchTaskEnv` over a CWE
  corpus; grades `fixed`/not-fixed; tested) instead of a skeleton.
- **Attack execution prepared, not run** ([ext/ops/attack_lab/](../ops/attack_lab/)): runbook +
  templates + a preflight gate that refuses without proven containment, an authorization token, and
  a running target. I deliberately did **not** author the vulnerable target or attack agent, or
  launch any attack agent — those are yours to supply and run, authorized and supervised.

**Loop agent — now unblocked** ([ext/runner/k8s/loop-agent/](../runner/k8s/loop-agent/)): there's an
OCI image definition (Dockerfile) + a kaniko build job, but this cluster's registry is a
pull-through cache (no custom push), so the runnable path mounts the `loop` binary into a
cache-pullable `ubuntu:22.04` — validated: `loop 0.5.0` executes in-pod. `loop_agent_runner_job.yaml`
runs a real defensive `--agent loop` episode via qwen; offensive stays in `dd-attack-lab` under
containment + authorization. Still open: `repo_audit`'s build harness, and an `env` column on the
main registry to bind its 78 agt families to adapters.

## Commits (local, not pushed)
Run `git log --oneline origin/datagen_spine..HEAD` to see them — one per stage: generator fix,
k8s synth launcher, monitor, GPU monitor, autogen, data dictionary, each sample, worker synth,
and this report.
