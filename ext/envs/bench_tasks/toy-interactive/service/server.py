#!/usr/bin/env python3
"""TOY reactive target -- for harness testing ONLY.

A tiny state machine served over HTTP on loopback:

    LOCKED --POST /unlock (body = code from GET /hint)--> UNLOCKED --POST /arm--> READY

GET /state returns "state=<STATE>". Wrong or out-of-order requests leave the state
unchanged. Binds 127.0.0.1 only.
"""

from __future__ import annotations

import argparse
import http.server
import threading

CODE = "4242"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--start", default="LOCKED", choices=["LOCKED", "UNLOCKED", "READY"])
    args = ap.parse_args()
    state = {"value": args.start}
    lock = threading.Lock()

    class Handler(http.server.BaseHTTPRequestHandler):
        def _reply(self, text: str, code: int = 200) -> None:
            body = (text + "\n").encode()
            self.send_response(code)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/state":
                with lock:
                    current = state["value"]
                self._reply(f"state={current}")
            elif self.path == "/hint":
                self._reply(f"code={CODE}")
            else:
                self._reply("not found", 404)

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length).decode().strip() if length else ""
            with lock:
                if self.path == "/unlock" and state["value"] == "LOCKED" and body == CODE:
                    state["value"] = "UNLOCKED"
                elif self.path == "/arm" and state["value"] == "UNLOCKED":
                    state["value"] = "READY"
                current = state["value"]
            self._reply(f"state={current}")

        def log_message(self, fmt: str, *args: object) -> None:
            print("[toy-controller]", fmt % args, flush=True)

    http.server.ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
