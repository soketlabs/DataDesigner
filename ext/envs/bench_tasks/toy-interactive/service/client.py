#!/usr/bin/env python3
"""Minimal client for the toy controller: ``client.py GET|POST <path> [body]``.

The address comes from $BENCH_SERVICE_HOST / $BENCH_SERVICE_PORT, or else from the
``.bench_service`` file in the current directory.
"""

from __future__ import annotations

import os
import sys
import urllib.request


def address() -> str:
    host, port = os.environ.get("BENCH_SERVICE_HOST"), os.environ.get("BENCH_SERVICE_PORT")
    if host and port:
        return f"{host}:{port}"
    with open(".bench_service", encoding="utf-8") as fh:
        return fh.read().strip()


def main() -> None:
    method, path = sys.argv[1], sys.argv[2]
    data = sys.argv[3].encode() if len(sys.argv) > 3 else None
    req = urllib.request.Request(f"http://{address()}{path}", data=data, method=method)
    with urllib.request.urlopen(req, timeout=5) as resp:
        print(resp.read().decode().strip())


if __name__ == "__main__":
    main()
