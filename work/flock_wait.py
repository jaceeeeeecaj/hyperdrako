#!/usr/bin/env python3
"""flock_wait.py -- how long the newest frame's data has waited when the read takes it (plan/57), from the Teensy's frxe while moving: MOTION
(pin 16) falls when a frame's data is ready, NCS (pin 18) falls when a read starts, both stamped by interrupt in the Teensy (~0.1 us, no
mouse-side latency). Data-ready instants repeat every frame T (fitted from the falls), so per read: wait = (read - last fall) mod T.
Free-running: wait spread over 0..T. Locked: a narrow band at the lock's margin (6 us at the default target).

    python3 work/flock_wait.py --label NAME [--captures 3] [--T-us 83.33]
"""
import argparse, os, subprocess, sys
import numpy as np
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE]
from flock_check import edges


def fit_T(m, lo, hi):
    best = None
    for T in np.arange(lo, hi, 0.01):
        z = np.abs(np.mean(np.exp(2j * np.pi * m / T)))
        if best is None or z > best[0]: best = (z, T)
    return best[1], best[0]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--label", default=""); ap.add_argument("--captures", type=int, default=3); ap.add_argument("--T-us", type=float, default=0)
    ap.add_argument("--save"); ap.add_argument("--from", dest="files", nargs="+")
    a = ap.parse_args(argv)
    texts = [open(f).read() for f in a.files] if a.files else []
    for k in range(0 if a.files else a.captures):
        t = subprocess.run([sys.executable, os.path.join(HERE, "teensy.py"), "frxe", "8000"], capture_output=True, text=True, timeout=30).stdout
        texts.append(t)
        if a.save: open(f"{a.save}_{k}.txt", "w").write(t)
    allw = []
    for k, txt in enumerate(texts):
        ncs = edges(txt, 0); mot = edges(txt, 1)
        if len(ncs) < 10 or len(mot) < 10: print(f"capture {k}: NCS {len(ncs)}, MOTION {len(mot)} falls: too few (moving? wires?)"); continue
        reads = ncs[np.r_[True, np.diff(ncs) > 100]]
        T, conc = (a.T_us, 0.0) if a.T_us else fit_T(mot, 55.0, 90.0)
        w = []
        for r in reads:
            j = np.searchsorted(mot, r) - 1
            if j >= 0 and r - mot[j] < 2000: w.append((r - mot[j]) % T)
        w = np.array(w); allw += list(w)
        print(f"capture {k}: {len(reads)} reads, {len(mot)} MOTION falls, frame {T:.2f} us (concentration {conc:.2f}); data's wait at the read: "
              f"p10 {np.percentile(w,10):.1f} median {np.median(w):.1f} p90 {np.percentile(w,90):.1f} max {w.max():.1f} us")
    if allw:
        w = np.array(allw)
        print(f"{a.label}: {len(w)} reads; wait p10 {np.percentile(w,10):.1f}  median {np.median(w):.1f}  mean {w.mean():.1f}  p90 {np.percentile(w,90):.1f}  max {w.max():.1f} us")


if __name__ == "__main__":
    main()
