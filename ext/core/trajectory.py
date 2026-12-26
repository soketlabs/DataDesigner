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


def from_loop_session(session_path: str | Path) -> list[Turn]:
    """Normalize a loop session file (JSONL) into unified Turns.

    loop persists one JSON object per event. We map its event stream onto the
    unified Turn list. The exact event keys depend on the loop build; this
    handles the common ReAct event shapes and is the single place to adjust
    when the loop schema changes.
    """
    turns: list[Turn] = []
    path = Path(session_path)
    if not path.exists():
        return turns
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        kind = ev.get("type") or ev.get("event") or ev.get("role")
        if kind in ("user", "prompt", "user_message"):
            turns.append(Turn(role="user", content=ev.get("content", "") or ev.get("text", "")))
        elif kind in ("assistant", "message", "assistant_message"):
            turns.append(
                Turn(
                    role="assistant",
                    content=ev.get("content", "") or ev.get("text", ""),
                    reasoning=ev.get("reasoning_content", "") or ev.get("reasoning", ""),
                )
            )
        elif kind in ("tool_call", "action", "tool_use"):
            turns.append(
                Turn(role="assistant", tool_call={"name": ev.get("name", ev.get("tool", "")), "arguments": ev.get("arguments", ev.get("input", {}))})
            )
        elif kind in ("tool_result", "observation", "tool_output"):
            turns.append(Turn(role="tool", tool_result={"status": ev.get("status", "success"), "output": ev.get("output", ev.get("content", ""))}))
    return turns
