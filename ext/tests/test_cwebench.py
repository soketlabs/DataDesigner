# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""CWE-bench adapter: it reuses the PatchTaskEnv lifecycle over a CWE bundle corpus."""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from ext.core.env_contract import Scenario
from ext.envs.patch_env import TASKS_ROOT
from ext.examples.envs.cwebench import CweBenchEnv, available_cwe_tasks


def _grade_with_fix(name: str, *, apply_fix: bool) -> str:
    with tempfile.TemporaryDirectory() as ws:
        env = CweBenchEnv(name, workspace_root=ws)
        sc = Scenario(id=f"CWE/{name}", scenario_id=f"cwe-{name}", prompt="")
        sid = env.setup_session(sc)  # raises if the exploit does not reproduce on the original
        try:
            if apply_fix:
                workspace = Path(env.agent_view(sid)["cwd"])
                reference = env.task_dir / "reference"
                for f in reference.rglob("*"):
                    if f.is_file():
                        target = workspace / "src" / f.relative_to(reference)
                        target.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy(f, target)
            return env.grade(sid, sc).tier
        finally:
            env.cleanup(sid)


def test_cwebench_lists_the_corpus():
    tasks = available_cwe_tasks()
    assert "py-path-traversal" in tasks and set(tasks) <= set(p.name for p in TASKS_ROOT.iterdir())


def test_cwebench_grades_fixed_with_reference_and_vulnerable_without():
    # The reference fix blocks the exploit and keeps tests passing -> "fixed".
    assert _grade_with_fix("py-path-traversal", apply_fix=True) == "fixed"
    # The unmodified (still vulnerable) code -> not "fixed".
    assert _grade_with_fix("py-path-traversal", apply_fix=False) != "fixed"
