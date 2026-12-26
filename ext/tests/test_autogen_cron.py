# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""The autogen cron wrapper must never arm the tick on its own; only ARM=1 does, via ext.ops.autogen."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
WRAPPER = REPO / "ext" / "ops" / "autogen_cron.sh"


@pytest.mark.parametrize("arm", ["0", "1", "yes", "false", ""])
def test_cron_wrapper_never_passes_arm_flag(arm: str) -> None:
    echo = shutil.which("echo") or "/bin/echo"
    env = {**os.environ, "ARM": arm, "PY": echo, "REPO": str(REPO)}
    out = subprocess.run(["bash", str(WRAPPER)], env=env, capture_output=True, text=True, check=True).stdout
    assert out.split()[:2] == ["-m", "ext.ops.autogen"]
    assert "--arm" not in out.split()
