#!/usr/bin/env python3
"""lock_budget.py -- instructions the radio-interrupt wrapper (WRAD) adds, per slot-end situation (lock_v2 gate L2).

    ./.ko1-venv/bin/python3 work/scenarios/lock_budget.py PATCHED.hex [--stock STOCK.hex]

Counts instructions of the wrapper around the (stubbed) stock timer ISR: link down, lock off, motion retime, idle
slot end with and without a retime, with the capture landing at once or after 3 polls.
"""
import argparse
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "out"))
import stats_patch as sp  # noqa: E402
from unicorn import UC_HOOK_CODE  # noqa: E402


def count(pat, *, link=True, lock=True, track=0, pre=8, post=8, queued=False, c=400, cc0=1000, R_ticks=1, delay=0,
          lead=0):
    e = sp.Emu(pat, 0)
    e.timer(c, delay)
    sp.set_lock(e, lock, lead)
    e.uc.mem_write(sp.STATS + sp.TRACKB, bytes([track]))
    e.uc.mem_write(sp.TIMER020_CC6, struct.pack("<I", 1))
    e.uc.mem_write(sp.RSTATE + 1, bytes([1 if link else 0, 1]))
    e.uc.mem_write(sp.RSTATE + 0x186, bytes([pre]))
    e.uc.mem_write(sp.Q2 + 1, bytes([0 if queued else 1]))
    e.uc.mem_write(sp.AE8A_DIV, b"\x01"); e.uc.mem_write(sp.AACB_TPMS, bytes([R_ticks]))
    e.uc.mem_write(sp.REPORT_TIMER + 0x540, struct.pack("<I", cc0))
    e.stub(sp.RADIO_TIMER_ISR & ~1)
    e.effect[sp.RADIO_TIMER_ISR & ~1] = lambda uc: uc.mem_write(sp.RSTATE + 0x186, bytes([post]))
    n = [0]
    e.uc.hook_add(UC_HOOK_CODE, lambda u, a, s, _: n.__setitem__(0, n[0] + 1))
    wrad = struct.unpack_from("<I", pat, sp.RADIO_LIT - sp.IMAGE_BASE)[0] & ~1
    e.run(wrad, regs={"r0": 0})
    return n[0], struct.unpack("<I", e.ram(sp.REPORT_TIMER + 0x540, 4))[0]


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("patched")
    a = ap.parse_args(argv)
    pat = sp.load_image(a.patched)
    cases = [("link down", dict(link=False)),
             ("lock off", dict(lock=False)),
             ("lock on, no slot work (idle, track off)", dict(pre=8, post=8, track=0)),
             ("lock on, motion retime (8 -> 4, queued)", dict(pre=8, post=4, queued=True, c=300)),
             ("track, idle, in phase (no retime)", dict(track=1, c=580, cc0=1000)),
             ("track, idle, retime", dict(track=1, c=333, cc0=1000)),
             ("track, idle, retime, capture after 3 polls", dict(track=1, c=333, cc0=1000, delay=3)),
             ("track, idle, read due in < 16 us", dict(track=1, c=990, cc0=1000))]
    base = None
    for name, kw in cases:
        n, cc0 = count(pat, **kw)
        print(f"{n:5d} instructions  CC0 {cc0:5d}  {name}")


if __name__ == "__main__":
    main()
