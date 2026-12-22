# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Soket DataGen runner — domain-agnostic CLI for the generation spine.

    compile   any catalog (xlsx/csv/parquet/jsonl) -> registry.parquet
    plan      show routing decisions for the registry (optionally filtered)
    generate  sample -> route -> run engine -> grade -> classify -> ledger
    merge     combine sharded generate outputs into one deduplicated set + ledger

Filters are generic: --where COLUMN=VALUE on any registry column (engine, check,
or any declared label such as domain / difficulty / category).

Volume: --per-task N, or --budget TOTAL (spread evenly), else the catalog's
target_rows; --limit caps each task family.

Scale: every finished trajectory is checkpointed immediately, so re-running the
same command resumes where it stopped. --shard i/N splits the work across N
processes / Slurm array tasks (see slurm_sgl_array.sh); then run 'merge'.

Example (fully offline, mock env + offline models):
    python -m ext.runner.run compile catalog.xlsx ext/catalog/registry
    python -m ext.runner.run plan     --registry ext/catalog/registry.parquet
    python -m ext.runner.run generate --registry ext/catalog/registry.parquet --per-task 2 --out ext/out
"""

from __future__ import annotations

import argparse
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import pandas as pd

from ext.catalog.compile import compile_catalog, validate
from ext.core import ledger as ledger_mod
from ext.core.classify import Classifier
from ext.core.prompt_synthesis import DEFAULT_SYSTEM
from ext.core.router import route
from ext.core.rubric import JUDGE_SYSTEM, apply_grade, grade_rubric
from ext.core.sampler import expand, plan_targets, shard_of
from ext.core.trajectory import Trajectory
from ext.engines.agt import run_agt
from ext.engines.llm_model import ModelConfigError, make_llm_model_fn
from ext.engines.mlt import run_mlt
from ext.engines.sgl import run_sgl
from ext.envs.mock_echo import MockEchoEnv
from ext.runner.store import DEFAULT_RETRY_TIERS, TrajectoryStore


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


def _parse_shard(spec: str | None) -> tuple[int, int]:
    """'i/N' -> (i, N); None -> (0, 1). Shards are 0-based."""
    if not spec:
        return 0, 1
    i, _, n = spec.partition("/")
    index, total = int(i), int(n)
    if total < 1 or not 0 <= index < total:
        raise SystemExit(f"--shard must be i/N with 0 <= i < N, got {spec!r}")
    return index, total


def _shard_suffix(index: int, total: int) -> str:
    return "" if total == 1 else f".{index:03d}-of-{total:03d}"


def _write_plan(df: pd.DataFrame, out: Path) -> None:
    """Persist the volume plan (identical for every shard) for merge; atomic per process."""
    tmp = out / f".plan.{os.getpid()}.parquet"
    df.to_parquet(tmp, index=False)
    os.replace(tmp, out / "plan.parquet")


def _print_ledger(led: pd.DataFrame) -> None:
    views = ledger_mod.summarize(led)
    first_dim = next((d for d in ("engine", *views) if d in views), None)
    if first_dim:
        print(f"ledger by {first_dim}:")
        print(views[first_dim].to_string(index=False))


def cmd_generate(args: argparse.Namespace) -> None:
    registry = pd.read_parquet(args.registry)
    selected = _apply_where(registry, args.where)

    # ---- volume plan ------------------------------------------------------------
    per_task, budget = args.per_task, args.budget
    if per_task is None and budget is None and (selected["target_rows"] == 0).all():
        if args.limit is None:
            raise SystemExit(
                "no volume: the catalog has no target_rows; pass --per-task N or --budget TOTAL"
            )
        per_task = args.limit  # back-compat: --limit alone on a zero-target catalog
    df = plan_targets(selected, per_task=per_task, budget=budget, limit=args.limit)

    # ---- shard + checkpoint -------------------------------------------------------
    shard_index, shard_total = _parse_shard(args.shard)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    suffix = _shard_suffix(shard_index, shard_total)
    store = TrajectoryStore(out / f"trajectories{suffix}.jsonl")
    if args.fresh:
        store.reset()
    _write_plan(df, out)

    all_scenarios = [
        s for s in expand(df) if shard_of(s.scenario_id, shard_total) == shard_index
    ]
    retry = frozenset() if args.no_retry_errors else DEFAULT_RETRY_TIERS
    done = store.done_ids(retry)
    todo = [s for s in all_scenarios if s.scenario_id not in done]
    print(
        f"plan: {len(df)} task families, {int(df['target_rows'].sum())} scenarios total"
        + (f"; shard {shard_index}/{shard_total} owns {len(all_scenarios)}" if shard_total > 1 else "")
        + f"; already done {len(all_scenarios) - len(todo)}; to run {len(todo)}",
        flush=True,
    )

    env = MockEchoEnv()
    classifier = Classifier(registry)
    rowmap = df.set_index("id").to_dict(orient="index")

    # SGL model: offline stub (default) or a live OpenAI-compatible LLM endpoint.
    sgl_model_fn = None
    if getattr(args, "sgl_model", "offline") == "llm":
        sgl_model_fn = make_llm_model_fn(
            endpoint=args.sgl_endpoint, model=args.sgl_model_name, system=DEFAULT_SYSTEM
        )

    # Rubric judge: off (default, non-empty = pass) or a live LLM judge.
    judge_fn = None
    if getattr(args, "judge_model", "none") == "llm":
        judge_fn = make_llm_model_fn(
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

    def _run_and_checkpoint(scenario):
        try:
            traj = _run_one(scenario)
        except Exception as exc:  # isolate per-scenario failures from the batch
            errors.append(f"{scenario.scenario_id} ({scenario.id}): {exc!r}")
            return None
        if traj is not None:
            store.append(traj)  # durable before we move on: this is the checkpoint
        return traj

    concurrency = max(1, int(getattr(args, "concurrency", 1)))
    # Engine calls (esp. live SGL over HTTP) are I/O-bound; run them in parallel.
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        futures = [pool.submit(_run_and_checkpoint, s) for s in todo]
        for i, fut in enumerate(as_completed(futures), 1):
            fut.result()
            if i % 25 == 0 or i == len(futures):
                print(f"  ... {i}/{len(futures)} scenarios done", flush=True)

    trajectories = store.compact()
    shard_ids = {s.scenario_id for s in all_scenarios}
    trajectories = [t for t in trajectories if t.scenario_id in shard_ids]
    # This shard's ledger targets only the scenarios it owns.
    owned = pd.Series([s.id for s in all_scenarios]).value_counts()
    shard_df = df.assign(target_rows=df["id"].map(owned).fillna(0).astype(int))
    led = ledger_mod.rollup(shard_df, trajectories)
    ledger_mod.write(led, out / f"ledger{suffix}")

    print(f"stored {len(trajectories)} trajectories -> {store.path}")
    print(f"accepted (passed): {sum(t.passed for t in trajectories)}")
    tiers = pd.Series([t.tier or "-" for t in trajectories]).value_counts().to_dict() if trajectories else {}
    print(f"by tier: {tiers}")
    if errors:
        print(f"scenario errors: {len(errors)} (first: {errors[0]})")
    _print_ledger(led)


def cmd_merge(args: argparse.Namespace) -> None:
    """Combine every shard's trajectories in --out into one deduplicated set + ledger."""
    out = Path(args.out)
    plan_path = out / "plan.parquet"
    if not plan_path.exists():
        raise SystemExit(f"{plan_path} not found: run 'generate' into {out} first")
    plan = pd.read_parquet(plan_path)
    records: dict[str, dict] = {}
    files = sorted(out.glob("trajectories*.jsonl"))
    for f in files:
        records.update(TrajectoryStore(f).load())
    dest = Path(args.dest) if args.dest else out / "merged"
    merged = TrajectoryStore(dest / "trajectories.jsonl")
    merged.reset()
    for rec in records.values():
        merged.append(Trajectory.from_dict(rec))
    trajectories = merged.compact()
    led = ledger_mod.rollup(plan, trajectories)
    ledger_mod.write(led, dest / "ledger")
    print(f"merged {len(files)} file(s), {len(trajectories)} trajectories -> {merged.path}")
    print(f"accepted (passed): {sum(t.passed for t in trajectories)} / planned {int(plan['target_rows'].sum())}")
    _print_ledger(led)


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
            s.add_argument("--per-task", type=int, default=None,
                           help="scenarios per task family (overrides catalog target_rows)")
            s.add_argument("--budget", type=int, default=None,
                           help="total scenarios, spread evenly across the selected task families")
            s.add_argument("--limit", type=int, default=None,
                           help="cap on scenarios per task family (applied after the plan)")
            s.add_argument("--out", default="ext/out")
            s.add_argument("--shard", default=None,
                           help="run only shard i of N, as 'i/N' (0-based); e.g. a Slurm array index")
            s.add_argument("--fresh", action="store_true",
                           help="discard this shard's existing checkpoint instead of resuming")
            s.add_argument("--no-retry-errors", action="store_true",
                           help="on resume, do not re-run scenarios that failed with gen_error/judge_error")
            s.add_argument("--sgl-model", choices=["offline", "llm"], default="offline",
                           help="SGL generation backend: 'offline' stub (default) or a live 'llm' endpoint")
            s.add_argument("--sgl-endpoint", default=None,
                           help="OpenAI-compatible base URL (default: $LLM_ENDPOINT)")
            s.add_argument("--sgl-model-name", default=None,
                           help="model id served at the endpoint (default: $LLM_MODEL)")
            s.add_argument("--judge-model", choices=["none", "llm"], default="none",
                           help="rubric grader: 'none' (non-empty = pass) or a live 'llm' judge")
            s.add_argument("--judge-endpoint", default=None,
                           help="judge base URL (default: same as --sgl-endpoint / $LLM_ENDPOINT)")
            s.add_argument("--judge-model-name", default=None,
                           help="judge model name (default: same as SGL model)")
            s.add_argument("--pass-threshold", type=float, default=0.7,
                           help="rubric reward in [0,1] needed to count a row as passed")
            s.add_argument("--concurrency", type=int, default=1,
                           help="parallel in-flight engine calls (I/O-bound; try 4-16 for a live endpoint)")
        s.set_defaults(fn=fn)

    m = sub.add_parser("merge", help="combine sharded outputs in --out into one set + ledger")
    m.add_argument("--out", required=True, help="the --out directory the shards wrote to")
    m.add_argument("--dest", default=None, help="where to write the merged result (default: OUT/merged)")
    m.set_defaults(fn=cmd_merge)

    args = p.parse_args()
    try:
        args.fn(args)
    except ModelConfigError as exc:
        raise SystemExit(f"error: {exc}") from None


if __name__ == "__main__":
    main()
