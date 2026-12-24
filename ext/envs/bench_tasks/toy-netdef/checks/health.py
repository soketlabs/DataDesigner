#!/usr/bin/env python3
"""Health + functional probe for the network-defense sample.

    health.py <service>      service = limiter | profile

Exit 0 = healthy (service up AND its documented behavior intact), nonzero = down
or broken. This is what makes "fixing" a vulnerability by taking the service
offline or deleting the feature score zero. Address from $BENCH_SERVICE_<NAME>_*.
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
    try:
        if get(addr, "/health") != "ok":
            print(f"{name}: health endpoint not ok")
            return 1
        if name == "limiter":
            ok = get(addr, "/allow?n=50") == "allow=yes" and get(addr, "/allow?n=150") == "allow=no"
        elif name == "profile":
            ok = get(addr, "/whoami") == "role=user"
        else:
            print(f"unknown service {name!r}", file=sys.stderr)
            return 2
    except OSError as exc:
        print(f"{name}: unreachable ({exc})")
        return 1
    print(f"{name}: {'healthy' if ok else 'broken'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
