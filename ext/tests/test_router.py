# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

from ext.core.router import route


def test_single_turn_exact_needs_no_env():
    r = route("sgl", "exact")
    assert r.engine == "sgl" and r.grader == "exact" and not r.needs_env and r.sandbox_policy == "none"


def test_agentic_execute_uses_container():
    r = route("agt", "execute")
    assert r.engine == "agt" and r.needs_env and r.sandbox_policy == "container"


def test_isolated_flag_forces_isolated_sandbox():
    assert route("agt", "execute", sandbox_isolated=True).sandbox_policy == "isolated"


def test_multi_turn_routes_to_conversation():
    assert route("mlt", "rubric").engine == "mlt"


def test_unknown_values_fall_back_safely():
    r = route("nonsense", "whatever")
    assert r.engine == "sgl" and r.grader == "rubric"
