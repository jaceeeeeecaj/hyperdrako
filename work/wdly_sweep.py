#!/usr/bin/env python3
"""wdly_sweep.py -- the P write's instant: fl_wdly (us before the write, SWD poke) swept on one boot, interleaved, short bursts (quick_cmp);
each with the write's time histogram (fl_wth, 4 us bins after the read).   python3 work/wdly_sweep.py ELF D1 D2 ... [--rounds 2]"""
import argparse, os, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "out")]
import flock_diag as fd
from state_regs import burst


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("elf"); ap.add_argument("d", type=int, nargs="+"); ap.add_argument("--rounds", type=int, default=2)
    a = ap.parse_args()
    fd.VARS = ("fl_wdly", "fl_wth"); Y = fd.syms(a.elf); t = fd.Teensy()
    ad = Y["fl_wdly"][0]; sh = 8 * (ad & 3)
    for r in range(a.rounds):
        for d in a.d:
            w0 = t.words(ad & ~3, 1)[0]; t.cmd(f"poke {ad & ~3:#x} {(w0 & ~(0xFF << sh)) | (d << sh):#x}", tmo=10)
            for k in range(64): pass
            h0 = t.words(Y["fl_wth"][0], 64)
            x = burst(f"wd{d}")
            h1 = t.words(Y["fl_wth"][0], 64); h = [b - c for b, c in zip(h1, h0)]; n = sum(h)
            pk = sorted(range(64), key=lambda i: -h[i])[:2]
            print(f"delay {d:2d} us: {x}   writes {n}, at {'/'.join(f'{4 * i}..{4 * i + 4}' for i in pk)} us after the read", flush=True)
    w0 = t.words(ad & ~3, 1)[0]; t.cmd(f"poke {ad & ~3:#x} {w0 & ~(0xFF << sh):#x}", tmo=10)


if __name__ == "__main__":
    main()
