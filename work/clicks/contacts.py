#!/usr/bin/env python3
"""contacts.py -- the switch-contact recordings (clicks*.json, made with the patch era's clicklog: microsecond stamps of every contact change,
in phases with a known truth) as per-button episodes, for designing the fast click.

    python3 work/clicks/contacts.py [clicks.json ...]

Level word: bit 2b = button b's top contact (NC), bit 2b+1 its bottom contact (NO); 1 = open. At rest NC is closed, NO open.
An episode: from NC opening to NC closed again and staying closed (>= 2 ms). Per episode: did NO close (a click), the NC-open time before NO
closed (the travel: what a fast press can gain over the latch), and for episodes without NO the NC-open duration (what a fast filter must reject).
"""
import json, sys

def episodes(tl, b, settle=2000):
    out, cur = [], None
    for i, (t, lv) in enumerate(tl):
        nc, no = lv >> (2 * b) & 1, lv >> (2 * b + 1) & 1
        if cur is None and nc == 1:
            cur = {"t0": t, "no_at": None, "nc_closed": None, "flips": 0}
        if cur is None:
            continue
        cur["flips"] += 1
        if no == 0 and cur["no_at"] is None:
            cur["no_at"] = t
        if nc == 0:
            cur["nc_closed"] = cur["nc_closed"] or t
            nxt = tl[i + 1][0] if i + 1 < len(tl) else t + 10 ** 7
            if nxt - t >= settle:
                cur["t1"] = t
                out.append(cur); cur = None
        else:
            cur["nc_closed"] = None
    return out

def first_open(tl, b, e):
    """the first NC-open stretch of an episode: how long NC stayed open before closing again (or NO closing)"""
    t0 = e["t0"]
    for t, lv in tl:
        if t <= t0: continue
        nc, no = lv >> (2 * b) & 1, lv >> (2 * b + 1) & 1
        if nc == 0 or no == 0:
            return t - t0
    return None

if __name__ == "__main__":
    files = sys.argv[1:] or ["clicks.json", "clicks2.json", "clicks3.json"]
    for f in files:
        d = json.load(open(f))
        for ph in d["phases"]:
            tl = ph["timeline"]
            for b, name in ((0, "left"), (1, "right")):
                eps = episodes(tl, b)
                clicks = [e for e in eps if e["no_at"] is not None]
                fakes = [e for e in eps if e["no_at"] is None]
                travel = sorted(e["no_at"] - e["t0"] for e in clicks)
                fake_open = sorted(first_open(tl, b, e) or 0 for e in fakes)
                q = lambda xs, p: xs[min(len(xs) - 1, int(p * len(xs)))] if xs else None
                print(f"{f:12s} {ph['label']:5s} {name:5s} clicks {len(clicks):3d} travel us min {q(travel,0)} p5 {q(travel,.05)} med {q(travel,.5)} | "
                      f"no-NO episodes {len(fakes):3d} first-open us max {fake_open[-1] if fake_open else None} p95 {q(fake_open,.95)} all {fake_open[-8:]}")
