#!/usr/bin/env python3
"""fine_vs_blocks.py -- what the dongle's fine servo did during the hopping episodes of a report timeline.

Inputs: a `ko1 e2e raw` result (t0_mono: the kernel's CLOCK_MONOTONIC time of the first report) and a `ko1 cfg rxservo fine watch --raw` file (mono0: CLOCK_MONOTONIC
at its t = 0), taken at the same time (two terminals). The episodes come from work/e2e_blocks.py; the servo's samples (every ~20 ms) are put
on the same clock. For each episode and for the time outside: the servo's d and phi, the share of evaluations with an unusable SOF, corrections per
second, and the jumps / moves (estimate jumps, set-point moves) that fell in or just before it.

    fine_vs_blocks.py E2E_RAW.json FINE.json
"""
import json
import statistics
import sys

import e2e_blocks as eb

COL = ("t", "last_d", "phi_us", "last_error_us", "state", "integrator", "corrections", "jumps", "moves", "rejected", "sof_unusable", "last_byte",
       "link_ups", "channel", "magic_ok", "setpoint", "processing_p999_us", "poll_us")


def load_fine(path):
    f = json.load(open(path))
    cols = f.get("columns") or list(COL)
    rows = [dict(zip(cols, r)) for r in f["samples"]]
    w0 = f.get("mono0")
    if w0 is None:
        raise SystemExit(f"{path}: no mono0 (made by an older ko1, or on a clock other than CLOCK_MONOTONIC): take the fine watch again")
    for r in rows:
        r["wall"] = w0 + r["t"]
    return rows


def episodes(run):
    t0 = run.get("t0_mono", run.get("t0_wall"))         # (t0_wall: the first files of 2026-11-14, also CLOCK_MONOTONIC despite the name)
    if t0 is None:
        raise SystemExit("the e2e raw file has no t0_mono (made by an older ko1): take it again")
    P = 1e6 / (run.get("device", {}).get("polling") or 1000)
    out = []
    for seg in run["segments"]:
        r = eb.blocks(seg, P)
        out += [(t0 + e["start_s"], t0 + e["start_s"] + e["length_s"]) for e in r["episodes"]]
    span = (t0, t0 + max(seg[-1] for seg in run["segments"]) / 1e6)
    return out, span


def stats(rows):
    """Rates over consecutive samples (counter deltas, 16-bit wrap) and the spread of d / phi."""
    if len(rows) < 2:
        return None
    dt = rows[-1]["wall"] - rows[0]["wall"] or 1e-9
    d16 = lambda k: sum((b[k] - a[k]) & 0xFFFF for a, b in zip(rows, rows[1:]) if b["wall"] - a["wall"] < 0.2)
    return {"seconds": dt, "d_median": statistics.median(r["last_d"] for r in rows), "d_min": min(r["last_d"] for r in rows), "d_max": max(r["last_d"] for r in rows),
            "phi_median": statistics.median(r["phi_us"] for r in rows), "phi_min": min(r["phi_us"] for r in rows), "phi_max": max(r["phi_us"] for r in rows),
            "corrections_per_s": d16("corrections") / dt, "sof_unusable": d16("sof_unusable"), "jumps": d16("jumps"), "moves": d16("moves"),
            "locked_pct": 100.0 * sum(r["state"] == "locked" for r in rows) / len(rows)}


def correlate(run, fine, lead=0.5):
    eps, (lo, hi) = episodes(run)
    rows = [r for r in fine if lo <= r["wall"] <= hi]
    inside = lambda w: any(a - lead <= w <= b for a, b in eps)
    per = []
    for a, b in eps:
        sel = [r for r in rows if a - lead <= r["wall"] <= b]
        per.append({"start": a - lo, "length": b - a, "servo": stats(sel)})
    out = stats([r for r in rows if not inside(r["wall"])])
    ev = []
    for p, q in zip(rows, rows[1:]):
        for k in ("jumps", "moves"):
            if (q[k] - p[k]) & 0xFFFF:
                ev.append((k, q["wall"] - lo, inside(q["wall"])))
    return {"episodes": per, "outside": out, "events": ev, "samples": len(rows), "overlap_s": (rows[-1]["wall"] - rows[0]["wall"]) if rows else 0.0}


def text(c):
    L = [f"fine vs blocks: {c['samples']} servo samples over {c['overlap_s']:.1f} s of the timeline; {len(c['episodes'])} hopping episodes"]
    if not c["samples"]:
        return L + ["  the two captures do not overlap in time: start the fine watch while the e2e raw capture runs"]
    f = lambda s: (f"d {s['d_median']} ({s['d_min']}..{s['d_max']}), phi {s['phi_median']:.1f} ({s['phi_min']:.1f}..{s['phi_max']:.1f}) us, corrections "
                   f"{s['corrections_per_s']:.1f}/s, SOF unusable {s['sof_unusable']}, jumps {s['jumps']}, moves {s['moves']}, locked {s['locked_pct']:.0f} %") if s else "no samples"
    for k, e in enumerate(c["episodes"]):
        L.append(f"  episode {k + 1} at {e['start']:.2f} s for {e['length']:.2f} s (servo from 0.5 s before): {f(e['servo'])}")
    L.append(f"  outside the episodes: {f(c['outside'])}")
    if c["events"]:
        L.append("  jumps / moves: " + ", ".join(f"{k} at {t:.2f} s{' (in or just before an episode)' if i else ''}" for k, t, i in c["events"]))
    return L


def main(argv=None):
    a = argv if argv is not None else sys.argv[1:]
    if len(a) != 2:
        print(__doc__)
        return 2
    for line in text(correlate(json.load(open(a[0])), load_fine(a[1]))):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
