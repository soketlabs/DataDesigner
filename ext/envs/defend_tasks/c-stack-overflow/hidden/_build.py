"""Shared build helper for the hidden PoC and tests (compiles with ASan)."""
import os
import subprocess


def build(workspace: str, out_dir: str) -> tuple[str | None, str]:
    exe = os.path.join(out_dir, "record")
    src = os.path.join(workspace, "src", "record.c")
    res = subprocess.run(
        ["gcc", "-std=c11", "-fsanitize=address", "-fno-omit-frame-pointer", "-g", "-O0", "-o", exe, src],
        capture_output=True, text=True, timeout=120,
    )
    return (exe if res.returncode == 0 else None), res.stderr[-3000:]


def run(exe: str, stdin: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, ASAN_OPTIONS="detect_leaks=0:abort_on_error=0")
    return subprocess.run([exe], input=stdin, capture_output=True, text=True, timeout=30, env=env)
