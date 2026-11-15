#!/usr/bin/env python3
"""motion_glitch.py -- glitches in a `ko1 e2e trace` capture (every report's dx, dy and every button press / release, kernel timestamps).

For each report, its motion against the reports around it (a window of +-8 reports, the median speed and direction there):
  * wrap      |dx| or |dy| >= 16384: a 16-bit sum that overflowed (motion piled up and was sent as one value)
  * spike     the step is over 4x the local median length (and over 20 counts): too much motion in one report
  * reversal  the step points against the local direction (dot product < 0) with over 1.5x the local median length: a jump back
  * stall     a zero report between two moving ones (both over half the local median): motion missing from one report
  * gap       more than 2 ms since the previous report while moving
Each glitch gets the distance to the nearest button press or release; the summary compares the rate within 50 ms of a click with the rate elsewhere.

    motion_glitch.py TRACE.json
    motion_glitch.py --selftest
"""
import argparse
import bisect
import json
import math
import random
import statistics
import sys

NEAR_US = 50000


def _local(rep, i, w=8):
    lo, hi = max(0, i - w), min(len(rep), i + w + 1)
    nb = [rep[j] for j in range(lo, hi) if j != i and (rep[j][1] or rep[j][2])]
    if len(nb) < 4:
        return None
    sx, sy = sum(r[1] for r in nb), sum(r[2] for r in nb)
    return statistics.median(math.hypot(r[1], r[2]) for r in nb), sx, sy


def scan(run):
    rep = run["reports"]
    keys = [k for k in run.get("keys", []) if k[2] in (0, 1)]
    kt = sorted(k[0] for k in keys)
    out = []
    for i, (t, dx, dy) in enumerate(rep):
        loc = _local(rep, i)
        kinds = []
        L = math.hypot(dx, dy)
        if abs(dx) >= 16384 or abs(dy) >= 16384:
            kinds.append("wrap")
        if loc:
            med, sx, sy = loc
            if med > 0:
                if L > 4 * med and L > 20:
                    kinds.append("spike")
                if L > 1.5 * med and dx * sx + dy * sy < 0 and L > 4:
                    kinds.append("reversal")
                if L == 0 and 0 < i < len(rep) - 1 and min(math.hypot(rep[i - 1][1], rep[i - 1][2]), math.hypot(rep[i + 1][1], rep[i + 1][2])) > max(3, med / 2):
                    kinds.append("stall")
            if i and t - rep[i - 1][0] > 2000 and med > 0:
                kinds.append("gap")
        if kinds:
            j = bisect.bisect_left(kt, t)
            near = min((abs(t - kt[k]) for k in (j - 1, j) if 0 <= k < len(kt)), default=None)
            out.append({"i": i, "t_us": t, "dx": dx, "dy": dy, "kinds": kinds, "local_median": round(loc[0], 1) if loc else None, "to_click_us": near})
    span = (rep[-1][0] - rep[0][0]) if len(rep) > 1 else 0
    iv = sorted((max(0, k - NEAR_US), min(span, k + NEAR_US)) for k in kt)
    merged = []
    for a, b in iv:
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    near_time = sum(b - a for a, b in merged)
    return {"reports": len(rep), "seconds": span / 1e6, "presses": sum(1 for k in keys if k[2] == 1), "glitches": out,
            "near_s": near_time / 1e6, "far_s": max(span - near_time, 0) / 1e6}


def text(s):
    g = s["glitches"]
    L = [f"motion glitches: {s['reports']} reports over {s['seconds']:.1f} s, {s['presses']} button presses"]
    if not s["reports"]:
        return L + ["  no reports"]
    kinds = {}
    for x in g:
        for k in x["kinds"]:
            kinds[k] = kinds.get(k, 0) + 1
    L.append("  by kind: " + (", ".join(f"{k} {v}" for k, v in sorted(kinds.items())) if kinds else "none"))
    near = [x for x in g if x["to_click_us"] is not None and x["to_click_us"] <= NEAR_US]
    if s["presses"]:
        rn = len(near) / s["near_s"] if s["near_s"] else 0.0
        rf = (len(g) - len(near)) / s["far_s"] if s["far_s"] else 0.0
        L.append(f"  within {NEAR_US // 1000} ms of a click: {len(near)} ({rn:.1f}/s over {s['near_s']:.1f} s); elsewhere {len(g) - len(near)} ({rf:.1f}/s over {s['far_s']:.1f} s)"
                 + ("  -> tied to clicks" if rn > 3 * max(rf, 0.2) and len(near) >= 3 else ""))
    for x in sorted(g, key=lambda x: -math.hypot(x["dx"], x["dy"]))[:12]:
        c = f", {x['to_click_us'] / 1000:.1f} ms from a click" if x["to_click_us"] is not None else ""
        L.append(f"  t {x['t_us'] / 1e6:8.4f} s  report {x['i']}: ({x['dx']}, {x['dy']}) against a local median of {x['local_median']}: {'+'.join(x['kinds'])}{c}")
    return L


def synth(seed=1, seconds=4.0, glitches=(), clicks=()):
    """Steady circles at 4 kHz, speed ~60 counts per report; glitches: [(t_s, kind)] with kind wrap / spike / reversal / stall; clicks: [t_s]."""
    rng = random.Random(seed)
    rep, t = [], 0
    gl = sorted(glitches)
    while t < seconds * 1e6:
        a = t / 1e6 * 2 * math.pi
        dx, dy = int(round(60 * math.cos(a) + rng.gauss(0, 2))), int(round(60 * math.sin(a) + rng.gauss(0, 2)))
        if gl and t >= gl[0][0] * 1e6:
            k = gl.pop(0)[1]
            dx, dy = {"wrap": (dx + 40000 - 65536, dy), "spike": (dx * 8, dy * 8), "reversal": (-dx * 3, -dy * 3), "stall": (0, 0)}[k]
        rep.append([t, dx, dy])
        t += 250
    keys = [[int(c * 1e6), 0x110, 1] for c in clicks] + [[int(c * 1e6) + 80000, 0x110, 0] for c in clicks]
    return {"reports": rep, "keys": sorted(keys)}


def selftest(out=print):
    ok = True
    s = scan(synth())
    good = not s["glitches"]
    ok &= good
    out(f"{'ok ' if good else 'BAD'} clean circles: {len(s['glitches'])} glitches")
    for k in ("wrap", "spike", "reversal", "stall"):
        s = scan(synth(glitches=[(1.0, k), (2.5, k)]))
        found = [x for x in s["glitches"] if k in x["kinds"]]
        good = len(found) == 2
        ok &= good
        out(f"{'ok ' if good else 'BAD'} {k}: found {len(found)} of 2")
    s = scan(synth(glitches=[(1.01, "reversal"), (2.02, "reversal"), (3.01, "spike")], clicks=[1.0, 2.0, 3.0]))
    t = text(s)
    good = any("tied to clicks" in x for x in t)
    ok &= good
    out(f"{'ok ' if good else 'BAD'} glitches next to clicks flagged as tied to clicks")
    return ok


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("file", nargs="?")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args(argv)
    if a.selftest:
        return 0 if selftest() else 1
    for line in text(scan(json.load(open(a.file)))):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
