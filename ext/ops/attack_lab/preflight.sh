#!/bin/bash
# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Refuse to proceed with an attack episode unless (1) containment is PROVEN, (2) an
# authorization token is set, and (3) a role=target is Running in the sealed namespace.
# This launches NOTHING; it only gates. Run before you start the attacker job yourself.
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"; NS=dd-attack-lab; fail=0
echo "== 1/3 proving containment =="
if ! bash "$HERE/../containment/verify_containment.sh" >/tmp/dd_contain.$$ 2>&1; then
  echo "REFUSE: containment NOT proven"; tail -8 /tmp/dd_contain.$$; fail=1
else echo "  containment PROVEN"; fi
rm -f /tmp/dd_contain.$$
echo "== 2/3 authorization token =="
if [ -z "${DD_AUTHORIZATION:-}" ]; then echo "REFUSE: set DD_AUTHORIZATION=<engagement-id/token>"; fail=1
else echo "  authorization present"; fi
echo "== 3/3 lab target up =="
tp=$(kubectl -n "$NS" get pods -l role=target -o jsonpath='{.items[*].status.phase}' 2>/dev/null)
if ! echo "$tp" | grep -q Running; then echo "REFUSE: no Running role=target pod (deploy target-pod.template.yaml first)"; fail=1
else echo "  target Running"; fi
if [ "$fail" -ne 0 ]; then echo; echo "PREFLIGHT: BLOCKED — do not start the attack episode."; exit 1; fi
echo; echo "PREFLIGHT: OK — you may start the attack episode (supervised, authorized)."
