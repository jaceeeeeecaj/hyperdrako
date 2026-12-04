#!/usr/bin/env python3
"""fastsim.py -- the fast press (NC open held >= F us, or NO closed first) against the latch (NO closed = press, NC closed = release) on the
recorded contacts, per phase: presses, presses the latch does not have (misclicks), and how much earlier the fast press is (the gain).

    python3 work/clicks/fastsim.py [--tick US] [clicks.json ...]

--tick: the firmware samples the contacts at its read ticks (0 = continuous: every recorded change seen at once)."""
import argparse, json, math

def run(tl, b, F, tick=0):
    """-> list of (press_time, release_time) for the fast design and for the latch"""
    def samples():
        if not tick:
            for t, lv in tl: yield t, lv
            return
        k, lv = 0, tl[0][1]
        t = tl[0][0]
        while t <= tl[-1][0] + 5000:
            while k < len(tl) and tl[k][0] <= t: lv = tl[k][1]; k += 1
            yield t, lv
            t += tick
    fast, latch = [], []
    fs, ls, nc_open_since = 0, 0, None
    fp = lp = None
    pend = []                                        # (continuous mode: a pending "NC still open at t0 + F" check)
    for t, lv in samples():
        nc, no = lv >> (2 * b) & 1, lv >> (2 * b + 1) & 1
        # latch
        if ls == 0 and no == 0 and nc == 1: ls, lp = 1, t
        elif ls == 1 and nc == 0 and no == 1: ls = 0; latch.append((lp, t))
        # fast: NC open timer
        if nc == 1 and nc_open_since is None: nc_open_since = t
        if nc == 0: nc_open_since = None
        if fs == 0:
            if no == 0 and nc == 1: fs, fp = 1, t
            elif nc_open_since is not None and t - nc_open_since >= F: fs, fp = 1, t
        elif fs == 1 and nc == 0 and no == 1:
            fs = 0; fast.append((fp, t))
    if not tick:                                     # (continuous: a press at exactly t0 + F when NC stayed open that long)
        fast, fs, nc_open_since, fp = [], 0, None, None
        ev = list(tl)
        for i, (t, lv) in enumerate(ev):
            nc, no = lv >> (2 * b) & 1, lv >> (2 * b + 1) & 1
            nxt = ev[i + 1][0] if i + 1 < len(ev) else t + 10 ** 7
            if fs == 0:
                if no == 0 and nc == 1: fs, fp = 1, t
                elif nc == 1:
                    s = nc_open_since if nc_open_since is not None else t
                    nc_open_since = s
                    if s + F < nxt and s + F >= t: fs, fp = 1, s + F
                    elif s + F < t: fs, fp = 1, t
            elif nc == 0 and no == 1:
                fs = 0; fast.append((fp, t))
            if nc == 0: nc_open_since = None
            elif nc_open_since is None: nc_open_since = t
    return fast, latch

def compare(fast, latch, win=20000):
    """misclicks: fast presses with no latch press within win; gains: latch press - fast press for matched ones; missing: latch presses with no fast press"""
    lp = [p for p, _ in latch]; used = set(); gains = []; extra = 0
    for p, _ in fast:
        j = min((k for k in range(len(lp)) if k not in used and abs(lp[k] - p) <= win), key=lambda k: abs(lp[k] - p), default=None)
        if j is None: extra += 1
        else: used.add(j); gains.append(lp[j] - p)
    return extra, len(lp) - len(used), sorted(gains)

if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--tick", type=float, default=0); ap.add_argument("files", nargs="*")
    a = ap.parse_args()
    files = a.files or ["clicks.json", "clicks2.json", "clicks3.json"]
    data = [(f, ph) for f in files for ph in json.load(open(f))["phases"] if ph["timeline"]]
    print(f"tick {a.tick or 'continuous'} us")
    print(f"{'F us':>6} {'misclicks (no latch press)':>27} {'missed':>7} {'gain med':>9} {'gain p10':>9} {'gain<=0 %':>10}   misclicks by phase")
    for F in (0, 125, 250, 375, 500, 625, 700, 750, 800, 900, 1000):
        ex, mi, g, byph = 0, 0, [], {}
        for f, ph in data:
            for b in (0, 1):
                fa, la = run(ph["timeline"], b, F, a.tick)
                e, m, gg = compare(fa, la)
                ex += e; mi += m; g += gg
                if e: byph[ph["label"]] = byph.get(ph["label"], 0) + e
        g.sort(); q = lambda p: g[min(len(g) - 1, int(p * len(g)))] / 1000 if g else float("nan")
        print(f"{F:6d} {ex:27d} {mi:7d} {q(.5):8.2f}ms {q(.1):8.2f}ms {100 * sum(x <= 0 for x in g) / max(1, len(g)):9.0f}%   {byph}")
