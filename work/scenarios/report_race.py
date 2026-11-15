#!/usr/bin/env python3
"""report_race.py -- what happens when a second context calls the mouse's report builder 0x0E06E608 while the first
is inside it (AGENT_TASK_stability.md, hypothesis H7). Uses emu_harness.preempt(): the first call is suspended after
k instructions, the second runs to completion on its own stack, then the first resumes.

    ./.ko1-venv/bin/python3 work/scenarios/report_race.py [--image HEX] [--seed N]

Per (first, second, ring index): preemption points where the sent reports differ from the two calls run one after the
other, where the ring index ends outside 0..7, and where a write lands past the 10-entry ring (RING + 80..).
"""
import argparse
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "out"))
from emu_harness import Machine, preempt, trace_call  # noqa: E402

BUILDER, SEND = 0x0E06E608, 0x0E084EA0
RING_IDX, RING, RING_ENTRIES = 0x2300AE41, 0x2300AE8C, 10
STOCK = os.path.join(ROOT, "official-firmware", "54H_mouse_Cpurad_App_v01.09.02.05.hex")


def machine(path, seed, idx):
    m = Machine("mouse_rad", path)
    rng = random.Random(seed)
    m.poke(0x23000000, bytes(rng.getrandbits(8) for _ in range(0x20000)))
    fixed = {RING_IDX: bytes([idx]), 0x2300AE83: b"\x01", 0x230064F4: bytes([1]), 0x2300A974: b"\x01"}
    for i in range(3):
        pb = 0x230064F0 + 0xD6 * i
        for off in (0x54, 0x5B, 0x12, 0x13):
            fixed[pb + off] = bytes([rng.randrange(0, 2)])
        fixed[pb + 7] = bytes([rng.randrange(0, 16)])
    for a, b in fixed.items():
        m.poke(a, b)
    sent = []
    m.sent = sent
    m.stub(0x0E084E98, ret=8)
    m.stub(SEND, lambda mm, t, b, *_: sent.append((t, mm.mem(b, 16))) or 0)
    m.stub(0x0E06C2F8)
    m.watch_writes(RING + 8 * RING_ENTRIES, RING + 8 * RING_ENTRIES + 32)
    return m


def outcome(path, seed, idx, first, second, at=None, nth=1):
    m = machine(path, seed, idx)
    if at is None:
        m.call(BUILDER, r0=first)
        m.call(BUILDER, stack=m.stack - 0x8000, r0=second)
        cut = False
    else:
        cut = preempt(m, (BUILDER, {"r0": first}), (BUILDER, {"r0": second}), at, nth)
    return sorted(m.sent), m.mem(RING_IDX, 1)[0], bool(m.writes), cut


def positions(path, seed, idx, first):
    """Ordered (address, occurrence) of every instruction the first call executes."""
    m = machine(path, seed, idx)
    order = trace_call(m, BUILDER, r0=first)
    cnt, out = {}, []
    for a in order:
        cnt[a] = cnt.get(a, 0) + 1
        out.append((a, cnt[a]))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", default=STOCK)
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args(argv)
    for first, second in ((3, 9), (3, 0x19), (9, 3), (0x19, 3)):
        for idx in range(8):
            ref = outcome(a.image, a.seed, idx, first, second)[0]
            n = bad_send = bad_idx = oob = 0
            bad_at = []
            for at, nth in positions(a.image, a.seed, idx, first):
                s, ix, w, cut = outcome(a.image, a.seed, idx, first, second, at, nth)
                if not cut:
                    continue
                n += 1
                bad_send += s != ref
                bad_idx += ix > 7
                oob += w
                if w:
                    bad_at.append(hex(at))
            print(f"first {first:#04x} second {second:#04x} ring idx {idx}: {n} preemption points, "
                  f"sends differ at {bad_send}, final index > 7 at {bad_idx}, writes past the ring at {oob} {bad_at}")


if __name__ == "__main__":
    main()
