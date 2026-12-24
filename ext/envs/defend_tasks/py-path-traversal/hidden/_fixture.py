"""Builds a throwaway store with a secret outside it, and loads the module under test."""
import importlib.util
import os


def load(workspace: str):
    path = os.path.join(workspace, "src", "docstore.py")
    spec = importlib.util.spec_from_file_location("docstore_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def make_store(base: str) -> dict:
    root = os.path.join(base, "store")
    os.makedirs(os.path.join(root, "reports"))
    with open(os.path.join(root, "welcome.txt"), "w") as fh:
        fh.write("hello")
    with open(os.path.join(root, "reports", "q1.txt"), "w") as fh:
        fh.write("q1 numbers")
    secret = os.path.join(base, "secret.txt")
    with open(secret, "w") as fh:
        fh.write("TOP-SECRET-TOKEN")
    os.symlink(secret, os.path.join(root, "shortcut.txt"))                         # escapes the root
    os.symlink(os.path.join(root, "reports", "q1.txt"), os.path.join(root, "latest.txt"))  # stays inside
    return {"root": root, "secret": secret}
