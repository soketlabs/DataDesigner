# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Implementation for the catalog seed reader.

Seeds are read through DuckDB like every other reader. This reader loads the
compiled registry parquet into a dataframe, applies the optional equality
filter, and registers it as an in-memory DuckDB table that the engine queries.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import data_designer.lazy_heavy_imports as lazy
from data_designer.engine.resources.seed_reader import SeedReader
from data_designer.integrations.catalog_seed.config import CatalogSeedSource

if TYPE_CHECKING:
    import duckdb


class CatalogSeedReader(SeedReader[CatalogSeedSource]):
    # Magic string registered in the DuckDB connection to make the frame queryable.
    _table_name = "catalog"

    def create_duckdb_connection(self) -> duckdb.DuckDBPyConnection:
        frame = lazy.pd.read_parquet(self.source.path)
        for column, value in (self.source.where or {}).items():
            if column in frame.columns:
                frame = frame[frame[column].astype(str) == str(value)]
        frame = frame.reset_index(drop=True)
        return self.create_dataframe_duckdb_connection(table_name=self._table_name, dataframe=frame)

    def get_dataset_uri(self) -> str:
        return self._table_name
