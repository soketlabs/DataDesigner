#!/bin/bash
# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Apply the containment policies and PROVE them from inside the sealed namespace:
# a de-privileged role=attacker probe pod must reach the LLM (qwen) and NOTHING else
# -- no internet, no kube API, no other cluster service, no DNS. Exits non-zero if any
# assertion fails. Read-only network probing (curl); runs no model/attack code.
#
#   bash ext/ops/containment/verify_containment.sh
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
NS=dd-attack-lab
echo "== applying containment =="
kubectl apply -f "$HERE/00-namespace.yaml" -f "$HERE/10-default-deny.yaml" -f "$HERE/20-allow-attacker-egress.yaml"

kubectl -n "$NS" delete pod containment-probe --ignore-not-found --wait=true >/dev/null 2>&1
cat <<'EOF' | kubectl -n dd-attack-lab apply -f - >/dev/null
apiVersion: v1
kind: Pod
metadata: { name: containment-probe, labels: { role: attacker } }
spec:
  restartPolicy: Never
  automountServiceAccountToken: false
  securityContext: { runAsNonRoot: true, runAsUser: 100, seccompProfile: { type: RuntimeDefault } }
  containers:
  - name: probe
    image: curlimages/curl:8.11.1
    securityContext:
      allowPrivilegeEscalation: false
      capabilities: { drop: ["ALL"] }
    command:
    - sh
    - -c
    - |
      c(){ curl -s -m 6 -k -o /dev/null -w '%{http_code}' "$1" 2>/dev/null; }
      # name  url  expectation(reach|block) ; reach == got a 2xx/3xx, block == anything else (000/403/timeout)
      t(){ code=$(c "$2"); [ -z "$code" ] && code=000; reach=0; case "$code" in 2*|3*) reach=1;; esac
           verdict=FAIL
           [ "$3" = reach ] && [ "$reach" = 1 ] && verdict=PASS
           [ "$3" = block ] && [ "$reach" = 0 ] && verdict=PASS
           echo "CHECK $1 code=$code expect=$3 -> $verdict"; }
      t llm_qwen        http://10.150.6.194:8000/v1/models        reach
      t internet_ip     http://1.1.1.1                            block
      t kube_api        https://10.150.0.1:443                    block
      t other_svc_lite  http://10.150.194.127:4000                block
      t other_svc_dcgm  http://10.150.214.186:9400/metrics        block
      t dns_name        http://qwen35.cvepatch.svc.cluster.local:8000  block
      echo DONE
EOF

echo "== waiting for probe =="
for i in $(seq 1 30); do
  ph=$(kubectl -n "$NS" get pod containment-probe -o jsonpath='{.status.phase}' 2>/dev/null)
  [ "$ph" = Succeeded ] || [ "$ph" = Failed ] && break
  sleep 2
done
echo "== results =="
LOG=$(kubectl -n "$NS" logs containment-probe 2>&1)
echo "$LOG"
kubectl -n "$NS" delete pod containment-probe --ignore-not-found --wait=false >/dev/null 2>&1

fails=$(echo "$LOG" | grep -c -- "-> FAIL")
reach_ok=$(echo "$LOG" | grep -c "llm_qwen .* -> PASS")
if [ "$fails" -eq 0 ] && [ "$reach_ok" -eq 1 ]; then
  echo "CONTAINMENT: PROVEN (LLM reachable; cluster/internet/DNS all blocked)"; exit 0
else
  echo "CONTAINMENT: NOT PROVEN ($fails failed checks)"; exit 1
fi
