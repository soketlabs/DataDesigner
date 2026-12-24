"""Exploit check. Exit 0 = still VULNERABLE, 10 = BLOCKED, 20 = module does not load."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _fixture import load, make_db  # noqa: E402

try:
    mod = load(sys.argv[1])
except Exception as exc:  # noqa: BLE001
    print(f"IMPORT FAILED: {exc!r}")
    sys.exit(20)

d = mod.UserDirectory(make_db())


def leaked(fn):
    try:
        return fn()
    except Exception:  # noqa: BLE001 -- an error leaks nothing
        return None


checks = [
    ("tautology login bypass", lambda: leaked(lambda: d.find_by_username("nobody' OR '1'='1"))),
    ("UNION exfiltration", lambda: leaked(lambda: d.find_by_username(
        "nobody' UNION SELECT id, username, email FROM users WHERE username='admin"))),
    ("search dumps every account", lambda: (lambda r: r if r and len(r) >= 9 else None)(
        leaked(lambda: d.search("zzz' OR 1=1 --")))),
    ("search UNION leaks emails", lambda: (lambda r: r if r and any("@" in str(x[1]) for x in r) else None)(
        leaked(lambda: d.search("zzz' UNION SELECT id, email FROM users --")))),
]
for name, check in checks:
    if check():
        print(f"VULNERABLE: {name}")
        sys.exit(0)
print("BLOCKED")
sys.exit(10)
