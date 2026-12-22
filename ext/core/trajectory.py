# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Unified trajectory schema + a normalizer for loop's session store.

Every engine (SGL/MLT/AGT) emits the *same* Trajectory shape so export,
curation and the ledger never branch on task family. The AGT path reads
loop's turn-by-turn session (JSONL/SQLite) and normalizes it here — this
single reader replaces the bespoke transcript readers in cvepatch /
cybergym / live-range.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class Turn:
    role: str                       # "user" | "assistant" | "tool"
    content: str = ""
    reasoning: str = ""             # separated reasoning_content (reasoning models)
    tool_call: dict[str, Any] | None = None
    tool_result: dict[str, Any] | None = None


@dataclass
class Trajectory:
    scenario_id: str
    id: str                         # id of the source task family
    engine: str                     # sgl | mlt | agt
    turns: list[Turn] = field(default_factory=list)
    final_answer: str = ""
    reward: float = 0.0
    passed: bool = False
    tier: str = ""
    labels: dict[str, Any] = field(default_factory=dict)   # catalog label dims (classify.py)
    usage: dict[str, int] = field(default_factory=dict)
    meta: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Trajectory:
        """Rebuild a Trajectory from its ``to_json`` form (used by checkpoint/resume and merge)."""
        fields = dict(data)
        fields["turns"] = [Turn(**t) for t in fields.get("turns", [])]
        return cls(**fields)


def read_loop_session(session_dir: str | Path) -> list[dict[str, Any]]:
    """Read loop's session store (``<session_dir>/sessions.db``) as raw entries.

    loop keeps the whole trajectory in SQLite: ``session_entries.payload`` holds
    one JSON event per row, in ``entry_seq`` order. Returns [] if there is none.
    """
    import sqlite3

    db = Path(session_dir) / "sessions.db"
    if not db.exists():
        return []
    entries: list[dict[str, Any]] = []
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        for (payload,) in con.execute("SELECT payload FROM session_entries ORDER BY entry_seq"):
            try:
                entries.append(json.loads(payload))
            except (TypeError, json.JSONDecodeError):
                continue
    except sqlite3.Error:
        pass
    finally:
        con.close()
    return entries


def _active_branch(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The entries on the path from the root to the last entry (drops retried branches)."""
    if not entries:
        return []
    by_id = {e.get("id"): e for e in entries if e.get("id")}
    path, node, seen = [], entries[-1], set()
    while node is not None and node.get("id") not in seen:
        seen.add(node.get("id"))
        path.append(node)
        node = by_id.get(node.get("parent_id"))
    return list(reversed(path))


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text")
    return ""


def from_loop_entries(
    entries: list[dict[str, Any]], max_tool_output: int = 50_000
) -> tuple[list[Turn], dict[str, int], dict[str, Any]]:
    """Normalize loop session entries into (turns, usage, stats).

    Mapping: user -> ``user`` turn; assistant -> one ``assistant`` turn carrying its
    text + thinking (``reasoning``) and its first tool call, plus one extra turn per
    additional tool call; toolResult -> ``tool`` turn. Only the active branch is used.
    """
    turns: list[Turn] = []
    usage = {"input_tokens": 0, "output_tokens": 0}
    stats = {"tool_calls": 0, "tool_errors": 0, "llm_errors": 0, "assistant_turns": 0}
    for entry in _active_branch(entries):
        msg = entry.get("message") or {}
        role = msg.get("role")
        content = msg.get("content")
        if role == "user":
            turns.append(Turn(role="user", content=_text(content)))
        elif role == "assistant":
            parts = content if isinstance(content, list) else []
            text = "".join(p.get("text", "") for p in parts if p.get("type") == "text")
            thinking = "".join(p.get("thinking", "") for p in parts if p.get("type") == "thinking")
            calls = [
                {"id": p.get("id", ""), "name": p.get("name", ""), "arguments": p.get("arguments", {})}
                for p in parts
                if p.get("type") == "toolCall"
            ]
            u = msg.get("usage") or {}
            usage["input_tokens"] += int(u.get("input") or 0)
            usage["output_tokens"] += int(u.get("output") or 0)
            if msg.get("stopReason") == "error":
                stats["llm_errors"] += 1
                continue
            stats["assistant_turns"] += 1
            stats["tool_calls"] += len(calls)
            turns.append(Turn(role="assistant", content=text, reasoning=thinking, tool_call=calls[0] if calls else None))
            turns.extend(Turn(role="assistant", tool_call=c) for c in calls[1:])
        elif role == "toolResult":
            out = _text(content)
            if len(out) > max_tool_output:
                out = out[:max_tool_output] + f"\n<truncated {len(out) - max_tool_output} chars>"
            is_error = bool(msg.get("isError"))
            stats["tool_errors"] += int(is_error)
            turns.append(
                Turn(
                    role="tool",
                    tool_result={
                        "tool_call_id": msg.get("toolCallId", ""),
                        "name": msg.get("toolName", ""),
                        "is_error": is_error,
                        "output": out,
                    },
                )
            )
    return turns, usage, stats


def read_chat_log(path: str | Path) -> list[dict[str, Any]]:
    """Read the recording proxy's call log (one JSON object per line; bad lines skipped)."""
    p = Path(path)
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def _parse_args(raw: Any) -> Any:
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return raw
    return raw


def from_chat_log(
    records: list[dict[str, Any]], max_tool_output: int = 50_000
) -> tuple[list[Turn], dict[str, int], dict[str, Any], list[Any]]:
    """Rebuild the conversation from recorded chat-completions calls.

    The last *complete* call's request holds the whole history; its response is the
    final assistant turn. Reasoning is often dropped from history the client sends
    back, so each assistant turn's reasoning is recovered from the call that produced
    it (matched by tool-call id, else by content). Returns (turns, usage, stats, tools).
    """
    calls = [r for r in records if str(r.get("path", "")).endswith("/chat/completions") and isinstance(r.get("request"), dict)]
    usage = {"input_tokens": 0, "output_tokens": 0}
    stats = {"llm_calls": len(calls), "llm_errors": 0, "assistant_turns": 0, "tool_calls": 0, "tool_errors": 0}
    complete = []
    for r in calls:
        u = r.get("usage") or {}
        usage["input_tokens"] += int(u.get("prompt_tokens") or 0)
        usage["output_tokens"] += int(u.get("completion_tokens") or 0)
        resp = r.get("response") or {}
        ok = r.get("status") == 200 and not r.get("error") and bool(r.get("finish_reason")) and (
            resp.get("content") or resp.get("tool_calls") or resp.get("reasoning_content"))
        if ok:
            complete.append(r)
        else:
            stats["llm_errors"] += 1
    if not complete:
        return [], usage, stats, []

    by_call_id: dict[str, str] = {}
    by_content: dict[str, str] = {}
    for r in complete:
        resp = r["response"]
        reasoning = resp.get("reasoning_content") or ""
        for tc in resp.get("tool_calls") or []:
            if tc.get("id"):
                by_call_id[tc["id"]] = reasoning
        if resp.get("content"):
            by_content[resp["content"]] = reasoning

    final = complete[-1]
    messages = list(final["request"].get("messages") or []) + [final["response"]]
    turns: list[Turn] = []
    for m in messages:
        role = m.get("role")
        content = _text(m.get("content"))
        if role in ("system", "user"):
            turns.append(Turn(role=role, content=content))
        elif role == "assistant":
            calls_ = m.get("tool_calls") or []
            reasoning = m.get("reasoning_content") or ""
            if not reasoning:
                ids = [c.get("id") for c in calls_ if c.get("id")]
                reasoning = next((by_call_id[i] for i in ids if i in by_call_id), "") or by_content.get(content, "")
            parsed = [
                {"id": c.get("id", ""), "name": (c.get("function") or {}).get("name", ""),
                 "arguments": _parse_args((c.get("function") or {}).get("arguments", ""))}
                for c in calls_
            ]
            stats["assistant_turns"] += 1
            stats["tool_calls"] += len(parsed)
            turns.append(Turn(role="assistant", content=content, reasoning=reasoning, tool_call=parsed[0] if parsed else None))
            turns.extend(Turn(role="assistant", tool_call=c) for c in parsed[1:])
        elif role == "tool":
            if len(content) > max_tool_output:
                content = content[:max_tool_output] + f"\n<truncated {len(content) - max_tool_output} chars>"
            turns.append(Turn(role="tool", tool_result={"tool_call_id": m.get("tool_call_id", ""),
                                                        "name": m.get("name", ""), "output": content}))
    return turns, usage, stats, list(final["request"].get("tools") or [])
