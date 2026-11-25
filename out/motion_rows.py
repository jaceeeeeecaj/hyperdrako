#!/usr/bin/env python3
"""motion_rows.py -- the hot paths in their usual state, stock against the motion_patch image, nothing on the path stubbed (instructions, not time).
(work/hotpath_ledger.py cannot compare these images: it stubs stock functions at their addresses, which the C inlines.)   motion_rows.py mouse|dongle"""
import os, struct, sys
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE)]
import motion_patch as mp, stockdiff as sd  # noqa: E402
u8, u16, u32 = sd.u8, sd.u16, sd.u32


def mq(put, motion=0):
    for i in range(7):
        put(0x2300B4E9 + 0x12A * i, bytes([0, 0 if motion and i == 2 else 1, 1 if motion and i == 2 else 0, 0, 24]) + bytes(0x120))


def mouse(put, what):
    mq(put, what == "build"); g = 0x2300B20E
    put(g, bytes([1, 1, 1, 0, 0, 0, 10])); put(0x2300B399, u8(1)); put(0x2300B39D, u8(8)); put(0x23009E8C, u32(40) + u32(5)); put(0x2300B207, u8(1)); put(0x5302CE0C, u32(1) + u32(1)); put(0x2300A956, u16(4000))
    put(0x2300A962, u16(125)); put(0x5302854C, u32(125)); put(0x2300B2D4, u8(7)); put(0x2300A94C, u16(3) + u16(5)); put(0x23003B4C, u32(0x5F9A5000)); put(0x23009D28, u32(0x0E086454)); put(0x2300BD2D, u8(1)); put(0x2300A868, u32(0x2301B001))
    put(0x2300AAC7, u8(1)); put(0x2300AAC6, u8(6)); put(0x230084C4, u32(sd.OUTB)); put(sd.OUTB, bytes([0, 0x80, 0xB7, 3, 0, 5, 0])); put(0x5F9A5108, u32(1))
    if what == "resend": put(g + 0x186, u8(6))
    else: put(g + 0x186, u8(8))
    if what == "ack": put(g + 0x186, u8(6)); put(0x5302C21C, u32(1)); put(g + 0x146, bytes([2, 1, 0xA8])); put(0x2300B204, u8(0)); put(0x2300B203, u8(1))
    if what == "sent": put(g + 0x186, u8(4)); put(0x5302C21C, u32(1)); put(0x2300B208, u8(1))


def dongle(put, what):
    for b in range(5): put(0x23005DDC + 0x280 * b, bytes([0, 1, 0, 0, 24, 25]))
    for b in range(2): put(0x23006FC4 + 0x280 * b, bytes([0, 1, 0, 0, 24, 25]))
    H = sd.H
    put(H, u32(1) + bytes([1, 1, 0, 1, 0])); put(0x23008018, u16(250) + u16(125)); put(0x23006FA4, u32(40) + u32(3)); put(0x23008417, u8(1)); put(0x5302CE0C, u32(1) + u32(1)); put(0x23008010, u16(500)); put(0x2301C000, bytes(32))
    put(H + 0x149, bytes([7, 0, 2, 0, 3, 0, 5, 0, 0])); put(0x230083C2, u8(3)); put(0x230083BF, bytes([0x60, 0x80, 0xFF])); put(0x23008006, u16(20)); put(0x53028554, u32(10)); put(0x53028550, u32(20)); put(0x5302854C, u32(250))
    put(H + 0x189, u8({"frame": 6, "addr": 6, "acked": 4, "miss": 6, "next": 8}.get(what, 8)))
    if what == "frame": put(0x5302C218, u32(1))
    if what == "addr": put(0x5302C20C, u32(1)); put(H + 0x189, u8(6))
    if what == "acked": put(0x5302C218, u32(1))
    put(0x23006E18, u32(1)); put(0x23006E1C, u8(1)); put(0x23008152, u8(1)); put(0x2300296C, u32(0x23002000))
    if what == "dispatch": put(0x23006FC4, bytes([0, 0, 1, 0, 24, 25])); put(0x23006FC4 + 12, bytes([7, 0x12, 1, 3, 0, 5, 0, 0]))
    if what == "complete": put(0x23005DDC + 0x500, bytes([0, 0, 2, 0, 24, 25])); put(0x23005DDC + 0x500 + 12, bytes([16, 0, 3, 0] + [1] * 12)); put(0x23005DDC + 0x500 + 12 + 25, bytes([16, 0, 3, 0] + [1] * 12)); put(0x23006D4C, u32(1))
    if what == "report": put(sd.OUTB, bytes(8))


ROWS = {"mouse": [("SPI end: decode", "spi_end_isr", [], "spi"), ("motion callback, motion queued", "motion_cb", [sd.OUTB + 32], "cb"), ("slot: build and send a motion frame", "slot_start", [], "build"),
                  ("slot: idle", "slot_start", [], "idle"), ("slot: resend", "slot_start", [], "resend"), ("radio: plain ACK", "radio_irq", [], "ack"), ("radio: frame sent, acked", "radio_irq", [], "sent"),
                  ("slot boundary", "slot_boundary", [], "idle")],
        "dongle": [("radio: ADDRESS", "radio_irq", [], "addr"), ("radio: motion frame, ACK", "radio_irq", [], "frame"), ("radio: ACK sent", "radio_irq", [], "acked"), ("slot miss", "slot_miss", [], "miss"),
                   ("slot begins", "slot_next", [], "next"), ("dispatch a motion frame", "rx_dispatch", [], "dispatch"), ("report: motion", "report_build", [2, sd.OUTB, 8], "report"), ("IN complete, next report", "hid_in_complete", [], "complete"),
                   ("SOF", "hid_sof", [], "sof")]}


def rows(dev):
    new = mp.build(dev)[0]
    S, P = sd.Machine(dev, b""), sd.Machine(dev, b"")
    P.uc.mem_write(new.base, bytes(new.buf)); P.uc.mem_write(P.ram, new.get(P.ram, P.n)); P.snap = P.uc.mem_read(0x23000000, 0x40000)
    sd.EXT["mouse"][0x0E06E448] = ([], [1])
    sd.EXT["dongle"][0x0E0BCFE8] = (["r0"], [0x2301C000]); sd.EXT["dongle"][0x0E0BFF3C] = (["r0", "r1", "r2", "m8@2"], [0])
    by, out = {f.name: f for f in sd.FNS[dev]}, []
    for name, fn, args, what in ROWS[dev]:
        mem = []
        (mouse if dev == "mouse" else dongle)(lambda a, d: mem.append((a, d)), what)
        if what == "cb": mem.append((sd.OUTB + 32, bytes([1, 0, 3, 0, 5, 0])))
        A, B = S.run(by[fn].addr, 1, args, mem), P.run(by[fn].addr, 1, args, mem)
        assert not A["fault"] and not B["fault"] and A["log"] == B["log"], (name, A["fault"], B["fault"], A["log"][:4], B["log"][:4])
        fl = lambda r: sum(1 for _ in ()) or None
        out.append((name, A["steps"], B["steps"], len(A["log"])))
    return out


if __name__ == "__main__":
    for r in rows(sys.argv[1]): print(f"{r[0]:38} {r[1]:4} -> {r[2]:4}  {r[2] - r[1]:+4}   ({r[3]} peripheral accesses / calls out, same in both)")
