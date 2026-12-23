# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""First-class code-task environments: thin ``BenchmarkEnv`` adapters.

Codegen, translation and transpilation all share ``BenchmarkEnv``'s lifecycle
(setup -> agent acts -> grade) and run through the ``agt`` engine with ``execute``
grading -- they differ only in which files are staged and which verify primitive
runs, all of which is declared per bundle. These adapters add nothing but a name
and a default corpus directory, so each task type is its own first-class, named
environment (``env=codegen:<task>``, ``translate:<task>``, ``transpile:<task>``)
with its own corpus, routed and tracked separately, with no new engine.

Grading (built-in primitives):
  * codegen        -> ``tests_pass``   (run the suite against the generated file)
  * translation    -> ``equivalence``  (differential: translated file vs. source)
  * transpilation  -> ``equivalence`` + a ``when:"grade"`` build phase for the target

Override a corpus root with ``$CODEGEN_TASKS_ROOT`` / ``$TRANSLATE_TASKS_ROOT`` /
``$TRANSPILE_TASKS_ROOT`` (or pass ``tasks_root=``). Same container guard and
offline/egress rules as ``BenchmarkEnv``.
"""

from __future__ import annotations

import os
from pathlib import Path

from ext.envs.benchmark_env import BenchmarkEnv

_ENVS = Path(__file__).resolve().parent
DEFAULT_CODEGEN_ROOT = Path(os.environ.get("CODEGEN_TASKS_ROOT", str(_ENVS / "codegen_tasks")))
DEFAULT_TRANSLATE_ROOT = Path(os.environ.get("TRANSLATE_TASKS_ROOT", str(_ENVS / "translate_tasks")))
DEFAULT_TRANSPILE_ROOT = Path(os.environ.get("TRANSPILE_TASKS_ROOT", str(_ENVS / "transpile_tasks")))


class CodegenEnv(BenchmarkEnv):
    """Generate a file that must pass a test suite."""

    name = "codegen"

    def __init__(self, task: str, workspace_root: str | os.PathLike[str] | None = None,
                 tasks_root: str | os.PathLike[str] | None = None) -> None:
        super().__init__(task, workspace_root=workspace_root, tasks_root=Path(tasks_root or DEFAULT_CODEGEN_ROOT))


class TranslateEnv(BenchmarkEnv):
    """Translate a program to another language; graded by behavioral equivalence."""

    name = "translate"

    def __init__(self, task: str, workspace_root: str | os.PathLike[str] | None = None,
                 tasks_root: str | os.PathLike[str] | None = None) -> None:
        super().__init__(task, workspace_root=workspace_root, tasks_root=Path(tasks_root or DEFAULT_TRANSLATE_ROOT))


class TranspileEnv(BenchmarkEnv):
    """Transpile to a compiled target (build phase), graded by behavioral equivalence."""

    name = "transpile"

    def __init__(self, task: str, workspace_root: str | os.PathLike[str] | None = None,
                 tasks_root: str | os.PathLike[str] | None = None) -> None:
        super().__init__(task, workspace_root=workspace_root, tasks_root=Path(tasks_root or DEFAULT_TRANSPILE_ROOT))
