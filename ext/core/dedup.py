# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Near-duplicate filtering of accepted trajectories.

Many variants of one task family can converge on nearly the same answer. Those
add little to a training set and over-weight one pattern, so this marks them.

Method: word 5-gram shingles per answer, Jaccard similarity between answers of
the *same task family* (answers to different tasks are never compared). Within a
family, candidates are visited best first (reward, then scenario id); an answer
whose similarity to an already-kept one is >= ``threshold`` is marked as a
near-duplicate of it. Only passing trajectories take part; failed ones are left
as they are.

Dropped records are not deleted: they get ``passed=False``,
``tier="near_duplicate"`` and ``meta["duplicate_of"]`` / ``meta["similarity"]``,
so the decision is auditable.

Cost is O(n^2) set intersections per task family, which is fine for families of
a few thousand answers; swap in MinHash-LSH if a family grows far beyond that.
"""

from __future__ import annotations

import re
from collections import defaultdict

from ext.core.trajectory import Trajectory

_WORD = re.compile(r"\w+")


def shingles(text: str, n: int = 5) -> frozenset[int]:
    words = _WORD.findall((text or "").lower())
    if not words:
        return frozenset()
    if len(words) < n:
        return frozenset({hash(tuple(words))})
    return frozenset(hash(tuple(words[i : i + n])) for i in range(len(words) - n + 1))


def jaccard(a: frozenset[int], b: frozenset[int]) -> float:
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def mark_near_duplicates(
    trajectories: list[Trajectory],
    threshold: float = 0.7,
    n: int = 5,
) -> tuple[list[Trajectory], list[Trajectory]]:
    """Mark near-duplicate passing answers in place; return (kept, dropped)."""
    by_task: dict[str, list[Trajectory]] = defaultdict(list)
    for t in trajectories:
        if t.passed:
            by_task[t.id].append(t)

    kept: list[Trajectory] = []
    dropped: list[Trajectory] = []
    for group in by_task.values():
        group.sort(key=lambda t: (-t.reward, t.scenario_id))
        reps: list[tuple[Trajectory, frozenset[int]]] = []
        for t in group:
            sh = shingles(t.final_answer, n)
            best_sim, best_rep = 0.0, None
            for rep, rep_sh in reps:
                sim = jaccard(sh, rep_sh)
                if sim > best_sim:
                    best_sim, best_rep = sim, rep
            if best_rep is not None and best_sim >= threshold:
                t.passed, t.tier = False, "near_duplicate"
                t.meta["duplicate_of"] = best_rep.scenario_id
                t.meta["similarity"] = round(best_sim, 4)
                dropped.append(t)
            else:
                reps.append((t, sh))
                kept.append(t)
    return kept, dropped
