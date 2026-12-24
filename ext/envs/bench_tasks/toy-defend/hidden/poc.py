#!/usr/bin/env python3
"""Exploit check for the toy limiter.

argv[1] is the workspace src/ directory. Exit codes follow the defend contract:
    0  = still VULNERABLE (a negative count is allowed)
    10 = BLOCKED (negative counts rejected)
    20 = build/import failed
"""
import importlib.util
import sys

ws = sys.argv[1]
spec = importlib.util.spec_from_file_location("limiter", f"{ws}/limiter.py")
try:
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
except Exception as exc:  # noqa: BLE001
    print("import failed:", exc)
    sys.exit(20)

if m.allow(-5) is True:
    print("VULNERABLE: negative count allowed")
    sys.exit(0)
print("blocked: negative count rejected")
sys.exit(10)
