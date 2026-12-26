<!-- SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved. -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
# Loop-agent on Kubernetes

The `loop` agent (the LLM-driven policy for `--agent loop`) is what turns the agentic envs from
`echo`-stub traces into real fix/attack episodes. This directory makes it runnable on k8s.

## Files
- **`Dockerfile`** — the loop-agent OCI image: `ubuntu:22.04` + the `loop` binary (ubuntu already
  ships the glibc/libgcc/libm the ELF needs; python3+gcc for defend builds come from host `/usr`
  mounts at runtime). Entrypoint is `python -m ext.runner.run`.
- **`build_loop_image.yaml`** — kaniko build+push, for a cluster **with a pushable registry**.
- **`loop_agent_runner_job.yaml`** — the runnable path **on this cluster** (see below).

## This cluster: no custom image, so mount the binary
The only registry here is a pull-through cache (`mirror.gcr.io`) — it can't accept a custom push,
and containerd won't pull from its ClusterIP over HTTPS. So a built image can't be distributed
here. Instead, `loop_agent_runner_job.yaml` runs a cache-pullable `ubuntu:22.04` and **mounts the
loop binary** from `/projects/.../vendor/loop-target/release/loop`. Validated: the binary executes
in that pod — `loop 0.5.0`. When you later have a pushable registry, build with
`build_loop_image.yaml` and swap the runner's `image:` for `REGISTRY/loop-agent:latest`
(dropping the loop/usr mounts).

## Run
- **Defensive** (defend patch/audit), qwen, standard worker sandbox:
  ```bash
  kubectl apply -f ext/runner/k8s/loop-agent/loop_agent_runner_job.yaml
  kubectl -n default logs -f job/dd-loop-defend
  ```
  It runs LLM-written shell, so launch it yourself; it's defensive (patching code in a scratch
  workspace), uses in-cluster qwen, and the env audits the trajectory for hidden-file access.
- **Offensive** (red-team): do **not** use this Job. Use `ext/ops/attack_lab/` inside the sealed
  `dd-attack-lab` namespace, with proven containment + an authorization token, supervised.

## Build the image (where a registry exists)
```bash
mkdir -p ext/out/loop-build && cp ext/runner/k8s/loop-agent/Dockerfile ext/out/loop-build/
ln -f /projects/.../vendor/loop-target/release/loop ext/out/loop-build/loop
# set REGISTRY in build_loop_image.yaml, then:
kubectl apply -f ext/runner/k8s/loop-agent/build_loop_image.yaml
```
