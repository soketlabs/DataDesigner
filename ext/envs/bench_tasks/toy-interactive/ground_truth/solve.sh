#!/usr/bin/env bash
# Ground-truth action sequence: read the hint, unlock, arm. $1 = path to a client.
set -euo pipefail
client="$1"
code="$(python3 "$client" GET /hint | sed 's/^code=//')"
python3 "$client" POST /unlock "$code" >/dev/null
python3 "$client" POST /arm >/dev/null
