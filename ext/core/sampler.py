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

from collections.abc import Iterator

import pandas as pd

from ext.catalog.compile import REGISTRY_COLUMNS
from ext.core.agent_adapter import new_scenario_id
from ext.core.env_contract import Scenario
from ext.core.prompt_synthesis import synthesize


def label_columns(registry: pd.DataFrame) -> list[str]:
    return [c for c in registry.columns if c not in REGISTRY_COLUMNS]


def expand(registry: pd.DataFrame, limit_per_task: int | None = None) -> Iterator[Scenario]:
    labels = label_columns(registry)
    for row in registry.to_dict(orient="records"):
        target = int(row.get("target_rows") or 0)
        n = min(target, limit_per_task) if limit_per_task is not None else target
        for variant in range(max(n, 0)):
            yield Scenario(
                id=str(row["id"]),
                scenario_id=new_scenario_id(),
                prompt=synthesize(row, variant, labels),
                sandbox_isolated=bool(row.get("sandbox", False)),
                labels={k: row.get(k, "") for k in labels},
                inputs={"synthesis": "self-contained", "seed_prompt": str(row.get("prompt", ""))},
                meta={"variant": variant, "engine": row.get("engine"), "check": row.get("check")},
            )
