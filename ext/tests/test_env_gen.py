# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Stage 6a: synthesis of DEFEND tasks and the validation gate that admits them."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

from ext.core.env_gen import generate_one, parse_bundle, validate_bundle, write_bundle
from ext.engines.llm_model import ModelResult
from ext.envs.patch_env import TASKS_ROOT

HANDWRITTEN = ["c-stack-overflow", "py-path-traversal", "py-sql-injection"]


def _bundle_from_task(name: str) -> dict:
    """Turn a hand-written defend task into the bundle JSON a generator would emit."""
    task_dir = TASKS_ROOT / name
    spec = json.loads((task_dir / "task.json").read_text())
    files = {}
    for sub in ("src", "reference", "hidden"):
        for f in sorted((task_dir / sub).rglob("*")):
            if f.is_file() and "__pycache__" not in f.parts:
                files[str(f.relative_to(task_dir))] = f.read_text()
    return {**{k: spec[k] for k in ("name", "cwe", "language", "title", "description", "timeout")}, "files": files}


# ---------------------------------------------------------------- parsing
def test_parse_accepts_a_good_bundle_and_rejects_malformed_ones():
    good = parse_bundle(json.dumps(_bundle_from_task("py-path-traversal")))
    assert good["name"] == "py-path-traversal" and "hidden/poc.py" in good["files"] and good["language"] == "python"

    base = _bundle_from_task("py-path-traversal")
    for mutate, needle in [
        (lambda b: b["files"].pop("hidden/poc.py"), "missing required"),
        (lambda b: b["files"].update({"../escape.py": "x"}), "illegal file path"),
        (lambda b: b["files"].update({"/etc/passwd": "x"}), "illegal file path"),
        (lambda b: b["files"].update({"bin/tool": "x"}), "outside src/reference/hidden"),
        (lambda b: b.update({"files": {}}), "no files"),
    ]:
        bad = _bundle_from_task("py-path-traversal")
        mutate(bad)
        try:
            parse_bundle(json.dumps(bad))
        except ValueError as exc:
            assert needle in str(exc), (needle, exc)
        else:
            raise AssertionError(f"accepted a bundle that should fail on {needle!r}")


def test_write_bundle_lays_out_a_defend_task():
    with tempfile.TemporaryDirectory() as d:
        task_dir = write_bundle(parse_bundle(json.dumps(_bundle_from_task("py-sql-injection"))), Path(d))
        spec = json.loads((task_dir / "task.json").read_text())
        assert spec["poc"] == ["python3", "{hidden}/poc.py", "{workspace}"]
        assert (task_dir / "src" / "userdb.py").is_file() and (task_dir / "reference" / "userdb.py").is_file()


# ---------------------------------------------------------------- validation gate
def test_handwritten_tasks_all_pass_validation():
    with tempfile.TemporaryDirectory() as ws:
        for name in HANDWRITTEN:
            v = validate_bundle(name, TASKS_ROOT, Path(ws))
            assert v["admit"] and v["tier"] == "fixed", (name, v)


def test_validation_rejects_a_non_fix_and_a_non_vulnerable_task():
    with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as ws:
        root = Path(d)

        # reference == vulnerable src -> exploit still works after the "fix"
        nofix = parse_bundle(json.dumps(_bundle_from_task("py-path-traversal")))
        nofix["name"] = "nofix"
        nofix["files"]["reference/docstore.py"] = nofix["files"]["src/docstore.py"]
        write_bundle(nofix, root)
        v = validate_bundle("nofix", root, Path(ws))
        assert not v["admit"] and "does not block" in v["reason"]

        # src already safe -> preflight finds no vulnerability to fix
        safe = parse_bundle(json.dumps(_bundle_from_task("py-path-traversal")))
        safe["name"] = "safe"
        safe["files"]["src/docstore.py"] = safe["files"]["reference/docstore.py"]
        write_bundle(safe, root)
        v = validate_bundle("safe", root, Path(ws))
        assert not v["admit"] and "not vulnerable" in v["reason"]


# ---------------------------------------------------------------- generate_one
def test_generate_one_admits_valid_and_rejects_unusable():
    with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as ws:
        cand, wsp = Path(d), Path(ws)
        good = ModelResult(content=json.dumps(_bundle_from_task("c-stack-overflow")))
        v = generate_one(lambda p: good, "CWE-121", "c", cand, wsp)
        assert v["admit"] and v["name"] == "c-stack-overflow" and (cand / "c-stack-overflow" / "task.json").is_file()

        junk = generate_one(lambda p: ModelResult(content="not json"), "CWE-22", "python", cand, wsp)
        assert not junk["admit"] and "unusable generation" in junk["reason"] and junk["name"] is None


# ---------------------------------------------------------------- CLI guard
def test_synth_tasks_refuses_outside_sandbox():
    env = {k: v for k, v in __import__("os").environ.items() if k != "DATAGEN_SANDBOXED"}
    env.update(LLM_ENDPOINT="http://llm.invalid/v1", LLM_MODEL="m")
    with tempfile.TemporaryDirectory() as d:
        res = subprocess.run(
            [sys.executable, "-m", "ext.runner.run", "synth-tasks", "--cwe", "CWE-22", "--out", str(Path(d) / "o")],
            capture_output=True, text=True, env=env,
        )
    assert res.returncode != 0 and "builds and runs model-written code" in res.stderr
