# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Compile any tabular catalog into the machine-readable task registry.

A *catalog* is a table (xlsx / csv / parquet / jsonl) where each row is a task
family. A ``TaxonomySpec`` says which columns mean what; this reads the table,
maps it to the canonical registry schema, and writes ``registry.parquet``.

The compiler is domain-agnostic: give it a CWE list, a finance catalog, a prompt
sheet, or the cyber sample and it works, as long as a spec describes the columns.
When no spec is given, one is *inferred* from the headers.

    python -m ext.catalog.compile catalog.xlsx out_stem [--sheet NAME]
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd

from ext.catalog.schema import RESERVED_COLUMNS, Check, Engine, TaxonomySpec

# Canonical registry columns (one row == one task family).
REGISTRY_COLUMNS = ["id", "prompt", "engine", "check", "sandbox", "env", "target_rows", "collected_rows"]

_PROMPTY = ("description", "prompt", "task", "instruction", "text", "question", "name", "title")
_ID_HINTS = ("address", "id", "uid", "key", "code", "cwe")
_ENGINE_HINTS = ("mode", "engine", "turn")
_CHECK_HINTS = ("check", "eval", "grader", "grade")
_ENV_NAMES = {"env", "environment", "env_adapter"}  # exact header names only


def read_table(path: str, sheet: str | None = None) -> pd.DataFrame:
    p = Path(path)
    ext = p.suffix.lower()
    if ext in (".xlsx", ".xls"):
        return _read_sheet(path, sheet)
    if ext == ".csv":
        return pd.read_csv(path)
    if ext == ".tsv":
        return pd.read_csv(path, sep="\t")
    if ext == ".parquet":
        return pd.read_parquet(path)
    if ext in (".jsonl", ".ndjson"):
        return pd.read_json(path, lines=True)
    if ext == ".json":
        return pd.read_json(path)
    raise ValueError(f"unsupported catalog format: {ext}")


def _read_sheet(path: str, sheet: str | None) -> pd.DataFrame:
    """Pick the sheet and find the header row (tolerates banner rows above it)."""
    xls = pd.ExcelFile(path)
    name = sheet or _best_sheet(xls)
    raw = pd.read_excel(path, sheet_name=name, header=None)
    header_row = _find_header_row(raw)
    return pd.read_excel(path, sheet_name=name, header=header_row)


def _best_sheet(xls: pd.ExcelFile) -> str:
    # Prefer the sheet with the most data rows (the tracker, not a dashboard).
    best, best_rows = xls.sheet_names[0], -1
    for n in xls.sheet_names:
        rows = len(pd.read_excel(xls, sheet_name=n, header=None))
        if rows > best_rows:
            best, best_rows = n, rows
    return best


def _find_header_row(raw: pd.DataFrame) -> int:
    for i in range(min(10, len(raw))):
        cells = [str(v).strip() for v in raw.iloc[i].tolist() if str(v).strip() and str(v) != "nan"]
        # Heuristic: the header row has several short, non-numeric, unique labels.
        if len(cells) >= 3 and len(set(cells)) == len(cells) and not any(c.replace(".", "").isdigit() for c in cells):
            if any(h in " ".join(cells).lower() for h in _PROMPTY + _ID_HINTS):
                return i
    return 0


def infer_spec(df: pd.DataFrame) -> TaxonomySpec:
    """Build a reasonable spec from headers when the caller gives none."""
    lower = {c: str(c).strip().lower() for c in df.columns}

    def find(hints: tuple[str, ...]) -> str | None:
        for col, lc in lower.items():
            if any(h in lc for h in hints):
                return col
        return None

    id_col = find(_ID_HINTS) or df.columns[0]
    engine_col = find(_ENGINE_HINTS)
    check_col = find(_CHECK_HINTS)
    prompt_cols = [c for c, lc in lower.items() if any(h in lc for h in _PROMPTY)] or [id_col]
    env_col = next((c for c, lc in lower.items() if lc in _ENV_NAMES), None)
    used = {id_col, engine_col, check_col, env_col, *prompt_cols}
    labels = [c for c in df.columns if c not in used and not lower[c].startswith(("target", "sft", "collected", "remaining", "%"))]
    return TaxonomySpec(
        id_column=id_col,
        prompt_columns=prompt_cols,
        engine_column=engine_col,
        check_column=check_col,
        env_column=env_col,
        label_columns=labels,
    )


def apply_spec(df: pd.DataFrame, spec: TaxonomySpec) -> pd.DataFrame:
    """Map an arbitrary catalog DataFrame onto the canonical registry."""
    ids = df[spec.id_column].astype(str).str.strip()
    src = df[ids.ne("") & ids.ne("nan")].reset_index(drop=True)

    out = pd.DataFrame({"id": src[spec.id_column].astype(str).str.strip()})
    out["prompt"] = src.apply(lambda r: _compose_prompt(r, spec), axis=1)
    out["engine"] = (
        src[spec.engine_column].map(spec.map_engine) if spec.engine_column in src.columns else spec.default_engine
    )
    out["engine"] = out["engine"].fillna(spec.default_engine)
    out["check"] = [
        spec.map_check(src[spec.check_column].iloc[i] if spec.check_column in src.columns else "", out["engine"].iloc[i])
        for i in range(len(src))
    ]
    if spec.sandbox_column and spec.sandbox_column in src.columns:
        vals = src[spec.sandbox_column].astype(str).str.strip().str.lower()
        out["sandbox"] = vals.isin(("1", "true", "yes", "isolated")) | vals.str.startswith("off")
    else:
        out["sandbox"] = False
    if spec.env_column and spec.env_column in src.columns:
        env = src[spec.env_column].fillna("").astype(str).str.strip()
        out["env"] = env.where(env.str.lower() != "nan", "")
    else:
        out["env"] = ""
    out["target_rows"] = _as_int(src, spec.target_column)
    out["collected_rows"] = _as_int(src, spec.collected_column)

    # Carry every declared label dimension verbatim (these drive classify + ledger).
    for col in spec.label_columns:
        if col in src.columns:
            key = _label_key(col)
            out[key] = src[col].astype(str).str.strip()
    return out.reset_index(drop=True)


def _compose_prompt(row: pd.Series, spec: TaxonomySpec) -> str:
    parts = []
    for col in spec.prompt_columns:
        if col in row and str(row[col]).strip() and str(row[col]) != "nan":
            parts.append(str(row[col]).strip())
    return "\n".join(parts)


def _as_int(df: pd.DataFrame, col: str) -> pd.Series:
    if col in df.columns:
        return pd.to_numeric(df[col], errors="coerce").fillna(0).astype(int)
    return pd.Series([0] * len(df))


def _label_key(col: str) -> str:
    key = str(col).strip().lower().replace(" ", "_").replace("(", "").replace(")", "").replace("/", "_")
    return f"label_{key}" if key in RESERVED_COLUMNS else key


def validate(df: pd.DataFrame) -> list[str]:
    problems: list[str] = []
    bad_engine = sorted(set(df["engine"]) - {e.value for e in Engine})
    if bad_engine:
        problems.append(f"unknown engine codes: {bad_engine}")
    bad_check = sorted(set(df["check"]) - {c.value for c in Check})
    if bad_check:
        problems.append(f"unknown check codes: {bad_check}")
    dupes = df["id"][df["id"].duplicated()].tolist()
    if dupes:
        problems.append(f"duplicate ids: {dupes[:5]}")
    return problems


def compile_catalog(path: str, spec: TaxonomySpec | None = None, sheet: str | None = None) -> pd.DataFrame:
    df = read_table(path, sheet)
    spec = spec or infer_spec(df)
    return apply_spec(df, spec)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("catalog")
    ap.add_argument("out")
    ap.add_argument("--sheet", default=None)
    args = ap.parse_args()

    df = compile_catalog(args.catalog, sheet=args.sheet)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(out.with_suffix(".parquet"), index=False)
    out.with_suffix(".jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in df.to_dict("records")))
    print(f"compiled {len(df)} task families -> {out.with_suffix('.parquet')}")
    print("  engines:", df["engine"].value_counts().to_dict())
    print("  checks: ", df["check"].value_counts().to_dict())
    print("  labels: ", [c for c in df.columns if c not in REGISTRY_COLUMNS])
    problems = validate(df)
    print("validation:", "OK" if not problems else problems)


if __name__ == "__main__":
    main()
