#!/bin/bash
# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Sharded, resumable SGL generation as a Slurm job array.
#
# Each array task runs one shard (--shard $SLURM_ARRAY_TASK_ID/$NUM_SHARDS) and
# checkpoints every finished trajectory, so a preempted or failed task can simply
# be resubmitted and it resumes. Shards are CPU-only HTTP clients of the GLM
# server: no GPUs requested.
#
# Submit (8 shards), then merge once all succeed:
#   cd /projects/data/datasets/code_data/saravanan/DataDesigner
#   export OUT=ext/out/run1 PER_TASK=50
#   JOB=$(sbatch --parsable --array=0-7 --export=ALL,NUM_SHARDS=8 ext/runner/slurm_sgl_array.sh)
#   sbatch --dependency=afterok:$JOB --wrap "python -m ext.runner.run merge --out $OUT"
#
# Resubmit only failed/preempted shards, e.g. 3 and 5:
#   sbatch --array=3,5 --export=ALL,NUM_SHARDS=8 ext/runner/slurm_sgl_array.sh
#
#SBATCH --job-name=datagen-sgl
#SBATCH --partition=pretrain
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=4
#SBATCH --mem=8G
#SBATCH --time=2-00:00:00
#SBATCH --requeue
#SBATCH --output=/projects/data/datasets/code_data/saravanan/serve_logs/datagen-sgl-%A_%a.log

set -euo pipefail

: "${NUM_SHARDS:?set NUM_SHARDS to the array size (e.g. --export=ALL,NUM_SHARDS=8)}"
: "${SLURM_ARRAY_TASK_ID:?submit as an array job (--array=0-N)}"

REPO="${REPO:-/projects/data/datasets/code_data/saravanan/DataDesigner}"
REGISTRY="${REGISTRY:-ext/catalog/registry.parquet}"
OUT="${OUT:-ext/out/run}"
PER_TASK="${PER_TASK:-10}"
CONCURRENCY="${CONCURRENCY:-8}"            # in-flight GLM calls per shard
WHERE="${WHERE:-engine=sgl}"               # registry filter
JUDGE="${JUDGE:-glm}"                      # rubric judge: glm | none
export GLM_ENDPOINT="${GLM_ENDPOINT:-http://10.67.100.139:30000/v1}"

cd "$REPO"
echo "[$(date -Is)] shard ${SLURM_ARRAY_TASK_ID}/${NUM_SHARDS} on $(hostname) -> $OUT"

python -m ext.runner.run generate \
  --registry "$REGISTRY" \
  --where "$WHERE" \
  --per-task "$PER_TASK" \
  --sgl-model glm \
  --judge-model "$JUDGE" \
  --concurrency "$CONCURRENCY" \
  --shard "${SLURM_ARRAY_TASK_ID}/${NUM_SHARDS}" \
  --out "$OUT"

echo "[$(date -Is)] shard ${SLURM_ARRAY_TASK_ID}/${NUM_SHARDS} done"
