# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Per-variant diversity facets: what makes variant #3 differ from variant #7.

Without facets, the only thing that varies between variants of one task family
is a "scenario seed #k" line, so the model tends to produce the same kind of
example every time. Facets draw explicit specifics per variant — difficulty,
organization, industry, region, audience, ... — and the prompt tells the model to
build the input and the answer around them.

Design:
  * Declarative and domain-agnostic: a facet spec is plain data (JSON), so each
    domain can ship its own. The shape mirrors DataDesigner's samplers:
    a categorical facet has ``values`` (+ optional ``weights``), like
    ``CategorySamplerParams``; a conditional facet has ``parent`` and a
    ``values`` mapping keyed by the parent's drawn value, like
    ``SubcategorySamplerParams``.
  * Deterministic: each facet is drawn from an RNG seeded by (scenario_id, facet
    name), so resume and sharding recompute identical facets, and reordering or
    adding facets does not change the others' draws.
  * Catalog wins: if a task row already carries a label with the facet's name,
    the facet is skipped for that row.

Spec format (JSON)::

    {
      "difficulty": {"values": ["easy", "medium", "hard"], "weights": [1, 2, 1]},
      "industry":   {"values": ["finance", "healthcare"]},
      "sub_sector": {"parent": "industry",
                     "values": {"finance": ["retail banking", "payments"],
                                "healthcare": ["hospital", "insurer"]}}
    }
"""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any

DEFAULT_FACETS: dict[str, dict[str, Any]] = {
    "difficulty": {"values": ["easy", "medium", "hard"], "weights": [1, 2, 1]},
    "organization": {
        "values": [
            "early-stage startup",
            "small business",
            "mid-size company",
            "large enterprise",
            "government agency",
            "university",
            "non-profit",
        ]
    },
    "industry": {
        "values": [
            "financial services",
            "healthcare",
            "manufacturing",
            "retail and e-commerce",
            "software and SaaS",
            "energy and utilities",
            "telecommunications",
            "logistics and transport",
            "education",
            "public sector",
        ]
    },
    "region": {
        "values": ["North America", "Europe", "India", "Asia-Pacific", "Middle East", "Latin America", "Africa"]
    },
    "audience": {
        "values": [
            "a technical peer",
            "a team lead",
            "a non-technical manager",
            "an executive",
            "an auditor or compliance reviewer",
        ]
    },
}


class FacetSpecError(ValueError):
    """Raised when a facet spec is malformed."""


def validate_spec(spec: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    names = set(spec)
    for name, cfg in spec.items():
        if not isinstance(cfg, dict) or "values" not in cfg:
            raise FacetSpecError(f"facet {name!r} needs a 'values' entry")
        parent = cfg.get("parent")
        values = cfg["values"]
        if parent is None:
            if not isinstance(values, list) or not values:
                raise FacetSpecError(f"facet {name!r}: 'values' must be a non-empty list")
            weights = cfg.get("weights")
            if weights is not None and (len(weights) != len(values) or any(w < 0 for w in weights) or not any(weights)):
                raise FacetSpecError(f"facet {name!r}: 'weights' must match 'values' and be non-negative")
        else:
            if parent not in names:
                raise FacetSpecError(f"facet {name!r}: parent {parent!r} is not a declared facet")
            if not isinstance(values, dict) or not values:
                raise FacetSpecError(f"facet {name!r}: conditional 'values' must map parent values to lists")
    _order(spec)  # raises on cycles
    return spec


def _order(spec: dict[str, dict[str, Any]]) -> list[str]:
    """Parents before children (topological), so conditionals can see their parent's draw."""
    ordered: list[str] = []
    visiting: set[str] = set()

    def visit(name: str) -> None:
        if name in ordered:
            return
        if name in visiting:
            raise FacetSpecError(f"facet dependency cycle through {name!r}")
        visiting.add(name)
        parent = spec[name].get("parent")
        if parent:
            visit(parent)
        visiting.discard(name)
        ordered.append(name)

    for name in spec:
        visit(name)
    return ordered


def load_facets(source: str | None) -> dict[str, dict[str, Any]]:
    """'default' -> DEFAULT_FACETS, 'none' -> {}, otherwise a path to a JSON spec."""
    if source is None or source == "default":
        return DEFAULT_FACETS
    if source == "none":
        return {}
    return validate_spec(json.loads(Path(source).read_text()))


def draw_facets(
    scenario_id: str,
    spec: dict[str, dict[str, Any]],
    skip: set[str] | None = None,
) -> dict[str, str]:
    """Deterministically draw one value per facet for this scenario."""
    skip = skip or set()
    drawn: dict[str, str] = {}
    for name in _order(spec):
        if name in skip:
            continue
        cfg = spec[name]
        rng = random.Random(f"{scenario_id}:{name}")
        parent = cfg.get("parent")
        if parent:
            options = cfg["values"].get(drawn.get(parent, ""), [])
            if options:
                drawn[name] = str(rng.choice(options))
            continue
        values = cfg["values"]
        weights = cfg.get("weights")
        drawn[name] = str(rng.choices(values, weights=weights, k=1)[0])
    return drawn
