# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Roll captured trajectories up into a progress ledger.

Domain-agnostic: ``collected`` is counted per task id, and ``summarize`` rolls
up by whatever label dimensions the catalog declared (plus engine/check), so a
dashboard for any catalog falls out of one group-by. Shard runs each write a
delta; ``merge`` combines them.

Only passing (or best-of-N accepted) trajectories count toward ``collected``.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from ext.core.sampler import label_columns
from ext.core.trajectory import Trajectory


def _pct(df: pd.DataFrame) -> pd.Series:
    """Percent of target collected; 0 where there is no target (no object-dtype downcast)."""
    target = df["target_rows"].astype(float)
    return (df["collected"].astype(float) / target.where(target > 0) * 100).fillna(0.0).round(1)


def rollup(registry: pd.DataFrame, trajectories: list[Trajectory]) -> pd.DataFrame:
    collected: dict[str, int] = {}
    for t in trajectories:
        if t.passed:
            collected[t.id] = collected.get(t.id, 0) + 1
    keep = ["id", "engine", "check", "target_rows", *label_columns(registry)]
    led = registry[[c for c in keep if c in registry.columns]].copy()
    led["collected"] = led["id"].map(collected).fillna(0).astype(int)
    led["remaining"] = (led["target_rows"] - led["collected"]).clip(lower=0)
    led["pct_done"] = _pct(led)
    return led


def summarize(ledger: pd.DataFrame) -> dict[str, pd.DataFrame]:
    """Dashboard views: totals by each available label dimension (+ engine/check)."""
    dims = [c for c in ledger.columns if c not in ("id", "target_rows", "collected", "remaining", "pct_done")]
    views = {}
    for dim in dims:
        views[dim] = ledger.groupby(dim)[["target_rows", "collected", "remaining"]].sum().reset_index()
    return views


def write(ledger: pd.DataFrame, out_stem: str | Path) -> None:
    out = Path(out_stem)
    out.parent.mkdir(parents=True, exist_ok=True)
    ledger.to_parquet(out.with_suffix(".parquet"), index=False)
    ledger.to_csv(out.with_suffix(".csv"), index=False)


def merge(shards: list[pd.DataFrame]) -> pd.DataFrame:
    base = shards[0].copy()
    for other in shards[1:]:
        base = base.merge(other[["id", "collected"]], on="id", suffixes=("", "_b"))
        base["collected"] = base["collected"] + base["collected_b"]
        base = base.drop(columns=["collected_b"])
    base["remaining"] = (base["target_rows"] - base["collected"]).clip(lower=0)
    base["pct_done"] = _pct(base)
    return base
