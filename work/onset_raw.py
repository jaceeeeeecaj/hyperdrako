#!/usr/bin/env python3
"""onset_raw.py LABEL -- plan/76: onset_shape.py --raw trials (the Teensy's edges around the first MOTION fall, t = 0) read closely.
Per onset: the regular read grid before it (the last read before the fall: the grid's phase), the first read after the fall (the wait), whether
the lock's three writes were running at the fall (they hold the core's level 3: the edge's handler waits), the read just before the fall
(an edge right at a regular read), and the firmware's own record (on_lg: why, timer count, deferred outcome).
The slot model (plan/29, the phase lock 26): slots every 125 us, a regular read 26 us before every other one; a read starting at least 26 us
before a slot makes it. Edge -> slot for the read that took the onset, and for "off" (the next regular read) from the same edges.
Prints the summary; the outliers in full."""
import json, os, statistics as st, sys
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE]
import relock
RIG = os.path.join(os.path.dirname(HERE), "out", "rig")
RD, SLOT, LEAD = 250.0, 125.0, 26.0


def q(v, f): v = sorted(v); return round(v[min(len(v) - 1, int(f * len(v)))], 1) if v else None


def summ(v): return f"n {len(v)} mean {st.mean(v):.1f} p50 {q(v, .5)} p90 {q(v, .9)} p99 {q(v, .99)} max {max(v):.1f}" if v else "n 0"


def lg_text(lg):
    out = []
    for w in lg or []:
        a, b = w[0], w[1]
        d = " deferred:motion" if b >> 30 & 1 else " deferred:none" if b >> 31 & 1 else ""
        out.append(f"why{a & 7} busy{a >> 3 & 1} idle{a >> 8 & 0xFF} cnt{(a >> 16) / 16:.1f}us{d}")
    return out


def main():
    T = json.load(open(os.path.join(RIG, f"onset_{sys.argv[1]}.json")))
    waits, slot_on, slot_off, phase, during_w, not_w, outl = [], [], [], [], [], [], []
    for t in T:
        ev = t.get("raw") or []
        ncs = [x for x, g in ev if g == 0]
        if not ncs or not any(g == 1 for _, g in ev): continue
        starts = relock.read_starts(ncs)
        writes = sorted(set(ncs) - set(starts))
        before = [s for s in starts if s <= 0]
        after = [s for s in starts if s > 0]
        if not before or not after: continue
        # the grid: regular reads are 250 us apart; the last read before the fall that is on the grid (an extra read is not)
        grid = [s for s in before if any(abs((s - o) - RD) < 3 for o in before if o < s)] or before
        g0 = grid[-1]; ph = (0 - g0) % RD
        r1 = after[0]; w = r1
        last_w = max([x for x in writes if x <= 0], default=None)
        in_w = last_w is not None and 0 - last_w < 40 and any(x <= 0 and 0 - x < 40 for x in writes)
        nxt_reg = g0 + RD * (int((0 - g0) // RD) + 1)
        def slot_for(s):                                   # (the first slot at least LEAD after the read's start; slots at g0 + LEAD + k * 125)
            k = 0
            while g0 + LEAD + k * SLOT < s + LEAD - 1e-6: k += 1
            return g0 + LEAD + k * SLOT
        waits.append(w); phase.append(ph); slot_on.append(slot_for(r1)); slot_off.append(slot_for(nxt_reg))
        (during_w if in_w else not_w).append(w)
        if w > 40:
            prev = before[-1]
            outl.append((t["move"], t["pause"], round(w, 1), round(prev, 1), [x for x in ev if -300 < x[0] < 300], lg_text(t.get("onlg"))[-3:]))
    print(f"onsets {len(waits)}")
    print("edge -> first read          ", summ(waits))
    print("  edge during the lock's writes", summ(during_w))
    print("  edge not during writes      ", summ(not_w))
    print("edge -> slot, onset read     ", summ(slot_on))
    print("edge -> slot, regular read   ", summ(slot_off), "(the same edges, no onset read)")
    print("edge phase after the grid's read (0..250):", "  ".join(f"{a}-{a + 25}: {sum(1 for p in phase if a <= p < a + 25)}" for a in range(0, 250, 25)))
    print(f"\noutliers (wait > 40 us): {len(outl)}")
    for o in outl:
        print(" ", o[0], o[1], "wait", o[2], "read before the fall at", o[3]); print("    edges -300..300:", o[4]); print("    firmware:", o[5])


if __name__ == "__main__":
    main()
