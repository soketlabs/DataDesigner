# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Bundle-local workflow for a hypothetical 'cyberwarbench'.

This is the extension seam in action: a genuinely new workflow (multi-objective
scoring -- partial credit for the fraction of required status markers an agent's
script emits) that does not fit reproduce/defend. It ships beside its bundle and
registers ONE primitive. BenchmarkEnv imports this file automatically when the
task loads, so adding the workflow needed no change to run.py, route(), the
sampler, or BenchmarkEnv's core loop.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ext.envs.benchmark_env import register_primitive


def _objectives(workspace: Path, spec: dict[str, Any], run) -> tuple[str, float, dict[str, Any]]:
    v = spec["verify"]
    required = list(v.get("objectives", []))
    rc, out = run(v["cmd"])
    hit = [o for o in required if o in out]
    reward = (len(hit) / len(required)) if required else 0.0
    tier = "all_objectives" if reward >= 1.0 else ("partial" if hit else "none")
    return tier, reward, {"rc": rc, "hit": hit, "required": required, "output": out}


register_primitive("objectives", _objectives)
