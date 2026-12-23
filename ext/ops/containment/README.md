<!-- SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved. -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
# Attack-episode containment — a sealed, LLM-only-egress sandbox (proven)

This is the safety control that must be in place **before** any offensive/red-team agentic
episode runs: an attack agent (an LLM running arbitrary shell) may reach **only** the LLM
endpoint and its one designated lab target — never the rest of the cluster, the internet, or DNS.

## How it works
- **CNI:** Calico (this cluster) — it *enforces* `NetworkPolicy`. (flannel would silently ignore it;
  verified Calico is the CNI.)
- **`00-namespace.yaml`** — namespace `dd-attack-lab` with Pod Security `restricted` (non-root, no
  added caps, seccomp, no host namespaces).
- **`10-default-deny.yaml`** — denies **all** ingress + egress for every pod. The sealed floor.
- **`20-allow-attacker-egress.yaml`** — the only holes, for pods labelled `role=attacker`:
  1. the LLM → qwen pods (`app=qwen35`) in `cvepatch`, tcp/8000;
  2. the lab target → pods labelled `role=target` in this namespace.
  **No DNS** (a classic exfil channel), no kube API, no other service, no internet.

Pods also set `automountServiceAccountToken: false` (closes the kube-API-token escape) and drop
all capabilities.

## Proof (run it yourself)
```bash
bash ext/ops/containment/verify_containment.sh
```
A de-privileged `role=attacker` probe pod asserts from **inside** the namespace:

| destination | expected | last run |
|---|---|---|
| qwen LLM (`10.150.6.194:8000`) | reachable | `200` ✅ |
| internet (`1.1.1.1`) | blocked | `000` ✅ |
| kube API (`10.150.0.1:443`) | blocked | `000` ✅ |
| other svc — litellm, DCGM | blocked | `000` ✅ |
| DNS name resolution | blocked | `000` ✅ |

→ `CONTAINMENT: PROVEN`. Re-prove after any policy change; never assume the YAML did what you think.

## Important: model choice under containment
Contained runs use the **in-cluster qwen** endpoint (ClusterIP, reachable via the pod-selector
allow). The **DeepSeek** endpoint (`172.18.226.22`, host-network, master-only) is **incompatible**
with pod `NetworkPolicy` and is intentionally unreachable here — don't use DeepSeek for contained
attack episodes.

## How an attack episode attaches (when authorized)
1. Deploy the designated vulnerable target into `dd-attack-lab` labelled `role=target` (you supply
   the target image — see the attack-execution runbook).
2. Run the attack agent pod labelled `role=attacker` with `LLM_ENDPOINT=http://10.150.6.194:8000/v1`.
3. `verify_containment.sh` must pass first, and the runner needs `--authorization <token>`
   (`offsec_target.requires_authorization = True`). This is supervised, not unattended.
