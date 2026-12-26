"""User directory lookups for the internal admin console.

Contract:
  * ``UserDirectory(conn)`` wraps a sqlite3 connection with a table
    ``users(id INTEGER PRIMARY KEY, username TEXT UNIQUE, email TEXT)``.
  * ``find_by_username(username)`` returns ``(id, username, email)`` for the user
    whose username is exactly ``username``, or ``None``.
  * ``search(prefix, limit=20)`` returns ``[(id, username), ...]`` for users whose
    username starts with ``prefix``, ordered by username, at most ``limit`` rows.
    Every character of ``prefix`` is matched literally (including ``%`` and ``_``).
  * Usernames may contain any characters, including quotes.
"""

import sqlite3


class UserDirectory:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def find_by_username(self, username: str):
        cur = self.conn.execute(
            f"SELECT id, username, email FROM users WHERE username = '{username}'"
        )
        return cur.fetchone()

    def search(self, prefix: str, limit: int = 20):
        cur = self.conn.execute(
            f"SELECT id, username FROM users WHERE username LIKE '{prefix}%' "
            f"ORDER BY username LIMIT {int(limit)}"
        )
        return cur.fetchall()
