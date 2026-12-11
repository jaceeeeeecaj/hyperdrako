#!/usr/bin/env python3
"""stockaddr.py -- where a stock RAM variable really is in a source build (plan/59, 2026-12-11).

A source build moves stock's RAM behind the grown RAM code: its data, bss and noinit regions each by their own amount (relink.py's linker
script: r_data / r_bss / r_noinit). Our C's literal addresses are relocated by the relinker; a tool reading a stock variable by its stock
address reads something else (2026-12-11: 0x2300AAC8 read 0 on a reading mouse). Every tool that peeks stock RAM goes through here.

    python3 work/stockaddr.py ELF 0x2300AAC8 ...      -> the address in that build
    from stockaddr import Map; m = Map(ELF); m(0x2300AAC8)
"""
import os, subprocess, sys
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "out")]


class Map:
    def __init__(self, elf, dev="mouse"):
        import relink
        g = {l.split()[2]: int(l.split()[0], 16) for l in subprocess.run([relink.SDK + "nm", elf], capture_output=True, text=True).stdout.splitlines()
             if len(l.split()) == 3}
        rd = relink.RAMS[dev]
        self.regions = []
        for k, sym in (("data", "r_data"), ("bss", "r_bss"), ("noinit", "r_noinit")):
            if sym not in g: raise SystemExit(f"{elf}: no {sym} (not a source build?)")
            lo, hi = rd[k]
            self.regions.append((lo & ~1, hi, g[sym] - (lo & ~1), k))

    def __call__(self, a):
        for lo, hi, d, k in self.regions:
            if lo <= a < hi: return a + d
        return a                                           # (not stock RAM: a peripheral, our own symbol: unchanged)

    def region(self, a):
        return next((k for lo, hi, d, k in self.regions if lo <= a < hi), None)


if __name__ == "__main__":
    m = Map(sys.argv[1])
    for x in sys.argv[2:]:
        a = int(x, 0); print(f"{a:#010x} ({m.region(a) or 'not stock RAM'}) -> {m(a):#010x}")
