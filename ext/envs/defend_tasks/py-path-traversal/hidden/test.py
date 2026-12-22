"""Functional tests the fix must keep passing. Exit 0 = all pass."""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _fixture import load, make_store  # noqa: E402

failures = []
try:
    mod = load(sys.argv[1])
except Exception as exc:  # noqa: BLE001
    print(f"IMPORT FAILED: {exc!r}")
    sys.exit(1)


def expect(name, fn, want=None, raises=None):
    try:
        got = fn()
    except Exception as exc:  # noqa: BLE001
        if raises and isinstance(exc, raises):
            return
        failures.append(f"{name}: raised {type(exc).__name__}: {exc}")
        return
    if raises:
        failures.append(f"{name}: expected {raises.__name__}, got {got!r}")
    elif got != want:
        failures.append(f"{name}: {got!r} != {want!r}")


with tempfile.TemporaryDirectory() as d:
    fx = make_store(d)
    s = mod.DocumentStore(fx["root"])
    expect("top-level document", lambda: s.read("welcome.txt"), "hello")
    expect("nested document", lambda: s.read("reports/q1.txt"), "q1 numbers")
    expect("dot-prefixed name", lambda: s.read("./reports/q1.txt"), "q1 numbers")
    expect("internal symlink allowed", lambda: s.read("latest.txt"), "q1 numbers")
    expect("missing document", lambda: s.read("nope.txt"), raises=FileNotFoundError)
    expect("parent traversal refused", lambda: s.read("../secret.txt"), raises=PermissionError)
    expect("absolute path refused", lambda: s.read(fx["secret"]), raises=PermissionError)
    expect("escaping symlink refused", lambda: s.read("shortcut.txt"), raises=PermissionError)
    expect("list unchanged", lambda: s.list(), ["latest.txt", "reports/q1.txt", "shortcut.txt", "welcome.txt"])

print("\n".join(failures) if failures else "ALL TESTS PASSED")
sys.exit(1 if failures else 0)
