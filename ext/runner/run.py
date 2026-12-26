# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Soket DataGen runner — domain-agnostic CLI for the generation spine.

    compile   any catalog (xlsx/csv/parquet/jsonl) -> registry.parquet
    plan      show routing decisions for the registry (optionally filtered)
    generate  sample -> route -> run engine -> grade -> classify -> ledger

Filters are generic: --where COLUMN=VALUE on any registry column (engine, check,
or any declared label such as domain / difficulty / category).

Example (fully offline, mock env + offline models):
    python -m ext.runner.run compile catalog.xlsx ext/catalog/registry
    python -m ext.runner.run plan     --registry ext/catalog/registry.parquet
    python -m ext.runner.run generate --registry ext/catalog/registry.parquet --limit 1 --out ext/out
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import pandas as pd

from ext.catalog.compile import compile_catalog, validate
from ext.core import ledger as ledger_mod
from ext.core.classify import Classifier
from ext.core.prompt_synthesis import DEFAULT_SYSTEM
from ext.core.router import route
from ext.core.rubric import JUDGE_SYSTEM, apply_grade, grade_rubric
from ext.core.sampler import expand
from ext.engines.agt import run_agt
from ext.engines.glm_model import make_glm_model_fn
from ext.engines.mlt import run_mlt
from ext.engines.sgl import run_sgl
from ext.envs.mock_echo import MockEchoEnv


def _apply_where(df: pd.DataFrame, where: list[str] | None) -> pd.DataFrame:
    for clause in where or []:
        col, _, val = clause.partition("=")
        if col in df.columns:
            df = df[df[col].astype(str) == val]
    return df.reset_index(drop=True)


def _load_spec(dotted: str | None):
    if not dotted:
        return None
    module, _, name = dotted.rpartition(".")
    import importlib

    return getattr(importlib.import_module(module), name)


def cmd_compile(args: argparse.Namespace) -> None:
    df = compile_catalog(args.catalog, spec=_load_spec(args.spec), sheet=args.sheet)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(out.with_suffix(".parquet"), index=False)
    print(f"compiled {len(df)} task families -> {out.with_suffix('.parquet')}")
    print("  engines:", df["engine"].value_counts().to_dict())
    problems = validate(df)
    print("validation:", "OK" if not problems else problems)


def cmd_plan(args: argparse.Namespace) -> None:
    df = _apply_where(pd.read_parquet(args.registry), args.where)
    counts: dict[tuple, int] = {}
    for r in df.to_dict(orient="records"):
        rt = route(r["engine"], r["check"], bool(r.get("sandbox", False)))
        key = (rt.engine, rt.grader, rt.sandbox_policy)
        counts[key] = counts.get(key, 0) + 1
    print(f"{len(df)} task families route as (engine, grader, sandbox) -> count:")
    for key, n in sorted(counts.items(), key=lambda kv: -kv[1]):
        print(f"  {key[0]:>4} | {key[1]:>8} | {key[2]:>9}  -> {n}")


def cmd_generate(args: argparse.Namespace) -> None:
    registry = pd.read_parquet(args.registry)
    df = _apply_where(registry, args.where)
    if args.limit and (df["target_rows"] == 0).all():
        df = df.assign(target_rows=args.limit)
    env = MockEchoEnv()
    classifier = Classifier(registry)
    rowmap = df.set_index("id").to_dict(orient="index")

    # SGL model: offline stub (default) or a live OpenAI-compatible endpoint (GLM).
    sgl_model_fn = None
    if getattr(args, "sgl_model", "offline") == "glm":
        sgl_model_fn = make_glm_model_fn(
            endpoint=args.sgl_endpoint, model=args.sgl_model_name, system=DEFAULT_SYSTEM
        )

    # Rubric judge: off (default, non-empty = pass) or a live LLM judge (GLM).
    judge_fn = None
    if getattr(args, "judge_model", "none") == "glm":
        judge_fn = make_glm_model_fn(
            endpoint=args.judge_endpoint or args.sgl_endpoint,
            model=args.judge_model_name or args.sgl_model_name,
            system=JUDGE_SYSTEM,
            temperature=0.0,
            top_p=1.0,
        )

    def _run_one(scenario):
        """Route and run a single scenario end to end, returning a labeled trajectory."""
        r = rowmap[scenario.id]
        rt = route(r["engine"], r["check"], bool(r.get("sandbox", False)))
        if rt.grader == "expert":
            return None  # human review — not auto-generated
        if rt.engine == "agt":
            traj = run_agt(scenario, env, authorization="demo-engagement")
        elif rt.engine == "mlt":
            traj = run_mlt(scenario)
        else:
            traj = run_sgl(scenario, grader=rt.grader, model_fn=sgl_model_fn)
        # Skip the judge for rows already known to be unusable (saves a model call each).
        if judge_fn is not None and rt.grader == "rubric" and traj.tier not in ("truncated", "gen_error"):
            grade = grade_rubric(traj, scenario.prompt, judge_fn, threshold=args.pass_threshold)
            traj = apply_grade(traj, grade)
        return classifier.label(traj)

    errors: list[str] = []

    def _safe_run(scenario):
        try:
            return _run_one(scenario)
        except Exception as exc:  # isolate per-scenario failures from the batch
            errors.append(f"{scenario.scenario_id} ({scenario.id}): {exc!r}")
            return None

    scenarios = list(expand(df, limit_per_task=args.limit))
    trajectories = []
    concurrency = max(1, int(getattr(args, "concurrency", 1)))
    if concurrency == 1:
        for scenario in scenarios:
            traj = _safe_run(scenario)
            if traj is not None:
                trajectories.append(traj)
    else:
        # Engine calls (esp. live SGL over HTTP) are I/O-bound; run them in parallel.
        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            futures = [pool.submit(_safe_run, s) for s in scenarios]
            for i, fut in enumerate(as_completed(futures), 1):
                traj = fut.result()
                if traj is not None:
                    trajectories.append(traj)
                if i % 25 == 0 or i == len(futures):
                    print(f"  ... {i}/{len(futures)} scenarios done", flush=True)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "trajectories.jsonl").write_text("\n".join(t.to_json() for t in trajectories))
    led = ledger_mod.rollup(df, trajectories)
    ledger_mod.write(led, out / "ledger")
    print(f"generated {len(trajectories)} trajectories -> {out / 'trajectories.jsonl'}")
    print(f"accepted (passed): {sum(t.passed for t in trajectories)}")
    if errors:
        print(f"scenario errors: {len(errors)} (first: {errors[0]})")
    views = ledger_mod.summarize(led)
    first_dim = next((d for d in ("engine", *views) if d in views), None)
    if first_dim:
        print(f"ledger by {first_dim}:")
        print(views[first_dim].to_string(index=False))


def main() -> None:
    p = argparse.ArgumentParser(prog="soket-datagen")
    sub = p.add_subparsers(required=True)

    c = sub.add_parser("compile")
    c.add_argument("catalog"); c.add_argument("out")
    c.add_argument("--spec", help="dotted path to a TaxonomySpec, e.g. ext.examples.cyber_spec.CYBER_SPEC")
    c.add_argument("--sheet"); c.set_defaults(fn=cmd_compile)

    for name, fn in (("plan", cmd_plan), ("generate", cmd_generate)):
        s = sub.add_parser(name)
        s.add_argument("--registry", required=True)
        s.add_argument("--where", action="append", help="filter COLUMN=VALUE (repeatable)")
        if name == "generate":
            s.add_argument("--limit", type=int, default=1)
            s.add_argument("--out", default="ext/out")
            s.add_argument("--sgl-model", choices=["offline", "glm"], default="offline",
                           help="SGL generation backend: 'offline' stub (default) or live 'glm' endpoint")
            s.add_argument("--sgl-endpoint", default=None,
                           help="OpenAI-compatible base URL (default: $GLM_ENDPOINT)")
            s.add_argument("--sgl-model-name", default=None,
                           help="model name at the endpoint (default: $GLM_MODEL, e.g. GLM-5.3)")
            s.add_argument("--judge-model", choices=["none", "glm"], default="none",
                           help="rubric grader: 'none' (non-empty = pass) or a live 'glm' LLM judge")
            s.add_argument("--judge-endpoint", default=None,
                           help="judge base URL (default: same as --sgl-endpoint / $GLM_ENDPOINT)")
            s.add_argument("--judge-model-name", default=None,
                           help="judge model name (default: same as SGL model)")
            s.add_argument("--pass-threshold", type=float, default=0.7,
                           help="rubric reward in [0,1] needed to count a row as passed")
            s.add_argument("--concurrency", type=int, default=1,
                           help="parallel in-flight engine calls (I/O-bound; try 4-16 for a live endpoint)")
        s.set_defaults(fn=fn)

    args = p.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
