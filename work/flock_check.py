#!/usr/bin/env python3
"""flock_check.py -- the frame lock's quality on the wire (plan/57): the Teensy's `frxe` (light under the lens, NCS and MOTION falls by
interrupt), per read the frame's age (time since its flash started) and per MOTION fall its time before the next read. Free-running: ages
spread over a whole frame (0..62.5 us at 16k-b). Locked: a narrow spread (one steering step is 5 us).

    python3 work/flock_check.py [--captures 2] [--save PREFIX]       (the mouse reading: moving, or a pause to see the lock hold)
"""
import argparse, os, subprocess, sys
import numpy as np
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE]
from fs_phase import parse_frxe, light_f0


def edges(txt, tag):
    hz = float(__import__("re").search(r"cycles at (\d+) Hz", txt).group(1))
    E = np.array([int(x) for l in txt.splitlines() if l.startswith("E ") for x in l.split()[1:]], dtype=np.int64).reshape(-1, 2)
    return np.sort(E[E[:, 1] == tag, 0]) / hz * 1e6 if len(E) else np.array([])


def analyse(txt):
    tl, v, falls = parse_frxe(txt)
    mot = edges(txt, 1)
    f0 = light_f0(tl, v); T = 1e6 / f0
    nb = 64; ph = (tl / T) % 1.0
    prof = np.array([v[(ph >= k / nb) & (ph < (k + 1) / nb)].mean() if np.any((ph >= k / nb) & (ph < (k + 1) / nb)) else np.nan for k in range(nb)])
    prof = np.where(np.isnan(prof), np.nanmean(prof), prof)
    sm = np.convolve(np.r_[prof[-3:], prof, prof[:3]], np.ones(5) / 5, "same")[3:-3]
    onset = (int(np.argmax(np.roll(sm, -1) - sm)) + 0.5) / nb
    ages = ((falls / T) - onset) % 1.0 * T
    m_ph = ((mot / T) - onset) % 1.0 * T if len(mot) else np.array([])
    nxt = []
    for m in mot:
        j = np.searchsorted(falls, m)
        if j < len(falls): nxt.append(falls[j] - m)
    return dict(f0=f0, T=T, ages=ages, reads=len(falls), mot=len(mot), m_ph=m_ph, m_next=np.array(nxt), contrast=1000 * (prof.max() - prof.min()),
                rp=float(np.median(np.diff(falls))) if len(falls) > 1 else 0)


def q(a):
    a = np.sort(a); n = len(a)
    return f"min {a[0]:.1f}  p10 {a[int(.1*n)]:.1f}  median {a[n//2]:.1f}  p90 {a[int(.9*n)]:.1f}  max {a[-1]:.1f}  (p10..p90 {a[int(.9*n)] - a[int(.1*n)]:.1f})"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--captures", type=int, default=2); ap.add_argument("--save"); ap.add_argument("--from", dest="files", nargs="+")
    a = ap.parse_args(argv)
    texts = [open(f).read() for f in a.files] if a.files else []
    for k in range(0 if a.files else a.captures):
        out = subprocess.run([sys.executable, os.path.join(HERE, "teensy.py"), "frxe", "8000"], capture_output=True, text=True, timeout=30).stdout
        texts.append(out)
        if a.save: open(f"{a.save}_{k}.txt", "w").write(out)
    for k, txt in enumerate(texts):
        r = analyse(txt)
        print(f"capture {k}: light {r['f0']:.1f} Hz (T {r['T']:.2f} us, contrast {r['contrast']:.0f} mV), reads {r['reads']} every {r['rp']:.1f} us, MOTION falls {r['mot']}")
        if r["reads"] > 2: print(f"  frame age at the read: {q(r['ages'])}")
        if r["mot"] > 2:
            print(f"  MOTION fall after its flash start: {q(r['m_ph'])}")
            if len(r["m_next"]): print(f"  MOTION fall -> the next read: {q(r['m_next'])}")


if __name__ == "__main__":
    main()
