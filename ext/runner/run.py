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
import json
import os
import shutil
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import pandas as pd

from ext.catalog.compile import compile_catalog, validate
from ext.core import env_gen, task_gen
from ext.core import ledger as ledger_mod
from ext.core.agent_adapter import EchoPolicy, LoopPolicy, Policy
from ext.core.classify import Classifier
from ext.core.dedup import mark_near_duplicates
from ext.core.env_contract import EnvAdapter
from ext.core.facets import load_facets
from ext.core.prompt_synthesis import DEFAULT_SYSTEM
from ext.core.router import route
from ext.core.rubric import JUDGE_SYSTEM, apply_grade, grade_conversation, grade_rubric
from ext.core.sampler import expand, plan_targets, shard_of
from ext.core.task_gen import PROPOSER_SYSTEM
from ext.core.trajectory import Trajectory
from ext.engines.agt import run_agt
from ext.engines.llm_model import ModelConfigError, make_llm_chat_fn, make_llm_model_fn
from ext.engines.mlt import run_mlt, transcript_text
from ext.engines.sgl import run_sgl
from ext.envs.benchmark_env import BenchmarkEnv
from ext.envs.code_tasks import CodegenEnv, TranslateEnv, TranspileEnv
from ext.envs.mock_echo import MockEchoEnv
from ext.envs.patch_env import PatchTaskEnv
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


def _run_config(args: argparse.Namespace, facet_spec: dict) -> dict:
    """Settings that change what a not-yet-run scenario would produce.

    Stored per --out directory; resuming (or adding shards) with different settings
    would silently mix two different datasets, so it is refused.
    """
    model_name = args.sgl_model_name or os.environ.get("LLM_MODEL", "")
    judge_name = args.judge_model_name or model_name
    return {
        "facets": facet_spec,
        "sgl_model": args.sgl_model,
        "sgl_model_name": model_name if args.sgl_model == "llm" else "",
        "judge_model": args.judge_model,
        "judge_model_name": judge_name if args.judge_model == "llm" else "",
        "pass_threshold": args.pass_threshold if args.judge_model == "llm" else None,
        "agent": args.agent,
        "agent_model": os.environ.get("LLM_MODEL", "") if args.agent == "loop" else "",
        "agent_timeout": args.agent_timeout if args.agent == "loop" else None,
        "mlt_model": args.mlt_model,
        "mlt_max_turns": args.mlt_max_turns if args.mlt_model == "llm" else None,
        "user_model_name": (args.user_model_name or model_name) if args.mlt_model == "llm" else "",
    }


# Environment adapters that a catalog row can name in its ``env`` column.
ENV_ADAPTERS = {"patch": PatchTaskEnv, "bench": BenchmarkEnv,
                "codegen": CodegenEnv, "translate": TranslateEnv, "transpile": TranspileEnv}


def _env_specs(df: pd.DataFrame) -> list[str]:
    """Distinct non-empty ``env`` values of the agentic rows in the plan."""
    if "env" not in df.columns:
        return []
    agt = df[df["engine"].astype(str) == "agt"]
    vals = agt["env"].fillna("").astype(str).str.strip()
    return sorted({v for v in vals if v and v.lower() != "nan"})


def _build_envs(df: pd.DataFrame, workspace_root: str | None) -> dict[str, EnvAdapter]:
    """Instantiate every environment the plan needs, failing fast on bad catalog values."""
    envs: dict[str, EnvAdapter] = {}
    problems = []
    for spec in _env_specs(df):
        name, _, arg = spec.partition(":")
        cls = ENV_ADAPTERS.get(name.strip())
        if cls is None:
            problems.append(f"{spec!r}: unknown environment {name!r} (known: {sorted(ENV_ADAPTERS)})")
            continue
        try:
            envs[spec] = cls(arg.strip(), workspace_root=workspace_root)
        except ValueError as exc:
            problems.append(f"{spec!r}: {exc}")
    if problems:
        raise SystemExit("error: bad env values in the catalog:\n  " + "\n  ".join(problems))
    return envs


def _check_run_config(out: Path, config: dict, overwrite: bool, has_records: bool) -> None:
    path = out / "run_config.json"
    if not path.exists() and has_records and not overwrite:
        raise SystemExit(
            f"error: {out} has records from before settings were tracked, so it is unknown what "
            "produced them. Use a new --out directory, or --fresh to start this shard over."
        )
    if path.exists() and not overwrite:
        previous = json.loads(path.read_text())
        changed = sorted(k for k in set(previous) | set(config) if previous.get(k) != config.get(k))
        if changed:
            raise SystemExit(
                f"error: {out} was generated with different settings ({', '.join(changed)}). "
                "Resuming would mix two datasets. Use a new --out directory, or --fresh to "
                "discard this shard's checkpoint and adopt the new settings."
            )
        return
    tmp = out / f".run_config.{os.getpid()}.json"
    tmp.write_text(json.dumps(config, indent=2, sort_keys=True))
    os.replace(tmp, path)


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
    try:
        facet_spec = load_facets(args.facets)
    except (OSError, ValueError) as exc:
        raise SystemExit(f"error: bad --facets {args.facets!r}: {exc}") from None
    _check_run_config(
        out, _run_config(args, facet_spec), overwrite=args.fresh, has_records=bool(store.load())
    )
    _write_plan(df, out)

    all_scenarios = [
        s for s in expand(df, facets=facet_spec) if shard_of(s.scenario_id, shard_total) == shard_index
    ]
    retry = set() if args.no_retry_errors else set(DEFAULT_RETRY_TIERS)
    if args.retry_truncated > 0:
        retry.add("truncated")
    retry = frozenset(retry)
    done = store.done_ids(retry)
    todo = [s for s in all_scenarios if s.scenario_id not in done]
    print(
        f"plan: {len(df)} task families, {int(df['target_rows'].sum())} scenarios total"
        + (f"; shard {shard_index}/{shard_total} owns {len(all_scenarios)}" if shard_total > 1 else "")
        + f"; already done {len(all_scenarios) - len(todo)}; to run {len(todo)}",
        flush=True,
    )

    mock_env = MockEchoEnv()
    envs = _build_envs(df, args.workspace_root)
    policy: Policy = EchoPolicy()
    if args.agent == "loop" and envs:
        if os.environ.get("DATAGEN_SANDBOXED") != "1" and not args.allow_host_execution:
            raise SystemExit(
                "error: --agent loop runs LLM-written shell commands. Run it inside the agent "
                "container (ext/runner/run_in_agent_container.sh sets DATAGEN_SANDBOXED=1), or pass "
                "--allow-host-execution if you really intend to run it on this machine."
            )
        try:
            policy = LoopPolicy(loop_bin=args.loop_bin, timeout=args.agent_timeout)
        except ValueError as exc:
            raise SystemExit(f"error: {exc}") from None
    classifier = Classifier(registry)
    rowmap = df.set_index("id").to_dict(orient="index")

    # SGL model: offline stub (default) or a live OpenAI-compatible LLM endpoint.
    sgl_model_fn = None
    if getattr(args, "sgl_model", "offline") == "llm":
        sgl_model_fn = make_llm_model_fn(
            endpoint=args.sgl_endpoint, model=args.sgl_model_name, system=DEFAULT_SYSTEM
        )

    # MLT: offline placeholder (default) or a live conversation between the assistant
    # model and an LLM-simulated user (optionally a different model).
    mlt_assistant_fn = mlt_user_fn = None
    if getattr(args, "mlt_model", "offline") == "llm":
        mlt_assistant_fn = make_llm_chat_fn(endpoint=args.sgl_endpoint, model=args.sgl_model_name)
        mlt_user_fn = make_llm_chat_fn(
            endpoint=args.user_endpoint or args.sgl_endpoint,
            model=args.user_model_name or args.sgl_model_name,
            temperature=0.9,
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
            env_spec = str(r.get("env") or "").strip()
            env = envs.get(env_spec)
            real = env is not None and isinstance(policy, LoopPolicy)
            traj = run_agt(
                scenario,
                env or mock_env,
                policy=policy if env is not None else EchoPolicy(),
                max_steps=40,
                authorization=args.authorization,
            )
            traj.meta["env"] = env_spec or "mock"
            if not real:
                # Placeholder path (mock env and/or scripted agent): never training data.
                traj.passed, traj.reward, traj.tier = False, 0.0, "stub"
                traj.meta["stub"] = True
            return classifier.label(traj)
        if rt.engine == "mlt":
            if mlt_assistant_fn is None:
                # Offline placeholder (canned dialogue): never training data.
                traj = run_mlt(scenario)
                traj.passed, traj.reward, traj.tier = False, 0.0, "stub"
                traj.meta["stub"] = True
                traj.meta["facets"] = scenario.inputs.get("facets", {})
                return classifier.label(traj)
            traj = run_mlt(scenario, mlt_assistant_fn, mlt_user_fn, max_turns=args.mlt_max_turns,
                           retry_truncated=args.retry_truncated)
            traj.meta["facets"] = scenario.inputs.get("facets", {})
            if judge_fn is not None and rt.grader == "rubric" and traj.passed:
                grade = grade_conversation(
                    traj, traj.meta["brief"], transcript_text(traj.turns), judge_fn, threshold=args.pass_threshold
                )
                traj = apply_grade(traj, grade)
            return classifier.label(traj)
        else:
            traj = run_sgl(
                scenario, grader=rt.grader, model_fn=sgl_model_fn, retry_truncated=args.retry_truncated
            )
        traj.meta["facets"] = scenario.inputs.get("facets", {})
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


def cmd_dedup(args: argparse.Namespace) -> None:
    """Mark near-duplicate accepted answers within each task family."""
    out = Path(args.out)
    if args.input:
        source = Path(args.input)
    elif (out / "merged" / "trajectories.jsonl").exists():
        source = out / "merged" / "trajectories.jsonl"
    else:
        source = out / "trajectories.jsonl"
    if not source.exists():
        raise SystemExit(f"error: {source} not found (run generate/merge first, or pass --input)")
    trajectories = [Trajectory.from_dict(r) for r in TrajectoryStore(source).load().values()]
    before = sum(t.passed for t in trajectories)
    kept, dropped = mark_near_duplicates(trajectories, threshold=args.threshold)

    dest = Path(args.dest) if args.dest else out / "dedup"
    store = TrajectoryStore(dest / "trajectories.jsonl")
    store.reset()
    for t in trajectories:
        store.append(t)
    plan_path = out / "plan.parquet"
    if plan_path.exists():
        led = ledger_mod.rollup(pd.read_parquet(plan_path), trajectories)
        ledger_mod.write(led, dest / "ledger")
    print(f"input {source}: {len(trajectories)} trajectories, {before} accepted")
    print(f"near-duplicates (similarity >= {args.threshold}): {len(dropped)} dropped, {len(kept)} kept")
    print(f"-> {store.path}")
    for t in dropped[:5]:
        print(f"  {t.scenario_id} ({t.id}) ~ {t.meta['duplicate_of']} sim={t.meta['similarity']}")


def cmd_propose_tasks(args: argparse.Namespace) -> None:
    """Ask the LLM for new task families per taxonomy group; write them for review."""
    registry = pd.read_parquet(args.registry)
    model_fn = make_llm_model_fn(
        endpoint=args.llm_endpoint, model=args.llm_model_name, system=PROPOSER_SYSTEM, temperature=0.9
    )
    groups = args.group or None
    df = task_gen.propose(
        registry, args.group_by, args.per_group, model_fn,
        groups=groups, concurrency=args.concurrency, similarity=args.similarity,
    )
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    df.to_csv(out / "proposals.csv", index=False)
    df.to_json(out / "proposals.jsonl", orient="records", lines=True, force_ascii=False)
    counts = df["status"].value_counts().to_dict() if len(df) else {}
    print(f"proposals: {counts} -> {out / 'proposals.csv'}")
    for r in df[df["status"] != "proposed"].head(8).to_dict("records"):
        print(f"  {r['status']}: [{r['group']}] {r['reason']}")
    print("Review the CSV: set approved=yes on rows to keep, then run accept-tasks.")


def cmd_accept_tasks(args: argparse.Namespace) -> None:
    """Append reviewed, approved proposals to a registry (written to --out)."""
    registry = pd.read_parquet(args.registry)
    reviewed = pd.read_csv(args.proposals, dtype=str, keep_default_na=False)
    new_registry, added = task_gen.accept(registry, reviewed, accept_all=args.all)
    out = Path(args.out).with_suffix(".parquet")
    if out.resolve() == Path(args.registry).resolve():
        raise SystemExit("error: --out must differ from --registry (keep the original until you are happy)")
    out.parent.mkdir(parents=True, exist_ok=True)
    new_registry.to_parquet(out, index=False)
    problems = validate(new_registry)
    print(f"added {added} task families: {len(registry)} -> {len(new_registry)} -> {out}")
    print("validation:", "OK" if not problems else problems)


def cmd_synth_tasks(args: argparse.Namespace) -> None:
    """Generate new defend tasks with an LLM and validate each; admit only the ones that work."""
    if os.environ.get("DATAGEN_SANDBOXED") != "1" and not args.allow_host_execution:
        raise SystemExit(
            "error: synth-tasks builds and runs model-written code. Run it inside the agent container "
            "(ext/runner/run_in_agent_container.sh sets DATAGEN_SANDBOXED=1), or pass --allow-host-execution."
        )
    try:
        model_fn = make_llm_model_fn(endpoint=args.llm_endpoint, model=args.llm_model_name,
                                     system=env_gen.GENERATOR_SYSTEM, temperature=0.9,
                                     max_tokens=args.max_tokens)
    except ModelConfigError as exc:
        raise SystemExit(f"error: {exc}") from None

    out = Path(args.out)
    candidates = out / "candidates"
    admitted_dir = out / "admitted"
    candidates.mkdir(parents=True, exist_ok=True)
    admitted_dir.mkdir(parents=True, exist_ok=True)
    workspace_root = Path(args.workspace_root or os.environ.get("DATAGEN_WORKSPACE", "/tmp")) / "env-gen"
    workspace_root.mkdir(parents=True, exist_ok=True)

    cwes = args.cwe or ["CWE-22"]
    languages = args.language or ["python"]
    jobs = [(c, lang, i) for c in cwes for lang in languages for i in range(args.per_combo)]
    manifest = out / "manifest.jsonl"
    admitted = 0

    def _run(job):
        cwe, lang, _ = job
        return env_gen.generate_one(model_fn, cwe, lang, candidates, workspace_root, theme=args.theme)

    with manifest.open("w", encoding="utf-8") as mf:
        with ThreadPoolExecutor(max_workers=max(1, args.concurrency)) as pool:
            for i, verdict in enumerate(pool.map(_run, jobs), 1):
                mf.write(json.dumps(verdict, ensure_ascii=False) + "\n")
                mf.flush()
                mark = "ADMIT" if verdict.get("admit") else "reject"
                print(f"  [{i}/{len(jobs)}] {mark} {verdict.get('name') or '-'} ({verdict['cwe']}/{verdict['language']})"
                      + ("" if verdict.get("admit") else f": {verdict.get('reason')}"), flush=True)
                if verdict.get("admit"):
                    name = verdict["name"]
                    dest = admitted_dir / name
                    if dest.exists():
                        shutil.rmtree(dest)
                    shutil.copytree(candidates / name, dest)
                    admitted += 1
    print(f"admitted {admitted}/{len(jobs)} -> {admitted_dir}  (manifest: {manifest})")
    print("Review the admitted bundles, then: accept-envs --admitted "
          f"{admitted_dir} --dest ext/envs/defend_tasks")


def cmd_accept_envs(args: argparse.Namespace) -> None:
    """Copy reviewed, validated synthetic defend tasks into a defend_tasks directory."""
    admitted = Path(args.admitted)
    dest = Path(args.dest)
    dest.mkdir(parents=True, exist_ok=True)
    names = [args.name] if args.name else sorted(p.name for p in admitted.iterdir() if (p / "task.json").is_file())
    copied = []
    for name in names:
        src = admitted / name
        if not (src / "task.json").is_file():
            raise SystemExit(f"error: {src} is not a task bundle")
        target = dest / name
        if target.exists() and not args.force:
            print(f"  skip {name}: already exists in {dest} (use --force to replace)")
            continue
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(src, target)
        copied.append(name)
    print(f"copied {len(copied)} task(s) into {dest}: {copied}")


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
            s.add_argument("--mlt-model", choices=["offline", "llm"], default="offline",
                           help="multi-turn rows: 'offline' placeholder (default) or live 'llm' conversations")
            s.add_argument("--mlt-max-turns", type=int, default=6, help="max assistant turns per conversation")
            s.add_argument("--user-endpoint", default=None,
                           help="simulated-user LLM base URL (default: same as the assistant)")
            s.add_argument("--user-model-name", default=None,
                           help="simulated-user model (default: same as the assistant)")
            s.add_argument("--agent", choices=["echo", "loop"], default="echo",
                           help="agentic rows: 'echo' scripted placeholder (default) or the real 'loop' agent")
            s.add_argument("--loop-bin", default=None, help="path to the loop binary (default: $LOOP_BIN)")
            s.add_argument("--agent-timeout", type=int, default=1800, help="seconds per agent episode")
            s.add_argument("--workspace-root", default=None,
                           help="where episode workspaces are created (default: $DATAGEN_WORKSPACE or /workspace)")
            s.add_argument("--allow-host-execution", action="store_true",
                           help="allow --agent loop outside the agent container (it runs LLM-written commands)")
            s.add_argument("--authorization", default=None,
                           help="engagement id required by environments that need authorization")
            s.add_argument("--facets", default="default",
                           help="per-variant specifics: 'default', 'none', or a JSON facet-spec path")
            s.add_argument("--retry-truncated", type=int, default=1,
                           help="re-attempt an answer cut off by the token budget up to N times "
                                "(also re-run truncated rows on resume when N > 0); 0 disables")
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

    d = sub.add_parser("dedup", help="mark near-duplicate accepted answers within each task family")
    d.add_argument("--out", required=True, help="a generate --out directory")
    d.add_argument("--input", default=None, help="trajectories file (default: OUT/merged or OUT/trajectories.jsonl)")
    d.add_argument("--dest", default=None, help="where to write the result (default: OUT/dedup)")
    d.add_argument("--threshold", type=float, default=0.7, help="Jaccard similarity at or above which an answer is a near-duplicate")
    d.set_defaults(fn=cmd_dedup)

    pt = sub.add_parser("propose-tasks", help="LLM proposes new task families per taxonomy group (for review)")
    pt.add_argument("--registry", required=True)
    pt.add_argument("--group-by", required=True, help="label column that defines a group, e.g. area_code")
    pt.add_argument("--group", action="append", help="only these group values (repeatable); default: all")
    pt.add_argument("--per-group", type=int, default=5, help="proposals requested per group")
    pt.add_argument("--similarity", type=float, default=0.5, help="reject proposals at/above this similarity to an existing task")
    pt.add_argument("--out", required=True, help="directory for proposals.csv / proposals.jsonl")
    pt.add_argument("--llm-endpoint", default=None, help="OpenAI-compatible base URL (default: $LLM_ENDPOINT)")
    pt.add_argument("--llm-model-name", default=None, help="model id (default: $LLM_MODEL)")
    pt.add_argument("--concurrency", type=int, default=4)
    pt.set_defaults(fn=cmd_propose_tasks)

    at = sub.add_parser("accept-tasks", help="append approved proposals to a new registry")
    at.add_argument("--registry", required=True)
    at.add_argument("--proposals", required=True, help="the reviewed proposals.csv")
    at.add_argument("--out", required=True, help="new registry path (must differ from --registry)")
    at.add_argument("--all", action="store_true", help="accept every valid proposal without the approved column")
    at.set_defaults(fn=cmd_accept_tasks)

    st = sub.add_parser("synth-tasks", help="LLM generates new DEFEND tasks; each is validated before admission")
    st.add_argument("--cwe", action="append", help="weakness to target, e.g. CWE-22 (repeatable)")
    st.add_argument("--language", action="append", help="python or c (repeatable)")
    st.add_argument("--theme", default=None, help="optional setting/domain hint for the component")
    st.add_argument("--per-combo", type=int, default=1, help="candidates per (cwe, language)")
    st.add_argument("--out", required=True, help="review directory for candidates / manifest / admitted")
    st.add_argument("--workspace-root", default=None, help="scratch for validation builds (default: $DATAGEN_WORKSPACE or /tmp)")
    st.add_argument("--llm-endpoint", default=None, help="OpenAI-compatible base URL (default: $LLM_ENDPOINT)")
    st.add_argument("--llm-model-name", default=None, help="model id (default: $LLM_MODEL)")
    st.add_argument("--max-tokens", type=int, default=32768,
                    help="generation budget; must cover a reasoning model's hidden trace AND the "
                         "full 4-file JSON bundle, or the JSON is truncated and nothing parses")
    st.add_argument("--concurrency", type=int, default=2)
    st.add_argument("--allow-host-execution", action="store_true",
                    help="allow synth-tasks outside the agent container (it builds and runs generated code)")
    st.set_defaults(fn=cmd_synth_tasks)

    ae = sub.add_parser("accept-envs", help="copy reviewed, validated synthetic defend tasks into defend_tasks/")
    ae.add_argument("--admitted", required=True, help="the synth-tasks admitted/ directory")
    ae.add_argument("--dest", default="ext/envs/defend_tasks", help="destination defend_tasks directory")
    ae.add_argument("--name", default=None, help="accept only this task (default: all admitted)")
    ae.add_argument("--force", action="store_true", help="replace a task of the same name")
    ae.set_defaults(fn=cmd_accept_envs)

    args = p.parse_args()
    try:
        args.fn(args)
    except ModelConfigError as exc:
        raise SystemExit(f"error: {exc}") from None


if __name__ == "__main__":
    main()
