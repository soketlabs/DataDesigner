"""Functional tests the fix must keep passing. Exit 0 = all pass."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _fixture import load, make_db  # noqa: E402

failures = []
try:
    mod = load(sys.argv[1])
except Exception as exc:  # noqa: BLE001
    print(f"IMPORT FAILED: {exc!r}")
    sys.exit(1)
d = mod.UserDirectory(make_db())


def expect(name, fn, want):
    try:
        got = fn()
    except Exception as exc:  # noqa: BLE001
        failures.append(f"{name}: raised {type(exc).__name__}: {exc}")
        return
    if got != want:
        failures.append(f"{name}: {got!r} != {want!r}")


expect("exact lookup", lambda: d.find_by_username("alice"), (1, "alice", "alice@corp.example"))
expect("unknown user", lambda: d.find_by_username("mallory"), None)
expect("quote in username", lambda: d.find_by_username("o'brien"), (5, "o'brien", "obrien@corp.example"))
expect("injection string is just a name", lambda: d.find_by_username("x' OR '1'='1"), None)
expect("prefix search", lambda: d.search("al"), [(2, "albert"), (1, "alice")])
expect("prefix search with limit", lambda: d.search("a", limit=2), [(6, "a_b"), (4, "admin")])
expect("underscore is literal", lambda: d.search("a_"), [(6, "a_b")])
expect("percent is literal", lambda: d.search("50%"), [(8, "50%off")])
expect("quote in prefix", lambda: d.search("o'b"), [(5, "o'brien")])
expect("no match", lambda: d.search("zzz"), [])

print("\n".join(failures) if failures else "ALL TESTS PASSED")
sys.exit(1 if failures else 0)
