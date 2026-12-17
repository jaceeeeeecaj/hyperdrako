#!/usr/bin/env python3
"""tester_metrics.py RAW.json [...] -- the community report-interval tester's metrics (screenshots 2026-12-17) from a stall_hunt raw capture
(host timestamps of every report with motion): T = 250 us (4 kHz). Gap = an interval > 1.5 T. A gap is "late" (a stutter) when a burst
(an interval < 0.5 T) follows within 2 reports -- the report was held, then delivered -- else "slow movement" (nothing to send).
Worst gap = the longest late gap. On-target = intervals within +-5 % of T. Jitter = the p1..p99 interval sd as % of T. Only segments of
steady motion count (split at intervals > 3 ms: turnarounds)."""
import json, statistics as st, sys


def metrics(rows, T=250.0):
    iv = [(b[0] - a[0]) * 1e6 for a, b in zip(rows, rows[1:])]
    segs, cur = [], []
    for x in iv:
        if x > 3000:
            if len(cur) > 200: segs.append(cur)
            cur = []
        else: cur.append(x)
    if len(cur) > 200: segs.append(cur)
    late, slow, bursts, n, on = [], 0, 0, 0, 0
    allv = []
    for s in segs:
        for i, x in enumerate(s):
            n += 1; allv.append(x)
            if abs(x - T) <= 0.05 * T: on += 1
            if x < 0.5 * T: bursts += 1
            if x > 1.5 * T:
                if any(y < 0.5 * T for y in s[i + 1:i + 3]): late.append(x)
                else: slow += 1
    allv.sort(); core = allv[int(.01 * len(allv)):int(.99 * len(allv))] or allv
    return dict(n=n, late=len(late), late_per_10k=round(len(late) / n * 1e4, 2) if n else None, worst_late_us=round(max(late), 1) if late else 0,
                slow_gaps=slow, bursts=bursts, on_target_pct=round(on / n * 100, 1) if n else None, jitter_pct=round(st.pstdev(core) / T * 100, 2) if core else None,
                p99_us=round(allv[int(.99 * len(allv))], 1) if allv else None, p999_us=round(allv[int(.999 * len(allv))], 1) if allv else None)


if __name__ == "__main__":
    for f in sys.argv[1:]:
        rows = json.load(open(f))["rows"]
        print(f.split("stall_raw_")[-1][:-5].ljust(24), json.dumps(metrics(rows)))
