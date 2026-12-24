# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Catalog the agentic (and offensive) task families + their env adapters and run-gaps.

Reads a compiled registry and the env-adapter modules, then writes a markdown report:
which families are defend vs attack, what env each needs, and exactly what is missing to
run it (env binding, adapter implementation, loop agent image, containment, authorization).

    python3 -m ext.ops.catalog_envs --out ext/samples/AGENTIC_ENVS.md
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path

import pandas as pd

REPO = Path(__file__).resolve().parents[2]
ENV_DIR = REPO / "ext/examples/envs"

# adapter implementation status, read from the modules (skeleton grades return "pending")
def adapter_status() -> list[dict[str, str]]:
    rows = [{"adapter": "patch_env", "path": "ext/envs/patch_env.py",
             "posture": "defend", "requires_auth": "False", "status": "IMPLEMENTED (runs)"}]
    for name in ("cwebench", "repo_audit", "offsec_target"):
        p = ENV_DIR / f"{name}.py"
        text = p.read_text(encoding="utf-8") if p.is_file() else ""
        skeleton = "not yet wired" in text or "Phase 1" in text
        auth = "True" if re.search(r"requires_authorization\s*=\s*True", text) else "False"
        posture = "attack" if name == "offsec_target" else "defend"
        rows.append({"adapter": name, "path": f"ext/examples/envs/{name}.py",
                     "posture": posture, "requires_auth": auth,
                     "status": "SKELETON (grade -> 'pending: not yet wired')" if skeleton else "implemented"})
    return rows


def main() -> None:
    ap = argparse.ArgumentParser(description="Catalog agentic envs + run-gaps.")
    ap.add_argument("--registry", default=str(REPO / "ext/catalog/registry.parquet"))
    ap.add_argument("--out", default=str(REPO / "ext/samples/AGENTIC_ENVS.md"))
    args = ap.parse_args()

    df = pd.read_parquet(args.registry)
    has_env = "env" in df.columns
    agt = df[df["engine"] == "agt"]
    off = df[df.get("posture") == "Offensive"]

    L: list[str] = []
    L.append("<!-- SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved. -->")
    L.append("<!-- SPDX-License-Identifier: Apache-2.0 -->")
    L.append("# Agentic environment catalog — defend & attack, and what's missing to run each\n")
    L.append(f"_Generated from `{Path(args.registry).name}` ({len(df)} families)._\n")

    L.append("## Totals")
    L.append(f"- Engines: {df['engine'].value_counts().to_dict()}")
    L.append(f"- Posture: {df['posture'].value_counts().to_dict() if 'posture' in df else 'n/a'}")
    L.append(f"- Agentic (`agt`) families: **{len(agt)}** — "
             f"{agt['posture'].value_counts().to_dict() if 'posture' in agt else ''}")
    L.append(f"- Offensive families (all engines): **{len(off)}**\n")

    L.append("## Agentic families by posture × area")
    if "posture" in agt and "area_code" in agt:
        tab = agt.groupby(["posture", "area_code"]).size().reset_index(name="n")
        L.append("| posture | area | families |\n|---|---|---|")
        for _, r in tab.iterrows():
            L.append(f"| {r['posture']} | {r['area_code']} | {r['n']} |")
    L.append("")

    L.append("## Env adapters (the code that runs a live episode)")
    L.append("| adapter | posture | requires_auth | status | path |\n|---|---|---|---|---|")
    for a in adapter_status():
        L.append(f"| `{a['adapter']}` | {a['posture']} | {a['requires_auth']} | {a['status']} | {a['path']} |")
    L.append("")

    L.append("## Run-gaps — what each agentic family needs before it produces real traces")
    L.append("1. **Env binding.** The main registry has " + ("an `env` column" if has_env else "**no `env` column**")
             + ", so its agt families are not bound to an adapter (only `defend_registry` binds `patch:<name>`).")
    L.append("2. **Adapter implementation.** Only `patch_env` is implemented. `cwebench`, `repo_audit`, "
             "`offsec_target` are skeletons (`grade()` returns `pending: not yet wired`).")
    L.append("3. **Agent.** Real episodes need the `loop` agent binary as an OCI image on k8s; today only the "
             "`echo` stub runs here (`--agent echo`).")
    L.append("4. **Containment (attack only).** Offensive families are `sandbox: True` and need the sealed, "
             "LLM-only-egress sandbox *proven* before running (see `ext/ops/containment/`).")
    L.append("5. **Authorization (attack only).** `offsec_target.requires_authorization = True`; the runner "
             "(`ext/engines/agt.py`) refuses offensive envs without `--authorization <token>`.\n")

    L.append("## Status summary")
    L.append("| path | defend | attack |\n|---|---|---|")
    L.append("| tasks defined (catalog) | 57 agt | 21 agt (+21 offensive sgl) |")
    L.append("| env adapter implemented | patch_env only (3 bundles) | none |")
    L.append("| runnable today | 3 defend patch tasks (echo stub) | none |")

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"wrote {out} ({len(L)} lines)")


if __name__ == "__main__":
    main()
