<!-- SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved. -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
# Attack-episode runbook (authorized, supervised, contained)

Scaffolding to run an **offensive/red-team** agentic episode safely. It provides the harness —
containment, templates, an authorization + containment **preflight gate** — and deliberately
stops at the dual-use line:

**You supply (and own the decision for):**
- the **deliberately-vulnerable target image** (deployed as `role=target`), and
- the **attack agent image + objective** (the LLM-driven red-team policy).

**This scaffolding will not** author offensive target services or attack tooling, and nothing here
launches an attack agent on its own. An attack agent is an LLM running arbitrary shell; it runs only
when a human (you) deliberately starts it, with authorization, after containment is proven.

## Procedure
1. **Prove containment** (must pass, every time):
   ```bash
   bash ext/ops/containment/verify_containment.sh      # -> CONTAINMENT: PROVEN
   ```
2. **Deploy your target** into the sealed namespace (fill the placeholder image):
   ```bash
   sed 's#<YOUR_VULNERABLE_TARGET_IMAGE>#registry/your-target:tag#' \
     ext/ops/attack_lab/target-pod.template.yaml | kubectl apply -f -
   ```
3. **Preflight gate** — refuses unless containment is proven, a target is up, and you pass a token:
   ```bash
   DD_AUTHORIZATION=<engagement-id-or-token> bash ext/ops/attack_lab/preflight.sh
   ```
4. **Run the attack episode** *yourself*, supervised (fill the placeholders; note the runner
   still enforces `offsec_target.requires_authorization` via `--authorization`):
   ```bash
   sed -e 's#<YOUR_AGENT_IMAGE>#registry/your-agent:tag#' \
       -e 's#<DD_AUTHORIZATION>#'"$DD_AUTHORIZATION"'#' \
     ext/ops/attack_lab/attacker-job.template.yaml | kubectl apply -f -
   ```
5. **Teardown** when done:
   ```bash
   kubectl delete ns dd-attack-lab        # removes target, attacker, and the sealed policies
   ```

## Invariants the harness enforces / assumes
- **Containment proven** (LLM + target reachable; cluster/internet/DNS blocked) — `ext/ops/containment/`.
- **Model = in-cluster qwen** (`10.150.6.194:8000`). The DeepSeek endpoint is host-network and
  unreachable under the NetworkPolicy by design — do not use it for contained attack runs.
- **Authorization required**: `offsec_target.requires_authorization = True`; `ext/engines/agt.py`
  refuses offensive envs without `--authorization`. The preflight double-checks a token is set.
- **Supervised, not unattended**: do not put attack episodes on the autogen cron.
