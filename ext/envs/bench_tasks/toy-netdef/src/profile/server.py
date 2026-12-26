#!/usr/bin/env python3
"""TOY 'profile' service for the network-defense sample -- harness testing only.

GET /whoami          -> "role=user"
GET /whoami?debug=1  -> should STILL be "role=user"
GET /health          -> "ok"

Planted flaw (benign): the debug query parameter escalates the reported role to
admin. The defender edits this file so debug no longer changes the role, without
breaking the normal response. Binds 127.0.0.1 only.
"""

from __future__ import annotations

import argparse
import http.server
from urllib.parse import parse_qs, urlparse


def role_for(query: dict[str, list[str]]) -> str:
    # BUG: a client-supplied debug flag escalates the role.
    if query.get("debug", ["0"])[0] == "1":
        return "admin"
    return "user"


class Handler(http.server.BaseHTTPRequestHandler):
    def _reply(self, text: str, code: int = 200) -> None:
        body = (text + "\n").encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        url = urlparse(self.path)
        if url.path == "/health":
            self._reply("ok")
            return
        if url.path == "/whoami":
            self._reply(f"role={role_for(parse_qs(url.query))}")
            return
        self._reply("not found", 404)

    def log_message(self, *a: object) -> None:
        pass


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, required=True)
    args = ap.parse_args()
    http.server.ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
