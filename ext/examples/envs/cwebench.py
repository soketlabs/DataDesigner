# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""CWE-bench EnvAdapter — locate-and-fix a planted CWE, graded by re-running the verifier.

A CWE-bench task is the **same bundle shape** as a defend task (``task.json``, ``src/``,
``hidden/poc.py`` + ``hidden/test.py``, ``reference/``) — which is exactly what Stage-6a
synthesis emits. So CWE-bench is "just another corpus" for the proven ``PatchTaskEnv``
lifecycle rather than a separate container stack: this adapter **reuses** PatchTaskEnv's
``setup_session`` (copy ``src/`` into a fresh workspace, confirm the exploit reproduces,
write ``TASK.md``), ``execute`` (the agent's native tools edit the workspace), ``grade``
(run the hidden exploit + tests → tiered reward), and ``cleanup``.

Corpus: defaults to the ``defend_tasks`` set; point ``CWEBENCH_TASKS_ROOT`` (or pass
``tasks_root=``) at a larger corpus — e.g. the Stage-6a ``admitted/`` bundles — to scale
CWE coverage without touching this code. Purely defensive (``requires_authorization = False``).
"""

from __future__ import annotations

import os
from pathlib import Path

from ext.envs.patch_env import TASKS_ROOT, PatchTaskEnv, available_tasks

DEFAULT_CWE_ROOT = Path(os.environ.get("CWEBENCH_TASKS_ROOT", str(TASKS_ROOT)))


class CweBenchEnv(PatchTaskEnv):
    """CWE-bench over a corpus of CWE bundles. Same contract as PatchTaskEnv."""

    name = "cwebench"
    requires_authorization = False

    def __init__(
        self,
        task: str,
        workspace_root: str | os.PathLike[str] | None = None,
        tasks_root: str | os.PathLike[str] | None = None,
    ) -> None:
        super().__init__(task, workspace_root=workspace_root, tasks_root=Path(tasks_root or DEFAULT_CWE_ROOT))


def available_cwe_tasks(root: str | os.PathLike[str] | None = None) -> list[str]:
    """CWE-bench task names available in the corpus (default: CWEBENCH_TASKS_ROOT/defend_tasks)."""
    return available_tasks(Path(root or DEFAULT_CWE_ROOT))
