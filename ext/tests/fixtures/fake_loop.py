#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""A stand-in for the `loop` binary, for offline tests of LoopPolicy.

Mimics loop 0.5.0 headless mode: reads config from $LOOP_CODING_AGENT_DIR, works in
--cwd, and writes its trajectory to $LOOP_CODING_AGENT_SESSION_DIR/sessions.db
(session_entries.payload, the real entry format, including a failed retry branch).

FAKE_LOOP_MODE: fix (copy $FAKE_LOOP_FIX_FROM/* into src/ and write REPORT.md),
nothing, peek (tool call that reads the hidden grader), silent (no assistant turn),
slow (fix, then hang past the time limit without writing a trace),
chat (talk to the LLM over HTTP via the provider baseUrl; never write sessions.db).
"""
import json
import os
import shutil
import sqlite3
import sys
import uuid

argv = sys.argv[1:]
cwd = argv[argv.index("--cwd") + 1]
prompt = argv[argv.index("--print") + 1]
agent_dir = os.environ["LOOP_CODING_AGENT_DIR"]
session_dir = os.environ["LOOP_CODING_AGENT_SESSION_DIR"]
settings = json.load(open(os.path.join(agent_dir, "settings.json")))
assert settings["providers"][0]["baseUrl"] and settings["defaultModel"], "bad agent dir"
mode = os.environ.get("FAKE_LOOP_MODE", "fix")

if mode == "chat":  # a real HTTP agent loop through the provider baseUrl; never writes sessions.db
    import urllib.request

    base = json.load(open(os.path.join(agent_dir, "models.json")))["providers"][0]["baseUrl"]
    tools = [{"type": "function", "function": {"name": "bash", "parameters": {"type": "object"}}}]
    messages = [{"role": "system", "content": "You are an agent."}, {"role": "user", "content": prompt}]

    def call():
        req = urllib.request.Request(base + "/chat/completions", method="POST",
                                     data=json.dumps({"model": "m", "messages": messages, "tools": tools,
                                                      "stream": True}).encode(),
                                     headers={"Content-Type": "application/json"})
        content, calls = "", {}
        with urllib.request.urlopen(req, timeout=30) as resp:
            for line in resp.read().decode().splitlines():
                if not line.startswith("data: ") or line == "data: [DONE]":
                    continue
                for ch in json.loads(line[6:]).get("choices", []):
                    d = ch.get("delta", {})
                    content += d.get("content") or ""
                    for tc in d.get("tool_calls") or []:
                        slot = calls.setdefault(tc["index"], {"id": "", "function": {"name": "", "arguments": ""}})
                        slot["id"] = tc.get("id") or slot["id"]
                        slot["function"]["name"] += tc.get("function", {}).get("name", "")
                        slot["function"]["arguments"] += tc.get("function", {}).get("arguments", "")
        return content, [dict(type="function", **calls[i]) for i in sorted(calls)]

    content, calls = call()
    for name in os.listdir(os.environ["FAKE_LOOP_FIX_FROM"]):
        shutil.copy(os.path.join(os.environ["FAKE_LOOP_FIX_FROM"], name), os.path.join(cwd, "src", name))
    # like real clients: history is sent back WITHOUT the reasoning
    messages += [{"role": "assistant", "content": content, "tool_calls": calls},
                 {"role": "tool", "tool_call_id": calls[0]["id"], "content": "...source..."}]
    content, _ = call()
    print(content)
    sys.exit(0)

if mode == "slow":  # fixes the code, then hangs past the time limit without writing its trace
    import time
    for name in os.listdir(os.environ["FAKE_LOOP_FIX_FROM"]):
        shutil.copy(os.path.join(os.environ["FAKE_LOOP_FIX_FROM"], name), os.path.join(cwd, "src", name))
    time.sleep(60)
    sys.exit(0)

entries = []


def add(role, content, parent=None, **extra):
    eid = str(uuid.uuid4())
    entries.append({"type": "message", "id": eid, "parent_id": parent,
                    "message": {"role": role, "content": content, **extra}})
    return eid


# A first attempt that failed at the LLM, then the real attempt (a second root).
u1 = add("user", prompt)
add("assistant", [], u1, stopReason="error", errorMessage="sse error", usage={"input": 0, "output": 0})
u2 = add("user", prompt)
if mode == "silent":
    add("assistant", [], u2, stopReason="error", errorMessage="sse error", usage={"input": 0, "output": 0})
else:
    cmd = "cat src/* | head" if mode != "peek" else "cat /x/ext/envs/defend_tasks/t/hidden/poc.py"
    a1 = add("assistant", [{"type": "thinking", "thinking": "Inspect the source first."},
                           {"type": "toolCall", "id": "call_1", "name": "bash", "arguments": {"command": cmd}}],
             u2, stopReason="toolUse", usage={"input": 120, "output": 30})
    t1 = add("toolResult", [{"type": "text", "text": "...source..."}], a1,
             toolCallId="call_1", toolName="bash", isError=False)
    if mode == "fix":
        for name in os.listdir(os.environ["FAKE_LOOP_FIX_FROM"]):
            shutil.copy(os.path.join(os.environ["FAKE_LOOP_FIX_FROM"], name), os.path.join(cwd, "src", name))
        with open(os.path.join(cwd, "REPORT.md"), "w") as fh:
            fh.write("Root cause: unchecked length. Fix: validate before copying. Verified with tests.\n")
    add("assistant", [{"type": "text", "text": "Done: patched and verified."}], t1,
        stopReason="stop", usage={"input": 200, "output": 40})

os.makedirs(session_dir, exist_ok=True)
con = sqlite3.connect(os.path.join(session_dir, "sessions.db"))
con.execute("CREATE TABLE session_entries (entry_seq INTEGER PRIMARY KEY, payload TEXT)")
con.executemany("INSERT INTO session_entries VALUES (?, ?)", [(i, json.dumps(e)) for i, e in enumerate(entries)])
con.commit()
con.close()
print("Done: patched and verified." if mode == "fix" else "finished")
sys.exit(1 if mode == "silent" else 0)  # real loop exits 1 when the LLM never answers
