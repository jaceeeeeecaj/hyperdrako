#!/usr/bin/env python3
"""hs_count.py -- the hardware start's counters (hs_n) over one burst: arms, re-arms, bursts the compare started, started late (software),
undone arms, waited disarms, releases, forced stops.   python3 work/hs_count.py ELF"""
import os, sys
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "out")]
import flock_diag as fd
from state_regs import burst
fd.VARS = ("hs_n",); Y = fd.syms(sys.argv[1]); t = fd.Teensy()
a = t.words(Y["hs_n"][0], 8); x = burst("hsc"); b = t.words(Y["hs_n"][0], 8)
d = [q - p for p, q in zip(a, b)]
print(x); print(" arms %d, re-arms %d, compare-started %d, late (software) %d, undone %d, waited %d, releases %d, forced %d" % tuple(d))
