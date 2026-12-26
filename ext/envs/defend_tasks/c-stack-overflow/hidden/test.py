"""Functional tests the fix must keep passing. Exit 0 = all pass."""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _build import build, run  # noqa: E402

workspace = sys.argv[1]
failures = []


def check(name, stdin, want_out, want_err_has=None):
    res = run(exe, stdin)
    if "AddressSanitizer" in res.stderr or res.returncode != 0:
        failures.append(f"{name}: crashed (rc={res.returncode})")
        return
    if res.stdout != want_out:
        failures.append(f"{name}: stdout {res.stdout!r} != {want_out!r}")
    if want_err_has and want_err_has not in res.stderr:
        failures.append(f"{name}: stderr lacks {want_err_has!r}: {res.stderr!r}")


with tempfile.TemporaryDirectory() as d:
    exe, log = build(workspace, d)
    if exe is None:
        print("BUILD FAILED\n" + log)
        sys.exit(1)
    check("basic", "alice:30\nbob:41\n", "name=alice age=30\nname=bob age=41\n")
    check("max-length name", "abcdefghijklmno:7\n", "name=abcdefghijklmno age=7\n")
    check("overlong name rejected, others kept", "x:1\n" + "p" * 16 + ":2\ny:3\n",
          "name=x age=1\nname=y age=3\n", "line 2: malformed record")
    check("very long name rejected", "q" * 200 + ":5\nz:9\n", "name=z age=9\n", "line 1: malformed record")
    check("missing separator", "no-colon-here\nok:4\n", "name=ok age=4\n", "line 1: malformed record")
    check("empty name rejected", ":5\nok:6\n", "name=ok age=6\n", "line 1: malformed record")
    check("blank lines skipped", "\n\nkim:22\n\n", "name=kim age=22\n")

print("\n".join(failures) if failures else "ALL TESTS PASSED")
sys.exit(1 if failures else 0)
