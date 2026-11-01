#!/usr/bin/env python3
"""abs_lite_patch.py -- absolute positions with a smaller hot path than stock (mouse ABSLITE + dongle RXABSLITE_RAD). work/hotpath_ledger.py is the gate: the mouse's path must not grow.

    abs_lite_patch.py spec   MOUSE_STOCK.hex DONGLE_STOCK.hex              # writes out/patch_spec_ABSLITE.json, out/patch_spec_RXABSLITE_RAD.json
    abs_lite_patch.py build  MOUSE_STOCK.hex DONGLE_STOCK.hex              # writes patched_ABSLITE.hex, patched_RXABSLITE_RAD.hex
    abs_lite_patch.py check  MOUSE_STOCK.hex DONGLE_STOCK.hex MOUSE.hex DONGLE.hex [--mutations]

The mouse is the stock image plus four edits in place. No new code, no new RAM, no settings, no calls: the stock sums simply stop being cleared on the radio path, so they ARE the running totals.
  * 0x0E070704, after a send that went through: `movs r3, #0; strh; strh; b` becomes `b`.          three instructions fewer
  * 0x0E070674, the send test: `sums != 0` becomes the sample's motion flag.                        two instructions fewer
  * 0x0E070630, state 7 (motion dropped): the two clears become nops, or the totals would step.
  * 0x0E088B06, frame header: `ldrsh.w r6, [sp, #4]` narrows to `ldr r6, [sp, #4]` (only its low half is stored) and the 2 bytes freed hold `movs r0, #10`: header 0x0A. One instruction more, in RAM.
It is always on, so **the pair must be flashed together**: a stock dongle reads totals as movement.

What it gives up against the click build's abs (V, from the code): a resend carries the position it was built with, the next frame then catches up; a send refused on the last sample of a movement waits for the next movement.
The wired path shares the sums (it clears them at 0x0E07077A): the first wired report after a radio session carries the totals, one jump at the moment the cable takes over (H, never run). Motion during state 7 stays in the totals, as in the click build.

The dongle is RXABS with one rule more: a totals frame reading 0, 0 is a button or wheel frame with no motion queued (a real total of 0, 0 changes nothing either): delta 0, baseline kept. This is in the receive dispatcher's context, level 6.
"""
import argparse
import hashlib
import json
import os
import random
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, ROOT, os.path.join(ROOT, "work")]
import rx_abs_patch as ra  # noqa: E402
import sof_servo_model as sm  # noqa: E402
import hotpath_ledger as hl  # noqa: E402

MOUSE_BASE = 0x0E067000
PROFILE, RAD_PROFILE = "ABSLITE", "RXABSLITE_RAD"
BROKEN = ("clear", "test", "state7", "header", "zero", "sub")


def mouse_edits(broken=None):
    b = broken
    e = []
    if b != "clear":
        e.append((0x0E070704, bytes.fromhex("00233b803380d9e7"), None, "after a send: no clear, the sums are the totals"))
    if b != "test":
        e.append((0x0E070674, None, None, "send test: the sample's motion flag instead of sums != 0"))
    if b != "state7":
        e.append((0x0E070630, bytes.fromhex("3b803380"), bytes.fromhex("00bf00bf"), "state 7: keep the totals"))
    if b != "header":
        e.append((0x0E088B06, bytes.fromhex("bdf90460"), bytes.fromhex("01 9e 0a 20".replace(" ", "")), "header 0x0A: ldr r6, [sp, #4]; movs r0, #10"))
    return e


def thumb_b(frm, to):
    return struct.pack("<H", 0xE000 | (((to - (frm + 4)) >> 1) & 0x7FF))


def build_mouse(stock, broken=None):
    img = bytearray(stock)
    out = []
    for addr, old, new, why in mouse_edits(broken):
        o = addr - MOUSE_BASE
        if addr == 0x0E070704:
            new = thumb_b(addr, 0x0E0706BE) + bytes.fromhex("00bf00bf00bf")
            old = bytes(stock[o:o + 8])
        if addr == 0x0E070674:
            old = bytes(stock[o:o + 8])
            new = bytes.fromhex("2c78") + thumb_b(addr + 2, 0x0E07067C) + bytes.fromhex("00bf00bf")      # ldrb r4, [r5]; b the cbz
        if bytes(stock[o:o + len(old)]) != old:
            sys.exit(f"edit site {addr:#x} holds {bytes(stock[o:o + len(old)]).hex()}, expected {old.hex()}")
        img[o:o + len(new)] = new
        from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
        cs = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
        ins = lambda b_: next(f"{i.mnemonic} {i.op_str}".strip() for i in cs.disasm(b_, addr, count=1))
        out.append({"profile": PROFILE, "address": f"0x{addr:08X}", "offset": o, "expected_old_bytes": old.hex(), "new_bytes": new.hex(), "encoding": "INSN", "instruction_before": ins(old), "instruction_after": ins(new), "reason": why})
    return bytes(img), out


def cave_lines(broken=None):
    lines = list(ra.cave_lines("abs", broken == "sub"))
    i = lines.index("beq stockfmt")
    if broken != "zero":
        lines[i + 1:i + 1] = ["orrs.w r2, r0, r1", "beq zero"]
    return lines


def build_dongle(stock, broken=None):
    img = bytearray(ra.build_image(stock, "abs"))
    code = ra.asm(cave_lines(broken), ra.CAVE)
    img[ra.CAVE - ra.IMAGE_BASE:] = code
    return bytes(img), code


def specs(mstock, dstock):
    img, edits = build_mouse(mstock)
    m = {"profile": PROFILE, "image_base": f"0x{MOUSE_BASE:08X}", "image_size": len(img), "stock_bin_sha256": hashlib.sha256(mstock).hexdigest(), "edit_count": len(edits), "byte_count": sum(len(e["new_bytes"]) // 2 for e in edits),
         "expected_write_log_differences": 0, "edits": edits, "image_sha256": hashlib.sha256(img).hexdigest(), "abs_lite": True}
    dimg, code = build_dongle(dstock)
    d = {"profile": RAD_PROFILE, "base": "RXABS", "image_base": f"0x{ra.IMAGE_BASE:08X}", "stock_sha256": ra.STOCK_SHA, "tail": {"address": f"0x{ra.CAVE:08X}", "bytes": code.hex(), "length": len(code)}, "image_sha256": hashlib.sha256(dimg).hexdigest(), "image_length": len(dimg)}
    return m, d


def hexfile(img, tmp):
    import ko1_flash
    ko1_flash.write_hex(tmp, MOUSE_BASE, img)
    return tmp


class Mouse:
    """The real callback and frame builder on the ledger's emulator."""

    def __init__(self, path):
        self.e = hl.Run(path, "mouse")
        self.e.w(hl.RSTATE + 1, [1]), self.e.w(hl.RSTATE + 2, [1]), self.e.w(hl.RSTATE + 0x186, [8])
    def sample(self, dx, dy, moved=True, state=8, connected=1):
        self.e.w(0x23020000, bytes([1 if moved else 0, 0]) + struct.pack("<hh", dx, dy))
        n = len(self.e.sends)
        c = self.e.call(hl.MOTION_CB, {"r0": 0x23020000}, ret={0x0E084E98: state})
        return c, [struct.unpack("<hh", x) for x in self.e.sends[n:]]

    def sums(self):
        return struct.unpack("<hh", bytes(self.e.uc.mem_read(0x2300A94E, 2)) + bytes(self.e.uc.mem_read(0x2300A94C, 2)))


class Rx:
    """The real dongle function behind the dispatcher hook, on the frame layout it sees."""

    def __init__(self, img):
        from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS
        self.uc = uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        uc.mem_map(ra.IMAGE_BASE, (len(img) + 0xFFF) & ~0xFFF)
        uc.mem_write(ra.IMAGE_BASE, img)
        uc.mem_map(0x23000000, 0x40000)
        uc.mem_write(0x23030000, b"\x00\xbf\x00\xbf")

    def frame(self, hdr, dx, dy):
        import unicorn.arm_const as C
        sp = 0x23010000
        self.uc.mem_write(sp, bytes(0x40))
        self.uc.mem_write(sp + 0x11, bytes([hdr]))
        self.uc.mem_write(sp + 0x13, struct.pack("<H", dx & 0xFFFF))
        self.uc.mem_write(sp + 0x15, struct.pack("<H", dy & 0xFFFF))
        self.uc.reg_write(C.UC_ARM_REG_SP, sp)
        self.uc.reg_write(C.UC_ARM_REG_LR, 0x23030001)
        self.uc.emu_start(ra.CAVE | 1, 0x23030000, count=400)
        return struct.unpack("<hh", bytes(self.uc.mem_read(sp + 0xA, 4)))


def check(a, mimg, dimg, verbose=True):
    import tempfile
    fails = []
    F = fails.append
    n = 0
    mstock, dstock = load(a.mouse_stock), load(a.dongle_stock)
    sites = [(0x0E070704, 8), (0x0E070674, 8), (0x0E070630, 4), (0x0E088B06, 4)]
    for i in range(min(len(mstock), len(mimg))):
        if mimg[i] != mstock[i] and not any(s - MOUSE_BASE <= i < s - MOUSE_BASE + k for s, k in sites):
            F(f"mouse differs outside the sites at {MOUSE_BASE + i:#x}")
            break
    if len(mimg) != len(mstock):
        F("the mouse image changed length: this patch adds no code")
    with tempfile.TemporaryDirectory() as t:
        mp, sp_ = os.path.join(t, "m.hex"), os.path.join(t, "s.hex")
        hexfile(mimg, mp), hexfile(mstock, sp_)
        # 1. the callback: every send carries the running total as of its sample; a sample without motion sends nothing; state 7 keeps the totals
        rng = random.Random(21)
        m = Mouse(mp)
        tx, ty = 0, 0
        for k in range(1500):
            moved = rng.random() < 0.8
            dx, dy = rng.randrange(-300, 300), rng.randrange(-300, 300)
            state = 7 if rng.random() < 0.02 else 8
            _, sent = m.sample(dx, dy, moved, state)
            n += 1
            if moved:
                tx, ty = ((tx + dx + 0x8000) & 0xFFFF) - 0x8000, ((ty + dy + 0x8000) & 0xFFFF) - 0x8000
            want = [(tx, ty)] if moved and state == 8 else []
            if sent != want:
                F(f"callback step {k}: sent {sent}, want {want}, moved {moved}, state {state}")
                break
        # 2. the frame: header 0x0A, the entry's dx and dy, a button frame's 0, 0 kept
        for ent in (struct.pack("<hh", 5, -3), struct.pack("<hh", -30000, 12345), bytes(4)):
            e = hl.Run(mp, "mouse")
            e.w(hl.RSTATE + 1, [1]), e.w(hl.RSTATE + 2, [1]), e.w(hl.RSTATE + 0x186, [8])
            e.w(hl.TIMER020 + 0x158, [1, 0, 0, 0])
            e.queued = ent
            e.call(struct.unpack_from("<I", e.buf, 0x0E072590 - e.base)[0] & ~1)
            fr = bytes(e.uc.mem_read(0x2300B2D4, 8))
            n += 1
            if fr[0] != 7 or fr[2] != 0x0A or fr[4:8] != ent:
                F(f"frame {fr.hex()} for entry {ent.hex()}")
        # 3. the gate: the mouse's path against stock
        lm, ls = hl.mouse_rows(mp), hl.mouse_rows(sp_)
        for k in lm:
            if lm[k]["fault"]:
                F(f"ledger: {k}: {lm[k]['fault']}")
        keys = ("sample to queue (thread hop)", "slot end: build the frame")
        tot, bas = sum(lm[k]["total"] for k in keys), sum(ls[k]["total"] for k in keys)
        if tot >= bas:
            F(f"hot path gate: {tot} instructions per motion report, stock {bas}")
        if lm["idle sample"]["total"] > ls["idle sample"]["total"]:
            F("hot path gate: the idle sample grew")
        if lm["slot end: build the frame"]["mram"] > ls["slot end: build the frame"]["mram"]:
            F("hot path gate: more MRAM at the slot end")
        ledger = (tot, bas)
    # 4. the dongle: reference model, every rule
    r = Rx(dimg)
    rng = random.Random(4)
    base = None
    for k in range(4000):
        kind = rng.choice(("t", "t", "t", "t", "t", "zero", "delta", "jump"))
        cur = base if base else (0, 0)
        if kind == "t":
            x, y = (cur[0] + rng.randrange(-900, 900)) & 0xFFFF, (cur[1] + rng.randrange(-900, 900)) & 0xFFFF
            hdr = 0x0A
        elif kind == "zero":
            x, y, hdr = 0, 0, 0x0A
        elif kind == "delta":
            x, y, hdr = rng.randrange(-90, 90) & 0xFFFF, rng.randrange(-90, 90) & 0xFFFF, 0x02
        else:
            x, y, hdr = (cur[0] + 0x4000) & 0xFFFF, cur[1], 0x0A
        got = r.frame(hdr, x, y)
        n += 1
        if not hdr & 8:
            want = (((x + 0x8000) & 0xFFFF) - 0x8000, ((y + 0x8000) & 0xFFFF) - 0x8000)
            base = None
        elif (x, y) == (0, 0):
            want = (0, 0)
        elif base is None:
            want, base = (0, 0), (x, y)
        else:
            dx, dy = ((x - base[0] + 0x8000) & 0xFFFF) - 0x8000, ((y - base[1] + 0x8000) & 0xFFFF) - 0x8000
            base = (x, y)
            want = (0, 0) if not (-0x4000 < dx < 0x4000 and -0x4000 < dy < 0x4000) else (dx, dy)
        if got != want:
            F(f"dongle {k} {kind} hdr {hdr:#x} {x:#x},{y:#x}: {got}, want {want}")
            break
    # 5. the link: real mouse totals through lost frames and button frames into the real dongle function; nothing is lost
    with tempfile.TemporaryDirectory() as t:
        mp = os.path.join(t, "m.hex")
        hexfile(mimg, mp)
        for loss in (0.0, 0.3, 0.8):
            rng = random.Random(int(loss * 10) + 1)
            m, r = Mouse(mp), Rx(dimg)
            r.frame(0x02, 0, 0)
            total, out, first = 0, 0, None
            last = None
            for k in range(1500):
                dx = rng.randrange(-200, 200)
                total += dx
                _, sent = m.sample(dx, 1)
                n += 1
                if rng.random() < 0.05:
                    r.frame(0x0A, 0, 0)                  # a button frame in between
                for s in sent:
                    if k < 1499 and rng.random() < loss:
                        continue
                    d = r.frame(0x0A, s[0], s[1])
                    out += d[0]
                    if first is None:
                        first = s[0]
                    last = s[0]
            if first is None:
                F(f"link loss {loss}: nothing arrived")
            elif ((last - first) - out) & 0xFFFF:
                F(f"link loss {loss}: deltas add to {out}, totals moved {last - first}")
    if verbose:
        print(f"ABSLITE: {n} cases; motion report {ledger[0]} instructions, stock {ledger[1]} ({ledger[0] - ledger[1]:+d}); dongle function {len(dimg) - (ra.CAVE - ra.IMAGE_BASE)} bytes")
        for f in fails[:20]:
            print("FAIL:", f)
        print("RESULT:", "PASS" if not fails else f"FAIL ({len(fails)})")
    return fails


def load(path):
    import ko1_flash
    return ko1_flash.load_hex(path)[1]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("spec", "build", "check"))
    ap.add_argument("mouse_stock")
    ap.add_argument("dongle_stock")
    ap.add_argument("mouse", nargs="?")
    ap.add_argument("dongle", nargs="?")
    ap.add_argument("--mutations", action="store_true")
    a = ap.parse_args(argv)
    ms, ds = load(a.mouse_stock), load(a.dongle_stock)
    if a.cmd == "spec":
        m, d = specs(ms, ds)
        json.dump(m, open(os.path.join(HERE, f"patch_spec_{PROFILE}.json"), "w"), indent=1)
        json.dump(d, open(os.path.join(HERE, f"patch_spec_{RAD_PROFILE}.json"), "w"), indent=1)
        return 0
    if a.cmd == "build":
        import ko1_flash
        ko1_flash.write_hex(f"patched_{PROFILE}.hex", MOUSE_BASE, build_mouse(ms)[0])
        ko1_flash.write_hex(f"patched_{RAD_PROFILE}.hex", ra.IMAGE_BASE, build_dongle(ds)[0])
        print("wrote", f"patched_{PROFILE}.hex", f"patched_{RAD_PROFILE}.hex")
        return 0
    fails = check(a, load(a.mouse), load(a.dongle))
    if a.mutations and not fails:
        bad = 0
        for mut in BROKEN:
            mi, di = (build_mouse(ms, mut)[0], build_dongle(ds)[0]) if mut in ("clear", "test", "state7", "header") else (build_mouse(ms)[0], build_dongle(ds, mut)[0])
            try:
                f = check(a, mi, di, verbose=False)
            except Exception as e:
                f = [str(e)]
            print(f"mutation {mut:8s}: {len(f):4d} failures" + ("" if f else "   <- NOT CAUGHT"))
            bad += not f
        return 1 if bad else 0
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
