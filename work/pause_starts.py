#!/usr/bin/env python3
"""pause_starts.py -- what a movement start after a pause does to the sampling (plan/38), from work/e2e_age.py --json captures taken with
synthetic pulses spaced beyond the receiver PLL's pause (--period 100: 25 ms at 4 kHz; the PLL restarts its lock at every pulse).

    python3 work/pause_starts.py p_on.json [p_off.json ...]

Per file: the read intervals in the 8 reads after each pulse read against all others (a lock-in that steps the slot grid moves the next reads),
the grid steps seen (TR_GRID) and their sizes, and the phase lock's error after each pulse.
"""
import json, statistics as st, sys

TR_READ, TR_PLOCK, TR_PULSE, TR_GRID = 1, 12, 23, 24


def q(xs):
    xs = sorted(xs); n = len(xs)
    return f"n {n:4}  med {st.median(xs):7.2f}  p1 {xs[int(.01 * n)]:7.2f}  p99 {xs[min(n - 1, int(.99 * n))]:7.2f}  max|dev| {max(abs(x - 250) for x in xs):6.2f}" if xs else "n 0"


for path in sys.argv[1:]:
    d = json.load(open(path)); mhz = d["mhz_m"]
    after, other, grid, ple = [], [], [], []
    for cap in d["captures"]:
        ev = cap[0]
        reads = [t for t, i, x in ev if i == TR_READ]
        pulses = [t for t, i, x in ev if i == TR_PULSE]
        for t, i, x in ev:
            if i == TR_GRID: grid.append(x)
        near = set()
        for p in pulses:
            k = max((j for j, r in enumerate(reads) if r <= p), default=None)
            if k is None: continue
            near |= set(range(k, k + 8))
        for j in range(1, len(reads)):
            v = ((reads[j] - reads[j - 1]) & 0xFFFFFFFF) / mhz
            (after if j in near else other).append(v)
        pls = [((x & 0xFF) - 128) for t, i, x in ev if i == TR_PLOCK]
        ple += pls
    kinds = {}
    for x in grid:
        k = "0xAA shift" if x >> 8 == 1 else "restore" if x >> 8 == 2 else "PLL fine step (ticks)" if x >> 8 == 3 else "PLL step"
        v = x & 0xFF if x >> 8 in (1, 2) else (x & 0xFF) - 256 * ((x & 0xFF) > 127)   # (0xAB: signed us; 0xAC (--slot16): signed 1/16 us)
        kinds.setdefault(k, []).append(v)
    print(path)
    print("  read intervals, 8 reads after a pulse:", q(after))
    print("  read intervals, the rest:             ", q(other))
    print("  grid corrections seen:", {k: sorted(set(v)) for k, v in kinds.items()}, {k: len(v) for k, v in kinds.items()})
    if ple: print(f"  phase lock error: min {min(ple)}  max {max(ple)} us")
