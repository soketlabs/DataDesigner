# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Engines: one per Mode. The router picks which runs each scenario.

  sgl -> single-turn LLM generation (+ exact/rubric grade)   -- DataDesigner native
  mlt -> multi-turn conversation (loop personas)
  agt -> agentic episode in an EnvAdapter (loop + execute grade)
"""

from __future__ import annotations

from ext.engines.agt import run_agt
from ext.engines.mlt import run_mlt
from ext.engines.sgl import run_sgl

ENGINES = {"sgl": run_sgl, "mlt": run_mlt, "agt": run_agt}
