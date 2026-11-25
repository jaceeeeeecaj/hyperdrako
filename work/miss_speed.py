#!/usr/bin/env python3
"""miss_speed.py -- missed 8 kHz ticks of a `ko1 e2e trace` against the local speed and the report sizes around them.   miss_speed.py TRACE.json ..."""
import collections, itertools, json, math, statistics as st, sys
B = [(0, 2), (2, 3), (3, 5), (5, 8), (8, 12), (12, 20), (20, 40), (40, 9999)]
for f in sys.argv[1:]:
    R = json.load(open(f))["reports"]
    t, mag = [r[0] for r in R], [math.hypot(r[1], r[2]) for r in R]
    g = [b - a for a, b in zip(t, t[1:])]
    c = [0] + list(itertools.accumulate(mag))
    sm = [(c[min(len(mag), i + 14)] - c[max(0, i - 12)]) / (min(len(mag), i + 14) - max(0, i - 12)) for i in range(len(mag))]
    mi = [i for i in range(len(g)) if g[i] >= 187 and g[i] < 5000]
    k = lambda x: next(j for j, (a, b) in enumerate(B) if a <= x < b)
    n, m = collections.Counter(k(x) for x in sm), collections.Counter(k(sm[i]) for i in mi)
    print(f"{f}: {len(R)} reports {t[-1] / 1e6:.1f} s, median {st.median(mag):.1f} counts, {len(mi)} gaps; gap sizes (ticks) {sorted(collections.Counter(round(g[i] / 125) for i in mi).items())}")
    for j in sorted(n): print(f"  {B[j]}: {n[j]:6} reports, {m[j]:4} gaps, {100 * m[j] / n[j]:.2f} %, {m[j] / (n[j] * 125e-6):.1f}/s")
    S = [i for i in mi if sm[i] >= 5 and 15 < i < len(mag) - 8]
    if S:
        loc = lambda i: st.median(mag[i - 12:i + 1] + mag[i + 3:i + 9])
        for off in (-1, 0, 1, 2, 3, 4): print(f"  at >= 5 counts: report {off:+} relative to the gap, size / local median: {st.median(mag[i + off] / loc(i) for i in S):.2f}" + (f"; 1.6..2.5x in {100 * sum(1.6 <= mag[i + off] / loc(i) <= 2.5 for i in S) / len(S):.0f} %" if off == 1 else ""))
        d = [b - a for a, b in zip((t[i] for i in S), [t[i] for i in S][1:])]
        print("  spacing of those gaps (ms):", sorted(collections.Counter(round(x / 1000) for x in d).items(), key=lambda z: -z[1])[:8], "; per second", collections.Counter(int(t[i] // 1e6) for i in S))
        # phase: step of the tick grid over each gap
        print("  examples:", [(g[i], [round(x) for x in mag[i - 2:i + 5]]) for i in S[:8]])
        # ms-time grid phase mod 125 before/after
        ph = lambda i: st.mean(((t[q] - t[i]) + 62.5) % 125 - 62.5 for q in range(i - 6, i + 1))
