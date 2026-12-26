# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Config for the catalog seed reader (domain-agnostic)."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from data_designer.config.seed_source import SeedSource


class CatalogSeedSource(SeedSource):
    """Seed rows are the compiled task families of a catalog (one row per family).

    Example:
        ``builder.with_seed_dataset(CatalogSeedSource(path="registry.parquet",
        where={"engine": "sgl", "domain": "finance"}))``
    """

    seed_type: Literal["catalog"] = "catalog"

    path: str = Field(
        ...,
        description=(
            "Path to a compiled catalog registry file (``.parquet``). Relative paths "
            "are resolved from the current working directory when the config is loaded."
        ),
    )
    where: dict[str, str] | None = Field(
        default=None,
        description=(
            "Optional equality filter applied before generation. Each key is a registry "
            "column (e.g. ``engine``, ``check``, or any declared label such as ``domain`` "
            "or ``difficulty``); only rows whose value equals the given string are kept. "
            "Columns not present in the registry are ignored."
        ),
    )
