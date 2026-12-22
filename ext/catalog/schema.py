# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Domain-agnostic taxonomy for the generation spine.

Nothing here knows about any domain. Two things are universal to *any* synthetic
data task and so are the only hardcoded concepts:

  * Engine -- how the task is produced: single-turn, multi-turn, or agentic.
  * Check  -- how the task is graded: exact, rubric, execute, or expert.

Everything else about a catalog -- its id column, which columns form the prompt,
and any number of label dimensions (domain, difficulty, language, category,
posture, ... whatever a given catalog uses) -- is *declared* at runtime in a
``TaxonomySpec``. The cyber workbook, a CWE list, a finance catalog, or a plain
prompt all describe themselves through a spec; the engine code never changes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class Engine(str, Enum):
    """How a task is produced. Catalog values map onto these via the spec."""

    SGL = "sgl"  # single-turn prompt -> response   (native DataDesigner LLM columns)
    MLT = "mlt"  # multi-turn conversation
    AGT = "agt"  # agentic workflow w/ tool calls inside an environment


class Check(str, Enum):
    """How a task is graded. Catalog values map onto these via the spec."""

    EXACT = "exact"      # deterministic / exact match   -> expression
    RUBRIC = "rubric"    # structured rubric / LLM-judge  -> judge column
    EXECUTE = "execute"  # verified by running the output -> env.grade()
    EXPERT = "expert"    # human review                   -> skipped by auto runner


# Common catalog spellings mapped to canonical engine/check codes. A spec may
# extend or replace these; they are only defaults so most catalogs "just work".
DEFAULT_ENGINE_MAP = {
    "sgl": "sgl", "single": "sgl", "single-turn": "sgl", "oneshot": "sgl", "one-shot": "sgl",
    "mlt": "mlt", "multi": "mlt", "multi-turn": "mlt", "conversation": "mlt", "chat": "mlt",
    "agt": "agt", "agent": "agt", "agentic": "agt", "tool": "agt", "tools": "agt", "env": "agt",
}
DEFAULT_CHECK_MAP = {
    "exact": "exact", "match": "exact", "deterministic": "exact",
    "rubric": "rubric", "judge": "rubric", "llm-judge": "rubric", "llm": "rubric",
    "execute": "execute", "exec": "execute", "run": "execute", "verify": "execute",
    "expert": "expert", "human": "expert", "sme": "expert",
}

# Reserved registry columns the engine relies on. Everything else is a label.
RESERVED_COLUMNS = {"id", "prompt", "engine", "check", "sandbox", "env", "target_rows", "collected_rows"}


@dataclass
class TaxonomySpec:
    """Declarative description of a catalog. This is the only place a domain is 'known'.

    Attributes:
        id_column: source column holding a unique id/address per task family.
        prompt_columns: source columns composed (in order) into the task prompt.
        engine_column: source column whose value selects the Engine (optional:
            when absent, everything routes to SGL unless ``default_engine`` is set).
        check_column: source column whose value selects the Check (optional).
        label_columns: arbitrary dimensions carried onto every trace and rolled
            up in the ledger (domain, difficulty, category, posture, ...).
        target_column / collected_column: volume + ledger columns.
        sandbox_column: optional column flagging a task that needs an isolated
            (no-egress) sandbox; purely generic, no domain meaning.
        env_column: optional column naming the environment that runs an agentic
            task, as ``adapter[:argument]`` (e.g. ``patch:c-stack-overflow``).
            Empty means no real environment (placeholder path).
        engine_map / check_map: catalog-value -> canonical-code lookups.
        default_engine / default_check: used when a column/value is missing.
    """

    id_column: str
    prompt_columns: list[str]
    engine_column: str | None = None
    check_column: str | None = None
    label_columns: list[str] = field(default_factory=list)
    target_column: str = "target_rows"
    collected_column: str = "collected_rows"
    sandbox_column: str | None = None
    env_column: str | None = None
    engine_map: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_ENGINE_MAP))
    check_map: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_CHECK_MAP))
    default_engine: str = "sgl"
    default_check: str = ""

    def map_engine(self, value: object) -> str:
        key = str(value).strip().lower()
        return self.engine_map.get(key, self.default_engine)

    def map_check(self, value: object, engine: str) -> str:
        key = str(value).strip().lower()
        if key in self.check_map:
            return self.check_map[key]
        if self.default_check:
            return self.default_check
        return infer_check(engine)


def infer_check(engine: str) -> str:
    """When a catalog omits Check, pick a sane default from the engine."""
    return Check.EXECUTE.value if engine == Engine.AGT.value else Check.RUBRIC.value
