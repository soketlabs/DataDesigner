# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Config for the catalog seed reader plugin (domain-agnostic).

Registers a ``catalog`` seed type so a DataDesigner config can read any
compiled registry directly, with an optional generic filter:

    builder.with_seed_dataset(CatalogSeedSource(
        path="ext/catalog/registry.parquet",
        where={"engine": "sgl", "domain": "finance"},
    ))
"""

from __future__ import annotations

from typing import Literal

from data_designer.config.seed_source import SeedSource


class CatalogSeedSource(SeedSource):
    """Seed rows are the compiled task families (one row == one family)."""

    seed_type: Literal["catalog"] = "catalog"
    path: str
    where: dict[str, str] | None = None   # filter on any registry column (engine/check/label)
