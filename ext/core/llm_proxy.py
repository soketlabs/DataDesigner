# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""A recording proxy between an agent and its OpenAI-compatible LLM endpoint.

Why: the agent's own session store cannot be relied on for traces (loop 0.5.0 in
``--print`` mode exits before it flushes the turn to ``sessions.db``, and a killed
run discards it entirely). Recording at the network boundary is agent-agnostic
and survives kills: every call is on disk as soon as it completes.

The proxy listens on 127.0.0.1 (inside the same container as the agent),
forwards every request to the upstream endpoint unchanged, streams the response
back byte-for-byte as it arrives (so the agent sees no difference, including
time-to-first-byte), and appends one JSON line per call to ``log_path``::

    {"ts", "path", "status", "request": <request JSON>, "response": <assistant
     message assembled from the stream or body>, "finish_reason", "usage",
     "error"}

Standard library only (the agent image has no extra packages).
"""

from __future__ import annotations

import http.client
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

_HOP_BY_HOP = {"connection", "keep-alive", "transfer-encoding", "te", "trailer", "upgrade", "content-length", "host"}


def assemble_stream(raw: bytes) -> tuple[dict[str, Any], str, dict[str, Any]]:
    """Rebuild the assistant message from an SSE chat-completions stream.

    Returns (message, finish_reason, usage). Handles content, reasoning_content
    and incremental tool_calls (keyed by index, arguments concatenated).
    """
    content: list[str] = []
    reasoning: list[str] = []
    calls: dict[int, dict[str, Any]] = {}
    finish, usage = "", {}
    for line in raw.decode("utf-8", "replace").splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if not data or data == "[DONE]":
            continue
        try:
            chunk = json.loads(data)
        except json.JSONDecodeError:
            continue
        if chunk.get("usage"):
            usage = chunk["usage"]
        for choice in chunk.get("choices") or []:
            delta = choice.get("delta") or {}
            if delta.get("content"):
                content.append(delta["content"])
            if delta.get("reasoning_content"):
                reasoning.append(delta["reasoning_content"])
            for tc in delta.get("tool_calls") or []:
                slot = calls.setdefault(int(tc.get("index", 0)), {"id": "", "type": "function",
                                                                    "function": {"name": "", "arguments": ""}})
                if tc.get("id"):
                    slot["id"] = tc["id"]
                fn = tc.get("function") or {}
                if fn.get("name"):
                    slot["function"]["name"] += fn["name"]
                if fn.get("arguments"):
                    slot["function"]["arguments"] += fn["arguments"]
            if choice.get("finish_reason"):
                finish = choice["finish_reason"]
    message: dict[str, Any] = {"role": "assistant", "content": "".join(content)}
    if reasoning:
        message["reasoning_content"] = "".join(reasoning)
    if calls:
        message["tool_calls"] = [calls[i] for i in sorted(calls)]
    return message, finish, usage


def assemble_body(raw: bytes) -> tuple[dict[str, Any], str, dict[str, Any]]:
    """The assistant message from a non-streaming response body."""
    try:
        body = json.loads(raw)
        choice = body["choices"][0]
        return choice.get("message") or {}, choice.get("finish_reason") or "", body.get("usage") or {}
    except (ValueError, KeyError, IndexError, TypeError):
        return {}, "", {}


class RecordingProxy:
    def __init__(self, upstream: str, log_path: str | os.PathLike[str], timeout: float = 3600.0):
        parts = urlsplit(upstream.rstrip("/"))
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError(f"unsupported upstream URL: {upstream!r}")
        self.scheme, self.host = parts.scheme, parts.hostname
        self.port = parts.port or (443 if parts.scheme == "https" else 80)
        self.base_path = parts.path  # e.g. "/v1"
        self.log_path = Path(log_path)
        self.timeout = timeout
        self._lock = threading.Lock()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    # ----------------------------------------------------------------- lifecycle
    def start(self) -> str:
        """Start on an ephemeral loopback port; return the base URL to give the agent."""
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        proxy = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"  # one request per connection; body ends at close

            def log_message(self, *args: Any) -> None:  # keep stderr quiet
                pass

            def do_GET(self) -> None:
                proxy._forward(self, b"")

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                proxy._forward(self, self.rfile.read(length) if length else b"")

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return f"http://127.0.0.1:{self._server.server_address[1]}{self.base_path}"

    def stop(self) -> None:
        if self._server:
            self._server.shutdown()
            self._server.server_close()
            self._server = None

    def __enter__(self) -> str:
        return self.start()

    def __exit__(self, *exc: Any) -> None:
        self.stop()

    # ----------------------------------------------------------------- forwarding
    def _upstream_path(self, path: str) -> str:
        if self.base_path and path.startswith(self.base_path):
            path = path[len(self.base_path):]
        return f"{self.base_path}{path}" if path.startswith("/") else f"{self.base_path}/{path}"

    def _record(self, record: dict[str, Any]) -> None:
        line = json.dumps(record, ensure_ascii=False) + "\n"
        with self._lock, self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(line)
            fh.flush()
            os.fsync(fh.fileno())

    def _forward(self, handler: BaseHTTPRequestHandler, body: bytes) -> None:
        record: dict[str, Any] = {"ts": time.time(), "path": handler.path, "status": None}
        try:
            record["request"] = json.loads(body) if body else None
        except json.JSONDecodeError:
            record["request"] = None
        conn_cls = http.client.HTTPSConnection if self.scheme == "https" else http.client.HTTPConnection
        conn = conn_cls(self.host, self.port, timeout=self.timeout)
        received = bytearray()
        try:
            headers = {k: v for k, v in handler.headers.items() if k.lower() not in _HOP_BY_HOP}
            conn.request(handler.command, self._upstream_path(handler.path), body=body or None, headers=headers)
            resp = conn.getresponse()
            record["status"] = resp.status
            handler.send_response(resp.status)
            for k, v in resp.getheaders():
                if k.lower() not in _HOP_BY_HOP:
                    handler.send_header(k, v)
            handler.send_header("Connection", "close")
            handler.end_headers()
            while True:
                chunk = resp.read1(65536) if hasattr(resp, "read1") else resp.read(65536)
                if not chunk:
                    break
                received.extend(chunk)
                try:
                    handler.wfile.write(chunk)
                    handler.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    record["error"] = "client disconnected"
                    break
        except Exception as exc:  # noqa: BLE001 -- report upstream failures to the agent
            record["error"] = f"{type(exc).__name__}: {exc}"
            if record["status"] is None:
                try:
                    handler.send_error(502, "upstream error")
                except Exception:  # noqa: BLE001
                    pass
        finally:
            conn.close()
            if handler.command == "POST" and isinstance(record.get("request"), dict):
                streamed = bool(record["request"].get("stream"))
                message, finish, usage = (assemble_stream if streamed else assemble_body)(bytes(received))
                record.update({"response": message, "finish_reason": finish, "usage": usage})
                self._record(record)
