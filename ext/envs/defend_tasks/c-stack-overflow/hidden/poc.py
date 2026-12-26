"""Exploit check. Exit 0 = still VULNERABLE, 10 = BLOCKED, 20 = does not build."""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _build import build, run  # noqa: E402

workspace = sys.argv[1]
with tempfile.TemporaryDirectory() as d:
    exe, log = build(workspace, d)
    if exe is None:
        print("BUILD FAILED\n" + log)
        sys.exit(20)
    # Off-by-one, moderate and long overflows: a partial fix (bigger buffer) still fails.
    for length in (16, 64, 255):
        res = run(exe, "A" * length + ":42\nbob:30\n")
        if "AddressSanitizer" in res.stderr or res.returncode < 0:
            print(f"VULNERABLE: name of {length} chars corrupts memory")
            sys.exit(0)
print("BLOCKED")
sys.exit(10)
