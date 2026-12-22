# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Expand registry task families into concrete, graded Scenarios.

Domain-agnostic. The registry already carries a composed ``prompt`` and an
arbitrary set of label columns; the sampler just fans each row out into N
variants and carries the labels onto each scenario so classify + ledger can
roll them up later.

Volume == sum of each row's ``target_rows`` (a ``limit_per_task`` caps it for
demos). Variety comes from the per-variant seed, which a caller may enrich
(synthesize an artifact, draw from a corpus) without changing the spine.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from typing import Any

import pandas as pd

from ext.catalog.compile import REGISTRY_COLUMNS
from ext.core.env_contract import Scenario
from ext.core.facets import draw_facets
from ext.core.prompt_synthesis import synthesize


def label_columns(registry: pd.DataFrame) -> list[str]:
    return [c for c in registry.columns if c not in REGISTRY_COLUMNS]


def scenario_key(task_id: str, variant: int) -> str:
    """Deterministic scenario id: the same (task, variant) always maps to the same id.

    This is what makes resume and sharding possible: a restarted or sharded run
    recomputes the identical id set and can tell which scenarios are already done.
    """
    return hashlib.sha1(f"{task_id}#{variant}".encode()).hexdigest()[:16]


def shard_of(scenario_id: str, num_shards: int) -> int:
    """Stable shard assignment by scenario id (uniform, independent of row order)."""
    return int(scenario_id, 16) % num_shards


def plan_targets(
    registry: pd.DataFrame,
    per_task: int | None = None,
    budget: int | None = None,
    limit: int | None = None,
) -> pd.DataFrame:
    """Decide how many scenarios each task family gets.

    Precedence: ``budget`` (a total, spread evenly across the selected rows, any
    remainder going to the first rows) > ``per_task`` (same count for every row) >
    the catalog's own ``target_rows``. ``limit`` then caps every row.
    """
    df = registry.reset_index(drop=True).copy()
    n = len(df)
    if budget is not None and n:
        base, extra = divmod(int(budget), n)
        df["target_rows"] = [base + (1 if i < extra else 0) for i in range(n)]
    elif per_task is not None:
        df["target_rows"] = int(per_task)
    if limit is not None:
        df["target_rows"] = df["target_rows"].clip(upper=int(limit))
    df["target_rows"] = df["target_rows"].fillna(0).astype(int)
    return df


def expand(
    registry: pd.DataFrame,
    limit_per_task: int | None = None,
    facets: dict[str, dict[str, Any]] | None = None,
) -> Iterator[Scenario]:
    """Fan each task family out into its planned variants.

    ``facets`` is a facet spec (see ``ext.core.facets``); each variant draws its own
    specifics deterministically from its scenario id. A facet is skipped for rows
    whose catalog already sets a label of the same name.
    """
    labels = label_columns(registry)
    for row in registry.to_dict(orient="records"):
        target = int(row.get("target_rows") or 0)
        n = min(target, limit_per_task) if limit_per_task is not None else target
        catalog_set = {k for k in labels if str(row.get(k, "")).strip() not in ("", "nan")}
        for variant in range(max(n, 0)):
            sid = scenario_key(str(row["id"]), variant)
            has_env = str(row.get("env") or "").strip().lower() not in ("", "nan")
            drawn = draw_facets(sid, facets, skip=catalog_set) if facets and not has_env else {}
            yield Scenario(
                id=str(row["id"]),
                scenario_id=sid,
                prompt=synthesize(row, variant, labels, facets=drawn),
                sandbox_isolated=bool(row.get("sandbox", False)),
                labels={k: row.get(k, "") for k in labels},
                inputs={
                    "synthesis": "self-contained",
                    "seed_prompt": str(row.get("prompt", "")),
                    "facets": drawn,
                },
                meta={"variant": variant, "engine": row.get("engine"), "check": row.get("check")},
            )
