#!/usr/bin/env python3
"""phold.py -- the frame lock's idle hold (fl_phold, plan/71 s1b) read / set over SWD (Teensy poke, a read-modify-write of its word):
    python3 work/phold.py ELF [off|on|N]      (off = 0xFFFF: P dithers through pauses as rc.2; on = 0: the default 1200 reads)"""
import os, sys
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "out")]
import flock_diag as fd
fd.VARS = ("fl_phold",); Y = fd.syms(sys.argv[1]); a, _ = Y["fl_phold"]; t = fd.Teensy()
w = t.words(a & ~3, 1)[0]; sh = 8 * (a & 3)
if len(sys.argv) > 2:
    v = {"off": 0xFFFF, "on": 0}.get(sys.argv[2]); v = int(sys.argv[2], 0) if v is None else v
    w2 = (w & ~(0xFFFF << sh)) | (v << sh); print(t.cmd(f"poke {a & ~3:08X} {w2:08X}").strip().splitlines()[-1]); w = t.words(a & ~3, 1)[0]
print("fl_phold =", hex(w >> sh & 0xFFFF))
