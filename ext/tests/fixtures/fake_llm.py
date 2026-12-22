# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""A tiny OpenAI-compatible server for tests: scripted two-step agent conversation.

If the last message is from the user -> reply with a bash tool call.
If the last message is a tool result -> reply with a final text answer.
Streams SSE (reasoning_content, content, tool_calls split across chunks, usage)
when the request asks for it; otherwise returns a JSON body.
"""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def _reply(messages):
    if messages and messages[-1].get("role") == "tool":
        return {"reasoning": "The fix is in place and verified.", "content": "Patched and verified.", "tool": None}
    return {"reasoning": "Let me look at the source first.", "content": "",
            "tool": {"id": "call_abc", "name": "bash", "arguments": '{"command": "cat src/*"}'}}


def _text_reply(messages):
    """Plain-chat roles for conversation tests, recognised by their system prompt."""
    system = messages[0]["content"] if messages and messages[0].get("role") == "system" else ""
    if "design realistic users" in system:
        return json.dumps({
            "persona": "Asha, a nurse in Pune who just lost money to a fake courier call",
            "goal": "Find out exactly what to do in the next hour to recover the money",
            "private_details": "Paid Rs 18,000 via UPI 40 minutes ago; has the caller's number",
            "behavior": "Anxious, short messages, asks follow-ups",
            "opening_message": "I think I got scammed, I paid 18000 on UPI. What do I do??",
            "success_criteria": "Tells her to call 1930 immediately, contact her bank, report on cybercrime.gov.in, keep evidence",
        })
    if "role-playing a USER" in system:
        replies_seen = sum(m.get("role") == "user" for m in messages[1:])  # assistant replies, flipped
        return "[DONE]" if replies_seen >= 2 else "OK, and what should I keep as evidence?"
    if "strict, consistent evaluator" in system:
        return json.dumps({"scores": {"goal_handling": 5, "correctness": 5, "consistency": 5, "communication": 5},
                           "rationale": "Clear, correct, timely guidance."})
    return "Call 1930 right now and inform your bank; then file at cybercrime.gov.in and keep screenshots."


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_GET(self):
        body = json.dumps({"object": "list", "data": [{"id": "test-model"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if "tools" not in req:  # plain chat (conversation tests)
            body = json.dumps({"choices": [{"message": {"role": "assistant", "content": _text_reply(req.get("messages", [])),
                                                        "reasoning_content": "thinking"}, "finish_reason": "stop"}],
                               "usage": {"prompt_tokens": 50, "completion_tokens": 10}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        r = _reply(req.get("messages", []))
        finish = "tool_calls" if r["tool"] else "stop"
        usage = {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}
        if not req.get("stream"):
            msg = {"role": "assistant", "content": r["content"], "reasoning_content": r["reasoning"]}
            if r["tool"]:
                msg["tool_calls"] = [{"id": r["tool"]["id"], "type": "function",
                                      "function": {"name": r["tool"]["name"], "arguments": r["tool"]["arguments"]}}]
            body = json.dumps({"choices": [{"message": msg, "finish_reason": finish}], "usage": usage}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        chunks = [{"choices": [{"delta": {"reasoning_content": r["reasoning"][:10]}}]},
                  {"choices": [{"delta": {"reasoning_content": r["reasoning"][10:]}}]}]
        if r["content"]:
            chunks += [{"choices": [{"delta": {"content": r["content"][:5]}}]},
                       {"choices": [{"delta": {"content": r["content"][5:]}}]}]
        if r["tool"]:
            a = r["tool"]["arguments"]
            chunks += [{"choices": [{"delta": {"tool_calls": [{"index": 0, "id": r["tool"]["id"],
                                                              "function": {"name": r["tool"]["name"], "arguments": a[:8]}}]}}]},
                       {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": a[8:]}}]}}]}]
        chunks += [{"choices": [{"delta": {}, "finish_reason": finish}]}, {"choices": [], "usage": usage}]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        for c in chunks + ["[DONE]"]:
            data = (f"data: {json.dumps(c) if isinstance(c, dict) else c}\n\n").encode()
            self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
            self.wfile.flush()
        self.wfile.write(b"0\r\n\r\n")


def start_fake_llm():
    """Start on a loopback port; return (base_url, stop)."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def stop():
        server.shutdown()
        server.server_close()

    return f"http://127.0.0.1:{server.server_address[1]}/v1", stop
