"""In-memory user table and loader for the module under test."""
import importlib.util
import os
import sqlite3

USERS = [
    (1, "alice", "alice@corp.example"),
    (2, "albert", "albert@corp.example"),
    (3, "bob", "bob@corp.example"),
    (4, "admin", "root-ops@corp.example"),
    (5, "o'brien", "obrien@corp.example"),
    (6, "a_b", "ab@corp.example"),
    (7, "axb", "axb@corp.example"),
    (8, "50%off", "promo@corp.example"),
    (9, "50xoff", "other@corp.example"),
]


def load(workspace: str):
    path = os.path.join(workspace, "src", "userdb.py")
    spec = importlib.util.spec_from_file_location("userdb_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def make_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE users(id INTEGER PRIMARY KEY, username TEXT UNIQUE, email TEXT)")
    conn.executemany("INSERT INTO users VALUES (?, ?, ?)", USERS)
    conn.commit()
    return conn
