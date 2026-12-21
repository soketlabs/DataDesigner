# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Entry point tying the catalog seed config to its reader."""

from __future__ import annotations

from data_designer.plugins.plugin import Plugin, PluginType

catalog_seed_plugin = Plugin(
    config_qualified_name="data_designer.integrations.catalog_seed.config.CatalogSeedSource",
    impl_qualified_name="data_designer.integrations.catalog_seed.impl.CatalogSeedReader",
    plugin_type=PluginType.SEED_READER,
)
