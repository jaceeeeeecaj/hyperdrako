#!/usr/bin/env python3
"""Tests for `ko1 e2e table` (ko1_e2e.py): the glance table, the distribution it carries, reading saved runs.
Run: `python tests/test_e2e_table.py` or pytest, from the repo root."""
import io
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [ROOT, HERE, os.path.join(ROOT, "out")]

import ko1_e2e  # noqa: E402
import test_ko1 as T  # noqa: E402


def test_glance_table_and_flags():
    good = {"intervals": 5000, "rate_hz": 2000, "late_pct": 0.1, "early_pct": 0.1, "missed_pct": 0.1, "p99_us": 540, "p999_us": 700, "max_us": 1500, "stalls": 0, "hist": [0, 1, 98, 0.5, 0.5, 0, 0]}
    bad = dict(good, late_pct=4.0, p99_us=1200, hist=[0, 1, 90, 2, 6, 1, 0])
    lines = []
    ko1_e2e.glance([{"label": "base", "metrics": good, "verdict": "PASS"}, {"label": "lock=off", "metrics": bad, "verdict": "WARN"}], out=lines.append)
    text = "\n".join(lines)
    assert "(baseline)" in text and "WORSE: late p99" in text and "distribution bins" in text
    assert ko1_e2e.spark(good["hist"])[2] == "█" and ko1_e2e.spark(good["hist"])[0] == " "          # a 98 % bin is full, an empty bin is blank
    assert ko1_e2e.spark(None) == "-" * 7
    h = ko1_e2e.hist([0.0005] * 98 + [0.0020] * 2, 0.0005)                                          # 1 x and 4 x the period: bins 0.9-1.1 and 2.5-5
    assert abs(h[2] - 98) < 1e-9 and abs(h[5] - 2) < 1e-9 and abs(sum(h) - 100) < 1e-9


def test_metrics_carry_the_distribution_and_aggregate_it():
    m = ko1_e2e.metrics([T._stream(2)[:3000]], 0.0005)
    assert len(m["hist"]) == 7 and abs(sum(m["hist"]) - 100) < 1e-6 and m["hist"][2] > 99
    agg = ko1_e2e.aggregate([m, m])
    assert abs(sum(agg["hist"]) - 100) < 1e-6


def test_table_command_reads_saved_runs():
    good = {"intervals": 5000, "rate_hz": 2000, "late_pct": 0.1, "early_pct": 0.1, "missed_pct": 0.1, "p99_us": 540, "p999_us": 700, "max_us": 1500, "stalls": 0, "hist": [0, 1, 98, 0.5, 0.5, 0, 0]}
    d = tempfile.mkdtemp()
    files = []
    for i, (label, m) in enumerate((("base", good), ("other", dict(good, late_pct=4.0, p99_us=1200)))):
        f = os.path.join(d, f"{i}.json")
        json.dump({"schema": ko1_e2e.SCHEMA, "label": label, "metrics": m, "verdict": "PASS" if i == 0 else "WARN"}, open(f, "w"))
        files.append(f)
    import contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = ko1_e2e.main(["table"] + files)
    assert rc == 0 and "base" in buf.getvalue() and "other" in buf.getvalue() and "(baseline)" in buf.getvalue()
