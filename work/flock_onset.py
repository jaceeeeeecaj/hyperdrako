#!/usr/bin/env python3
"""flock_onset.py -- how fast the frame lock re-locks when motion starts after a pause (plan/57 v3): the mouse's onset recorder (fl_olog:
up to 8 onsets after >= 50 ms without MOTION edges, 64 edges each, reads since the onset and the edge's time after its read). Per onset:
the quiet before it, then the phase error (us, the lock's target) of its edges by reads since the onset, and when it first stays within
+-10 us.

    python3 work/flock_onset.py ELF [--target-us 77.3125] [--nf 3]
"""
import argparse, os, sys
import numpy as np
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "out")]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("elf"); ap.add_argument("--target-us", type=float, default=77.3125); ap.add_argument("--nf", type=int, default=3)
    a = ap.parse_args(argv)
    import mouse_trace as mt, ko1_dbg as kd, sensor_sample as ss
    S = ss.syms(a.elf); link, tg = mt.link_for("wired")
    n = kd.peek(link, tg, S["fl_oi"], 1)[0]; nk = kd.peek(link, tg, S["fl_ok"], 1)[0]
    gaps = kd.peek(link, tg, S["fl_ogap"], 8)
    log = []
    for k in range(8): log += kd.peek(link, tg, S["fl_olog"] + 256 * k, 64)
    T = 250.0 / a.nf
    print(f"{n} onsets recorded")
    allfirst = []
    for o in range(min(n, 8)):
        m = 64 if o < n - 1 else min(nk, 64)
        w = np.array(log[o * 64: o * 64 + m], dtype=np.int64)
        nz = np.nonzero(w)[0]; w = w[:nz[-1] + 1] if len(nz) else w[:0]; m = len(w)   # (a slot never written: the next onset came first)
        if not len(w): continue
        rd = w >> 16; t = (w & 0xFFFF) / 16.0
        e = ((t - a.target_us) + T / 2) % T - T / 2
        ok = np.abs(e) < 10
        # first read from which the next 8 edges are all within 10 us (latency outliers aside: 7 of 8)
        first = next((int(rd[j]) for j in range(len(e) - 7) if ok[j:j + 8].sum() >= 7), None)
        allfirst.append(first)
        gap = gaps[o]
        print(f"onset {o}: quiet {'>' if gap > 60000 else ''}{min(gap, 99999)} ms before; {m} edges over {rd[-1] if len(rd) else 0} reads; "
              f"locked (7 of 8 within 10 us) from read {first if first is not None else 'never'}"
              + (f" = {first * 0.25:.1f} ms" if first is not None else ""))
        print("   error (us) of the first 16 edges [read]: " + "  ".join(f"{x:+.0f}[{r}]" for x, r in zip(e[:16], rd[:16])))


if __name__ == "__main__":
    main()
