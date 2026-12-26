# SPDX-FileCopyrightText: Copyright (c) 2026 Soket Labs. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Fleet observer: classification, streak accounting, courtesy rule, quarantine."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from ext.ops.fleet.observer import (
    FleetConfig,
    apply_quarantine,
    classify_node,
    load_config,
    update_streaks,
)


def _node(name, state, gres="gpu:h100:8", reason=""):
    return {"name": name, "state": state, "gres": gres, "partition": "defq", "reason": reason}


def test_classification_covers_every_bucket():
    cfg = FleetConfig(exclude_nodes=["skip1"])
    held = {"mine1"}
    cases = [
        (_node("free1",  "idle"),                                  "free"),
        (_node("busy1",  "mixed"),                                 "mixed"),
        (_node("busy2",  "allocated"),                             "unusable"),
        (_node("broken", "drained"),                               "unusable"),
        (_node("skip1",  "idle"),                                  "excluded"),
        (_node("mine1",  "idle"),                                  "held"),
        (_node("cpuonly","idle", gres=""),                         "wrong_gres"),
    ]
    for node, want in cases:
        got = classify_node(node, cfg, held)
        assert got == want, (node["name"], want, got)


def test_streak_counts_consecutive_free_ticks_and_resets_on_a_gap():
    prev = {}
    s1 = update_streaks(prev,            ["a", "b"], "t1")
    s2 = update_streaks({"streaks": s1}, ["a", "b"], "t2")
    s3 = update_streaks({"streaks": s2}, ["b"],      "t3")   # a dropped out
    s4 = update_streaks({"streaks": s3}, ["a", "b"], "t4")   # a comes back from zero
    assert s2["a"]["count"] == 2 and s2["b"]["count"] == 2
    assert "a" not in s3 and s3["b"]["count"] == 3
    assert s4["a"]["count"] == 1 and s4["b"]["count"] == 4
    assert s2["a"]["first_seen"] == "t1"  # first_seen is preserved across ticks


def test_quarantine_expires_after_the_configured_window():
    now = 1_000_000.0
    prev = {"quarantine": {"old": now - 25 * 3600,   # expired
                           "fresh": now - 1 * 3600,  # kept
                           "bad": "not-a-number"}}   # dropped silently
    kept = apply_quarantine(prev, now, hours=24)
    assert kept == {"fresh": now - 1 * 3600}


def test_config_file_overrides_defaults():
    with tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False) as fh:
        fh.write('partitions   = ["defq", "pretrain"]\n')
        fh.write('min_streak   = 3\n')
        fh.write('courtesy     = false\n')
        fh.write('exclude_nodes= ["n1", "n2"]\n')
        path = Path(fh.name)
    cfg = load_config(path)
    assert cfg.partitions == ["defq", "pretrain"]
    assert cfg.min_streak == 3
    assert cfg.courtesy is False
    assert cfg.exclude_nodes == ["n1", "n2"]


def test_observer_writes_state_safely(tmp_path):
    from ext.ops.fleet.observer import save
    p = tmp_path / "s.json"
    save(p, {"tick_at": "x", "nodes": []})
    assert json.loads(p.read_text())["tick_at"] == "x"
