#!/bin/bash
# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Run agentic generation (--agent loop) INSIDE the agent container via pyxis.
#
# The real agent executes LLM-written shell commands, so it must never run on a
# login/head node. This wrapper starts the runner inside the agent image with
# narrow mounts:
#   repo (code, python deps, task bundles)  read-only
#   loop binary directory                    read-only
#   this run's output directory              read-write
#   home directory                           NOT mounted (no credentials inside)
#   episode workspaces                       container-private /tmp, gone on exit
# and sets DATAGEN_SANDBOXED=1, which the runner requires for --agent loop.
#
# Known limits: the container shares the node's network (it can reach the
# internet and the cluster), so this is for DEFENSIVE tasks only; and the agent
# can read the (read-only) hidden grader files -- the env audits the trajectory
# and fails any episode that touches them.
#
# Run from the head node after `module load slurm`, e.g. a quick test as an
# overlap step inside an existing allocation:
#   export LLM_ENDPOINT=http://<host>:<port>/v1 LLM_MODEL=<model-id>
#   SRUN_ARGS="--jobid=3959 --overlap -w soketlab-slurm129 -N1 -n1 --cpus-per-task=4 --mem=16G --gres=none" \
#   OUT=ext/out/agent_test ext/runner/run_in_agent_container.sh --per-task 1 --concurrency 3
# Inside an sbatch allocation (see slurm_agent_array.sh) leave SRUN_ARGS empty.
# Any extra arguments are passed to `ext.runner.run generate`.
set -euo pipefail

REPO="${REPO:-/projects/data/datasets/code_data/saravanan/DataDesigner}"
AGENT_SQSH="${AGENT_SQSH:-/projects/data/datasets/code_data/saravanan/cybergym_synthetic/synthetic_data_gen/vendor/agent.sqsh}"
LOOP_BIN="${LOOP_BIN:-/projects/data/datasets/code_data/saravanan/cybergym_synthetic/synthetic_data_gen/vendor/loop-target/release/loop}"
REGISTRY="${REGISTRY:-ext/catalog/defend_registry.parquet}"
OUT="${OUT:?set OUT (output directory, relative to the repo or absolute)}"
SRUN_ARGS="${SRUN_ARGS:-}"
: "${LLM_ENDPOINT:?export LLM_ENDPOINT (OpenAI-compatible base URL)}"
: "${LLM_MODEL:?export LLM_MODEL (model id served at LLM_ENDPOINT)}"

case "$OUT" in /*) OUT_ABS="$OUT" ;; *) OUT_ABS="$REPO/$OUT" ;; esac
mkdir -p "$OUT_ABS"
LOOP_DIR="$(dirname "$LOOP_BIN")"
for f in "$AGENT_SQSH" "$LOOP_BIN" "$REPO/$REGISTRY" "$REPO/.pydeps-py310"; do
  [ -e "$f" ] || { echo "missing: $f" >&2; exit 2; }
done

export DATAGEN_SANDBOXED=1
export DATAGEN_WORKSPACE=/tmp/datagen-ws
export PYTHONPATH="$REPO/.pydeps-py310:$REPO"
export PYTHONDONTWRITEBYTECODE=1
export LOOP_BIN LLM_ENDPOINT LLM_MODEL
export LLM_API_KEY="${LLM_API_KEY:-EMPTY}"

# shellcheck disable=SC2086  # SRUN_ARGS is intentionally word-split
exec srun $SRUN_ARGS \
  --container-image="$AGENT_SQSH" \
  --no-container-mount-home \
  --container-mounts="$REPO:$REPO:ro,$LOOP_DIR:$LOOP_DIR:ro,$OUT_ABS:$OUT_ABS" \
  --container-workdir="$REPO" \
  python3 -m ext.runner.run generate \
    --registry "$REGISTRY" \
    --out "$OUT_ABS" \
    --agent loop \
    "$@"
