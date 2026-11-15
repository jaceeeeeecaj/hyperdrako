#!/usr/bin/env python3
"""e2e_gaps.py -- the multi-millisecond gaps hiding in saved `ko1 e2e` runs.

    python3 work/e2e_gaps.py [e2e_results/*.json] [--min-ms 2]

`ko1 e2e` keeps per-window summaries only. Its stall / hole logic starts at 20 ms (MOTION_GAP, STALL_MIN in ko1_e2e.py), so a gap of 10..15 ms
between two reports that both carry motion is counted as one long interval: it shows up only as the window's `max_us` and as missed polls.
This prints, per window, the longest interval when it is at least --min-ms, then a histogram of those lengths and the share of windows that have one.
Written for out/analysis/state_review_20261111.md. It reads saved files only; no device.
"""
import argparse
import collections
import glob
import json
import os


def windows(paths):
    """(file, polling, label, max_ms, early_pct) for every saved window."""
    for f in sorted(paths):
        try:
            d = json.load(open(f))
        except (OSError, ValueError):
            continue
        pol = d.get("device", {}).get("polling")
        for w in d.get("windows", []):
            if "max_us" in w:
                yield os.path.basename(f), pol, d.get("label", ""), w["max_us"] / 1000.0, w.get("early_pct", 0.0)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("files", nargs="*")
    ap.add_argument("--min-ms", type=float, default=2.0)
    a = ap.parse_args()
    paths = a.files or glob.glob(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "e2e_results", "*.json"))
    rows = list(windows(paths))
    if not rows:
        print("no saved windows")
        return
    by_rate = collections.defaultdict(list)
    for f, pol, label, mx, early in rows:
        by_rate[pol].append(mx)
    for pol, mxs in sorted(by_rate.items(), key=lambda kv: kv[0] or 0):
        gaps = [m for m in mxs if m >= a.min_ms]
        hist = collections.Counter(round(m * 2) / 2 for m in gaps)
        print(f"{pol} Hz: {len(gaps)} of {len(mxs)} windows have a gap >= {a.min_ms} ms ({100.0 * len(gaps) / len(mxs):.0f} %)")
        print("  length (0.5 ms bins): " + ", ".join(f"{k:g}:{v}" for k, v in sorted(hist.items())))
        if gaps:
            print(f"  shortest {min(gaps):.1f} ms, median {sorted(gaps)[len(gaps) // 2]:.1f} ms, longest {max(gaps):.1f} ms")


if __name__ == "__main__":
    main()
