#!/usr/bin/env python3
"""battery_replay.py -- replay the mouse's battery thread (0x0E06834C) on a scripted ADC series (stage 2 of
AGENT_TASK_stability.md). The real code runs in the shared harness (out/emu_harness.py); the kernel/driver calls it
makes are stubbed.

    ./.ko1-venv/bin/python3 work/scenarios/battery_replay.py [--lo RAW --hi RAW --noise N --charging 0|1]

One raw ADC value per 1-second loop iteration. Prints the published level and the reports sent per iteration.
"""
import argparse
import os
import random
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "out"))
sys.path.insert(0, os.path.join(ROOT, "work"))
from emu_harness import Machine  # noqa: E402

THREAD, SLEEP, ADC_READ, ADC_DONE, ADC_READY = 0x0E06834C, 0x0E07BEE0, 0x0E06818C, 0x0E068154, 0x0E0681A0
SEQ = 0x23003AA8                                     # ADC sequence struct: sample buffer pointer at +8
LEVEL, STATE, CNT, ENABLED = 0x2300473C, 0x2300A972, 0x2300A973, 0x2300A974
GPIO_CHARGER = 0x5F938C0C                            # bit 0 of the pin register: low = charging
STOCK = os.path.join(ROOT, "official-firmware", "54H_mouse_Cpurad_App_v01.09.02.05.hex")


def run_series(path, raws, charging=0, noise=0, seed=1, verbose=0):
    """Returns [(raw, level, reports, executed addresses)] per iteration."""
    m = Machine("mouse_rad", path)
    chg = charging if isinstance(charging, (list, tuple)) else [charging] * len(raws)
    rng = random.Random(seed)
    cur = {"raw": 0, "reports": [], "done": False}

    def adc(mm, *_):
        buf = struct.unpack("<I", mm.mem(SEQ + 8, 4))[0]
        mm.poke(buf, struct.pack("<H", cur["raw"] & 0xFFFF))
        return 0

    def sleep(mm, *_):
        cur["done"] = True
        return ("stop", 0)                             # return from k_sleep, then end the run: one iteration is over

    m.stub(ADC_READY)
    m.stub(ADC_READ, adc, jump=ADC_DONE)              # the driver then calls the completion callback
    m.stub(SLEEP, sleep)
    m.stub(0x0E06E608, lambda mm, rid, *_: cur["reports"].append(rid) or 0)
    for a in (0x0E0831B4, 0x0E07C580, 0x0E07B3D8, 0x0E07B370, 0x0E06B9C0):
        m.stub(a)
    m.poke(ENABLED, b"\x01")                          # battery reports enabled (set by 0x0E06811C when the host asks)
    m.trace()
    m.set_regs(sp=m.stack, lr=0x0D000001)
    pc, out = THREAD, []
    for it, (raw, ch) in enumerate(zip(raws, chg)):
        m.poke(GPIO_CHARGER, struct.pack("<I", 0 if ch else 1))
        cur["raw"] = raw + (rng.randint(-noise, noise) if noise else 0)
        cur["reports"], cur["done"] = [], False
        m.pcs.clear()
        m.halt = False
        m.set_regs(sp=m.stack, lr=0x0D000001) if it == 0 else None
        m.step(pc)
        if not cur["done"]:
            raise RuntimeError(f"thread returned at {m.reg('pc'):#x}")
        pc = m.reg("pc")
        lvl = m.mem(LEVEL, 1)[0]
        if verbose > 1:
            print("it", it, "state", m.mem(STATE, 1)[0], "cnt", m.mem(CNT, 1)[0], "lvl", lvl)
        out.append((raw, lvl, list(cur["reports"]), set(m.pcs)))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", default=STOCK)
    ap.add_argument("--lo", type=int, default=3300)
    ap.add_argument("--hi", type=int, default=3500)
    ap.add_argument("--noise", type=int, default=0)
    ap.add_argument("--charging", type=int, default=0)
    a = ap.parse_args(argv)
    raws = [a.hi] * 40 + list(range(a.hi, a.lo, -1))
    prev = None
    for i, (raw, lvl, rep, _) in enumerate(run_series(a.image, raws, a.charging, a.noise)):
        if (lvl, tuple(rep)) != prev:
            print(i, raw, lvl, rep)
        prev = (lvl, tuple(rep))


if __name__ == "__main__":
    main()
