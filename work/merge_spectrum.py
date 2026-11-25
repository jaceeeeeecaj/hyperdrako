#!/usr/bin/env python3
"""merge_spectrum.py -- is the mouse's motion queue full at 8 kHz? (reads every 115 us, slots every 125: 695 reads a second too many.) A full queue merges the surplus: a
report of double size every 11.5 reports, 695.7 Hz. Sizes along the local direction, divided by the local speed; amplitude spectrum.   TRACE.json ... | --synth"""
import json, sys
import numpy as np


def series(R):
    t = np.array([r[0] for r in R], float); x = np.array([r[1:3] for r in R], float)
    k = np.round((t - t[0]) / 125).astype(int)
    k = np.maximum.accumulate(k + np.arange(len(k)) * 0)
    n = k[-1] + 1
    g = np.zeros((n, 2)); np.add.at(g, k, x)
    w = np.ones(81) / 81
    s = np.stack([np.convolve(g[:, i], w, "same") for i in (0, 1)], 1)
    v = np.hypot(*s.T)
    ok = v > 1.2
    p = np.where(ok, (g * s).sum(1) / np.maximum(v, .1) ** 2 - 1, 0)          # 1 = the local mean
    return p, ok, v


def spec(p, ok, L=4000):
    acc, m = 0, 0
    for i in range(0, len(p) - L, L // 2):
        if ok[i:i + L].mean() > .9:
            acc = acc + np.abs(np.fft.rfft(p[i:i + L] * np.hanning(L))) ** 2; m += 1
    return (np.fft.rfftfreq(L, 125e-6), acc / max(m, 1), m)


def report(name, p, ok, v):
    f, a, m = spec(p, ok)
    if not m: print(name, "no steady stretch"); return
    noise = np.median(a[(f > 200) & (f < 3900)])
    band = lambda c, w=12: a[(f > c - w) & (f < c + w)].max() / noise
    top = sorted(((a[i] / noise, f[i]) for i in range(1, len(f) - 1) if f[i] > 60 and a[i] > a[i - 1] and a[i] > a[i + 1]), reverse=True)[:8]
    print(f"{name}: {m} stretches, median speed {np.median(v[ok]):.1f}; power over noise at 695.7 Hz {band(695.7):.1f}, 2x {band(1391):.1f}, control 640 Hz {band(640):.1f}, 760 Hz {band(760):.1f}; strongest {[(round(q), round(w, 1)) for w, q in top]}")


if __name__ == "__main__":
    if sys.argv[1:] == ["--synth"]:
        sys.path[:0] = ["out", "."]
        import chain, struct
        for rd in (125, 115):
            s = chain.Sim(read=rd, speed=3, seed=3); s.run(1000000)
            R = [(t, *struct.unpack_from("<hh", r, 2)) for t, r in s.host]
            report(f"simulated, reads every {rd} us", *series(R))
    else:
        for f in sys.argv[1:]: report(f, *series(json.load(open(f))["reports"]))
