#!/usr/bin/env python3
"""rx_abs_patch.py -- receiver radio core (Cpurad) side of the absolute-position link.

    rx_abs_patch.py spec  STOCK_CPURAD.hex --mode pass|abs [-o out/patch_spec_RXABS_RAD.json]
    rx_abs_patch.py build STOCK_CPURAD.hex --mode pass|abs -o patched_RXABS_RAD.hex
    rx_abs_patch.py check STOCK_CPURAD.hex PATCHED_CPURAD.hex [--spec SPEC.json]

Background (out/analysis/abs_position.md; V = disassembly of the receiver Cpurad v01.09.02.05 and the Unicorn harness out/dongle_emu.py):
  The receive dispatcher 0x0E0C49F0 turns a motion frame [len, hdr, flags, dx(2), dy(2)] into an 8-byte entry {flags & 0x1f, mode, dx, dy}
  and hands it on. The two halfword copies of dx and dy sit at 0x0E0C4A60..6F. A mouse that sends running totals marks its frames with
  bit 3 of the header byte (0x0A instead of the stock 0x02; the stock dongle ignores bits 3..7 of it for type 2).

  Hook (16 bytes at 0x0E0C4A60): `movw ip / movt ip / blx ip` to a function in the free tail of the Cpurad flash, 0x0E0C8010 (the image ends 4
  bytes into the 4 KiB page at 0x0E0C8000; the rest of the page reads as 0xFF on the receiver).
    mode pass: the function does exactly what the 16 bytes did (a pass-through, to prove the mechanism on the hardware first).
    mode abs : header bit 3 clear -> the frame carries deltas: copied as stock, and the baseline is invalidated. Bit 3 set -> the frame
               carries running totals: delta = total - baseline (16 bit, wrapping), baseline = total. The first totals frame after an
               invalid baseline, and a step of 16384 counts or more on either axis, only set the baseline and give delta 0 (a resync).
  The baseline (valid byte, x, y: 6 bytes) lives at 0x23007EE4 in the unused entry area of ring queue 6 (queues 2..6 are initialised and never
  used by the Cpurad: analysis/abs_position.md).
"""
import argparse
import hashlib
import json
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

IMAGE_BASE = 0x0E0B1000
STOCK_LEN = 94212
STOCK_SHA = "925ce5288590ddd19a54d6192dcb390aff430c3fe524e3dc1980ca4b31337dcc"          # of the image bytes (the hex file's own SHA is in ko1.py)
HOOK = 0x0E0C4A60
HOOK_OLD = bytes.fromhex("bdf81330" "adf80a30" "bdf81530" "adf80c30")   # ldrh.w r3,[sp,#0x13]; strh.w r3,[sp,#0xa]; ldrh.w r3,[sp,#0x15]; strh.w r3,[sp,#0xc]
CAVE = 0x0E0C8010
CAVE_END = 0x0E0C9000                       # the 4 KiB page that the image already ends in
BASELINE = 0x23007EE4                       # +0 valid, +2 x total, +4 y total (ring queue 6, entry area)
QUEUE6 = (0x23006FC4 + 6 * 0x280, 0x23006FC4 + 7 * 0x280)
JUMP_LIMIT = 0x4000                         # |step| >= this on either axis: resync
MODES = ("pass", "abs")
PROFILE = {"pass": "RXHOOK0", "abs": "RXABS"}


def _ks():
    from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB
    return Ks(KS_ARCH_ARM, KS_MODE_THUMB)


def asm(lines, addr):
    enc, _ = _ks().asm("\n".join(lines), addr)
    return bytes(enc)


def hook_bytes_asm():
    t = CAVE | 1
    b = asm([f"movw ip, #{t & 0xFFFF:#x}", f"movt ip, #{t >> 16:#x}", "blx ip", "nop", "nop", "nop"], HOOK)
    assert len(b) == 16, len(b)
    return b


def _prebuilt(mode):
    """The assembled bytes stored in out/patch_spec_<profile>_RAD.json (regenerated and compared by the tests), so that building and checking need no assembler:
    the Windows setup installs unicorn and capstone but not keystone. Returns (hook bytes, function bytes) or None."""
    path = os.path.join(HERE, f"patch_spec_{PROFILE[mode]}_RAD.json")
    if not os.path.exists(path):
        return None
    spec = json.load(open(path))
    return bytes.fromhex(spec["edits"][0]["new_bytes"]), bytes.fromhex(spec["appended"][0]["bytes"])


def hook_bytes(mode="abs"):
    pre = _prebuilt(mode)
    return pre[0] if pre is not None else hook_bytes_asm()


def cave_lines(mode, broken=False):
    """Assembly of the function behind the hook. Entered with the dispatcher's sp (no frame of its own before the push):
    sp+0x11 = header byte of the frame, +0x13 = dx, +0x15 = dy; the 8-byte entry is at sp+8 (dx at +0xA, dy at +0xC)."""
    if mode == "pass":
        return ["ldrh.w r3, [sp, #0x13]", "strh.w r3, [sp, #0xa]", "ldrh.w r3, [sp, #0x15]", "strh.w r3, [sp, #0xc]", "bx lr"]
    sub = "subs r0, r2, r0" if broken else "subs r0, r0, r2"          # (broken: the mutation the checker must catch)
    return ["push {r4, lr}",
            "ldrh.w r0, [sp, #0x1b]", "ldrh.w r1, [sp, #0x1d]", "ldrb.w r2, [sp, #0x19]",
            f"movw r4, #{BASELINE & 0xFFFF:#x}", f"movt r4, #{BASELINE >> 16:#x}",
            "tst r2, #8", "beq stockfmt",
            "ldrb r2, [r4]", "cmp r2, #0", "beq first",
            "ldrh r2, [r4, #2]", "ldrh r3, [r4, #4]", "strh r0, [r4, #2]", "strh r1, [r4, #4]",
            sub, "uxth r0, r0", "subs r1, r1, r3", "uxth r1, r1",
            "sxth r2, r0", f"cmp.w r2, #{JUMP_LIMIT}", "bge zero", f"add.w r3, r2, #{JUMP_LIMIT}", "cmp r3, #0", "ble zero",
            "sxth r2, r1", f"cmp.w r2, #{JUMP_LIMIT}", "bge zero", f"add.w r3, r2, #{JUMP_LIMIT}", "cmp r3, #0", "ble zero",
            "b store",
            "first:", "movs r2, #1", "strb r2, [r4]", "strh r0, [r4, #2]", "strh r1, [r4, #4]",
            "zero:", "movs r0, #0", "movs r1, #0", "b store",
            "stockfmt:", "movs r2, #0", "strb r2, [r4]",
            "store:", "strh.w r0, [sp, #0x12]", "strh.w r1, [sp, #0x14]", "pop {r4, pc}"]


def cave_bytes(mode, broken=False):
    pre = None if broken else _prebuilt(mode)
    return pre[1] if pre is not None else asm(cave_lines(mode, broken), CAVE)


def build_image(stock, mode, broken=False):
    """Stock Cpurad image bytes -> patched image bytes (hook inside the image, function appended behind it)."""
    if len(stock) != STOCK_LEN or hashlib.sha256(stock).hexdigest() != STOCK_SHA:
        sys.exit("not the stock receiver Cpurad v01.09.02.05 image")
    o = HOOK - IMAGE_BASE
    if stock[o:o + 16] != HOOK_OLD:
        sys.exit("the hook site does not hold the expected instructions")
    cave = cave_bytes(mode, broken)
    if CAVE + len(cave) > CAVE_END:
        sys.exit(f"cave overflow: {len(cave)} bytes")
    img = bytearray(stock)
    img[o:o + 16] = hook_bytes(mode)
    img += b"\xff" * (CAVE - IMAGE_BASE - len(img))
    img += cave
    return bytes(img)


def spec_for(stock, mode):
    cave = asm(cave_lines(mode), CAVE)
    return {"profile": PROFILE[mode] + "_RAD", "image_base": f"0x{IMAGE_BASE:08X}", "stock_sha256": STOCK_SHA, "mode": mode,
            "edits": [{"address": f"0x{HOOK:08X}", "expected_old_bytes": HOOK_OLD.hex(), "new_bytes": hook_bytes_asm().hex(),
                       "reason": "call the delta function instead of copying dx and dy"}],
            "appended": [{"address": f"0x{CAVE:08X}", "bytes": cave.hex(), "length": len(cave)}],
            "baseline": f"0x{BASELINE:08X}", "image_length": CAVE - IMAGE_BASE + len(cave)}


def load(path):
    import ko1_flash
    base, img = ko1_flash.load_hex(path)
    return base, img


# ------------------------------------------------------------------------------------------------ check
def frames(rng, n):
    """Random dispatcher inputs: [len, hdr, flags, dx(2), dy(2)] as the radio ISR queues them."""
    out = []
    for _ in range(n):
        hdr = rng.choice((0x02, 0x0A, 0x0A, 0x0A, 0x12, 0x1A))
        out.append(bytes([7, hdr, rng.getrandbits(8), *struct.pack("<HH", rng.getrandbits(16), rng.getrandbits(16))]))
    return out


def model_run(frames_in):
    """Reference: what the dispatcher must hand on for each frame, given the stock entry (flags and mode bytes unchanged)."""
    valid, bx, by = False, 0, 0
    out = []
    for f in frames_in:
        hdr, dx, dy = f[1], struct.unpack_from("<H", f, 3)[0], struct.unpack_from("<H", f, 5)[0]
        if not hdr & 8:
            valid = False
            out.append((dx, dy))
            continue
        if not valid:
            valid, bx, by = True, dx, dy
            out.append((0, 0))
            continue
        ddx, ddy = (dx - bx) & 0xFFFF, (dy - by) & 0xFFFF
        bx, by = dx, dy
        sx, sy = ddx - 0x10000 if ddx & 0x8000 else ddx, ddy - 0x10000 if ddy & 0x8000 else ddy
        out.append((0, 0) if abs(sx) >= JUMP_LIMIT or abs(sy) >= JUMP_LIMIT else (ddx, ddy))
    return out


def run_frames(d, frames_in):
    res = []
    for f in frames_in:
        d.reset_queue() if False else None
        assert d.put_frame(f)
        r, pushed = d.dispatch()
        res.append((r, pushed))
    return res


def cmd_check(args):
    import random
    from unicorn import UC_HOOK_MEM_WRITE
    from unicorn.arm_const import UC_ARM_REG_PC
    from dongle_emu import Dongle, STACK_TOP
    fails = []
    F = fails.append
    base, stock = load(args.stock)
    pbase, patched = load(args.patched)
    spec = json.load(open(args.spec)) if args.spec else None
    mode = spec["mode"] if spec else ("abs" if len(patched) > len(stock) + 40 else "pass")
    # 1. bytes: stock up to the hook, the 16 hook bytes, stock after, then padding and the function
    if pbase != base:
        F(f"image base {pbase:#x}, stock {base:#x}")
    if patched[:HOOK - base] != stock[:HOOK - base] or patched[HOOK - base + 16:len(stock)] != stock[HOOK - base + 16:]:
        F("the image differs from stock outside the 16 hook bytes")
    if patched[HOOK - base:HOOK - base + 16] != hook_bytes(mode):
        F("hook bytes differ from the generator's")
    cave = patched[CAVE - base:]
    if patched[len(stock):CAVE - base] != b"\xff" * (CAVE - base - len(stock)):
        F("the gap between the stock end and the function is not 0xFF")
    if cave != cave_bytes(mode):
        F("the appended function differs from the generator's")
    if CAVE + len(cave) > CAVE_END:
        F("the function leaves the 4 KiB page")
    # 2. the function's calls and branches stay inside it (no stray absolute target), literal-free
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
    cs = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
    for i in cs.disasm(cave, CAVE):
        if i.mnemonic in ("bl", "blx", "bx") and i.op_str not in ("lr",) or i.mnemonic in ("ldr", "adr") and "pc" in i.op_str:
            F(f"unexpected {i.mnemonic} {i.op_str} in the function")
        if i.mnemonic in ("b", "b.w", "beq", "bne", "bge", "blt", "ble", "beq.w", "bne.w", "bge.w", "blt.w", "ble.w") and i.op_str.startswith("#"):
            t = int(i.op_str[1:], 16)
            if not CAVE <= t < CAVE + len(cave):
                F(f"branch at {i.address:#x} leaves the function: {t:#x}")
    # 3. emulation
    patched_map = {HOOK: patched[HOOK - base:HOOK - base + 16], CAVE: cave}
    ref = Dongle(args.stock_hex)
    dut = Dongle(args.stock_hex, patched=patched_map)
    writes = []

    def guard(uc, access, addr, size, value, _):
        pc = uc.reg_read(UC_ARM_REG_PC)
        if not (CAVE <= pc < CAVE + len(cave)):
            return
        sp0 = STACK_TOP - 0x14 - 0x2C                    # the dispatcher's frame
        ok = sp0 <= addr < STACK_TOP or sp0 - 0x40 <= addr < sp0 or BASELINE <= addr and addr + size <= BASELINE + 6
        if not ok:
            writes.append((pc, addr, size))
    dut.uc.hook_add(UC_HOOK_MEM_WRITE, guard)
    rng = random.Random(11)
    n = 0
    # 3a. stock-format frames (and pass mode for every frame): the entry equals stock's, RAM equal outside the stack
    seqs = []
    for k in range(60):
        seq = frames(rng, rng.randrange(1, 12))
        if mode == "abs":
            seq = [bytes([f[0], 0x02, *f[2:]]) for f in seq]            # stock header: deltas
        seqs.append(seq)
    for seq in seqs:
        a, b = run_frames(ref, seq), run_frames(dut, seq)
        n += len(seq)
        if a != b:
            F(f"entries differ from stock for stock-format frames: {[(x, y) for x, y in zip(a, b) if x != y][:2]}")
        if ref.uc.mem_read(0x23000000, 0x3D000) != dut.uc.mem_read(0x23000000, 0x3D000) and mode == "pass":
            F("pass mode changed RAM")
    # 3b. totals frames against the model; the flags and mode bytes of the entry stay the stock ones
    if mode == "abs":
        for trial in range(120):
            seq = []
            x, y = rng.getrandbits(16), rng.getrandbits(16)
            for _ in range(rng.randrange(2, 40)):
                kind = rng.random()
                if kind < 0.55:
                    x, y = (x + rng.randrange(-60, 61)) & 0xFFFF, (y + rng.randrange(-60, 61)) & 0xFFFF
                elif kind < 0.7:
                    x, y = (x + rng.randrange(-3000, 3000)) & 0xFFFF, (y + rng.randrange(-3000, 3000)) & 0xFFFF   # lost frames
                elif kind < 0.78:
                    x = (x + rng.choice((JUMP_LIMIT, JUMP_LIMIT - 1, -JUMP_LIMIT, -JUMP_LIMIT - 1, 32768))) & 0xFFFF   # edge of the resync
                hdr = rng.choice((0x0A, 0x0A, 0x0A, 0x0A, 0x1A)) if rng.random() < 0.9 else 0x02
                seq.append(bytes([7, hdr, rng.getrandbits(8), *struct.pack("<HH", x, y)]))
            dut2 = Dongle(args.stock_hex, patched=patched_map)
            ref2 = Dongle(args.stock_hex)
            dut2.uc.hook_add(UC_HOOK_MEM_WRITE, guard)
            got, stk = run_frames(dut2, seq), run_frames(ref2, seq)
            want = model_run(seq)
            n += len(seq)
            for f, (r1, p1), (r2, p2), (wx, wy) in zip(seq, got, stk, want):
                if r1 != r2 or len(p1) != 1 or len(p2) != 1:
                    F(f"dispatch result {r1} vs stock {r2}, messages {len(p1)}")
                    continue
                t1, e1 = p1[0]
                t2, e2 = p2[0]
                if e1[:2] != e2[:2] or e1[6:] != e2[6:] or struct.unpack_from("<HH", e1, 2) != (wx, wy):
                    F(f"frame {f.hex()}: entry {e1.hex()} want dx {wx:04x} dy {wy:04x} (flags/mode {e2[:2].hex()})")
                    break
    if writes:
        F(f"stray writes by the function: {[(hex(p), hex(a), s) for p, a, s in writes[:4]]}")
    # 4. the baseline stays inside the unused area of queue 6, away from the queue header
    if not (QUEUE6[0] + 0x0C <= BASELINE and BASELINE + 6 <= QUEUE6[0] + 0x0C + 25 * 25):
        F("the baseline is not in the entry area of queue 6")
    print(f"receiver Cpurad hook ({mode}): {n} frames through the real dispatcher and ring queue; function {len(cave)} bytes at {CAVE:#x}")
    print("stray-write guard: every write of the function checked against the dispatcher's frame, the stack and the 6 baseline bytes")
    for f in fails[:20]:
        print("FAIL:", f)
    print("RESULT:", "PASS" if not fails else f"FAIL ({len(fails)})")
    return 0 if not fails else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("spec", "build"):
        p = sub.add_parser(name)
        p.add_argument("stock")
        p.add_argument("--mode", choices=MODES, required=True)
        p.add_argument("-o", "--output")
        p.add_argument("--broken", action="store_true", help=argparse.SUPPRESS)       # (the mutation the checker must catch)
    c = sub.add_parser("check")
    c.add_argument("stock")
    c.add_argument("patched")
    c.add_argument("--spec")
    a = ap.parse_args(argv)
    base, stock = load(a.stock)
    if a.cmd == "spec":
        s = spec_for(stock, a.mode)
        out = a.output or os.path.join(HERE, f"patch_spec_{PROFILE[a.mode]}_RAD.json")
        open(out, "w").write(json.dumps(s, indent=1) + "\n")
        print(f"wrote {out}: hook {HOOK:#x}, function {s['appended'][0]['length']} bytes at {CAVE:#x}")
        return 0
    if a.cmd == "build":
        import ko1_flash
        img = build_image(stock, a.mode, broken=a.broken)
        ko1_flash.write_hex(a.output or f"patched_{PROFILE[a.mode]}_RAD.hex", base, img)
        print(f"wrote {a.output or 'patched_' + PROFILE[a.mode] + '_RAD.hex'}  sha256 {hashlib.sha256(img).hexdigest()}  ({len(img)} bytes, stock {len(stock)})")
        return 0
    a.stock_hex = a.stock
    return cmd_check(a)


if __name__ == "__main__":
    sys.exit(main())
