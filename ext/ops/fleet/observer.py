# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Slurm fleet observer: read-only snapshot of idle capacity, with a streak counter.

Each tick reads ``sinfo`` (and, where helpful, ``squeue``) and classifies every
H100 node against configurable filters -- partitions, excludes, drained/down,
nodes we already hold, nodes someone else is pending on. Idle candidates get a
running streak that increments by one per tick and resets whenever a node
stops being an idle candidate. A node becomes DEPLOY-READY once its streak
reaches ``--min-streak`` (default 2, i.e. "still idle 30 minutes later").

This process **never submits jobs, cancels jobs, or touches the cluster**.
Its output is a decision report and ``fleet_state.json`` that a human reads
(or feeds into the monitor dashboard). Deploying is a separate step that a
person runs by hand -- the observer prints the exact ``sbatch`` command.

    python3 -m ext.ops.fleet.observer                    # one snapshot
    python3 -m ext.ops.fleet.observer --watch 1800       # every 30 min
    python3 -m ext.ops.fleet.observer --config ext/ops/fleet/fleet.toml
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
DEFAULT_STATE = REPO / "ext/out/fleet/fleet_state.json"
DEFAULT_CONFIG = REPO / "ext/ops/fleet/fleet.toml"

# Node states Slurm reports. "idle" is the only one we treat as a candidate.
# "mixed" means partially allocated; we do NOT treat it as free because another
# user's job already lives there.
_FREE_STATES = {"idle"}
_UNUSABLE_STATES = {"drained", "drain", "down", "fail", "failing", "not_responding",
                    "maint", "reserved", "unknown", "planned"}


def _now_iso() -> str:
    return datetime.now(UTC).astimezone().isoformat(timespec="seconds")


@dataclass
class FleetConfig:
    """Everything the observer needs. Edit fleet.toml (or pass flags) to change."""

    partitions: list[str] = field(default_factory=lambda: ["defq"])
    gres_match: str = "gpu:h100"          # only count nodes with this gres prefix
    exclude_nodes: list[str] = field(default_factory=list)
    min_streak: int = 2                   # ticks a node must be idle to be ready
    max_hold_nodes: int = 1               # ceiling on nodes WE would hold
    managed_prefix: str = "dgfleet-"      # job-name prefix for jobs we own
    courtesy: bool = True                 # step aside if others queued on partition
    quarantine_hours: int = 24
    serving_template: str = "ext/runner/slurm/serve_deepseek_v4_1node.sbatch"
    serving_time_limit: str = "6:00:00"   # pass to sbatch --time; cap our hold


def load_config(path: Path | None) -> FleetConfig:
    if not path or not path.is_file():
        return FleetConfig()
    # tiny TOML: we only need key = value and lists; avoid an import on 3.10.
    cfg = FleetConfig()
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip()
        val = val.strip()
        if val.startswith("[") and val.endswith("]"):
            items = [v.strip().strip('"').strip("'") for v in val[1:-1].split(",") if v.strip()]
            setattr(cfg, key, items)
        elif val.lower() in ("true", "false"):
            setattr(cfg, key, val.lower() == "true")
        elif val.isdigit():
            setattr(cfg, key, int(val))
        else:
            setattr(cfg, key, val.strip('"').strip("'"))
    return cfg


# ---------------------------------------------------------- slurm readers
def _slurm_ok() -> tuple[bool, str]:
    which = subprocess.run(["bash", "-lc", "module load slurm 2>/dev/null; command -v sinfo"],
                           capture_output=True, text=True, timeout=10)
    path = which.stdout.strip()
    return bool(path), path or which.stderr.strip()


def _run_slurm(cmd: str) -> tuple[int, str]:
    r = subprocess.run(["bash", "-lc", f"module load slurm 2>/dev/null; {cmd}"],
                       capture_output=True, text=True, timeout=30)
    return r.returncode, (r.stdout if r.returncode == 0 else (r.stdout + r.stderr))


def read_sinfo(cfg: FleetConfig) -> list[dict[str, Any]]:
    """One record per (partition, node). Fields: name, state, gres, partition, reason."""
    parts = ",".join(cfg.partitions)
    rc, out = _run_slurm(f"sinfo -h -N -p {parts} -o '%N|%T|%G|%P|%E'")
    if rc != 0:
        return []
    nodes: list[dict[str, Any]] = []
    for line in out.splitlines():
        name, state, gres, part, reason = (line.split("|", 4) + ["", "", "", "", ""])[:5]
        if not name:
            continue
        nodes.append({"name": name, "state": state.strip().lower(),
                      "gres": gres.strip(), "partition": part.strip().rstrip("*"),
                      "reason": reason.strip()})
    return nodes


def read_squeue_pending(cfg: FleetConfig) -> dict[str, int]:
    """Who else is waiting? Returns {user: pending_count} on the configured partitions."""
    parts = ",".join(cfg.partitions)
    rc, out = _run_slurm(f"squeue -h -t PD -p {parts} -o '%u'")
    if rc != 0:
        return {}
    counts: dict[str, int] = {}
    for u in out.split():
        counts[u] = counts.get(u, 0) + 1
    return counts


def read_my_jobs(cfg: FleetConfig) -> list[dict[str, Any]]:
    """My running jobs that match our managed prefix (so we can see what we hold)."""
    me = os.environ.get("USER", "")
    rc, out = _run_slurm(f"squeue -u {me} -h -o '%i|%j|%T|%M|%N'")
    jobs: list[dict[str, Any]] = []
    if rc != 0:
        return jobs
    for line in out.splitlines():
        jid, name, state, _runtime, nodes = (line.split("|", 4) + [""] * 5)[:5]
        if not jid:
            continue
        jobs.append({"jobid": jid, "name": name, "state": state, "nodes": nodes,
                     "managed": name.startswith(cfg.managed_prefix)})
    return jobs


# ---------------------------------------------------------- classification + streaks
def classify_node(n: dict[str, Any], cfg: FleetConfig, held: set[str]) -> str:
    """One of: free | mixed | unusable | excluded | held | wrong_gres."""
    if n["name"] in cfg.exclude_nodes:
        return "excluded"
    if n["name"] in held:
        return "held"
    if not n["gres"].startswith(cfg.gres_match):
        return "wrong_gres"
    if n["state"] in _FREE_STATES:
        return "free"
    if n["state"] == "mixed":
        return "mixed"
    if n["state"] in _UNUSABLE_STATES:
        return "unusable"
    return "unusable"


def update_streaks(prev: dict[str, Any], free_nodes: list[str], now: str) -> dict[str, Any]:
    """Increment streak for each node still free; reset the rest."""
    old_streaks: dict[str, dict[str, Any]] = prev.get("streaks", {}) if prev else {}
    new: dict[str, dict[str, Any]] = {}
    for name in free_nodes:
        prior = old_streaks.get(name, {"count": 0, "first_seen": now})
        new[name] = {"count": int(prior.get("count", 0)) + 1,
                     "first_seen": prior.get("first_seen", now),
                     "last_seen": now}
    return new


def apply_quarantine(prev: dict[str, Any], now_ts: float, hours: int) -> dict[str, float]:
    """Drop expired quarantines; keep the rest."""
    q = prev.get("quarantine", {}) if prev else {}
    kept: dict[str, float] = {}
    for name, since in q.items():
        try:
            if (now_ts - float(since)) < hours * 3600:
                kept[name] = float(since)
        except (ValueError, TypeError):
            continue
    return kept


# ---------------------------------------------------------- snapshot
def collect(cfg: FleetConfig, state_path: Path) -> dict[str, Any]:
    now_iso = _now_iso()
    now_ts = time.time()
    prev: dict[str, Any] = {}
    if state_path.is_file():
        try:
            prev = json.loads(state_path.read_text())
        except json.JSONDecodeError:
            prev = {}

    ok, sinfo_path = _slurm_ok()
    if not ok:
        return {"tick_at": now_iso, "host": socket.gethostname(),
                "error": f"sinfo not reachable from this host ({sinfo_path!r}); "
                         "run on the Slurm login node", "config": asdict(cfg)}

    nodes = read_sinfo(cfg)
    my_jobs = read_my_jobs(cfg)
    pending = read_squeue_pending(cfg)

    held_nodes: set[str] = set()
    for j in my_jobs:
        if j["managed"] and j["nodes"]:
            held_nodes.update(_expand(j["nodes"]))
    quarantine = apply_quarantine(prev, now_ts, cfg.quarantine_hours)

    classified = {"free": [], "mixed": [], "unusable": [],
                  "excluded": [], "held": [], "wrong_gres": [], "quarantined": []}
    for n in nodes:
        if n["name"] in quarantine:
            classified["quarantined"].append(n)
            continue
        classified[classify_node(n, cfg, held_nodes)].append(n)

    free_names = [n["name"] for n in classified["free"]]
    streaks = update_streaks(prev, free_names, now_iso)

    other_users_pending = sum(c for u, c in pending.items() if u != os.environ.get("USER", ""))
    courtesy_block = cfg.courtesy and other_users_pending > 0
    held_count = len(held_nodes)
    room = max(0, cfg.max_hold_nodes - held_count)

    ready = [name for name, s in streaks.items()
             if s["count"] >= cfg.min_streak][:room if not courtesy_block else 0]

    decision = _decide(ready, courtesy_block, other_users_pending, held_count, cfg)

    snap = {
        "tick_at": now_iso,
        "host": socket.gethostname(),
        "config": asdict(cfg),
        "nodes_by_class": {k: [n["name"] for n in v] for k, v in classified.items()},
        "unusable_reasons": {n["name"]: n["reason"] for n in classified["unusable"] if n["reason"]},
        "streaks": streaks,
        "quarantine": quarantine,
        "held_nodes": sorted(held_nodes),
        "held_jobs": [j for j in my_jobs if j["managed"]],
        "other_users_pending": other_users_pending,
        "deploy_ready_nodes": ready,
        "decision": decision,
    }
    return snap


def _expand(nodelist: str) -> list[str]:
    """Expand a Slurm nodelist like 'soketlab-slurm[009,128-129]' -- best effort."""
    rc, out = _run_slurm(f"scontrol show hostnames '{nodelist}'")
    if rc == 0 and out.strip():
        return [x for x in out.split() if x]
    return [nodelist] if nodelist else []


def _decide(ready: list[str], courtesy_block: bool, others_pending: int,
            held: int, cfg: FleetConfig) -> dict[str, Any]:
    if courtesy_block:
        return {"action": "hold", "reason": f"{others_pending} job(s) pending from other users; "
                                           "courtesy mode is on, standing down"}
    if held >= cfg.max_hold_nodes:
        return {"action": "hold", "reason": f"already holding {held} node(s) "
                                           f"(max_hold_nodes={cfg.max_hold_nodes})"}
    if not ready:
        return {"action": "wait", "reason": "no node has reached min_streak yet"}
    n = ready[0]
    tmpl = REPO / cfg.serving_template
    sbatch_hint = (f"sbatch --job-name={cfg.managed_prefix}deepseek-v4 "
                   f"--nodelist={n} --time={cfg.serving_time_limit} "
                   f"{tmpl}" if tmpl.exists() else
                   f"# missing serving template at {tmpl}")
    return {"action": "ready_to_deploy",
            "reason": f"{n} has been idle for enough ticks",
            "target_node": n,
            "run_this_yourself": sbatch_hint}


# ---------------------------------------------------------- output + CLI
def render(snap: dict[str, Any]) -> str:
    if "error" in snap:
        return f"[{snap['tick_at']}] ERROR: {snap['error']}"
    L = [f"[{snap['tick_at']}] host={snap['host']}"]
    cls = snap["nodes_by_class"]
    L.append(f"  free: {len(cls['free'])}  mixed: {len(cls['mixed'])}  "
             f"unusable: {len(cls['unusable'])}  held(us): {len(snap['held_nodes'])}  "
             f"quarantined: {len(cls['quarantined'])}  excluded: {len(cls['excluded'])}")
    L.append(f"  others_pending: {snap['other_users_pending']}  "
             f"ready_streak_>=_{snap['config']['min_streak']}: "
             f"{sum(1 for s in snap['streaks'].values() if s['count'] >= snap['config']['min_streak'])}")
    if snap["held_jobs"]:
        for j in snap["held_jobs"]:
            L.append(f"  held: {j['jobid']} {j['name']} on {j['nodes']} [{j['state']}]")
    for name, s in sorted(snap["streaks"].items(), key=lambda kv: -kv[1]["count"]):
        if s["count"] >= 1:
            L.append(f"  streak: {name:<30} ticks_idle={s['count']}  first_seen={s['first_seen']}")
    d = snap["decision"]
    L.append(f"  DECISION: {d['action']} -- {d['reason']}")
    if d.get("run_this_yourself"):
        L.append(f"  YOU RUN:  {d['run_this_yourself']}")
    return "\n".join(L)


def save(state_path: Path, snap: dict[str, Any]) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_path.with_suffix(state_path.suffix + ".tmp")
    tmp.write_text(json.dumps(snap, indent=2))
    os.replace(tmp, state_path)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--config", default=str(DEFAULT_CONFIG))
    ap.add_argument("--state", default=str(DEFAULT_STATE))
    ap.add_argument("--watch", type=int, default=0, help="refresh every N seconds (0 = one shot)")
    ap.add_argument("--json", action="store_true", help="print the raw JSON snapshot instead of a summary")
    args = ap.parse_args()

    cfg = load_config(Path(args.config))
    state_path = Path(args.state)
    while True:
        snap = collect(cfg, state_path)
        save(state_path, snap)
        print(json.dumps(snap, indent=2) if args.json else render(snap))
        print(f"-> {state_path}\n")
        if not args.watch:
            return 0
        time.sleep(args.watch)


if __name__ == "__main__":
    sys.exit(main())
