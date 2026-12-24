# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""EXAMPLE spec: how the generic spine ingests one particular catalog.

This maps the columns of a cybersecurity taxonomy workbook onto the canonical
registry. It lives in ``examples/`` on purpose — it is *data about a catalog*,
not engine code. A CWE list, a finance catalog, or a prompt sheet each get their
own small spec exactly like this; the spine never changes.

    from ext.examples.cyber_spec import CYBER_SPEC
    from ext.catalog.compile import compile_catalog
    registry = compile_catalog("Cybersecurity Taxonomy.xlsx", CYBER_SPEC)
"""

from __future__ import annotations

from ext.catalog.schema import TaxonomySpec

CYBER_SPEC = TaxonomySpec(
    id_column="Unique Address",
    prompt_columns=["Area Name", "Task Name", "Subtask Description"],
    engine_column="Mode",            # SGL / AGT / MLT -> sgl / agt / mlt (default map handles it)
    check_column="Check",
    label_columns=["Area Code", "Posture", "Type", "Input (In)", "Phase"],
    target_column="Target SFT Rows",
    collected_column="SFT Rows Collected",
    sandbox_column="Posture",        # Offensive -> isolated sandbox (generic flag)
    # Offensive posture maps to the isolated-sandbox flag; recognised by apply_spec.
    engine_map={"sgl": "sgl", "agt": "agt", "mlt": "mlt"},
    check_map={"exact": "exact", "rubric": "rubric", "execute": "execute", "expert": "expert"},
)
