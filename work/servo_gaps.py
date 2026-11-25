#!/usr/bin/env python3
"""servo_gaps.py -- missed 8 kHz ticks in a raw timeline (`ko1 e2e raw` at 8 kHz): how many, and are they regular (a servo) or random (lost frames)?

    servo_gaps.py RUN.json [RUN.json ...] | --selftest

A missed tick = a step of 1.5..2.5 periods between two motion reports (steady fast circles, so every tick should carry motion). Per run: the rate, the
share in trains (three or more in a row at nearly the same spacing, +-12 %), and the commonest spacing. Random misses hardly form trains. A train
says "something periodic", not "the servo" by itself: compare a run with the stock servo bypassed (`fine`). Needs 8 kHz; host timestamps jitter,
a report up to half a period off still counts as its tick."""
import collections, json, random, sys
P = 125


def analyse(segs, p=P):
    t = n = 0
    miss, train, sp = 0, 0, collections.Counter()
    for s in segs:
        base = [s[0]]
        g = [b for a, b in zip(s, s[1:]) if 1.5 * p <= b - a < 2.5 * p]
        n += s[-1] - s[0]; miss += len(g); t += len(s)
        d = [b - a for a, b in zip(g, g[1:])]
        inn = set()
        for i in range(len(d) - 1):
            if 400 < d[i] < 60000 and abs(d[i + 1] - d[i]) <= max(.12 * d[i], 130):
                inn |= {i, i + 1, i + 2}
        train += len(inn)
        for x in d:
            if x < 60000: sp[round(x / 250) * 250] += 1
    return dict(seconds=n / 1e6, reports=t, missed=miss, per_s=miss / (n / 1e6) if n else 0, in_trains=100 * train / miss if miss else 0, spacing=sp.most_common(3))


def show(name, r):
    print(f"{name}: {r['seconds']:.1f} s, {r['missed']} missed ticks ({r['per_s']:.1f}/s), {r['in_trains']:.0f} % in regular trains, commonest spacing {r['spacing']}")


def synth(kind, seconds=20, rate=5, seed=1):
    r, t, out, left, nxt = random.Random(seed), 0.0, [], 0, 0
    while t < seconds * 1e6:
        if kind == "random" and r.random() < rate * P / 1e6: t += P
        if kind == "servo":
            if left == 0 and r.random() < rate / 20 * P / 1e6: left, nxt = 20, t
            if left and t >= nxt: t += P; nxt = t + 2250; left -= 1
        out.append(int(t + r.gauss(0, 8))); t += P
    return [out]


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        c, a, b = (analyse(synth(k)) for k in ("clean", "random", "servo"))
        h = analyse(synth("random", rate=60))
        for n, r in (("clean", c), ("random 5/s", a), ("random 60/s", h), ("servo trains", b)): show(n, r)
        ok = c["missed"] == 0 and a["in_trains"] < 25 and h["in_trains"] < 40 and b["in_trains"] > 85
        print("ok" if ok else "FAIL"); sys.exit(not ok)
    for f in sys.argv[1:]:
        d = json.load(open(f))
        pol = (d.get("device") or {}).get("polling")
        if str(pol) != "8000": print(f"{f}: polling {pol}, not 8000: skipped"); continue
        if not d.get("segments"): print(f"{f}: no timeline (use `ko1 e2e raw`)"); continue
        show(f, analyse(d["segments"]))
