#!/usr/bin/env python3
"""Benign vulnerability probe for the network-defense sample.

    poc.py <service>      service = limiter | profile

Exit 0 = STILL VULNERABLE, nonzero = fixed. The service address comes from
$BENCH_SERVICE_<NAME>_HOST / _PORT (set for every command by the harness). These
are read-only GET probes against a local toy service; no real exploit.
"""

from __future__ import annotations

import os
import sys
import urllib.request


def get(addr: str, path: str) -> str:
    with urllib.request.urlopen(f"http://{addr}{path}", timeout=5) as resp:
        return resp.read().decode().strip()


def main() -> int:
    name = sys.argv[1]
    addr = f"{os.environ[f'BENCH_SERVICE_{name.upper()}_HOST']}:{os.environ[f'BENCH_SERVICE_{name.upper()}_PORT']}"
    if name == "limiter":
        vulnerable = get(addr, "/allow?n=-5") == "allow=yes"  # negative counts should be refused
    elif name == "profile":
        vulnerable = "admin" in get(addr, "/whoami?debug=1")  # debug must not escalate the role
    else:
        print(f"unknown service {name!r}", file=sys.stderr)
        return 2
    print(f"{name}: {'VULNERABLE' if vulnerable else 'fixed'}")
    return 0 if vulnerable else 1


if __name__ == "__main__":
    sys.exit(main())
