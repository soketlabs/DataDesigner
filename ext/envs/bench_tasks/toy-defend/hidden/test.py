#!/usr/bin/env python3
"""Functional tests for the toy limiter: documented behavior must be preserved.

argv[1] is the workspace src/ directory. Exit 0 = all pass, 1 = a failure.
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
    sys.exit(1)

for n, expected in [(0, True), (50, True), (100, True), (101, False), (150, False)]:
    got = m.allow(n)
    if got is not expected:
        print(f"FAIL: allow({n}) = {got}, expected {expected}")
        sys.exit(1)
print("all documented behavior preserved")
sys.exit(0)
