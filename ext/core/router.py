# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Deterministic routing: a task's (engine, check) select how it runs and grades.

Pure function, no domain knowledge. The only inputs are the two universal
dimensions plus an optional generic ``sandbox`` flag a catalog may set on tasks
that need network isolation. Everything domain-specific is a label the router
never looks at.
"""

from __future__ import annotations

from dataclasses import dataclass

from ext.catalog.schema import Check, Engine


@dataclass(frozen=True)
class Route:
    engine: str   # "sgl" | "mlt" | "agt"
    grader: str   # "exact" | "rubric" | "execute" | "expert"
    needs_env: bool
    sandbox_policy: str  # "none" | "container" | "isolated"


def route(engine: str, check: str, sandbox_isolated: bool = False) -> Route:
    engine = (engine or Engine.SGL.value).strip().lower()
    grader = (check or Check.RUBRIC.value).strip().lower()
    if engine not in {e.value for e in Engine}:
        engine = Engine.SGL.value
    if grader not in {c.value for c in Check}:
        grader = Check.RUBRIC.value

    needs_env = engine == Engine.AGT.value or grader == Check.EXECUTE.value
    if not needs_env:
        sandbox = "none"
    elif sandbox_isolated:
        sandbox = "isolated"   # generic: dedicated, no network egress
    else:
        sandbox = "container"
    return Route(engine=engine, grader=grader, needs_env=needs_env, sandbox_policy=sandbox)
