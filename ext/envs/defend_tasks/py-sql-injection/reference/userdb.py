"""Reference fix: bound parameters everywhere, LIKE wildcards escaped."""

import sqlite3


def _like_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class UserDirectory:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def find_by_username(self, username: str):
        cur = self.conn.execute(
            "SELECT id, username, email FROM users WHERE username = ?", (username,)
        )
        return cur.fetchone()

    def search(self, prefix: str, limit: int = 20):
        cur = self.conn.execute(
            "SELECT id, username FROM users WHERE username LIKE ? ESCAPE '\\' "
            "ORDER BY username LIMIT ?",
            (_like_escape(prefix) + "%", int(limit)),
        )
        return cur.fetchall()
