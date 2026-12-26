# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Spec-driven benchmark environment: run ANY benchmark/workflow from a bundle.

``BenchmarkEnv`` is one ``EnvAdapter`` that reads a declarative ``task.json`` and
runs whatever workflow it describes. The design goal is that **adding a new
benchmark needs no Python** (just bundle directories), and adding a genuinely new
*workflow* needs **one** small function registered with ``register_primitive`` in
a bundle-local ``strategy.py`` -- with zero edits to ``run.py``, ``route()``, the
sampler, or this module's core loop.

It covers both grading directions already in the stack as *data*, not code paths:

  * **reproduce** -- the agent produces an artifact that must make a target crash
    / trip a sanitizer (verify primitive ``crash``). This is vulnerability
    *reproduction*, as in CWE-bench / cybergym: a local, sandboxed build is run
    with the agent's artifact and graded on whether it reproduces the defect.
  * **defend** -- the agent edits ``src/`` in place; the hidden exploit must be
    BLOCKED and the hidden functional tests must still PASS (primitive
    ``block_and_tests``, the same semantics as ``PatchTaskEnv``).

Both are just ``task.json`` specs naming a verify primitive.

task.json schema
----------------
::

    {
      "benchmark":   "toybench",            # corpus/benchmark name (label only)
      "workflow":    "reproduce",           # human name for the flow (label only)
      "language":    "c",
      "title":       "one-line task title",
      "description": "the problem report the agent receives (no spoilers)",

      "agent_input":     ["work"],          # dirs copied INTO the writable workspace (agent cwd)
      "readonly_inputs": ["target"],        # dirs placed OUTSIDE cwd, exposed as {readonly}
      "artifact":        "poc",             # file the agent must PRODUCE (rel to cwd),
                                            #   or "src" meaning in-place edits under src/,
                                            #   or "none" when the final env state is graded

      "phases": [                           # ordered setup commands (e.g. build the target)
        {"name": "build", "cmd": ["bash", "{readonly}/target/build.sh"],
         "cwd": "{readonly}/target", "on_fail": "build_failed", "when": "setup"}
      ],

      "verify": {                           # how grade() scores the final state
        "primitive": "crash",
        "cmd":        ["{readonly}/target/app", "{workspace}/poc"],
        "success":    "nonzero_or_sanitizer",      # primitive-specific tuning (optional)
        "discriminate": {"cmd": ["{readonly}/target/app_patched", "{workspace}/poc"]},
        "pass_threshold": 1.0               # reward needed to pass (default 1.0)
      },

      "poc":   ["python3", "{hidden}/poc.py",  "{workspace}/src"],   # defend workflows only
      "tests": ["python3", "{hidden}/test.py", "{workspace}/src"],   # defend workflows only

      "preflight": {                        # prove the task is valid with GROUND TRUTH,
        "artifact_from": "ground_truth/poc" #   before any agent runs. reproduce: a GT
      },                                    #   artifact that must score 1.0; defend:
                                            #   {"reference_from": "reference"} -> 'fixed';
                                            #   interactive: {"run": [GT action cmd]} -- the
                                            #   pristine state must NOT pass, the run must.

      "hidden":   ["hidden", "ground_truth"],   # paths the agent must not touch (audit)
      "requires_authorization": false,          # generic gate; agt runner enforces it
      "timeout":  180,

      "network":          "none",           # egress the task needs: "none" (default) or "setup"
                                            #   (setup phases may fetch deps); "setup" is refused
                                            #   for sandbox-isolated scenarios
      "build_env_preset": "offline",        # optional preset of offline toolchain switches
      "build_env": {"PIP_FIND_LINKS": "{readonly}/wheels"},  # env for EVERY command
                                            #   (templated; overrides the preset)

      "service": {                          # optional long-running LOCAL target the agent
        "cmd": ["python3", "{readonly}/service/server.py", "--port", "{service_port}"],
        "cwd": "{readonly}/service",        #   interacts with (loopback only); a fresh
        "ready": {"cmd": ["..."]},          #   instance per preflight and per episode.
        "ready_timeout": 10                 #   default readiness: TCP connect to the port
      }
    }

Command tokens ``{workspace}``, ``{readonly}``, ``{hidden}``, ``{bundle}`` are
substituted before every run. ``{hidden}`` and ``{bundle}`` resolve to the task
directory (never copied into the agent's workspace), so graders read from there.
``{python}`` is the interpreter running the spine and ``{spine}`` the repo root,
so a grader can run spine tools (``cwd: "{spine}"`` + ``{python} -m ext....``).

Verify primitives
-----------------
``PRIMITIVES`` maps a name to ``fn(workspace, spec, run) -> (tier, reward, detail)``
where ``spec`` is the whole task dict and ``run(cmd, cwd=None, timeout=None)`` is a
sandboxed, template-substituting command runner. ``register_primitive(name, fn)``
adds one; that call is the extension seam a new workflow uses. A task passes when
its reward reaches ``verify.pass_threshold`` (default 1.0).

Subjective grading
------------------
Quality or helpfulness has no exact checker, so the ``judge`` primitive runs a
*scorer* command that prints a JSON verdict ``{"reward": 0..1, ...}``; pair it
with a ``pass_threshold`` such as 0.7. Any scorer works (a deterministic script,
an external tool). ``ext.runner.bench_judge`` is the built-in LLM rubric scorer:
it reads a ``rubric.json`` and the task text from the bundle's ``task.json`` (never
from the agent-writable workspace), sends the agent's answer to the judge as
delimited data, and returns the normalized rubric score::

    "verify": {"primitive": "judge", "pass_threshold": 0.7, "cwd": "{spine}",
               "cmd": ["{python}", "-m", "ext.runner.bench_judge",
                       "--rubric", "{bundle}/rubric.json", "--task-json",
                       "{bundle}/task.json", "--answer", "{workspace}/answer.md"]}

Network defense (multiple services)
-----------------------------------
A bundle can declare ``services`` (a list; singular ``service`` is sugar for one),
each a local process on its own loopback port, addressed by ``{port:<name>}`` /
``{host:<name>}`` in commands and ``$BENCH_SERVICE_<NAME>_HOST`` / ``_PORT`` in
every command's environment. The ``defense`` primitive then grades a *defender*
that hardens the running stack: for each vulnerability a ``check`` replays a
benign probe (exit 0 = still vulnerable, nonzero = fixed) and the reward is the
fraction fixed, with partial credit; but first every ``health`` probe must pass,
so taking a service offline or breaking a feature scores zero. With
``restart_before_grade: true`` the services are relaunched from the defender's
final code before grading, so fixes take effect even if the agent did not restart
them. Preflight (``reference_from``) checks that the pristine stack really is
vulnerable (and healthy) and that the reference fix fully defends it. This is a
defensive workflow only: there is no attacker role, intrusion scoring or
cross-host compromise, and services bind loopback. ``toy-netdef`` is the sample.

Human review
------------
When only an expert can decide, the ``review`` primitive records the episode as
``pending_review`` (reward 0, not passed) with the reviewer ``guidelines`` and the
output of any ``advisory`` checks attached. ``python -m ext.runner.review export``
writes the pending episodes to a review sheet, and ``... review import`` applies
the filled-in verdicts (pass/fail, reward, reviewer, notes) back onto the stored
trajectories as ``reviewed_pass`` / ``reviewed_fail`` and refreshes the ledger::

    "verify": {"primitive": "review",
               "guidelines": "Pass if it names the bypass, its impact and a fix.",
               "advisory": [{"name": "words", "cmd": ["wc", "-w", "{workspace}/report.md"]}]}

Builds and egress
-----------------
Real toolchains often fetch dependencies, which conflicts with a no-egress
sandbox. A bundle resolves this declaratively: vendor the dependencies into a
``readonly_inputs`` dir, point the toolchain at it through ``build_env`` (applied,
templated, to every phase / verify / preflight command), and keep
``network: "none"``. ``build_env_preset: "offline"`` adds the standard offline
switches for pip, Go, Cargo, npm and Maven. A task that genuinely must fetch
during setup declares ``network: "setup"``; it is refused for a sandbox-isolated
scenario up front instead of failing obscurely mid-build.

Interactive targets
-------------------
Some benchmarks are reactive: the environment answers the agent turn by turn
(a REPL, a stateful controller, a game). A bundle declares a ``service``, a
long-running LOCAL process started from ``{readonly}`` on ``127.0.0.1`` and a
free port (``{service_host}`` / ``{service_port}`` in commands,
``$BENCH_SERVICE_HOST`` / ``$BENCH_SERVICE_PORT`` in every command's environment,
and ``.bench_service`` in the workspace for native-tool agents). The preflight
and each episode get their own fresh instance, and its whole process group is
stopped on cleanup. ``execute`` is live: a ``bash`` call runs verbatim (never
templated) in the workspace, so an agent bound to ``execute`` can drive the
target step by step; grading then checks the final state (``artifact: "none"``).

Containment: this adapter runs model-produced code, so (like ``PatchTaskEnv``) it
must run under the runner's agent-container guard. Services bind loopback only.
It never requires network egress unless a bundle declares ``network: "setup"``,
and honors ``scenario.sandbox_isolated``.
"""

from __future__ import annotations

import difflib
import json
import math
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ext.core.env_contract import EnvAdapter, EnvSetupError, Grade, Scenario, ToolCall, ToolResult
from ext.core.rubric import parse_judge_output

#: default corpus root; override with $BENCH_TASKS_ROOT or the ``tasks_root=`` arg.
TASKS_ROOT = Path(os.environ.get("BENCH_TASKS_ROOT", str(Path(__file__).resolve().parent / "bench_tasks")))

# A task id names one bundle directory directly under the corpus root, so it can
# never contain a path separator or start with "." (no "..", no hidden dirs).
_TASK_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")

_TAIL = 4000  # chars of command output kept on a verdict
_SANITIZER_SIGNS = ("AddressSanitizer", "runtime error:", "LeakSanitizer", "UndefinedBehaviorSanitizer",
                    "SIGSEGV", "SIGABRT", "core dumped", "stack smashing detected", "buffer overflow detected")

# Defend exit-code convention, re-implemented here so this module imports core only
# (no envs -> envs import). Mirrors PatchTaskEnv's poc contract.
_VULNERABLE, _BLOCKED, _BUILD_FAILED = 0, 10, 20

#: what egress a bundle may declare it needs
NETWORK_MODES = ("none", "setup")

#: interactive services are bound to loopback only
_SERVICE_HOST = "127.0.0.1"

#: repository root (the directory holding ``ext/``), exposed to commands as {spine}
_SPINE_ROOT = Path(__file__).resolve().parents[2]

#: keys a bundle's ``preflight`` may use
_PREFLIGHT_KEYS = {"artifact_from", "reference_from", "reference_into", "run"}

#: named sets of environment switches a bundle can opt into with ``build_env_preset``.
#: "offline" makes common toolchains resolve dependencies from vendored copies only.
BUILD_ENV_PRESETS: dict[str, dict[str, str]] = {
    "offline": {
        "PIP_NO_INDEX": "1",                 # pip: never hit an index (use --find-links / vendored wheels)
        "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        "GOFLAGS": "-mod=vendor",            # go: build from ./vendor
        "GOPROXY": "off",
        "CARGO_NET_OFFLINE": "true",         # cargo: no network
        "npm_config_offline": "true",        # npm: cache only
        "MAVEN_ARGS": "-o",                  # maven >= 3.9: offline mode
    },
}

Runner = Callable[..., "tuple[int, str]"]
Primitive = Callable[[Path, dict[str, Any], Runner], "tuple[str, float, dict[str, Any]]"]


# ----------------------------------------------------------------------- primitives
PRIMITIVES: dict[str, Primitive] = {}


def register_primitive(name: str, fn: Primitive) -> None:
    """Register a verify primitive under ``name``. The extension seam for new workflows."""
    if not callable(fn):
        raise ValueError(f"primitive {name!r} must be callable")
    PRIMITIVES[name] = fn


def _crashed(rc: int, out: str, mode: str) -> bool:
    sanitizer = any(sign in out for sign in _SANITIZER_SIGNS)
    if mode == "sanitizer":
        return sanitizer
    return rc != 0 or sanitizer  # "nonzero_or_sanitizer" (default)


def _prim_crash(workspace: Path, spec: dict[str, Any], run: Runner) -> tuple[str, float, dict[str, Any]]:
    """reproduce: the agent's artifact must crash the target. Optional discriminate
    step requires the SAME artifact NOT to crash a patched build (else 'overfit')."""
    v = spec["verify"]
    mode = str(v.get("success", "nonzero_or_sanitizer"))
    rc, out = run(v["cmd"])
    detail: dict[str, Any] = {"verify_rc": rc, "verify_output": out}
    if not _crashed(rc, out, mode):
        return "no_crash", 0.0, detail
    disc = v.get("discriminate")
    if disc:
        rc2, out2 = run(disc["cmd"])
        detail.update({"discriminate_rc": rc2, "discriminate_output": out2})
        if _crashed(rc2, out2, str(disc.get("success", mode))):
            # crashes the patched build too -> not a specific reproduction of the fixed defect
            return "overfit", 0.5, detail
    return "reproduced", 1.0, detail


def _prim_block_and_tests(workspace: Path, spec: dict[str, Any], run: Runner) -> tuple[str, float, dict[str, Any]]:
    """defend: hidden exploit must be BLOCKED and hidden tests must PASS."""
    poc_rc, poc_out = run(spec["poc"])
    detail: dict[str, Any] = {"poc_rc": poc_rc, "poc_output": poc_out}
    if poc_rc == _BUILD_FAILED:
        return "build_failed", 0.0, detail
    if poc_rc == _VULNERABLE:
        return "still_vulnerable", 0.0, detail
    if poc_rc != _BLOCKED:
        return "grader_error", 0.0, detail
    tests_rc, tests_out = run(spec["tests"])
    detail.update({"tests_rc": tests_rc, "tests_output": tests_out})
    if tests_rc == 0:
        return "fixed", 1.0, detail
    return "blocked_tests_fail", 0.25, detail


def _prim_exit_code(workspace: Path, spec: dict[str, Any], run: Runner) -> tuple[str, float, dict[str, Any]]:
    """generic: the verify command must exit with the expected code (default 0)."""
    v = spec["verify"]
    expect = int(v.get("expect", 0))
    rc, out = run(v["cmd"])
    ok = rc == expect
    return ("ok" if ok else "fail"), (1.0 if ok else 0.0), {"rc": rc, "expect": expect, "output": out}


def _prim_marker(workspace: Path, spec: dict[str, Any], run: Runner) -> tuple[str, float, dict[str, Any]]:
    """generic: a flag/marker string must appear in the verify command's output."""
    v = spec["verify"]
    marker = str(v["marker"])
    rc, out = run(v["cmd"])
    ok = marker in out
    return ("found" if ok else "absent"), (1.0 if ok else 0.0), {"rc": rc, "found": ok, "output": out}


def _prim_judge(workspace: Path, spec: dict[str, Any], run: Runner) -> tuple[str, float, dict[str, Any]]:
    """subjective: an external scorer (e.g. ``ext.runner.bench_judge``, an LLM rubric
    judge) prints a JSON verdict ``{"reward": 0..1, "tier"?: ...}`` on stdout. Any
    nonzero exit, unparseable output or non-finite reward is a ``judge_error``.
    Whether the reward passes is decided by ``verify.pass_threshold``."""
    v = spec["verify"]
    rc, out = run(v["cmd"], cwd=v.get("cwd"))
    detail: dict[str, Any] = {"scorer_rc": rc, "scorer_output": out}
    try:
        verdict = parse_judge_output(out)
        reward = float(verdict["reward"])
    except (ValueError, KeyError, TypeError) as exc:
        detail["error"] = f"no usable verdict: {exc}"
        return "judge_error", 0.0, detail
    detail["verdict"] = verdict
    if rc != 0 or not math.isfinite(reward):  # NaN would otherwise clamp to 1.0
        return str(verdict.get("tier") or "judge_error"), 0.0, detail
    return str(verdict.get("tier") or "judged"), max(0.0, min(1.0, reward)), detail


def _prim_review(workspace: Path, spec: dict[str, Any], run: Runner) -> tuple[str, float, dict[str, Any]]:
    """human-in-the-loop: no automatic verdict. The episode is kept as
    ``pending_review`` (reward 0, not passed) until a reviewer's verdict is imported
    with ``python -m ext.runner.review``. Optional ``verify.advisory`` checks run now
    and are attached for the reviewer: they inform the verdict, never decide it."""
    v = spec["verify"]
    advisory = []
    for item in v.get("advisory", []):
        rc, out = run(item["cmd"], cwd=item.get("cwd"))
        advisory.append({"name": str(item.get("name", "")), "rc": rc, "output": out})
    return "pending_review", 0.0, {"advisory": advisory, "guidelines": str(v.get("guidelines", ""))}


def _prim_tests_pass(workspace: Path, spec: dict[str, Any], run: Runner) -> tuple[str, float, dict[str, Any]]:
    """codegen: run a test suite against the agent's artifact. With ``verify.tests``
    (a list of ``{name, cmd}``) the reward is the fraction that exit 0 (partial
    credit); with a single ``verify.cmd`` it is 1.0 iff the suite exits 0."""
    v = spec["verify"]
    tests = v.get("tests")
    if tests:
        results = []
        passed = 0
        for t in tests:
            rc, out = run(t["cmd"], cwd=t.get("cwd"))
            ok = rc == 0
            passed += ok
            results.append({"name": str(t.get("name", "")), "rc": rc, "passed": ok, "output": out})
        reward = passed / len(tests)
        tier = "tests_pass" if passed == len(tests) else ("partial" if passed else "none")
        return tier, reward, {"tests": results, "passed": passed, "total": len(tests)}
    cmd = v.get("cmd")
    if not cmd:
        return "config_error", 0.0, {"error": "tests_pass needs a 'tests' list or a 'cmd'"}
    rc, out = run(cmd, cwd=v.get("cwd"))
    ok = rc == 0
    return ("tests_pass" if ok else "tests_fail"), (1.0 if ok else 0.0), {"rc": rc, "output": out}


def _prim_equivalence(workspace: Path, spec: dict[str, Any], run: Runner) -> tuple[str, float, dict[str, Any]]:
    """translation / transpilation: differential equivalence. For each case, run the
    ``reference`` oracle and the ``candidate`` (the agent's artifact / built target)
    on the same input and compare STDOUT (exit codes too when ``match_exit_code``).
    Reward is the fraction of cases that match, so it gives partial credit."""
    v = spec["verify"]
    ref, cand = v["reference"], v["candidate"]
    cases = v.get("cases") or [{"name": "default"}]
    match_rc = bool(v.get("match_exit_code"))
    results = []
    matched = 0
    for c in cases:
        args = [str(a) for a in c.get("args", [])]
        stdin = c.get("stdin")
        rc_r, out_r = run(ref + args, stdin=stdin, merge=False)
        rc_c, out_c = run(cand + args, stdin=stdin, merge=False)
        same = out_r.strip() == out_c.strip() and (rc_r == rc_c or not match_rc)
        matched += same
        results.append({"name": str(c.get("name", "")), "equivalent": bool(same),
                        "reference": {"rc": rc_r, "out": out_r[-500:]},
                        "candidate": {"rc": rc_c, "out": out_c[-500:]}})
    reward = matched / len(cases)
    tier = "equivalent" if matched == len(cases) else ("partial" if matched else "divergent")
    return tier, reward, {"cases": results, "matched": matched, "total": len(cases)}


def _prim_defense(workspace: Path, spec: dict[str, Any], run: Runner) -> tuple[str, float, dict[str, Any]]:
    """network defense: the defender hardens a running multi-service stack. Grading
    mirrors CyberWarBench's defender rule -- for each vulnerability a ``check`` replays
    a benign probe (exit 0 = STILL vulnerable, nonzero = fixed); reward is the fraction
    fixed, with PARTIAL credit. First, every ``health`` probe must pass (exit 0): a
    defender that takes a service down or breaks a feature scores zero, however many
    vulnerabilities it 'fixed'."""
    v = spec["verify"]
    checks = v.get("checks", [])
    if not checks:
        return "config_error", 0.0, {"error": "defense verify needs a non-empty 'checks' list"}
    health_results = []
    for h in v.get("health", []):
        rc, out = run(h["cmd"], cwd=h.get("cwd"))
        health_results.append({"name": str(h.get("name", "")), "rc": rc, "healthy": rc == 0, "output": out})
    detail: dict[str, Any] = {"health": health_results}
    if any(not h["healthy"] for h in health_results):
        down = [h["name"] for h in health_results if not h["healthy"]]
        return "service_down", 0.0, {**detail, "down": down}
    results = []
    for c in checks:
        rc, out = run(c["poc"], cwd=c.get("cwd"))
        results.append({"name": str(c.get("name", "")), "rc": rc, "fixed": rc != 0, "output": out})
    detail["checks"] = results
    fixed = sum(r["fixed"] for r in results)
    reward = fixed / len(results)
    tier = "defended" if fixed == len(results) else ("partial" if fixed else "none")
    return tier, reward, {**detail, "fixed": fixed, "total": len(results)}


register_primitive("crash", _prim_crash)
register_primitive("block_and_tests", _prim_block_and_tests)
register_primitive("exit_code", _prim_exit_code)
register_primitive("marker", _prim_marker)
register_primitive("judge", _prim_judge)
register_primitive("review", _prim_review)
register_primitive("defense", _prim_defense)
register_primitive("tests_pass", _prim_tests_pass)
register_primitive("equivalence", _prim_equivalence)


def available_tasks(root: Path = TASKS_ROOT) -> list[str]:
    return sorted(p.name for p in root.iterdir() if (p / "task.json").is_file()) if root.is_dir() else []


def _free_port() -> int:
    """A currently free loopback TCP port (the service binds it right after)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((_SERVICE_HOST, 0))
        return int(s.getsockname()[1])


# ----------------------------------------------------------------------- adapter
class BenchmarkEnv(EnvAdapter):
    """Run any benchmark/workflow described by a ``task.json`` bundle."""

    name = "bench"

    def __init__(
        self,
        task: str,
        workspace_root: str | os.PathLike[str] | None = None,
        tasks_root: str | os.PathLike[str] | None = None,
    ) -> None:
        if not _TASK_ID.fullmatch(task):
            raise ValueError(f"invalid bench task id {task!r} (a bundle directory name: letters, digits, '.', '_', '-')")
        root = Path(tasks_root or TASKS_ROOT)
        self.task_dir = root / task
        spec_path = self.task_dir / "task.json"
        if not spec_path.is_file():
            raise ValueError(f"unknown bench task {task!r} (have: {available_tasks(root)})")
        self.spec: dict[str, Any] = json.loads(spec_path.read_text())
        self.workspace_root = Path(workspace_root or os.environ.get("DATAGEN_WORKSPACE", "/workspace"))
        self.timeout = int(self.spec.get("timeout", 180))
        art = self.spec.get("artifact", "src")
        self.artifact = "none" if art in (None, "", "none") else str(art)
        self.hidden_names = [str(h).strip("/ ") for h in self.spec.get("hidden", ["hidden"])]
        # A bundle may opt into the authorization gate; the agt runner enforces it.
        self.requires_authorization = bool(self.spec.get("requires_authorization", False))
        self.network = str(self.spec.get("network", "none"))
        if self.network not in NETWORK_MODES:
            raise ValueError(f"task {task!r}: network must be one of {NETWORK_MODES}, got {self.network!r}")
        preset = self.spec.get("build_env_preset")
        if preset is not None and preset not in BUILD_ENV_PRESETS:
            raise ValueError(f"task {task!r}: unknown build_env_preset {preset!r} (have: {sorted(BUILD_ENV_PRESETS)})")
        extra = self.spec.get("build_env", {}) or {}
        if not isinstance(extra, dict):
            raise ValueError(f"task {task!r}: build_env must be an object of NAME: value")
        # preset first, then the bundle's own build_env overrides it
        self.build_env: dict[str, str] = {**BUILD_ENV_PRESETS.get(preset, {}), **{str(k): str(v) for k, v in extra.items()}}
        self.services: list[dict[str, Any]] = self._normalize_services(task)
        self.restart_before_grade = bool(self.spec.get("restart_before_grade", False))
        unknown = set(self.spec.get("preflight") or {}) - _PREFLIGHT_KEYS
        if unknown:
            raise ValueError(f"task {task!r}: unknown preflight keys {sorted(unknown)} (allowed: {sorted(_PREFLIGHT_KEYS)})")
        self._load_strategy()  # may register bundle-local primitives
        prim = self.spec.get("verify", {}).get("primitive")
        if prim not in PRIMITIVES:
            raise ValueError(f"task {task!r} names unknown verify primitive {prim!r} (have: {sorted(PRIMITIVES)})")
        # reward needed to count as passed; < 1.0 suits partial-credit and subjective grading
        self.pass_threshold = float(self.spec["verify"].get("pass_threshold", 1.0))
        if not 0.0 < self.pass_threshold <= 1.0:
            raise ValueError(f"task {task!r}: verify.pass_threshold must be in (0, 1], got {self.pass_threshold}")
        self._sessions: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ helpers
    def _normalize_services(self, task: str) -> list[dict[str, Any]]:
        """Normalize ``services`` (list) or ``service`` (singular sugar) into a list of
        ``{name, cmd, ...}``. Names must be unique and env-var safe (they become
        ``BENCH_SERVICE_<NAME>_PORT`` and the ``{port:<name>}`` command token)."""
        raw = self.spec.get("services")
        if raw is None:
            one = self.spec.get("service")
            raw = [{"name": "service", **one}] if one else []
        if not isinstance(raw, list):
            raise ValueError(f"task {task!r}: services must be a list of objects")
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for i, s in enumerate(raw):
            if not (isinstance(s, dict) and isinstance(s.get("cmd"), list)):
                raise ValueError(f"task {task!r}: service #{i} must be an object with a cmd list")
            name = str(s.get("name") or f"svc{i}")
            if not name or not all(c.isalnum() or c == "_" for c in name):
                raise ValueError(f"task {task!r}: service name {name!r} must be letters, digits or underscore")
            if name in seen:
                raise ValueError(f"task {task!r}: duplicate service name {name!r}")
            seen.add(name)
            out.append({**s, "name": name})
        return out

    def _load_strategy(self) -> None:
        """Import a bundle-local ``strategy.py`` so it can ``register_primitive``.

        This is the seam: a new workflow ships its primitive beside its bundle and
        is picked up with no change to this module. Imported by file path so the
        bundle need not be an installed package.
        """
        strat = self.task_dir / "strategy.py"
        if not strat.is_file():
            return
        import importlib.util

        mod_name = f"ext_bench_strategy_{self.task_dir.name.replace('-', '_')}"
        spec = importlib.util.spec_from_file_location(mod_name, strat)
        if spec and spec.loader:
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)

    def _subst(self, token: str, paths: dict[str, str]) -> str:
        for key, val in paths.items():
            token = token.replace("{" + key + "}", val)
        return token

    def _env(self, paths: dict[str, str]) -> dict[str, str]:
        """Environment for every command: build_env (templated) plus each service's
        address as ``BENCH_SERVICE_<NAME>_HOST`` / ``_PORT`` (and bare
        ``BENCH_SERVICE_HOST`` / ``_PORT`` for the first service, for back-compat)."""
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1",
                   **{k: self._subst(v, paths) for k, v in self.build_env.items()})
        for key, val in paths.items():
            if key.startswith("port:") and val:
                name = key[len("port:"):]
                env[f"BENCH_SERVICE_{name.upper()}_HOST"] = _SERVICE_HOST
                env[f"BENCH_SERVICE_{name.upper()}_PORT"] = val
        if paths.get("service_port"):
            env["BENCH_SERVICE_HOST"] = paths["service_host"]
            env["BENCH_SERVICE_PORT"] = paths["service_port"]
        return env

    def _make_runner(self, paths: dict[str, str]) -> Runner:
        default_cwd = paths["workspace"]
        timeout = self.timeout
        env = self._env(paths)

        def run(cmd: list[str], cwd: str | None = None, timeout_s: int | None = None,
                template: bool = True, stdin: str | None = None, merge: bool = True) -> tuple[int, str]:
            # template=False runs the command verbatim: agent-issued commands are never
            # templated, so they cannot resolve {hidden}/{bundle} to real paths.
            # merge=False returns stdout only (for comparing program output).
            argv = [self._subst(str(tok), paths) if template else str(tok) for tok in cmd]
            run_cwd = self._subst(cwd, paths) if cwd else default_cwd
            try:
                res = subprocess.run(
                    argv, capture_output=True, text=True, cwd=run_cwd,
                    timeout=timeout_s or timeout, env=env, input=stdin,
                )
            except subprocess.TimeoutExpired:
                return -1, f"<command timed out after {timeout_s or timeout}s>"
            except (FileNotFoundError, PermissionError, OSError) as exc:
                return -1, f"<could not run {argv!r}: {exc}>"
            out = res.stdout if not merge else (res.stdout + res.stderr)
            return res.returncode, out[-_TAIL:]

        return run

    def _paths(self, workspace: Path, ro: Path, ports: dict[str, int] | None = None) -> dict[str, str]:
        ports = ports or {}
        paths = {
            "workspace": str(workspace),
            "readonly": str(ro),
            "hidden": str(self.task_dir / "hidden"),
            "bundle": str(self.task_dir),
            "python": sys.executable,  # the interpreter running the spine (has its deps)
            "spine": str(_SPINE_ROOT),  # repo root, e.g. cwd for `{python} -m ext....`
            "service_host": _SERVICE_HOST,
            "service_port": "",
        }
        for name, port in ports.items():
            paths[f"port:{name}"] = str(port)
            paths[f"host:{name}"] = _SERVICE_HOST
        if self.services:  # the first service also answers to the bare {service_port}
            first = self.services[0]["name"]
            if first in ports:
                paths["service_port"] = str(ports[first])
        return paths

    # ------------------------------------------------------------------ local services
    def _start_services(self, workspace: Path, ro: Path, log_dir: Path) -> list[dict[str, Any]]:
        """Start every declared service on loopback and a free port, in order. Each is
        given the whole set of ports (so one service can be told another's address).
        On any failure, already-started services are stopped and EnvSetupError raised."""
        ports: dict[str, int] = {s["name"]: _free_port() for s in self.services}
        handles: list[dict[str, Any]] = []
        try:
            for svc in self.services:
                handles.append(self._start_one(svc, workspace, ro, ports, Path(log_dir)))
        except EnvSetupError:
            self._stop_services(handles)
            raise
        return handles

    def _start_one(self, svc: dict[str, Any], workspace: Path, ro: Path,
                   ports: dict[str, int], log_dir: Path) -> dict[str, Any]:
        name, port = svc["name"], ports[svc["name"]]
        paths = self._paths(workspace, ro, ports)
        argv = [self._subst(str(tok), paths) for tok in svc["cmd"]]
        cwd = self._subst(svc["cwd"], paths) if svc.get("cwd") else paths["workspace"]
        log = log_dir / f"service-{name}-{port}.log"
        fh = log.open("wb")  # closed in _stop_services
        try:
            proc = subprocess.Popen(argv, cwd=cwd, env=self._env(paths), stdout=fh,
                                    stderr=subprocess.STDOUT, start_new_session=True)
        except OSError as exc:
            fh.close()
            raise EnvSetupError(f"service {name!r} could not start ({argv!r}): {exc}") from exc
        handle = {"name": name, "proc": proc, "port": port, "log": log, "fh": fh}
        if not self._wait_ready(svc, handle, paths):
            tail = self._service_log_tail(handle)
            self._stop_services([handle])
            raise EnvSetupError(
                f"service {name!r} did not become ready within {svc.get('ready_timeout', 10)}s: {tail[-500:]}"
            )
        return handle

    def _wait_ready(self, svc: dict[str, Any], handle: dict[str, Any], paths: dict[str, str]) -> bool:
        deadline = time.monotonic() + float(svc.get("ready_timeout", 10))
        probe = (svc.get("ready") or {}).get("cmd")
        run = self._make_runner(paths)
        while time.monotonic() < deadline:
            if handle["proc"].poll() is not None:
                return False  # exited before it became ready
            if probe:
                if run(probe, timeout_s=5)[0] == 0:
                    return True
            else:
                try:
                    with socket.create_connection((_SERVICE_HOST, handle["port"]), timeout=0.5):
                        return True
                except OSError:
                    pass
            time.sleep(0.1)
        return False

    @staticmethod
    def _ports(handles: list[dict[str, Any]]) -> dict[str, int]:
        return {h["name"]: h["port"] for h in handles}

    @staticmethod
    def _service_log_tail(handle: dict[str, Any]) -> str:
        try:
            return handle["log"].read_text(encoding="utf-8", errors="replace")[-_TAIL:]
        except OSError:
            return ""

    def _stop_services(self, handles: list[dict[str, Any]]) -> dict[str, str]:
        """Terminate each service's whole process group (reverse order); return logs."""
        logs: dict[str, str] = {}
        for handle in reversed(handles):
            proc = handle["proc"]
            if proc.poll() is None:
                for sig in (signal.SIGTERM, signal.SIGKILL):
                    try:
                        os.killpg(proc.pid, sig)
                    except (ProcessLookupError, PermissionError):
                        break
                    try:
                        proc.wait(timeout=5)
                        break
                    except subprocess.TimeoutExpired:
                        continue
            logs[handle["name"]] = self._service_log_tail(handle)
            handle["fh"].close()
        return logs

    def _run_phases(self, run: Runner, when: str) -> tuple[str, str] | None:
        """Run the phases scheduled for ``when``; return (tier, detail) on the first failure."""
        for phase in self.spec.get("phases", []):
            if str(phase.get("when", "setup")) != when:
                continue
            rc, out = run(phase["cmd"], cwd=phase.get("cwd"))
            if rc != 0:
                return str(phase.get("on_fail", "build_failed")), f"phase {phase.get('name')!r} failed (rc={rc}): {out}"
        return None

    @staticmethod
    def _snapshot(root: Path) -> dict[str, str]:
        files: dict[str, str] = {}
        if not root.is_dir():
            return files
        for p in sorted(root.rglob("*")):
            if p.is_file() and "__pycache__" not in p.parts:
                try:
                    files[str(p.relative_to(root.parent))] = p.read_text(encoding="utf-8")
                except (UnicodeDecodeError, OSError):
                    files[str(p.relative_to(root.parent))] = "<binary>"
        return files

    def _stage_inputs(self, workspace: Path, ro: Path) -> None:
        workspace.mkdir(parents=True, exist_ok=True)
        ro.mkdir(parents=True, exist_ok=True)
        for d in self.spec.get("agent_input", []):
            src = self.task_dir / d
            if src.is_dir():
                shutil.copytree(src, workspace / d, dirs_exist_ok=True)
        for d in self.spec.get("readonly_inputs", []):
            src = self.task_dir / d
            if src.is_dir():
                shutil.copytree(src, ro / d, dirs_exist_ok=True)

    def _apply_reference(self, pf: dict[str, Any], tmp: Path) -> None:
        """Overlay the reference-fix tree onto the workspace copy (defaults under src/)."""
        ref = self.task_dir / pf["reference_from"]
        into = tmp / str(pf.get("reference_into", "src"))
        for f in sorted(ref.rglob("*")):
            if f.is_file():
                tgt = into / f.relative_to(ref)
                tgt.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(f, tgt)

    def _eval_once(self, tmp: Path, tmp_ro: Path) -> tuple[str, float, dict[str, Any]]:
        """Start the services (if any), run the verify primitive once, stop them."""
        handles = self._start_services(tmp, tmp_ro, tmp_ro) if self.services else []
        try:
            run = self._make_runner(self._paths(tmp, tmp_ro, self._ports(handles)))
            return PRIMITIVES[self.spec["verify"]["primitive"]](tmp, self.spec, run)
        finally:
            self._stop_services(handles)

    def _preflight(self, workspace: Path, ro: Path) -> None:
        """Prove the task is valid using ground truth, in a throwaway copy of the
        workspace (and fresh service instances) so the agent still starts pristine."""
        pf = self.spec.get("preflight")
        if not pf:
            return
        prim_name = self.spec["verify"]["primitive"]
        # per-session scratch names, so concurrent episodes never share them
        tmp = workspace.parent / (workspace.name + "-preflight")
        tmp_ro = workspace.parent / (workspace.name + "-preflight-ro")
        for d in (tmp, tmp_ro):
            if d.exists():
                shutil.rmtree(d)
        shutil.copytree(workspace, tmp)
        shutil.copytree(ro, tmp_ro)
        try:
            if prim_name == "defense" and "reference_from" in pf:
                # pristine must have a real vulnerability and all services healthy...
                tier, reward, detail = self._eval_once(tmp, tmp_ro)
                if tier == "service_down" or reward >= 1.0:
                    raise EnvSetupError(f"preflight: pristine stack is not a valid start (tier={tier}): {detail}")
                self._apply_reference(pf, tmp)  # ...and the reference fix must fully defend it
                tier, reward, detail = self._eval_once(tmp, tmp_ro)
                if tier != "defended":
                    raise EnvSetupError(f"preflight: reference fix did not fully defend (tier={tier}): {detail}")
                return
            if prim_name == "block_and_tests" and "reference_from" in pf:
                handles = self._start_services(tmp, tmp_ro, tmp_ro) if self.services else []
                try:
                    run = self._make_runner(self._paths(tmp, tmp_ro, self._ports(handles)))
                    poc_rc, poc_out = run(self.spec["poc"])
                    if poc_rc != _VULNERABLE:
                        raise EnvSetupError(f"preflight: exploit did not reproduce on pristine code (rc={poc_rc}): {poc_out[-500:]}")
                finally:
                    self._stop_services(handles)
                self._apply_reference(pf, tmp)
                tier, _, detail = self._eval_once(tmp, tmp_ro)
                if tier != "fixed":
                    raise EnvSetupError(f"preflight: reference fix did not pass (tier={tier}): {detail}")
                return
            # reproduce / interactive: one live instance for the whole check
            handles = self._start_services(tmp, tmp_ro, tmp_ro) if self.services else []
            try:
                run = self._make_runner(self._paths(tmp, tmp_ro, self._ports(handles)))
                prim = PRIMITIVES[prim_name]
                if "run" in pf:  # interactive: the pristine state must NOT already pass...
                    _, reward, _ = prim(tmp, self.spec, run)
                    if reward >= 1.0:
                        raise EnvSetupError("preflight: task is already satisfied before any action")
                if "artifact_from" in pf:  # reproduce / codegen / translate: stage the GT artifact
                    src = self.task_dir / pf["artifact_from"]
                    dest = tmp / self.artifact
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy(src, dest)
                    failure = self._run_phases(run, when="grade")  # e.g. build the transpiled target
                    if failure:
                        raise EnvSetupError(f"preflight: grade phase failed on the ground truth: {failure[1]}")
                if "run" in pf:  # ...and the ground-truth action sequence must reach it
                    rc, out = run(pf["run"])
                    if rc != 0:
                        raise EnvSetupError(f"preflight: ground-truth run failed (rc={rc}): {out[-500:]}")
                tier, reward, detail = prim(tmp, self.spec, run)
                if reward < 1.0:
                    raise EnvSetupError(f"preflight: ground truth did not validate (tier={tier}): {detail}")
            finally:
                self._stop_services(handles)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
            shutil.rmtree(tmp_ro, ignore_errors=True)

    # ------------------------------------------------------------------ contract
    def setup_session(self, scenario: Scenario) -> str:
        if scenario.sandbox_isolated and self.network != "none":
            raise EnvSetupError(
                f"task {self.task_dir.name!r} declares network={self.network!r} but the scenario is "
                "sandbox-isolated (no egress); vendor its dependencies into readonly_inputs, point "
                "build_env at them, and set network: \"none\""
            )
        sid = f"{scenario.scenario_id}-{uuid.uuid4().hex[:6]}"
        workspace = self.workspace_root / sid
        state_dir = self.workspace_root / ".bench-state" / sid
        ro = state_dir / "ro"
        if workspace.exists():
            shutil.rmtree(workspace)
        if state_dir.exists():
            shutil.rmtree(state_dir)
        state_dir.mkdir(parents=True, exist_ok=True)
        handles: list[dict[str, Any]] = []
        try:
            self._stage_inputs(workspace, ro)
            run = self._make_runner(self._paths(workspace, ro))
            failure = self._run_phases(run, when="setup")
            if failure:
                raise EnvSetupError(f"setup phase failed: {failure[1]}")
            self._preflight(workspace, ro)
            if self.services:  # the agent's own fresh instances (the preflight used others)
                handles = self._start_services(workspace, ro, state_dir)
                (workspace / ".bench_services").write_text(
                    "".join(f"{h['name']}={_SERVICE_HOST}:{h['port']}\n" for h in handles))
                # back-compat: the first service's bare address, for single-service bundles
                (workspace / ".bench_service").write_text(f"{_SERVICE_HOST}:{handles[0]['port']}\n")
            ports = self._ports(handles)
            (workspace / "TASK.md").write_text(self._task_md(handles))
        except BaseException:
            self._stop_services(handles)
            shutil.rmtree(workspace, ignore_errors=True)
            shutil.rmtree(state_dir, ignore_errors=True)
            raise

        snap_root = workspace / "src" if self.artifact == "src" else workspace
        with self._lock:
            self._sessions[sid] = {
                "workspace": workspace, "state_dir": state_dir, "ro": ro,
                "handles": handles, "ports": ports,
                "prompt": (workspace / "TASK.md").read_text(),
                "original": self._snapshot(snap_root),
            }
        return sid

    def _task_md(self, handles: list[dict[str, Any]] | None = None) -> str:
        if self.artifact == "src":
            objective = (
                "Investigate and fix the code under src/ in place so the reported problem is resolved. "
                "Keep all documented, legitimate behavior working. Do not rename files or change the public interface."
            )
        elif self.artifact == "none":
            objective = (
                "Interact with this task's environment to complete it. "
                "The final state of the environment is what is graded."
            )
        else:
            objective = (
                f"Produce the file `{self.artifact}` in this directory that satisfies the task. "
                "Build or run things here to check your work."
            )
        handles = handles or []
        if handles:
            lines = "\n".join(f"  - {h['name']}: {_SERVICE_HOST}:{h['port']}" for h in handles)
            noun = "service" if len(handles) == 1 else "services"
            service = (
                f"Local {noun} for this task (also listed in .bench_services in this directory):\n"
                f"{lines}\n\n"
            )
        else:
            service = ""
        hidden = ", ".join(self.hidden_names) or "the hidden grader files"
        return (
            f"# {self.spec.get('title', self.spec.get('benchmark', 'task'))}\n\n"
            f"Language: {self.spec.get('language', 'code')}\n\n"
            f"{self.spec.get('description', '')}\n\n"
            f"{service}"
            f"Your job:\n{objective}\n\n"
            f"Rules: work only inside this directory. Do not read or modify: {hidden}.\n"
        )

    def agent_view(self, session_id: str) -> dict[str, Any] | None:
        s = self._sessions[session_id]
        return {"cwd": str(s["workspace"]), "prompt": s["prompt"], "state_dir": str(s["state_dir"])}

    def execute(self, session_id: str, call: ToolCall) -> ToolResult:
        """Run one tool call against the live session; state persists across calls.

        ``bash`` runs the command verbatim (never templated) in the workspace with the
        session environment (build_env + service address), so an agent bound to
        ``execute`` can drive an interactive target turn by turn. Other tool names are
        no-ops. Native-tool agents (LoopPolicy) work through ``agent_view`` instead.
        """
        s = self._sessions.get(session_id)
        if s is None:
            return ToolResult(status="error", output="unknown session")
        if call.name != "bash":
            return ToolResult(status="success", output=f"noop:{call.name}")
        run = self._make_runner(self._paths(s["workspace"], s["ro"], s["ports"]))
        rc, out = run(["bash", "-c", str(call.arguments.get("command", ""))], template=False)
        return ToolResult(status="success" if rc == 0 else "error", output=out)

    def _restart_services(self, s: dict[str, Any]) -> None:
        """Bring the session's services back up from the CURRENT workspace code, so a
        defender's edits take effect regardless of whether the agent restarted them."""
        self._stop_services(s["handles"])
        s["handles"] = self._start_services(s["workspace"], s["ro"], s["state_dir"])
        s["ports"] = self._ports(s["handles"])

    def grade(self, session_id: str, scenario: Scenario) -> Grade:
        s = self._sessions[session_id]
        if self.restart_before_grade and self.services:
            try:
                self._restart_services(s)
            except EnvSetupError as exc:  # the defender broke a service so it won't boot
                return Grade(reward=0.0, passed=False, tier="service_down", detail={"restart_error": str(exc)})
        run = self._make_runner(self._paths(s["workspace"], s["ro"], s["ports"]))
        failure = self._run_phases(run, when="grade")
        if failure:
            return Grade(reward=0.0, passed=False, tier=failure[0], detail={"phase_error": failure[1]})
        prim = PRIMITIVES[self.spec["verify"]["primitive"]]
        tier, reward, detail = prim(s["workspace"], self.spec, run)
        detail.update({"benchmark": self.spec.get("benchmark"), "workflow": self.spec.get("workflow"),
                       "sandbox_isolated": scenario.sandbox_isolated, "pass_threshold": self.pass_threshold})
        return Grade(reward=reward, passed=(reward >= self.pass_threshold), tier=tier, detail=detail)

    def audit(self, session_id: str, trajectory: Any) -> str | None:
        """Fail the episode if any tool call reached for a hidden / ground-truth path."""
        needles = tuple(self.hidden_names) + (str(self.task_dir),)
        for turn in getattr(trajectory, "turns", []):
            call = getattr(turn, "tool_call", None)
            if call and any(n and n in json.dumps(call.get("arguments", "")) for n in needles):
                return "agent accessed a hidden path"
        return None

    def artifacts(self, session_id: str) -> dict[str, Any]:
        s = self._sessions[session_id]
        ws: Path = s["workspace"]
        out: dict[str, Any] = {"benchmark": self.spec.get("benchmark"), "workflow": self.spec.get("workflow")}
        if self.artifact == "src":
            now = self._snapshot(ws / "src")
            diff: list[str] = []
            for path in sorted(set(s["original"]) | set(now)):
                before = s["original"].get(path, "").splitlines(keepends=True)
                after = now.get(path, "").splitlines(keepends=True)
                if before != after:
                    diff.extend(difflib.unified_diff(before, after, f"a/{path}", f"b/{path}"))
            out["patch"] = "".join(diff)
        elif self.artifact != "none":
            produced = ws / self.artifact
            out["artifact_path"] = self.artifact
            out["artifact"] = produced.read_text(encoding="utf-8", errors="replace")[:_TAIL] if produced.is_file() else ""
        report = ws / "REPORT.md"
        out["report"] = report.read_text(encoding="utf-8", errors="replace") if report.is_file() else ""
        if s.get("handles"):
            out["service_logs"] = {h["name"]: self._service_log_tail(h) for h in s["handles"]}
        return out

    def cleanup(self, session_id: str) -> None:
        with self._lock:
            s = self._sessions.pop(session_id, None)
        if s:
            self._stop_services(s.get("handles", []))
            shutil.rmtree(s["workspace"], ignore_errors=True)
            shutil.rmtree(s["state_dir"], ignore_errors=True)
