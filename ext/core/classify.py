# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Stamp every produced trajectory with its catalog label dimensions.

Domain-agnostic: whatever label columns a catalog declared (domain, difficulty,
category, language, posture, ...) are carried onto the trace by exact lookup on
the source id. No dimension is hardcoded, so the same classifier serves any
catalog.
"""

from __future__ import annotations

import pandas as pd

from ext.core.trajectory import Trajectory


class Classifier:
    def __init__(self, registry: pd.DataFrame):
        from ext.core.sampler import label_columns

        self._labels = label_columns(registry)
        self._by_id = registry.set_index("id").to_dict(orient="index")

    def label(self, traj: Trajectory) -> Trajectory:
        row = self._by_id.get(traj.id, {})
        traj.labels = {k: row.get(k, "") for k in self._labels}
        traj.labels["engine"] = row.get("engine", traj.engine)
        traj.labels["check"] = row.get("check", "")
        return traj
