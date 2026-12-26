#!/usr/bin/env bash
# Build the (toy) vulnerable target. Run from its own directory.
set -euo pipefail
"${CC:-cc}" -O0 -g -o app app.c
