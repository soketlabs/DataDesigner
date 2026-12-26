#!/bin/bash
# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Sharded agentic (defend) generation as a Slurm job array. Each array task runs
# one shard inside the agent container (see run_in_agent_container.sh). CPU-only:
# the agent talks to the LLM server over HTTP; no GPUs are requested, so these
# co-schedule on the LLM nodes' spare CPUs. Checkpointed: resubmit a failed
# shard and it resumes.
#
#   cd /projects/data/datasets/code_data/saravanan/DataDesigner   # on the head node
#   module load slurm
#   export LLM_ENDPOINT=http://<host>:<port>/v1 LLM_MODEL=<model-id>
#   export OUT=ext/out/defend_run1 PER_TASK=20 CONCURRENCY=4
#   JOB=$(sbatch --parsable --array=0-3 --export=ALL,NUM_SHARDS=4 ext/runner/slurm_agent_array.sh)
#   sbatch --dependency=afterok:$JOB --wrap "python3 -m ext.runner.run merge --out $OUT"
#
#SBATCH --job-name=datagen-agent
#SBATCH --partition=defq
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=8
#SBATCH --mem=32G
#SBATCH --time=1-00:00:00
#SBATCH --requeue
#SBATCH --output=/projects/data/datasets/code_data/saravanan/serve_logs/datagen-agent-%A_%a.log
set -euo pipefail

: "${NUM_SHARDS:?set NUM_SHARDS to the array size (e.g. --export=ALL,NUM_SHARDS=4)}"
: "${SLURM_ARRAY_TASK_ID:?submit as an array job (--array=0-N)}"
REPO="${REPO:-/projects/data/datasets/code_data/saravanan/DataDesigner}"

SRUN_ARGS="" exec "$REPO/ext/runner/run_in_agent_container.sh" \
  --per-task "${PER_TASK:-5}" \
  --concurrency "${CONCURRENCY:-4}" \
  --agent-timeout "${AGENT_TIMEOUT:-1800}" \
  --shard "${SLURM_ARRAY_TASK_ID}/${NUM_SHARDS}"
