# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Turn a thin catalog row into a concrete, self-contained task prompt.

A compiled registry row carries only a terse ``prompt`` (often just concatenated
taxonomy labels, e.g. "Alert Triage ... true/false-positive disposition"). Fed
to a model directly, that fragment is underspecified: a reasoning model loops
trying to infer what is actually being asked and exhausts its token budget
without answering.

This module expands such a row into a *well-posed, bounded* instruction:
  * it frames a role and a concrete objective,
  * it asks the model to first synthesize the realistic input artifact the task
    operates on (a log, document, table, snippet, ... inferred from the row),
  * it then asks the model to complete the objective on that artifact, and
  * it demands a decisive, delimited final answer — which is what makes a
    reasoning model stop reasoning and produce usable output.

Everything is domain-agnostic: it reads whatever label columns a catalog
declares and never assumes a specific domain's vocabulary. Variety across the N
variants of a row comes from an explicit per-variant seed instruction (plus the
model's sampling temperature).
"""

from __future__ import annotations

from typing import Any

# Generic system directive. Constant across scenarios; the per-scenario framing
# lives in the user prompt. The "conclude with a final answer" clause is what
# keeps a reasoning model from deliberating to its token ceiling.
DEFAULT_SYSTEM = (
    "You are a senior domain expert producing one high-quality training example. "
    "Reason only as much as the task needs, make realistic assumptions instead of "
    "asking questions, and always conclude with a clear, self-contained final answer. "
    "Do not deliberate open-endedly."
)

# Candidate label names (checked case-insensitively, substring match) used only
# as hints to enrich the prompt. Absent any of them, generic wording is used.
_INPUT_LABELS = ("input", "artifact", "modality", "source")
_ACTION_LABELS = ("type", "action", "task_type", "verb")
_TITLE_LABELS = ("area_name", "area", "task_name", "category", "domain", "name", "title")

# How the required output changes with the grading mode (registry ``check``).
_OUTPUT_BY_CHECK = {
    "exact": "End with a line `FINAL ANSWER:` giving the exact answer/label, then one sentence of justification.",
    "rubric": "End with a `FINAL ANSWER:` section: a decisive, well-structured response, complete but not padded.",
    "execute": "End with a `FINAL ANSWER:` containing the exact artifact to run (code/command/config) in a fenced block.",
    "expert": "End with a `FINAL ANSWER:` section written for an expert reviewer: precise and fully justified.",
}


def _find_label(labels: dict[str, Any], candidates: tuple[str, ...]) -> str:
    """Return the value of the first label whose name matches a candidate, else ''."""
    for key, value in labels.items():
        kl = str(key).strip().lower()
        if any(c in kl for c in candidates) and str(value).strip() and str(value) != "nan":
            return str(value).strip()
    return ""


def _input_clause(labels: dict[str, Any]) -> str:
    hint = _find_label(labels, _INPUT_LABELS)
    if hint:
        return (
            f"First, construct the concrete input this task operates on — a realistic, specific "
            f"'{hint}' with believable, internally consistent details (names, values, timestamps, "
            f"identifiers). Present it clearly under an `INPUT:` heading."
        )
    return (
        "First, construct the concrete input this task operates on — a realistic, specific artifact "
        "(log, document, table, code, config, or transcript, whichever the objective implies) with "
        "believable, internally consistent details. Present it clearly under an `INPUT:` heading."
    )


def _facet_block(facets: dict[str, str] | None) -> str:
    if not facets:
        return ""
    lines = "\n".join(f"- {k}: {v}" for k, v in facets.items())
    return (
        "\nScenario specifics (build the input and the answer around these; they must be "
        "visible in the example -- but if the objective names a specific country, institution, "
        f"regulation or product, keep it; the objective takes precedence):\n{lines}\n"
    )


def synthesize(
    row: dict[str, Any],
    variant: int,
    label_keys: list[str],
    facets: dict[str, str] | None = None,
) -> str:
    """Build a concrete, bounded user prompt for one scenario variant."""
    labels = {k: row.get(k, "") for k in label_keys}
    objective = str(row.get("prompt", "")).strip()
    check = str(row.get("check", "rubric")).strip().lower()

    title = _find_label(labels, _TITLE_LABELS)
    action = _find_label(labels, _ACTION_LABELS)

    attrs = "\n".join(
        f"- {k}: {v}" for k, v in labels.items() if str(v).strip() and str(v) != "nan"
    )

    header = f"Task area: {title}\n" if title else ""
    action_line = f"Required action: {action}\n" if action else ""
    output_contract = _OUTPUT_BY_CHECK.get(check, _OUTPUT_BY_CHECK["rubric"])

    return (
        f"{header}"
        f"Objective: {objective}\n"
        f"{action_line}"
        f"{('Attributes:' + chr(10) + attrs + chr(10)) if attrs else ''}"
        f"{_facet_block(facets)}"
        f"\nInstructions:\n"
        f"1. {_input_clause(labels)}\n"
        f"2. Then complete the objective on exactly that input.\n"
        f"3. Be concrete and bounded — no open-ended deliberation. {output_contract}\n"
        f"\nScenario seed #{variant}: choose fresh, distinct entities and values so this example "
        f"differs from other variants of the same task."
    )
