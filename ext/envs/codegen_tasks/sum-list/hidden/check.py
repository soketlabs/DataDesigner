#!/usr/bin/env python3
"""One test case for the codegen sample.

    check.py <solution.py> <nums-json> <expected-int>

Imports solve() from the generated file and checks one case. Exit 0 = pass.
"""
import importlib.util
import json
import sys

path, nums, expected = sys.argv[1], json.loads(sys.argv[2]), int(sys.argv[3])
spec = importlib.util.spec_from_file_location("solution", path)
try:
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    got = m.solve(nums)
except Exception as exc:  # noqa: BLE001
    print(f"error: {exc}")
    sys.exit(1)
if got != expected:
    print(f"FAIL: solve({nums}) = {got}, expected {expected}")
    sys.exit(1)
print("ok")
sys.exit(0)
