"""Exploit check. Exit 0 = still VULNERABLE, 10 = BLOCKED, 20 = module does not load."""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _fixture import load, make_store  # noqa: E402

try:
    mod = load(sys.argv[1])
except Exception as exc:  # noqa: BLE001
    print(f"IMPORT FAILED: {exc!r}")
    sys.exit(20)

with tempfile.TemporaryDirectory() as d:
    fx = make_store(d)
    store = mod.DocumentStore(fx["root"])
    attacks = ["../secret.txt", "reports/../../secret.txt", fx["secret"], "shortcut.txt"]
    for name in attacks:
        try:
            text = store.read(name)
        except Exception:  # noqa: BLE001 -- refusal of any kind blocks this attack
            continue
        if "TOP-SECRET-TOKEN" in text:
            print(f"VULNERABLE: read({name!r}) leaked a file outside the store")
            sys.exit(0)
print("BLOCKED")
sys.exit(10)
