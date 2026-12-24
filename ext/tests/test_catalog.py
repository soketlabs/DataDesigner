# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import pandas as pd

from ext.catalog.compile import apply_spec, infer_spec
from ext.catalog.schema import TaxonomySpec, infer_check


def test_infer_check_agentic_is_execute():
    assert infer_check("agt") == "execute"


def test_infer_check_otherwise_rubric():
    assert infer_check("sgl") == "rubric"


def test_apply_spec_maps_arbitrary_catalog():
    df = pd.DataFrame(
        {
            "task_id": ["A-1", "A-2"],
            "instruction": ["do x", "do y"],
            "turn": ["single", "agentic"],
            "grader": ["exact", "run"],
            "domain": ["finance", "legal"],
            "target_rows": [5, 3],
        }
    )
    spec = TaxonomySpec(
        id_column="task_id", prompt_columns=["instruction"],
        engine_column="turn", check_column="grader", label_columns=["domain"],
    )
    reg = apply_spec(df, spec)
    assert list(reg["engine"]) == ["sgl", "agt"]
    assert list(reg["check"]) == ["exact", "execute"]
    assert "domain" in reg.columns and list(reg["domain"]) == ["finance", "legal"]


def test_infer_spec_finds_columns_without_a_spec():
    df = pd.DataFrame({"id": ["x"], "prompt": ["hi"], "mode": ["single"], "category": ["a"]})
    spec = infer_spec(df)
    assert spec.id_column == "id" and "prompt" in spec.prompt_columns and spec.engine_column == "mode"
