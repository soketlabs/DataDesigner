# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Catalog seed reader integration.

Registers a ``catalog`` seed type so a Data Designer config can read a compiled
task registry (``registry.parquet``) directly, with an optional equality filter
on any column (engine / check / any label such as domain or difficulty).
"""

from __future__ import annotations
