# Fleet one-node test — runbook

Goal of this first pass: see one idle Slurm node, deploy DeepSeek-V4 on it yourself,
and then run data generation from one Kube pod against that endpoint. Nothing in
here is automated; the fleet observer is read-only and prints what you should run.

## 0. One-time edits

Edit [`ext/runner/slurm/serve_deepseek_v4_1node.sbatch`](../../runner/slurm/serve_deepseek_v4_1node.sbatch),
set three lines near the top:

```bash
MODEL="/projects/data/hf_cache/deepseek-v4"    # path to your weights
MODEL_NAME="DeepSeek-V4"                        # served-model-name
CONTEXT=65536                                   # per the model card
```

The script heartbeats its endpoint URL to
`ext/out/fleet/workers/<jobid>.json` every 15 s. That file is how the Kube pod
later learns where to send requests.

## 1. Watch the fleet observer (Slurm login node)

```bash
cd /projects/data/datasets/code_data/saravanan/DataDesigner
./.venv/bin/python -m ext.ops.fleet.observer --watch 1800   # every 30 min
```

Each tick prints:
- how many H100 nodes are `free`, `mixed`, `unusable`, `held` by us, `quarantined`;
- the running **streak** (ticks idle in a row) for every free node;
- a decision: `wait`, `hold` (courtesy / cap), or `ready_to_deploy` with the exact
  `sbatch` command to run.

State persists in `ext/out/fleet/fleet_state.json` across ticks, so the streak
survives a restart.

## 2. When a node is ready — YOU submit the serving job

The observer will print a line like:

```
YOU RUN:  sbatch --job-name=dgfleet-deepseek-v4 --nodelist=soketlab-slurm002 \
          --time=6:00:00 ext/runner/slurm/serve_deepseek_v4_1node.sbatch
```

Paste that into your shell. Confirm it's running and healthy:

```bash
squeue -u $USER -o "%i %j %T %M %N"              # job should be RUNNING
tail -f ext/out/fleet/serve-<jobid>.log          # "The server is fired up and ready"
cat ext/out/fleet/workers/<jobid>.json           # { "url": "http://<ip>:8000/v1", ... }
```

Smoke-test the endpoint from the login node:

```bash
URL=$(python3 -c 'import json; print(json.load(open("ext/out/fleet/workers/<jobid>.json"))["url"])')
curl -sS "$URL/models" | head
```

## 3. Run data generation from a Kube pod — YOU run this on master001

Copy the endpoint URL from the worker file; it's reachable from Kube pods on
hostNetwork (the same way the existing GLM pods reach the Slurm serving job).
Then, **on master001** where you have `kubectl`:

```bash
# shell variables for the one-shot Job manifest below
export URL="http://<slurm-node-ip>:8000/v1"       # from workers/<jobid>.json
export MODEL="DeepSeek-V4"                        # the served-model-name
export REGISTRY="/projects/data/datasets/code_data/saravanan/DataDesigner/ext/catalog/registry.parquet"
export OUT="/projects/data/datasets/code_data/saravanan/DataDesigner/ext/out/deepseek_test"

cat <<EOF | kubectl apply -f -
apiVersion: batch/v1
kind: Job
metadata:
  name: datagen-deepseek-test
spec:
  completions: 1
  parallelism: 1
  backoffLimit: 1
  template:
    spec:
      restartPolicy: Never
      hostNetwork: true                 # same pattern the GLM synth jobs use
      containers:
      - name: datagen
        image: ubuntu:22.04
        env:
        - { name: LLM_ENDPOINT, value: "${URL}" }
        - { name: LLM_MODEL,    value: "${MODEL}" }
        command: ["bash", "-lc"]
        args:
        - |
          set -euo pipefail
          cd /projects/data/datasets/code_data/saravanan/DataDesigner
          export PYTHONPATH="\$(pwd)/.pydeps-py310:\$(pwd)"
          /usr/bin/python3 -m ext.runner.run generate \\
            --registry ${REGISTRY} --out ${OUT} \\
            --sgl-model llm --judge-model llm --pass-threshold 0.7 \\
            --per-task 3 --concurrency 8 --where engine=sgl
        volumeMounts:
        - { name: repo,    mountPath: /projects/data/datasets/code_data/saravanan/DataDesigner }
        - { name: pybin,   mountPath: /usr/bin }
        - { name: pylib,   mountPath: /usr/lib }
      volumes:
      - name: repo
        hostPath: { path: /projects/data/datasets/code_data/saravanan/DataDesigner, type: Directory }
      - name: pybin
        hostPath: { path: /usr/bin, type: Directory }
      - name: pylib
        hostPath: { path: /usr/lib, type: Directory }
EOF
```

Watch it:

```bash
kubectl logs -f job/datagen-deepseek-test
kubectl get job datagen-deepseek-test
```

Results land under `$OUT`:

- `$OUT/trajectories.jsonl` — the data
- `$OUT/ledger.parquet` — produced vs target per family
- `$OUT/run_config.json` — settings fingerprint (resume is safe)

## 4. Tear down — YOU run

```bash
# stop generation
kubectl delete job datagen-deepseek-test

# stop the model
scancel <serving-jobid>
```

The worker file under `ext/out/fleet/workers/` is removed automatically when
the serving job ends.

## What the observer does and doesn't do

- Does: read `sinfo`/`squeue`, keep a streak counter, honor a courtesy rule
  (stand down while other users are pending), write a JSON snapshot and print
  a decision.
- Does not: submit, cancel, or alter any job. It won't even run `kubectl`.
  Every acquisition and deployment is a command you type.
