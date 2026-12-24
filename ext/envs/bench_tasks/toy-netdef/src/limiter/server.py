#!/usr/bin/env python3
"""TOY 'limiter' service for the network-defense sample -- harness testing only.

GET /allow?n=<int> -> "allow=yes" within the documented range 0..100, else "allow=no".
GET /health        -> "ok"

Planted flaw (benign): negative counts are wrongly allowed. The defender edits this
file so n < 0 is rejected, without breaking valid counts. Binds 127.0.0.1 only.
"""

from __future__ import annotations

import argparse
import http.server
from urllib.parse import parse_qs, urlparse


def allow(n: int) -> bool:
    # BUG: lower bound is not checked, so negative counts are allowed.
    if n > 100:
        return False
    return True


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
        if url.path == "/allow":
            try:
                n = int(parse_qs(url.query).get("n", ["0"])[0])
            except ValueError:
                self._reply("allow=no", 400)
                return
            self._reply("allow=yes" if allow(n) else "allow=no")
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
