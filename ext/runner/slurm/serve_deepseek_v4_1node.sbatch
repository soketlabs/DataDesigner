#!/bin/bash
#SBATCH --job-name=dgfleet-deepseek-v4
#SBATCH --partition=defq
#SBATCH --nodes=1
#SBATCH --ntasks-per-node=1
#SBATCH --gres=gpu:8
#SBATCH --cpus-per-task=64
#SBATCH --mem=0
#SBATCH --time=6:00:00
#SBATCH --output=/projects/data/datasets/code_data/saravanan/DataDesigner/ext/out/fleet/serve-%j.log

# 1-node DeepSeek-V4 serving template, patterned on the working GLM-5.3 setup.
# YOU submit this, not the observer.
#
# Required one-time edits before first submit:
#   1. MODEL     -- local path to your DeepSeek-V4 weights
#   2. MODEL_NAME-- the `--served-model-name` clients will use
#   3. CONTEXT   -- context length appropriate for the model
# Everything else (TP=8, single node, fp8 KV) is a safe default; adjust per model card.
#
# Usage, after editing:
#   sbatch --nodelist=soketlab-slurmNNN ext/runner/slurm/serve_deepseek_v4_1node.sbatch
#
# This writes a WORKER FILE every 15 s so other scripts can see the endpoint:
#   ext/out/fleet/workers/<jobid>.json  { "url": "...", "model": "...", "end_ts": ... }
# If startup fails or the job ends, the file is cleaned up.
#
# To stop:
#   scancel <jobid>

set -uo pipefail
REPO=/projects/data/datasets/code_data/saravanan/DataDesigner
WORKERS=$REPO/ext/out/fleet/workers
mkdir -p "$WORKERS"

# ---- EDIT ME ------------------------------------------------------------------
MODEL="/projects/data/hf_cache/deepseek-v4"          # TODO: path to the weights
MODEL_NAME="DeepSeek-V4"                              # TODO: served-model-name
CONTEXT=65536                                         # TODO: safe default; raise per model
# ------------------------------------------------------------------------------

PORT=8000
IFACE_NAME=${IFACE_NAME:-bond0}

# Reuse the sglang-env that already serves GLM here. If your DeepSeek needs a
# different env, point SGLANG_ENV at it.
SGLANG_ENV=${SGLANG_ENV:-/projects/data/datasets/code_data/saravanan/exploitbench_datagen/sglang-env}
CUDA_HOME=${CUDA_HOME:-/projects/data/datasets/code_data/saravanan/exploitbench_datagen/cuda129}
export PATH=$SGLANG_ENV/bin:$CUDA_HOME/bin:$PATH
export HF_HOME=/projects/data/hf_cache
export HF_HUB_OFFLINE=1
export GLOO_SOCKET_IFNAME=$IFACE_NAME
export NCCL_SOCKET_IFNAME=$IFACE_NAME

# Resolve this node's data-plane IP so a client on another host can reach us
HOST=$(hostname -s)
IP=$(ip -o -4 addr show "$IFACE_NAME" 2>/dev/null | awk '{print $4}' | cut -d/ -f1)
IP=${IP:-$(hostname -i | awk '{print $1}')}
URL="http://$IP:$PORT/v1"
WORKER_FILE="$WORKERS/$SLURM_JOB_ID.json"

cleanup() {
  rm -f "$WORKER_FILE"
}
trap cleanup EXIT

echo "[$(date -Is)] node=$HOST ip=$IP model=$MODEL_NAME context=$CONTEXT"

# Quick pre-flight: no foreign GPU processes on this node, GPUs reachable.
if ! command -v nvidia-smi >/dev/null; then
  echo "FATAL: nvidia-smi missing"; exit 2
fi
FOREIGN=$(nvidia-smi --query-compute-apps=pid,process_name --format=csv,noheader 2>/dev/null | wc -l)
if [ "$FOREIGN" -gt 0 ]; then
  echo "FATAL: $FOREIGN foreign GPU process(es) on $HOST; refusing to start"
  nvidia-smi --query-compute-apps=pid,process_name,used_memory --format=csv
  exit 3
fi

# Background: heartbeat the worker file while the server is up
( while :; do
    END_TS=$(( $(date +%s) + 3600 ))      # advertises "fresh for ~1h"; the observer checks mtime
    printf '{"url":"%s","model":"%s","host":"%s","jobid":"%s","end_ts":%s,"ctx":%s}\n' \
      "$URL" "$MODEL_NAME" "$HOST" "$SLURM_JOB_ID" "$END_TS" "$CONTEXT" > "$WORKER_FILE"
    sleep 15
  done ) &
HEARTBEAT=$!

# Serve. Single-node TP=8 is appropriate for a ~8xH100 node; adjust if the model needs pp>1.
python -m sglang.launch_server \
  --model-path "$MODEL" \
  --served-model-name "$MODEL_NAME" \
  --host 0.0.0.0 --port $PORT \
  --tp-size 8 \
  --kv-cache-dtype fp8_e4m3 \
  --context-length "$CONTEXT" \
  --max-running-requests 32 \
  --mem-fraction-static 0.85 \
  --watchdog-timeout 1800 \
  --trust-remote-code

kill "$HEARTBEAT" 2>/dev/null || true
