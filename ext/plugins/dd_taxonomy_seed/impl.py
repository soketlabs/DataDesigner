# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Implementation for the catalog seed reader (domain-agnostic)."""

from __future__ import annotations

import pandas as pd

from data_designer_taxonomy_seed.config import CatalogSeedSource


class CatalogSeedReader:
    def __init__(self, config: CatalogSeedSource):
        self.config = config

    def load(self) -> pd.DataFrame:
        df = pd.read_parquet(self.config.path)
        for col, val in (self.config.where or {}).items():
            if col in df.columns:
                df = df[df[col].astype(str) == str(val)]
        return df.reset_index(drop=True)
