#!/usr/bin/env python3
"""flock_hold.py -- the frame lock holding without MOTION edges (plan/57 v3, the learned rate alone): from `frxe` captures (light + NCS),
each read's frame age (the first NCS fall of each read; the lock's own writes are later falls in the same read), unwrapped across reads:
its drift in us a read (0 = held) and the spread around the drift.

    python3 work/flock_hold.py [--captures 3] [--from FILES]
"""
import argparse, os, subprocess, sys
import numpy as np
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE]
from fs_phase import parse_frxe
import flock_check as fc


def hold(txt):
    tl, v, falls = parse_frxe(txt)
    r = fc.analyse(txt)
    from fs_phase import light_f0
    x = v - v.mean(); tt = tl * 1e-6                       # (the frame near 12k: a wide search can land on the reads' own 20 kHz harmonic, crosstalk into pin 14)
    fs = np.arange(11500, 12500, 0.5); f0 = fs[int(np.argmax(np.abs(np.exp(-2j * np.pi * np.outer(fs, tt)) @ x)))]
    fs = np.arange(f0 - 1, f0 + 1, 0.02); f0 = fs[int(np.argmax(np.abs(np.exp(-2j * np.pi * np.outer(fs, tt)) @ x)))]
    T = 1e6 / f0
    d = np.diff(falls); rs = falls[np.r_[True, d > 100]]
    # (the reads only: on the 250 us grid; the pause probe's own register reads (2026-12-10) can come > 100 us after a read)
    if len(rs) > 3:
        ph = (rs - rs[0]) % 250.0; ph = np.where(ph > 125, ph - 250, ph)
        base = np.median(ph[np.abs(ph) < 20]) if np.any(np.abs(ph) < 20) else 0.0
        rs = rs[np.abs(ph - base) < 10]
    # the light's own onset (the folded profile at the mean frequency), then each read's age, unwrapped
    ph = (tl / T) % 1.0; nb = 64
    prof = np.array([v[(ph >= k / nb) & (ph < (k + 1) / nb)].mean() for k in range(nb)])
    sm = np.convolve(np.r_[prof[-3:], prof, prof[:3]], np.ones(5) / 5, "same")[3:-3]
    on = (int(np.argmax(np.roll(sm, -1) - sm)) + 0.5) / nb
    age = ((rs / T) - on) % 1.0 * T
    u = np.unwrap(age * 2 * np.pi / T) * T / (2 * np.pi)
    if len(u) < 10 or not np.all(np.isfinite(u)): return dict(T=T, reads=len(rs), drift=float('nan'), spread=float('nan'), age0=float('nan'), contrast=r["contrast"])
    k = np.arange(len(u)); sl, c = np.polyfit(k, u, 1); res = u - (sl * k + c)
    return dict(T=T, reads=len(rs), drift=sl, spread=np.percentile(res, 90) - np.percentile(res, 10), age0=c % T, contrast=r["contrast"])


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--captures", type=int, default=3); ap.add_argument("--from", dest="files", nargs="+")
    a = ap.parse_args(argv)
    texts = [open(f).read() for f in a.files] if a.files else [subprocess.run([sys.executable, os.path.join(HERE, "teensy.py"), "frxe", "8000"],
             capture_output=True, text=True, timeout=30).stdout for _ in range(a.captures)]
    for k, t in enumerate(texts):
        h = hold(t)
        print(f"capture {k}: frame {h['T']:.3f} us (x3 = {3 * h['T']:.2f}), {h['reads']} reads; age drift {h['drift']:+.3f} us a read "
              f"({h['drift'] * 4000:+.0f} us a second), spread around it p10..p90 {h['spread']:.1f} us; contrast {h['contrast']:.0f} mV")


if __name__ == "__main__":
    main()
