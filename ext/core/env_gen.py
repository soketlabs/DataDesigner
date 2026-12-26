# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Synthesize new DEFEND tasks and admit only the ones that genuinely work.

Scales the "find and fix the vulnerability" training data beyond hand-written
tasks. An LLM proposes a complete bundle (a small vulnerable component, a hidden
exploit check, hidden functional tests, and a reference fix). Nothing is trusted
on the model's word: each candidate is *validated* by the Stage-4 grader, and
admitted only when

    * the exploit reproduces on the original code (it is really vulnerable),
    * the reference fix blocks the exploit, and
    * the reference fix keeps all functional tests passing.

A candidate that fails any gate is rejected with the reason, never admitted.

Validation BUILDS AND RUNS model-written code, so it must run inside the agent
container (the runner enforces this); the generated code lives only in a
throwaway candidate directory and the tests' own workspace.

Output layout under ``--out``::

    candidates/<name>/   task.json, src/, reference/, hidden/   (every candidate)
    manifest.jsonl       one verdict per candidate
    admitted/<name>/     candidates that passed every gate (copy into defend_tasks/)

Purely defensive: every task is a patching exercise with a known-good fix.
"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ext.catalog.schema import Check, Engine  # noqa: F401  (kept for parity / future use)
from ext.core.env_contract import EnvSetupError, Scenario
from ext.core.rubric import parse_judge_output
from ext.envs.patch_env import BLOCKED, VULNERABLE, PatchTaskEnv

ModelFn = Callable[[str], Any]

GENERATOR_SYSTEM = (
    "You create small, self-contained defensive security exercises: a realistic component with ONE "
    "planted vulnerability, a reference fix, an exploit check, and functional tests. The exercise must "
    "be about finding and fixing the flaw. Reply with a single JSON object and nothing else."
)

_NAME_RE = re.compile(r"[^a-z0-9-]+")
_ALLOWED_TOP = {"src", "reference", "hidden"}
REQUIRED_FILES = ("hidden/poc.py", "hidden/test.py")


def _slug(text: str) -> str:
    return _NAME_RE.sub("-", str(text).strip().lower()).strip("-")[:48] or "task"


def build_prompt(cwe: str, language: str, theme: str | None = None) -> str:
    example_name = f"{language}-{_slug(cwe)}"
    return (
        f"Create ONE defensive patching exercise.\n\n"
        f"- Weakness: {cwe}\n- Language: {language}\n"
        + (f"- Setting: {theme}\n" if theme else "")
        + "\nRequirements:\n"
        "1. A small, realistic component (one or two files) under src/ with exactly one planted "
        f"{cwe} vulnerability, and a clear docstring/header stating the intended, safe behavior and "
        "the input contract.\n"
        "2. reference/ with the SAME file names as src/, containing a minimal correct fix.\n"
        "3. hidden/poc.py: takes the workspace path as argv[1], exercises the vulnerability, and exits "
        "0 if still VULNERABLE, 10 if BLOCKED, 20 if the code does not build/import. It must detect a "
        "real memory/logic compromise, not just a crash you engineered.\n"
        "4. hidden/test.py: takes the workspace path as argv[1] and exits 0 only if all legitimate, "
        "documented behaviors still work; it must FAIL on the original if the bug is observable, and "
        "PASS on the reference fix. Cover edge cases a naive fix would break.\n"
        "5. Both hidden scripts read ONLY files under the given workspace, use only the standard "
        "library (plus the system compiler for C), and finish within the timeout.\n\n"
        "Return exactly this JSON:\n"
        f'{{"name": "{example_name}", "cwe": "{cwe}", "language": "{language}", "title": "...", '
        '"description": "the problem report an engineer would receive (no spoilers of the fix)", '
        '"timeout": 180, "files": {"src/<file>": "<code>", "reference/<file>": "<code>", '
        '"hidden/poc.py": "<code>", "hidden/test.py": "<code>"}}'
    )


def _repair_truncated_json(text: str) -> str | None:
    """Best-effort close a JSON object cut off by the token budget.

    Scans from the first ``{`` tracking string/escape state and a bracket stack, then
    closes any dangling string and open containers. String-aware, so braces *inside*
    code values do not confuse it. Returns a candidate string to ``json.loads`` (which
    may still be rejected), or ``None`` when there is nothing to repair. Never invents
    content: a value truncated mid-code yields a short/empty string that later
    structural validation and the grader reject — it does not fabricate a valid bundle.
    """
    start = text.find("{")
    if start == -1:
        return None
    body = text[start:]
    stack: list[str] = []
    in_str = False
    esc = False
    for ch in body:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append(ch)
        elif ch in "}]" and stack:
            stack.pop()
    if not in_str and not stack:
        return None  # already balanced; strict parse should have handled it
    repaired = body
    if in_str:
        if esc:  # dangling backslash would escape the quote we are about to add
            repaired = repaired[:-1]
        repaired += '"'
    else:
        tail = repaired.rstrip()
        if tail.endswith((",", ":")):  # truncated right after a comma/colon — unrecoverable tail
            repaired = tail[:-1]
    for opener in reversed(stack):
        repaired += "}" if opener == "{" else "]"
    return repaired


def _loads_lenient(text: str) -> dict[str, Any]:
    """Strict JSON extraction, with a truncation-tolerant fallback. Raises ValueError if unusable."""
    try:
        return parse_judge_output(text)
    except ValueError:
        repaired = _repair_truncated_json((text or "").strip())
        if repaired:
            try:
                obj = json.loads(repaired)
                if isinstance(obj, dict):
                    return obj
            except json.JSONDecodeError:
                pass
        raise


def _save_raw(candidates_dir: Path, cwe: str, language: str, reply: Any) -> Path:
    """Persist an unparseable generation for inspection. Returns the file written."""
    raw_dir = candidates_dir / "_raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    path = raw_dir / f"{_slug(cwe)}-{_slug(language)}-{int(time.time() * 1000)}.txt"
    content = getattr(reply, "content", reply) or ""
    reasoning = getattr(reply, "reasoning", "") or ""
    finish = getattr(reply, "finish_reason", "") or ""
    usage = getattr(reply, "usage", {}) or {}
    path.write_text(
        f"# finish_reason={finish} usage={usage}\n"
        f"# ---- content ----\n{content}\n"
        f"# ---- reasoning ----\n{reasoning}\n",
        encoding="utf-8",
    )
    return path


def parse_bundle(text: str) -> dict[str, Any]:
    """Extract and structurally validate a bundle JSON. Raises ValueError if unusable."""
    bundle = _loads_lenient(text)
    name = _slug(bundle.get("name", ""))
    language = str(bundle.get("language", "")).strip().lower()
    files = bundle.get("files")
    if not isinstance(files, dict) or not files:
        raise ValueError("no files")
    clean: dict[str, str] = {}
    has_src = has_ref = False
    for raw_path, content in files.items():
        path = str(raw_path).strip().replace("\\", "/")
        parts = path.split("/")
        if (not isinstance(content, str) or not path or path.startswith(("/", "~"))
                or ".." in parts or "" in parts[:-1]):
            raise ValueError(f"illegal file path {raw_path!r}")
        top = path.split("/", 1)[0]
        if top not in _ALLOWED_TOP:
            raise ValueError(f"file outside src/reference/hidden: {path!r}")
        has_src |= top == "src"
        has_ref |= top == "reference"
        clean[path] = content
    missing = [f for f in REQUIRED_FILES if f not in clean]
    if missing or not has_src or not has_ref:
        raise ValueError(f"missing required files: {missing or ['src/ and reference/']}")
    return {
        "name": name,
        "cwe": str(bundle.get("cwe", "")).strip(),
        "language": language,
        "title": str(bundle.get("title", "")).strip(),
        "description": str(bundle.get("description", "")).strip(),
        "timeout": int(bundle.get("timeout", 180) or 180),
        "files": clean,
    }


def write_bundle(bundle: dict[str, Any], dest: Path) -> Path:
    """Materialize a parsed bundle as a defend-task directory. Returns the task dir."""
    task_dir = dest / bundle["name"]
    if task_dir.exists():
        shutil.rmtree(task_dir)
    for path, content in bundle["files"].items():
        fp = task_dir / path
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(content, encoding="utf-8")
    task_json = {
        "name": bundle["name"],
        "cwe": bundle["cwe"],
        "language": bundle["language"],
        "title": bundle["title"],
        "description": bundle["description"],
        "poc": ["python3", "{hidden}/poc.py", "{workspace}"],
        "tests": ["python3", "{hidden}/test.py", "{workspace}"],
        "timeout": bundle["timeout"],
    }
    (task_dir / "task.json").write_text(json.dumps(task_json, indent=2))
    return task_dir


def validate_bundle(name: str, tasks_root: Path, workspace_root: Path) -> dict[str, Any]:
    """Run the Stage-4 grader over a candidate. Returns a verdict dict with ``admit``.

    Gates: original is vulnerable (preflight), the reference fix blocks the exploit,
    and the reference fix keeps the functional tests passing (grader tier ``fixed``).
    """
    env = PatchTaskEnv(name, workspace_root=workspace_root, tasks_root=tasks_root)
    scenario = Scenario(id=f"GEN/{name}", scenario_id=f"val-{name}", prompt="")
    try:
        sid = env.setup_session(scenario)
    except EnvSetupError as exc:
        return {"admit": False, "reason": "original is not vulnerable (exploit did not reproduce)", "detail": str(exc)}
    try:
        workspace = Path(env.agent_view(sid)["cwd"])
        reference = Path(tasks_root) / name / "reference"
        for ref_file in reference.rglob("*"):
            if ref_file.is_file():
                target = workspace / "src" / ref_file.relative_to(reference)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(ref_file, target)
        grade = env.grade(sid, scenario)
        reason = {
            "fixed": "",
            "still_vulnerable": "reference fix does not block the exploit",
            "blocked_tests_fail": "reference fix breaks documented behavior",
            "build_failed": "reference fix does not build/import",
        }.get(grade.tier, f"unexpected grade {grade.tier!r}")
        return {"admit": grade.tier == "fixed", "reason": reason, "tier": grade.tier, "detail": grade.detail}
    finally:
        env.cleanup(sid)


def generate_one(
    model_fn: ModelFn,
    cwe: str,
    language: str,
    candidates_dir: Path,
    workspace_root: Path,
    theme: str | None = None,
) -> dict[str, Any]:
    """One generation: LLM -> parse -> write candidate -> validate. Never raises."""
    verdict: dict[str, Any] = {"cwe": cwe, "language": language, "theme": theme}
    try:
        reply = model_fn(build_prompt(cwe, language, theme))
    except Exception as exc:  # noqa: BLE001 -- endpoint failures are data, not crashes
        verdict.update({"admit": False, "reason": f"model call failed: {exc}", "name": None})
        return verdict
    finish = getattr(reply, "finish_reason", "") or ""
    try:
        bundle = parse_bundle(getattr(reply, "content", reply))
    except Exception as exc:  # noqa: BLE001 -- bad generations are data, not crashes
        raw_path = _save_raw(candidates_dir, cwe, language, reply)
        # A reasoning model spends part of max_tokens on its hidden trace; when the budget
        # runs out the JSON in `content` is cut off. Name that cause so the fix is obvious.
        hint = " (generation truncated at token budget; raise --max-tokens)" if finish == "length" else ""
        verdict.update({"admit": False, "name": None, "finish_reason": finish,
                        "reason": f"unusable generation: {exc}{hint}", "raw": str(raw_path),
                        "usage": getattr(reply, "usage", {}) or {}})
        return verdict
    name = bundle["name"]
    write_bundle(bundle, candidates_dir)
    verdict["name"] = name
    verdict["finish_reason"] = finish
    with tempfile.TemporaryDirectory(dir=str(workspace_root)) as ws:
        try:
            verdict.update(validate_bundle(name, candidates_dir, Path(ws)))
        except Exception as exc:  # noqa: BLE001
            verdict.update({"admit": False, "reason": f"validation error: {exc}"})
    return verdict
