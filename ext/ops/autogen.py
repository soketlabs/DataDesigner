# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Autonomous generation tick: check GPUs, ensure a model endpoint, start generation.

Intended to run from cron (see autogen_cron.sh) every 30-60 min. One tick:

  1. GPU check    - via gpu_monitor: are there >= --min-free-gpus free to schedule,
                    and is the cluster healthy?
  2. Endpoint     - is the LLM endpoint serving? If not and --serve-manifest is given,
                    (armed) apply it to deploy a model, then wait for it to come up.
  3. Generation   - if nothing is already running, (armed) launch the generation Job.

SAFETY: dry-run by default. It only PRINTS and logs its decision unless ARM=1 (or
--arm) is set. It never installs itself into crontab. Deploying a model and running
generation unattended on a shared cluster is a deliberate action — arm it yourself
once you have watched a few dry-run ticks. Every tick appends a JSON line to
--log so the decisions are auditable.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ext.ops import gpu_monitor

REPO = Path(__file__).resolve().parents[2]


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def endpoint_healthy(base_url: str, timeout: int = 8) -> bool:
    try:
        req = urllib.request.Request(base_url.rstrip("/") + "/models")
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 (trusted cluster endpoint)
            return r.status == 200
    except Exception:  # noqa: BLE001
        return False


def job_active(name: str, namespace: str) -> bool:
    try:
        r = subprocess.run(["kubectl", "-n", namespace, "get", "job", name, "-o", "json"],
                           capture_output=True, text=True, timeout=15)
        if r.returncode != 0:
            return False
        st = json.loads(r.stdout).get("status", {})
        return int(st.get("active", 0) or 0) > 0
    except Exception:  # noqa: BLE001
        return False


def _apply(manifest: str, armed: bool) -> str:
    if not armed:
        return f"DRY-RUN would: kubectl apply -f {manifest}"
    r = subprocess.run(["kubectl", "apply", "-f", manifest], capture_output=True, text=True, timeout=60)
    return f"applied {manifest}: rc={r.returncode} {(r.stdout or r.stderr).strip()[:160]}"


def tick(args: argparse.Namespace) -> dict[str, Any]:
    armed = args.arm or os.environ.get("ARM") == "1"
    decision: dict[str, Any] = {"at": _now(), "armed": armed, "actions": []}

    gpu = gpu_monitor.build(None, None, 85.0)
    free = gpu["totals"].get("gpu_free_slots")
    decision["gpu_free_slots"] = free
    decision["gpu_healthy"] = gpu["healthy"]
    decision["free_gpu_nodes"] = gpu["free_gpu_nodes"]

    healthy = endpoint_healthy(args.endpoint)
    decision["endpoint"] = args.endpoint
    decision["endpoint_healthy"] = healthy

    # 1. gate on GPU capacity + health
    if free is not None and free < args.min_free_gpus:
        decision["result"] = f"hold: only {free} free GPU slots (< {args.min_free_gpus})"
        return decision
    if not gpu["healthy"] and not args.ignore_health:
        decision["result"] = f"hold: cluster unhealthy ({'; '.join(gpu['health'][:3])})"
        return decision

    # 2. ensure an endpoint (optional deploy)
    if not healthy:
        if args.serve_manifest:
            decision["actions"].append(_apply(args.serve_manifest, armed))
            decision["result"] = "deploy requested; endpoint not yet up — will re-check next tick"
            return decision
        decision["result"] = "hold: endpoint down and no --serve-manifest to deploy"
        return decision

    # 3. launch generation if not already running
    if job_active(args.gen_job_name, args.namespace):
        decision["result"] = f"hold: job {args.gen_job_name} already active"
        return decision
    decision["actions"].append(_apply(args.gen_manifest, armed) if args.gen_manifest
                               else f"no --gen-manifest set; would launch: {args.gen_cmd}")
    decision["result"] = "LAUNCHED generation" if armed else "DRY-RUN would launch generation"
    return decision


def main() -> None:
    ap = argparse.ArgumentParser(description="One autonomous generation tick (dry-run unless armed).")
    ap.add_argument("--endpoint", default=os.environ.get("LLM_ENDPOINT", "http://172.18.226.22:30000/v1"))
    ap.add_argument("--min-free-gpus", type=int, default=2, help="require this many free GPU slots")
    ap.add_argument("--ignore-health", action="store_true", help="proceed even if a GPU/node is unhealthy")
    ap.add_argument("--serve-manifest", default=None, help="k8s manifest to deploy a model if the endpoint is down")
    ap.add_argument("--gen-manifest", default=str(REPO / "ext/runner/k8s/synth_tasks_job.yaml"),
                    help="k8s Job manifest to launch generation")
    ap.add_argument("--gen-job-name", default="dd-stage6-synth")
    ap.add_argument("--gen-cmd", default="(see --gen-manifest)")
    ap.add_argument("--namespace", default="default")
    ap.add_argument("--arm", action="store_true", help="actually act (default: dry-run; or set ARM=1)")
    ap.add_argument("--log", default=str(REPO / "ext/out/samples/autogen.log"))
    args = ap.parse_args()

    d = tick(args)
    Path(args.log).parent.mkdir(parents=True, exist_ok=True)
    with open(args.log, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(d) + "\n")
    print(f"[{d['at']}] armed={d['armed']} free_gpus={d.get('gpu_free_slots')} "
          f"endpoint_healthy={d.get('endpoint_healthy')} -> {d['result']}")
    for a in d["actions"]:
        print("   ", a)


if __name__ == "__main__":
    main()
