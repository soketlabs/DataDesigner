# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Append-only trajectory store: the checkpoint that makes runs resumable.

Every finished trajectory is appended as one JSON line and flushed immediately,
so a run that is killed (Slurm preemption, OOM, Ctrl-C) loses at most the
scenarios that were in flight. On restart the runner loads the store, skips
scenario ids that are already done, and runs only the rest.

Rules:
  * The last record for a scenario id wins (a retried error replaces the error).
  * A half-written final line from a crash is ignored, not fatal.
  * Records whose tier is in ``retry_tiers`` (transient failures) are not "done"
    and are re-run on resume.
  * ``compact`` rewrites the file with one record per id, atomically.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

from ext.core.trajectory import Trajectory

# Transient failures worth re-running on resume (endpoint down / judge hiccup).
# agent_error: the agent run produced no usable turn (LLM unreachable / crashed).
DEFAULT_RETRY_TIERS = frozenset({"gen_error", "judge_error", "agent_error"})


class TrajectoryStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def _terminate_partial_line(self) -> None:
        """If a crash left a half-written last line, end it so new records start clean.

        Without this, the next append would be glued onto the corrupt fragment and
        be lost along with it.
        """
        if self.path.exists() and self.path.stat().st_size > 0:
            with self.path.open("rb") as fh:
                fh.seek(-1, os.SEEK_END)
                if fh.read(1) != b"\n":
                    with self.path.open("ab") as out:
                        out.write(b"\n")

    def load(self) -> dict[str, dict[str, Any]]:
        """Return {scenario_id: record}, last record per id wins; skips corrupt lines."""
        records: dict[str, dict[str, Any]] = {}
        if not self.path.exists():
            return records
        with self.path.open(encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue  # partial line from an interrupted write
                sid = rec.get("scenario_id")
                if sid:
                    records[sid] = rec
        return records

    def done_ids(self, retry_tiers: frozenset[str] = DEFAULT_RETRY_TIERS) -> set[str]:
        return {sid for sid, rec in self.load().items() if rec.get("tier", "") not in retry_tiers}

    def append(self, traj: Trajectory) -> None:
        line = traj.to_json() + "\n"
        with self._lock:
            self._terminate_partial_line()  # 1-byte check; negligible vs. a model call
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(line)
                fh.flush()
                os.fsync(fh.fileno())

    def compact(self) -> list[Trajectory]:
        """Rewrite the store with one record per scenario id; return the trajectories."""
        records = self.load()
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        with self._lock:
            with tmp.open("w", encoding="utf-8") as fh:
                for rec in records.values():
                    fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            os.replace(tmp, self.path)
        return [Trajectory.from_dict(r) for r in records.values()]

    def reset(self) -> None:
        if self.path.exists():
            self.path.unlink()
