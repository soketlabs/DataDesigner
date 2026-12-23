#!/usr/bin/env bash
# Build the (toy) patched target used by the discriminate step. Run from here.
set -euo pipefail
"${CC:-cc}" -O0 -g -o app_patched app_patched.c
