# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""GPU health + memory monitor for the soket k8s cluster (and, when reachable, Slurm).

Two independent views, each best-effort:
  * hardware  - scrapes the cluster's DCGM exporter (per-GPU framebuffer MiB, util %,
                temperature, XID errors, and the pod occupying each GPU);
  * scheduling - kubectl: nvidia.com/gpu allocatable vs the sum of pod GPU requests per
                node, i.e. how many GPUs are free to schedule, plus node readiness/taints.

A GPU/node is flagged UNHEALTHY on: XID error, temperature over --temp-crit, NotReady
node, or a resource-pressure taint. Writes gpu_status.json + gpu_dashboard.html.

Slurm: this k8s login node has no Slurm client, so the Slurm view is off unless you
pass --slurm-ssh user@slurm-login (it runs `sinfo`/`squeue` there over SSH).

    python3 -m ext.ops.gpu_monitor
    python3 -m ext.ops.gpu_monitor --watch 1800         # every 30 min
    python3 -m ext.ops.gpu_monitor --slurm-ssh me@slurm-headnode
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import time
import urllib.request
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
DEFAULT_DCGM = "http://10.150.214.186:9400/metrics"  # nvidia-dcgm-exporter ClusterIP (gpu-operator)
DCGM_NS, DCGM_SVC, DCGM_PORT = "gpu-operator", "nvidia-dcgm-exporter", 9400
_LINE = re.compile(r"^(DCGM_FI_DEV_\w+)\{([^}]*)\}\s+([0-9.eE+-]+)")
_LABEL = re.compile(r'(\w+)="([^"]*)"')
WANT = {"DCGM_FI_DEV_FB_USED", "DCGM_FI_DEV_FB_FREE", "DCGM_FI_DEV_GPU_UTIL",
        "DCGM_FI_DEV_GPU_TEMP", "DCGM_FI_DEV_POWER_USAGE", "DCGM_FI_DEV_XID_ERRORS"}


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def dcgm_targets(url: str | None) -> list[str]:
    """DCGM scrape URLs. An explicit --dcgm-url wins; else resolve every exporter
    endpoint pod (the ClusterIP load-balances, so one scrape sees only one node)."""
    if url:
        return [url]
    try:
        r = subprocess.run(
            ["kubectl", "-n", DCGM_NS, "get", "endpoints", DCGM_SVC, "-o", "json"],
            capture_output=True, text=True, timeout=15,
        )
        data = json.loads(r.stdout)
        ips = [a["ip"] for s in data.get("subsets", []) for a in s.get("addresses", [])]
        if ips:
            return [f"http://{ip}:{DCGM_PORT}/metrics" for ip in ips]
    except Exception:  # noqa: BLE001
        pass
    return [DEFAULT_DCGM]  # fallback: at least sample one node via the ClusterIP


def scrape_dcgm(urls: list[str], timeout: int = 10) -> dict[tuple[str, str], dict[str, Any]]:
    """Return {(node, gpu): {metric: value, modelName, pod}} merged over all exporter URLs."""
    gpus: dict[tuple[str, str], dict[str, Any]] = defaultdict(dict)
    errors: list[str] = []
    for url in urls:
        try:
            with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310 (trusted cluster endpoint)
                text = resp.read().decode("utf-8", "replace")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{url}: {exc}")
            continue
        _parse_dcgm_text(text, gpus)
    if not gpus and errors:
        return {("__error__", ""): {"error": "; ".join(errors[:3])}}
    return gpus


def _parse_dcgm_text(text: str, gpus: dict[tuple[str, str], dict[str, Any]]) -> None:
    for line in text.splitlines():
        m = _LINE.match(line)
        if not m:
            continue
        metric, labelstr, value = m.group(1), m.group(2), m.group(3)
        if metric not in WANT:
            continue
        labels = dict(_LABEL.findall(labelstr))
        node = labels.get("Hostname", "?")
        gpu = labels.get("gpu", "?")
        rec = gpus[(node, gpu)]
        try:
            rec[metric] = float(value)
        except ValueError:
            rec[metric] = value
        rec.setdefault("modelName", labels.get("modelName", "?"))
        if labels.get("pod"):
            rec["pod"] = f"{labels.get('namespace', '')}/{labels['pod']}"


def scheduling_view() -> dict[str, Any]:
    """Per-node allocatable vs requested nvidia.com/gpu, node Ready + taints (kubectl)."""
    def kget(args: list[str]) -> dict[str, Any] | None:
        try:
            r = subprocess.run(["kubectl", *args, "-o", "json"], capture_output=True, text=True, timeout=20)
            return json.loads(r.stdout) if r.returncode == 0 else None
        except Exception:  # noqa: BLE001
            return None

    nodes = kget(["get", "nodes"])
    pods = kget(["get", "pods", "-A", "--field-selector=status.phase=Running"])
    if not nodes:
        return {"error": "kubectl get nodes failed"}
    out: dict[str, Any] = {}
    for n in nodes.get("items", []):
        name = n["metadata"]["name"]
        alloc = int(n.get("status", {}).get("allocatable", {}).get("nvidia.com/gpu", 0) or 0)
        if alloc == 0:
            continue
        ready = next((c["status"] for c in n.get("status", {}).get("conditions", [])
                      if c["type"] == "Ready"), "Unknown")
        taints = [t.get("key", "") for t in (n.get("spec", {}).get("taints") or [])]
        out[name] = {"gpu_allocatable": alloc, "gpu_requested": 0,
                     "ready": ready == "True", "taints": taints}
    for p in (pods or {}).get("items", []):
        node = p.get("spec", {}).get("nodeName")
        if node not in out:
            continue
        for c in p["spec"].get("containers", []):
            req = c.get("resources", {}).get("requests", {}).get("nvidia.com/gpu")
            if req:
                out[node]["gpu_requested"] += int(req)
    for v in out.values():
        v["gpu_free"] = max(0, v["gpu_allocatable"] - v["gpu_requested"])
    return out


def slurm_view(ssh: str | None) -> dict[str, Any]:
    """Slurm GPU view over SSH, if a target is given and reachable; else a reason."""
    if not ssh:
        return {"enabled": False, "reason": "no --slurm-ssh target (this node has no Slurm client)"}
    try:
        r = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", ssh,
             "sinfo -h -o '%n %G %t' 2>/dev/null; echo '---'; squeue -h -o '%i %u %b %T %N' 2>/dev/null | head -40"],
            capture_output=True, text=True, timeout=30,
        )
        if r.returncode != 0:
            return {"enabled": False, "reason": f"ssh/sinfo failed: {r.stderr.strip()[:120]}"}
        nodes_raw, _, jobs_raw = r.stdout.partition("---")
        return {"enabled": True, "target": ssh,
                "nodes": [ln for ln in nodes_raw.splitlines() if ln.strip()],
                "jobs": [ln for ln in jobs_raw.splitlines() if ln.strip()]}
    except Exception as exc:  # noqa: BLE001
        return {"enabled": False, "reason": f"ssh error: {exc}"}


def build(dcgm_url: str | None, slurm_ssh: str | None, temp_crit: float) -> dict[str, Any]:
    gpus = scrape_dcgm(dcgm_targets(dcgm_url))
    sched = scheduling_view()
    per_node: dict[str, dict[str, Any]] = defaultdict(lambda: {"gpus": [], "mem_used": 0.0, "mem_total": 0.0})
    health: list[str] = []
    dcgm_err = gpus.get(("__error__", ""))
    if dcgm_err:
        health.append(f"DCGM scrape failed: {dcgm_err['error']}")
        gpus = {}
    totals = {"gpus": 0, "mem_used_mib": 0.0, "mem_total_mib": 0.0, "util_sum": 0.0, "busy": 0}
    for (node, gpu), rec in sorted(gpus.items()):
        used = float(rec.get("DCGM_FI_DEV_FB_USED", 0) or 0)
        free = float(rec.get("DCGM_FI_DEV_FB_FREE", 0) or 0)
        util = float(rec.get("DCGM_FI_DEV_GPU_UTIL", 0) or 0)
        temp = float(rec.get("DCGM_FI_DEV_GPU_TEMP", 0) or 0)
        xid = float(rec.get("DCGM_FI_DEV_XID_ERRORS", 0) or 0)
        total = used + free
        entry = {"gpu": gpu, "model": rec.get("modelName", "?"), "mem_used_mib": used,
                 "mem_total_mib": total, "util_pct": util, "temp_c": temp,
                 "xid": xid, "pod": rec.get("pod", "")}
        per_node[node]["gpus"].append(entry)
        per_node[node]["mem_used"] += used
        per_node[node]["mem_total"] += total
        totals["gpus"] += 1
        totals["mem_used_mib"] += used
        totals["mem_total_mib"] += total
        totals["util_sum"] += util
        totals["busy"] += 1 if util > 5 else 0
        if xid > 0:
            health.append(f"{node} gpu{gpu}: XID error ({int(xid)})")
        if temp >= temp_crit:
            health.append(f"{node} gpu{gpu}: temp {int(temp)}C >= {int(temp_crit)}C")
    for node, info in sched.items() if isinstance(sched, dict) and "error" not in sched else []:
        if not info.get("ready", True):
            health.append(f"{node}: NotReady")
        for t in info.get("taints", []):
            if "pressure" in t or "unreachable" in t or "not-ready" in t:
                health.append(f"{node}: taint {t}")
    free_nodes = sorted(
        [n for n, v in sched.items() if v.get("gpu_free", 0) > 0]
    ) if isinstance(sched, dict) and "error" not in sched else []
    totals["gpu_free_slots"] = sum(v.get("gpu_free", 0) for v in sched.values()) if isinstance(sched, dict) and "error" not in sched else None
    return {
        "generated_at": _iso(time.time()), "dcgm_url": dcgm_url,
        "totals": totals, "per_node": {k: per_node[k] for k in sorted(per_node)},
        "scheduling": sched, "free_gpu_nodes": free_nodes,
        "slurm": slurm_view(slurm_ssh), "health": health,
        "healthy": not health,
    }


def render_console(s: dict[str, Any]) -> str:
    t = s["totals"]
    L = [f"GPU monitor @ {s['generated_at']}", "=" * 78]
    if t["mem_total_mib"]:
        L.append(f"GPUs seen: {t['gpus']} | busy(>5% util): {t['busy']} | "
                 f"mem {t['mem_used_mib']/1024:.0f}/{t['mem_total_mib']/1024:.0f} GiB | "
                 f"free-to-schedule: {t.get('gpu_free_slots')}")
    L.append(f"health: {'OK' if s['healthy'] else '; '.join(s['health'][:6])}")
    L.append("-" * 78)
    L.append(f"{'node':<18}{'gpus':>5}{'mem GiB':>12}{'avg util':>10}{'free':>6}")
    sched = s["scheduling"] if isinstance(s["scheduling"], dict) else {}
    for node, info in s["per_node"].items():
        n = len(info["gpus"])
        util = sum(g["util_pct"] for g in info["gpus"]) / n if n else 0
        free = sched.get(node, {}).get("gpu_free", "?")
        L.append(f"{node:<18}{n:>5}{info['mem_used']/1024:>6.0f}/{info['mem_total']/1024:<5.0f}"
                 f"{util:>9.0f}%{str(free):>6}")
    sl = s["slurm"]
    L.append("-" * 78)
    L.append(f"slurm: {'on '+sl.get('target','') if sl.get('enabled') else 'off ('+sl.get('reason','')+')'}")
    return "\n".join(L)


GPU_DASH = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta http-equiv="refresh" content="{refresh}">
<title>GPU Monitor</title><style>
:root{{--bg:#0f1420;--card:#19202e;--ink:#e7ecf3;--mut:#95a3b8;--line:#2a3443;--ok:#3fb950;--bad:#f85149;--acc:#58a6ff;--warm:#d29922}}
@media(prefers-color-scheme:light){{:root:not([data-theme=dark]){{--bg:#f6f8fa;--card:#fff;--ink:#1f2328;--mut:#636c76;--line:#d0d7de}}}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--ink);font:13px/1.5 system-ui,sans-serif;padding:16px}}
h1{{font-size:18px;margin:0 0 2px}}.sub{{color:var(--mut);font-size:12px;margin-bottom:14px}}
.hbar{{padding:8px 12px;border-radius:8px;margin-bottom:14px;font-weight:600}}.h-ok{{background:rgba(63,185,80,.16);color:var(--ok)}}.h-bad{{background:rgba(248,81,73,.16);color:var(--bad)}}
table{{width:100%;border-collapse:collapse;background:var(--card);border:1px solid var(--line);border-radius:10px;overflow:hidden}}
th,td{{text-align:left;padding:7px 10px;border-bottom:1px solid var(--line)}}th{{color:var(--mut);font-weight:600;font-size:11px;text-transform:uppercase}}
.mono{{font-family:ui-monospace,Menlo,monospace}}.mbar{{height:6px;background:var(--line);border-radius:999px;overflow:hidden;min-width:70px}}.mbar>i{{display:block;height:100%;background:var(--acc)}}
</style></head><body>
<h1>GPU Monitor — soket k8s cluster</h1><div class="sub">snapshot {generated_at} · auto-refresh {refresh}s · free-to-schedule GPUs: {free_slots}</div>
<div class="hbar {hcls}">{health}</div>
<table><thead><tr><th>node</th><th>GPU</th><th>model</th><th>memory</th><th>util</th><th>temp</th><th>occupant</th></tr></thead><tbody id="b"></tbody></table>
<script>
const D={data_json};const b=document.getElementById('b');
for(const[node,info]of Object.entries(D.per_node)){{
 for(const g of info.gpus){{const pct=g.mem_total_mib?Math.round(100*g.mem_used_mib/g.mem_total_mib):0;
  const tr=document.createElement('tr');tr.innerHTML=
   `<td>${{node}}</td><td class=mono>${{g.gpu}}</td><td>${{g.model}}</td>`+
   `<td><div class=mbar><i style="width:${{pct}}%"></i></div><span class=mono>${{(g.mem_used_mib/1024).toFixed(0)}}/${{(g.mem_total_mib/1024).toFixed(0)}}G</span></td>`+
   `<td class=mono>${{g.util_pct}}%</td><td class=mono style="color:${{g.temp_c>=84?'var(--bad)':'inherit'}}">${{g.temp_c}}°</td><td class=mono>${{g.pod||'-'}}</td>`;
  b.appendChild(tr);}}
}}
if(!Object.keys(D.per_node).length)b.innerHTML='<tr><td colspan=7>No DCGM data (scrape failed or no GPUs reporting).</td></tr>';
</script></body></html>
"""


def write_outputs(s: dict[str, Any], out: Path, refresh: int) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / "gpu_status.json").write_text(json.dumps(s, indent=2), encoding="utf-8")
    html = GPU_DASH.format(
        refresh=refresh, generated_at=s["generated_at"],
        free_slots=s["totals"].get("gpu_free_slots"), data_json=json.dumps(s),
        hcls="h-ok" if s["healthy"] else "h-bad",
        health="All monitored GPUs healthy" if s["healthy"] else " · ".join(s["health"][:8]),
    )
    (out / "gpu_dashboard.html").write_text(html, encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser(description="GPU health + memory monitor (k8s DCGM + Slurm).")
    ap.add_argument("--dcgm-url", default=os.environ.get("DCGM_URL"),
                    help="explicit DCGM metrics URL; default auto-resolves every exporter endpoint")
    ap.add_argument("--slurm-ssh", default=os.environ.get("SLURM_SSH"), help="user@host with a Slurm client")
    ap.add_argument("--temp-crit", type=float, default=85.0, help="flag GPUs at/over this temperature (C)")
    ap.add_argument("--out", default=str(REPO / "ext/out/samples"))
    ap.add_argument("--watch", type=int, default=0, help="refresh every N seconds (0 = one shot)")
    ap.add_argument("--json", action="store_true", help="print status.json to stdout instead of the table")
    args = ap.parse_args()
    out = Path(args.out)
    refresh = args.watch or 1800
    while True:
        snap = build(args.dcgm_url, args.slurm_ssh, args.temp_crit)
        write_outputs(snap, out, refresh)
        if args.watch:
            print("\033[2J\033[H", end="")
        print(json.dumps(snap, indent=2) if args.json else render_console(snap))
        print(f"\n-> {out/'gpu_status.json'}\n-> {out/'gpu_dashboard.html'}")
        if not args.watch:
            return
        time.sleep(args.watch)


if __name__ == "__main__":
    main()
