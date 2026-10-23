#!/usr/bin/env python3
"""abs_e2e.py -- the absolute-position link end to end, in emulation.

    abs_e2e.py MOUSE_STOCK.hex MOUSE_PATCHED.hex DONGLE_STOCK.hex DONGLE_PATCHED.hex

The real patched mouse motion callback (`0x0E0705F8`, out/stats_patch.py) is run sample by sample with the totals setting on. Frames are made by the
real patched header bytes of the frame builder (`0x0E088B04`): one for every motion that was sent (queue entry = the stock sums) and also for button /
wheel events, which have no motion queued (queue entry 0, 0) -- the case that made the position teleport on a double click while the frame carried the
entry. Each frame [7, hdr, flags, dx, dy] goes into the receiver's ring queue and through the real patched dispatcher (`0x0E0C49F0`,
out/rx_abs_patch.py), which hands on the delta. The send can fail (radio queue full: the motion stays in the mouse's sums) and a frame can be lost on the
air. Checked: every frame carries the mouse's live totals and header 0x0A; between the first and the last frame that arrives, the deltas the receiver
hands on add up to exactly the change of the totals -- no count is lost, whatever was dropped in between (stock needs ACK and resend for that); a
receiver that subtracts the wrong way fails.
"""
import os
import random
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))


def build_frame(e, entry, flags, sp):
    """Run the patched header bytes of the frame builder (the hook at ABS_HDR_SITE) on queue entry `entry` (dx, dy, 4 bytes); returns the frame the
    dispatcher sees: [len, header, flags, dx(2), dy(2)]."""
    dx, dy = struct.unpack("<hh", entry)
    e.uc.mem_write(0x23030004, struct.pack("<h", dx))
    e.uc.mem_write(0x23020100, bytes(16))
    e.run(sp.ABS_HDR_SITE, regs={"r0": 2, "r2": 1, "r3": 0x2300B1FA, "r4": 0x23020100, "r5": dy & 0xFFFFFFFF, "r6": 0})
    buf = e.ram(0x23020100, 8)
    return bytes([7, buf[2], flags]) + buf[4:8]


def main(argv):
    from unicorn.arm_const import UC_ARM_REG_R1
    import stats_patch as sp
    import rx_abs_patch as ra
    from dongle_emu import Dongle
    mouse_stock, mouse_pat, don_stock, don_pat = argv
    pat = sp.load_image(mouse_pat)
    sp.build_cave(("lock", "db", "track", "click"))
    base, dimg = ra.load(don_pat)
    pm = {ra.HOOK: dimg[ra.HOOK - base:ra.HOOK - base + 16], ra.CAVE: dimg[ra.CAVE - base:]}
    fails, runs, frames_total = [], 0, 0
    rng = random.Random(2026)
    for scen in range(80):
        loss = rng.choice((0.0, 0.05, 0.3, 0.8))
        full = rng.choice((0.0, 0.1, 0.5))
        e = sp.Emu(pat, 0)
        e.uc.mem_write(sp.STATS + sp.HD_FLAGS, bytes([sp.HD_F_ABS]))
        sends = []
        for a, r in ((0x0E06E448, 1), (0x0E084E98, 8), (0x0E07D932, 0), (0x0E07D938, 0), (0x0E06B964, 0)):
            e.stub(a, r)

        def send_eff(uc):
            r1 = uc.reg_read(UC_ARM_REG_R1)
            sends.append(bytes(uc.mem_read(r1 + 4, 4)))
        e.effect[sp.SEND] = send_eff
        e.end(0x0E068B64)
        e.end(sp.ABS_HDR_SITE + 16)
        d = Dongle(don_stock, patched=pm)
        totx = toty = 0                       # the mouse's true running totals (what the sensor reported)
        got = [0, 0]                          # sum of the receiver's deltas after the first delivered frame
        first = last = None                   # totals carried by the first / the last delivered frame
        for step in range(rng.randrange(20, 400)):
            motion = rng.random() < 0.8
            dx, dy = (rng.randrange(-400, 400), rng.randrange(-400, 400)) if motion else (0, 0)
            if rng.random() < 0.02:
                dx = rng.choice((-6000, 6000))                       # a fast flick (below the resync limit)
            e.uc.mem_write(0x23020000, bytes([1 if motion else 0, 0]) + struct.pack("<hh", dx, dy))
            e.stub(sp.SEND, 0 if rng.random() < full else 1)        # a full radio queue refuses the motion: it stays in the sums
            sends.clear()
            e.calls.clear()
            e.run(sp.MOTION_CB, regs={"r0": 0x23020000})
            runs += 1
            if motion:
                totx, toty = (totx + dx) & 0xFFFF, (toty + dy) & 0xFFFF
            entries = list(sends[:1])                               # a motion frame (queue entry = the stock sums)
            if rng.random() < 0.12:
                entries.append(bytes(4))                            # a button / wheel frame (no motion queued)
            for entry in entries:
                frame = build_frame(e, entry, rng.getrandbits(8) & 0x1F, sp)
                tx, ty = struct.unpack_from("<HH", frame, 3)
                if frame[1] != 0x0A:
                    fails.append(f"scenario {scen} step {step}: header {frame[1]:02x}, want 0x0A")
                if (tx, ty) != (totx, toty):
                    fails.append(f"scenario {scen} step {step}: the frame carries {tx:04x} {ty:04x}, the mouse's totals are {totx:04x} {toty:04x} (queue entry {entry.hex()})")
                if rng.random() < loss:
                    continue                                        # lost on the air
                assert d.put_frame(frame)
                r, pushed = d.dispatch()
                frames_total += 1
                if len(pushed) != 1:
                    fails.append(f"scenario {scen} step {step}: {len(pushed)} messages")
                    continue
                ddx, ddy = struct.unpack_from("<HH", pushed[0][1], 2)
                if first is None:
                    first = (tx, ty)
                    if (ddx, ddy) != (0, 0):
                        fails.append(f"scenario {scen}: the first frame must only set the baseline, gave {ddx:04x} {ddy:04x}")
                else:
                    got[0], got[1] = (got[0] + ddx) & 0xFFFF, (got[1] + ddy) & 0xFFFF
                last = (tx, ty)
        if first is not None and last is not None:
            want = ((last[0] - first[0]) & 0xFFFF, (last[1] - first[1]) & 0xFFFF)
            if tuple(got) != want:
                fails.append(f"scenario {scen} (loss {loss}, full {full}): the receiver's deltas add up to {got[0]:04x} {got[1]:04x}, want {want[0]:04x} {want[1]:04x}")
    print(f"absolute-position link: {runs} sensor samples through the patched mouse callback, {frames_total} frames (motion and button) through the patched "
          f"receiver dispatcher (loss up to 80 %, queue full up to 50 %)")
    for f in fails[:10]:
        print("FAIL:", f)
    print("RESULT:", "PASS" if not fails else f"FAIL ({len(fails)})")
    return 0 if not fails else 1


if __name__ == "__main__":
    if len(sys.argv) != 5:
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1:]))
