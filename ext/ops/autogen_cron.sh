#!/bin/bash
# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Cron wrapper for one autogen tick (GPU check -> ensure model -> start generation).
# Runs on soket-master001 (the node that reaches the DeepSeek endpoint and has kubectl).
#
# SAFETY: dry-run by default. It logs what it WOULD do and changes nothing. To let it
# actually deploy models and launch generation, set ARM=1 in the environment/crontab.
# This script does NOT install itself; add the crontab line yourself when ready.
#
# Install (every 30 min), dry-run first to watch its decisions:
#   crontab -e
#   */30 * * * * /projects/data/datasets/code_data/saravanan/DataDesigner/ext/ops/autogen_cron.sh >> /projects/data/datasets/code_data/saravanan/DataDesigner/ext/out/samples/autogen_cron.out 2>&1
# Arm it (only after you trust the dry-run output) by adding ARM=1:
#   */30 * * * * ARM=1 /projects/.../ext/ops/autogen_cron.sh >> .../autogen_cron.out 2>&1
set -uo pipefail
REPO="${REPO:-/projects/data/datasets/code_data/saravanan/DataDesigner}"
cd "$REPO" || exit 2
export PYTHONPATH="$REPO/.pydeps-py310:$REPO"
export PYTHONDONTWRITEBYTECODE=1
PY="${PY:-/usr/bin/python3}"

# Pass ARM=1 through (the python side also honors it); every other flag has a default.
exec "$PY" -m ext.ops.autogen \
  --endpoint "${LLM_ENDPOINT:-http://172.18.226.22:30000/v1}" \
  --min-free-gpus "${MIN_FREE_GPUS:-2}" \
  --gen-manifest "${GEN_MANIFEST:-$REPO/ext/runner/k8s/synth_tasks_job.yaml}" \
  --gen-job-name "${GEN_JOB_NAME:-dd-stage6-synth}" \
  ${SERVE_MANIFEST:+--serve-manifest "$SERVE_MANIFEST"} \
  ${ARM:+--arm}
