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
  The baseline (valid byte, x, y: 6 bytes) lives at 0x23007EE4 (BASELINE below): entry 18 of the 32-entry link table at 0x23007E04, not proven free
  (out/analysis/dongle_ram.md). A move to entry 31 (0x23007F78) on 2026-10-28 felt worse and was rolled back. (Old text: queues 2..6 are initialised and
  never used by the Cpurad: analysis/abs_position.md; that claim is in doubt, analysis/dongle_ram.md).
  The baseline is never invalidated by a link loss: after a mouse reset (its totals restart at 0) the first totals frame hands on new - old baseline unless a
  step of 16384 or more resyncs (out/abs_patch.py dongle shows it on this code). Open; the fix would invalidate the baseline where the link drops.
    mode sof : everything of mode abs, plus the SOF phase fix (analysis/dongle_flow.md, "Candidate fix"; diagnostic profile RXABSSOF):
               the stock host-clock servo takes its SOF phase in the `usbd` thread (HID `sof` callback 0x0E0C5624: a software capture of the SOF-sync timer
               0x5F9A3000 and a read of CC0), after the USB interrupt -> message queue -> cooperative thread hop, and with a capture/read pair the slot interrupt can
               split (it uses CC0 of the same timer). Here the USB interrupt itself captures the timer at each SOF (a `bl` replaces `movs r3, #5; ldr r2, [r4, #0x10]`
               at 0x0E0B80CE in the dwc2 SOF branch): CC2 = the previous capture, then TASKS_CAPTURE[1] makes CC1 = now. The callback's state-3 block (18 bytes at
               0x0E0C563C) then stores prev = CC2 and cur = CC1 (low bytes) instead of capturing CC0 itself. No RAM is used (the state is in timer registers).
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
BASELINE = 0x23007EE4                       # +0 valid, +2 x total, +4 y total. TEMPORARY ROLLBACK (user, 2026-10-28): the build with the baseline at 0x23007F78 (entry 31 of the
                                            # 32-entry link table at 0x23007E04, see out/analysis/dongle_ram.md) felt like more latency, so the original location is back; 0x23007EE4 is entry 18 of that table
QUEUE6 = (0x23006FC4 + 6 * 0x280, 0x23006FC4 + 7 * 0x280)
JUMP_LIMIT = 0x4000                         # |step| >= this on either axis: resync
MODES = ("pass", "abs", "sof", "sofonly")
PROFILE = {"pass": "RXHOOK0", "abs": "RXABS", "sof": "RXABSSOF", "sofonly": "RXSOF"}
# sofonly (2026-11-02): the SOF phase fix without abs. The dispatcher is not hooked at all (a mouse that sends deltas costs nothing there); the SOF function
# sits at the start of the tail instead of behind the abs function. RXSOF, and RXSOFSERVO on top of it (out/rx_servo_patch.py --base sofonly).
SOF_TIMER = 0x5F9A3000                      # the SOF-sync timer (32 bit, 1 MHz, period 250 us in steady state)
SOF_ISR_SITE = 0x0E0B80CE                   # dwc2 SOF branch of the USB interrupt 0x0E0B8034: movs r3, #5; ldr r2, [r4, #0x10]
SOF_ISR_OLD = bytes.fromhex("0523" "2269")
SOF_CB_SITE = 0x0E0C563C                    # HID sof callback 0x0E0C5624, state-3 block: capture CC0, prev = old cur, cur = CC0
SOF_CB_OLD = bytes.fromhex("0364" "0b78" "284c" "dbb2" "2370" "d0f84035" "dbb2" "0b70")
# new block (same 18 bytes): r3 = CC2 (previous SOF capture); r4 = &prev (the unchanged `ldr r4, [pc, #0xa0]`); prev = r3; r3 = CC1 (this SOF); cur = r3; two nops
SOF_CB_NEW = bytes.fromhex("d0f84835" "284c" "2370" "d0f84435" "0b70" "00bf" "00bf")
SOF_CC1, SOF_CC2, SOF_CAPTURE1 = 0x544, 0x548, 0x44


def _ks():
    from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB
    return Ks(KS_ARCH_ARM, KS_MODE_THUMB)


def asm(lines, addr):
    enc, _ = _ks().asm("\n".join(lines), addr)
    return bytes(enc)


def bl_bytes(src, dst):
    """Thumb-2 BL (T1) from the instruction at src to dst, as bytes (no assembler needed)."""
    off = dst - (src + 4)
    assert -(1 << 24) <= off < (1 << 24) and off % 2 == 0
    s, i1, i2 = (off >> 24) & 1, (off >> 23) & 1, (off >> 22) & 1
    j1, j2 = (~(i1 ^ s)) & 1, (~(i2 ^ s)) & 1
    return struct.pack("<HH", 0xF000 | (s << 10) | ((off >> 12) & 0x3FF), 0xD000 | (j1 << 13) | (j2 << 11) | ((off >> 1) & 0x7FF))


def sof_lines(broken=False):
    """The function behind the bl at SOF_ISR_SITE (priority-1 USB interrupt context): CC2 = previous capture, capture the SOF timer into CC1 now, then the two
    displaced instructions. Literal-free; clobbers ip only (r3 and r2 end as the stock instructions leave them)."""
    cap = 0x40 if broken else SOF_CAPTURE1             # (broken: captures into CC0, the register the callback no longer reads: the mutation the checker must catch)
    return [f"movw ip, #{SOF_TIMER & 0xFFFF:#x}", f"movt ip, #{SOF_TIMER >> 16:#x}", f"ldr r3, [ip, #{SOF_CC1:#x}]", f"str r3, [ip, #{SOF_CC2:#x}]",
            "movs r3, #1", f"str r3, [ip, #{cap:#x}]", "movs r3, #5", "ldr r2, [r4, #0x10]", "bx lr"]


def abs_len():
    """Length of the abs function (the sof function follows it, 4-byte aligned)."""
    return len(cave_bytes("abs"))


def sof_addr(mode="sof"):
    return CAVE if mode == "sofonly" else CAVE + ((abs_len() + 3) & ~3)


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


def sof_edit_bytes(broken=False, mode="sof"):
    """(ISR site bytes, callback block bytes) for mode sof / sofonly; no assembler needed."""
    return bl_bytes(SOF_ISR_SITE, sof_addr(mode)), SOF_CB_NEW


def hook_bytes(mode="abs"):
    pre = _prebuilt(mode)
    return pre[0] if pre is not None else hook_bytes_asm()


def cave_lines(mode, broken=False):
    """Assembly of the function behind the hook. Entered with the dispatcher's sp (no frame of its own before the push):
    sp+0x11 = header byte of the frame, +0x13 = dx, +0x15 = dy; the 8-byte entry is at sp+8 (dx at +0xA, dy at +0xC)."""
    if mode == "sof":
        return cave_lines("abs", False)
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
    if mode == "sofonly":
        pre = None if broken else _prebuilt("sofonly")
        return pre[1] if pre is not None else asm(sof_lines(broken), CAVE)
    if mode == "sof":
        a = cave_bytes("abs")
        pad = b"\xff" * (((len(a) + 3) & ~3) - len(a))
        pre = None if broken else _prebuilt("sof")
        if pre is not None:
            return pre[1]
        return a + pad + asm(sof_lines(broken), CAVE + len(a) + len(pad))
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
    if mode != "sofonly":
        img[o:o + 16] = hook_bytes(mode)
    if mode in ("sof", "sofonly"):
        for site, old in ((SOF_ISR_SITE, SOF_ISR_OLD), (SOF_CB_SITE, SOF_CB_OLD)):
            if stock[site - IMAGE_BASE:site - IMAGE_BASE + len(old)] != old:
                sys.exit(f"the edit site {site:#x} does not hold the expected instructions")
        isr, cb = sof_edit_bytes(mode=mode)
        img[SOF_ISR_SITE - IMAGE_BASE:SOF_ISR_SITE - IMAGE_BASE + 4] = isr
        img[SOF_CB_SITE - IMAGE_BASE:SOF_CB_SITE - IMAGE_BASE + len(cb)] = cb
    img += b"\xff" * (CAVE - IMAGE_BASE - len(img))
    img += cave
    return bytes(img)


def spec_for(stock, mode):
    if mode == "sofonly":
        cave = asm(sof_lines(), CAVE)
        edits = []
    else:
        if mode == "sof":
            a = asm(cave_lines("abs"), CAVE)
            pad = b"\xff" * (((len(a) + 3) & ~3) - len(a))
            cave = a + pad + asm(sof_lines(), CAVE + len(a) + len(pad))
        else:
            cave = asm(cave_lines(mode), CAVE)
        edits = [{"address": f"0x{HOOK:08X}", "expected_old_bytes": HOOK_OLD.hex(), "new_bytes": hook_bytes_asm().hex(),
                  "reason": "call the delta function instead of copying dx and dy"}]
    if mode in ("sof", "sofonly"):
        isr, cb = bl_bytes(SOF_ISR_SITE, CAVE if mode == "sofonly" else CAVE + len(a) + len(pad)), SOF_CB_NEW
        edits += [{"address": f"0x{SOF_ISR_SITE:08X}", "expected_old_bytes": SOF_ISR_OLD.hex(), "new_bytes": isr.hex(),
                   "reason": "USB SOF interrupt: capture the SOF-sync timer into CC1 (CC2 = previous), then the displaced movs r3, #5; ldr r2, [r4, #0x10]"},
                  {"address": f"0x{SOF_CB_SITE:08X}", "expected_old_bytes": SOF_CB_OLD.hex(), "new_bytes": cb.hex(),
                   "reason": "HID sof callback, state 3: prev = CC2 low byte, cur = CC1 low byte (the interrupt's captures) instead of a software capture of CC0"}]
    return {"profile": PROFILE[mode] + "_RAD", "image_base": f"0x{IMAGE_BASE:08X}", "stock_sha256": STOCK_SHA, "mode": mode,
            "edits": edits,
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


def sof_checks(args, patched, stock, base, F, mode="sof", sofa=None, site_target=None):
    """Emulation of the two SOF changes on the real image (Unicorn); returns the number of cases.
    (a) the interrupt function: the displaced instructions leave r2, r3, r4 as stock does, nothing else changes except ip, CC2 = the old CC1 and TASKS_CAPTURE[1] = 1,
        and no other write happens;
    (b) the bl at SOF_ISR_SITE reaches that function;
    (c) the HID sof callback: for every state but 3 the whole RAM and timer window equal stock's; in state 3 prev = CC2 and cur = CC1 (low bytes), no software capture of
        CC0 any more, and everything else equals stock's."""
    import random
    from unicorn import UC_HOOK_MEM_WRITE
    import unicorn.arm_const as C
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
    from dongle_emu import Dongle
    rng = random.Random(23)
    n = 0
    cave = patched[CAVE - base:]
    pmap = {HOOK: patched[HOOK - base:HOOK - base + 16], CAVE: cave,
            SOF_ISR_SITE: patched[SOF_ISR_SITE - base:SOF_ISR_SITE - base + 4], SOF_CB_SITE: patched[SOF_CB_SITE - base:SOF_CB_SITE - base + len(SOF_CB_OLD)]}
    sofa = sof_addr(mode) if sofa is None else sofa                 # (out/rxmodbuild.py passes the composed addresses)
    site_target = sofa if site_target is None else site_target       # (with servo the site calls its wrapper, which calls the SOF function)
    stop = 0x23038000
    rd = lambda uc, a: struct.unpack("<I", bytes(uc.mem_read(a, 4)))[0]
    # (b) the site
    cs = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
    sd = list(cs.disasm(patched[SOF_ISR_SITE - base:SOF_ISR_SITE - base + 4], SOF_ISR_SITE))
    if len(sd) != 1 or sd[0].mnemonic != "bl" or int(sd[0].op_str[1:], 16) != site_target:
        F(f"the SOF interrupt site does not hold a bl to {site_target:#x}: {[(i.mnemonic, i.op_str) for i in sd]}")
    # (a) the function
    regnames = ["r0", "r1", "r5", "r6", "r7", "r8", "sb", "sl", "fp"]
    for case in range(40):
        d = Dongle(args.stock_hex, patched=pmap)
        uc = d.uc
        old_cc1, old_cc2 = rng.getrandbits(32), rng.getrandbits(32)
        uc.mem_write(SOF_TIMER + SOF_CC1, struct.pack("<I", old_cc1))
        uc.mem_write(SOF_TIMER + SOF_CC2, struct.pack("<I", old_cc2))
        dev, ptr = 0x23020000, rng.getrandbits(32)
        uc.mem_write(dev + 0x10, struct.pack("<I", ptr))
        regs = {r: rng.getrandbits(32) for r in regnames}
        for r, v in regs.items():
            uc.reg_write(getattr(C, "UC_ARM_REG_" + r.upper()), v)
        uc.reg_write(C.UC_ARM_REG_R4, dev)
        uc.reg_write(C.UC_ARM_REG_R2, rng.getrandbits(32)); uc.reg_write(C.UC_ARM_REG_R3, rng.getrandbits(32))
        uc.reg_write(C.UC_ARM_REG_SP, 0x23030000); uc.reg_write(C.UC_ARM_REG_LR, stop | 1)
        wr = []
        h = uc.hook_add(UC_HOOK_MEM_WRITE, lambda u, a, ad, sz, v, _: wr.append((ad, sz, v & 0xFFFFFFFF)))
        uc.emu_start(sofa | 1, stop, count=60)
        uc.hook_del(h)
        got = {r: uc.reg_read(getattr(C, "UC_ARM_REG_" + r.upper())) for r in regnames}
        n += 1
        if uc.reg_read(C.UC_ARM_REG_R3) != 5 or uc.reg_read(C.UC_ARM_REG_R2) != ptr or uc.reg_read(C.UC_ARM_REG_R4) != dev or got != regs:
            F(f"SOF function: registers r2={uc.reg_read(C.UC_ARM_REG_R2):#x} (want {ptr:#x}) r3={uc.reg_read(C.UC_ARM_REG_R3):#x} (want 5), others changed: {got != regs}")
        if rd(uc, SOF_TIMER + SOF_CC2) != old_cc1:
            F(f"SOF function: CC2 {rd(uc, SOF_TIMER + SOF_CC2):#x}, want the old CC1 {old_cc1:#x}")
        if rd(uc, SOF_TIMER + SOF_CAPTURE1) != 1 or rd(uc, SOF_TIMER + 0x40) != 0:
            F(f"SOF function: TASKS_CAPTURE[1] = {rd(uc, SOF_TIMER + SOF_CAPTURE1):#x} (want 1), TASKS_CAPTURE[0] = {rd(uc, SOF_TIMER + 0x40):#x} (want 0)")
        if sorted(a for a, _, _ in wr) != sorted((SOF_TIMER + SOF_CC2, SOF_TIMER + SOF_CAPTURE1)):
            F(f"SOF function: writes {[(hex(a), z) for a, z, _ in wr]}")
    # (c) the callback
    CB, FLAG, STATE, CUR, PREV, VAR, CNT = 0x0E0C5624, 0x230083C5, 0x230083C2, 0x230083C1, 0x230083C0, 0x230083C4, 0x23008004
    TW = (SOF_TIMER, 0x1000)
    for case in range(120):
        state = rng.choice((0, 1, 2, 3, 3, 3, 4, 5))
        v0, v1, v2 = (rng.getrandbits(32) for _ in range(3))
        runs = []
        for tag, hexmap in (("stock", None), ("patched", pmap)):
            d = Dongle(args.stock_hex, patched=hexmap) if hexmap else Dongle(args.stock_hex)
            uc = d.uc
            ram = {FLAG: bytes([rng.getrandbits(1) | 1 if case % 7 else 0]), STATE: bytes([state]), VAR: bytes([1]), CUR: bytes([0x55]), PREV: bytes([0xAA])}
            rng2 = random.Random(1000 + case)
            ram[CNT] = struct.pack("<H", rng2.choice((0, 5, 0x3F, 0x40, 0x41)))
            ram[0x230083C5] = bytes([1 if case % 7 else 0])
            for a, b in ram.items():
                uc.mem_write(a, b)
            for off, v in ((0x540, v0), (SOF_CC1, v1), (SOF_CC2, v2)):
                uc.mem_write(SOF_TIMER + off, struct.pack("<I", v))
            uc.reg_write(C.UC_ARM_REG_SP, 0x23030000); uc.reg_write(C.UC_ARM_REG_LR, stop | 1)
            try:
                uc.emu_start(CB | 1, stop, count=400)
            except Exception as e:
                F(f"HID sof callback ({tag}, state {state}): emulation stopped: {e}")
                break
            runs.append((bytes(uc.mem_read(0x23000000, 0x3D000)), bytes(uc.mem_read(TW[0], TW[1]))))
        if len(runs) != 2:
            continue
        n += 1
        (ram_s, tim_s), (ram_p, tim_p) = runs
        if state != 3 or not ram_s[FLAG - 0x23000000]:
            if ram_s != ram_p or tim_s != tim_p:
                F(f"HID sof callback state {state}: differs from stock (RAM {ram_s != ram_p}, timer {tim_s != tim_p})")
            continue
        # state 3 with the callback enabled: only prev, cur and the software capture of CC0 differ from stock
        cur_p, prev_p = ram_p[CUR - 0x23000000], ram_p[PREV - 0x23000000]
        cur_s, prev_s = ram_s[CUR - 0x23000000], ram_s[PREV - 0x23000000]
        if (cur_p, prev_p) != (v1 & 0xFF, v2 & 0xFF):
            F(f"HID sof callback state 3: cur {cur_p:#x} prev {prev_p:#x}, want CC1 {v1 & 0xFF:#x} and CC2 {v2 & 0xFF:#x}")
        if (cur_s, prev_s) != (v0 & 0xFF, 0x55):
            F(f"HID sof callback state 3 (stock): cur {cur_s:#x} prev {prev_s:#x} (the reference run is not what the model expects)")
        mask = lambda r: r[:PREV - 0x23000000] + b"\0\0" + r[CUR - 0x23000000 + 1:]
        if mask(ram_s) != mask(ram_p):
            F("HID sof callback state 3: RAM differs from stock outside prev and cur")
        if tim_p[0x40:0x44] != b"\0\0\0\0" or tim_s[0x40:0x44] != b"\1\0\0\0":
            F(f"HID sof callback state 3: TASKS_CAPTURE[0] patched {tim_p[0x40:0x44].hex()} stock {tim_s[0x40:0x44].hex()} (want 0 and 1)")
        if tim_p[:0x40] != tim_s[:0x40] or tim_p[0x44:] != tim_s[0x44:]:
            F("HID sof callback state 3: timer registers differ from stock beyond TASKS_CAPTURE[0]")
    return n


def frame_checks(stock_hex, patched_map, abs_range, sof_range, mode, F):
    """The dispatcher on the real code (3a stock-format frames, 3b totals frames against the model, sofonly: every header as stock) with the patched bytes
    of `patched_map` ({address: bytes}); writes made by code in abs_range must stay in the dispatcher's frame, the stack and the baseline, writes by code in
    sof_range only CC2 / TASKS_CAPTURE[1] of the SOF timer. Returns (cases, stray writes). Used by cmd_check and by out/rxmodbuild.py."""
    import random
    from unicorn import UC_HOOK_MEM_WRITE
    from unicorn.arm_const import UC_ARM_REG_PC
    from dongle_emu import Dongle, STACK_TOP
    absish = mode in ("abs", "sof")
    ref = Dongle(stock_hex)
    dut = Dongle(stock_hex, patched=patched_map)
    writes = []

    def guard(uc, access, addr, size, value, _):
        pc = uc.reg_read(UC_ARM_REG_PC)
        in_abs, in_sof = abs_range[0] <= pc < abs_range[1], sof_range[0] <= pc < sof_range[1]
        if not (in_abs or in_sof):
            return
        sp0 = STACK_TOP - 0x14 - 0x2C                    # the dispatcher's frame
        if in_sof:                                       # the SOF function: only CC2 and TASKS_CAPTURE[1] of the SOF-sync timer
            ok = size == 4 and addr in (SOF_TIMER + SOF_CAPTURE1, SOF_TIMER + SOF_CC2)
        else:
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
        if absish:
            seq = [bytes([f[0], 0x02, *f[2:]]) for f in seq]            # stock header: deltas
        seqs.append(seq)
    for seq in seqs:
        a, b = run_frames(ref, seq), run_frames(dut, seq)
        n += len(seq)
        if a != b:
            F(f"entries differ from stock for stock-format frames: {[(x, y) for x, y in zip(a, b) if x != y][:2]}")
        if ref.uc.mem_read(0x23000000, 0x3D000) != dut.uc.mem_read(0x23000000, 0x3D000) and mode in ("pass", "sofonly"):
            F(f"{mode} mode changed RAM on the dispatcher path")
    if mode == "sofonly":                              # every header, totals included: the dispatcher is stock, entries and RAM equal stock's
        for k in range(60):
            seq = frames(rng, rng.randrange(1, 12))
            a, b = run_frames(ref, seq), run_frames(dut, seq)
            n += len(seq)
            if a != b or ref.uc.mem_read(0x23000000, 0x3D000) != dut.uc.mem_read(0x23000000, 0x3D000):
                F("sofonly: the dispatcher does not behave as stock")
                break
    # 3b. totals frames against the model; the flags and mode bytes of the entry stay the stock ones
    if absish:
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
            dut2 = Dongle(stock_hex, patched=patched_map)
            ref2 = Dongle(stock_hex)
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
    return n, writes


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
    sof_edited = patched[SOF_ISR_SITE - base:SOF_ISR_SITE - base + 4] != stock[SOF_ISR_SITE - base:SOF_ISR_SITE - base + 4]
    hook_edited = patched[HOOK - base:HOOK - base + 16] != stock[HOOK - base:HOOK - base + 16]
    mode = spec["mode"] if spec else (("sof" if hook_edited else "sofonly") if sof_edited else "abs" if len(patched) > len(stock) + 40 else "pass")
    absish = mode in ("abs", "sof")
    # 1. bytes: stock up to the hook, the 16 hook bytes, stock after, then padding and the function (mode sof: also the two SOF edits, compared as a whole)
    if pbase != base:
        F(f"image base {pbase:#x}, stock {base:#x}")
    if mode in ("sof", "sofonly"):
        want_img = build_image(stock, mode)
        if patched != want_img:
            at = next((i for i in range(min(len(patched), len(want_img))) if patched[i] != want_img[i]), None)
            F(f"the image differs from the generator's (first difference at {base + at:#x})" if at is not None else "the image length differs from the generator's")
        keep = ([] if mode == "sofonly" else [(HOOK, 16)]) + [(SOF_ISR_SITE, 4), (SOF_CB_SITE, len(SOF_CB_OLD))]
        diff = [i for i in range(len(stock)) if patched[i] != stock[i]]
        if any(not any(a - base <= i < a - base + n for a, n in keep) for i in diff):
            F(f"the image differs from stock outside the {len(keep)} edit sites")
    elif patched[:HOOK - base] != stock[:HOOK - base] or patched[HOOK - base + 16:len(stock)] != stock[HOOK - base + 16:]:
        F("the image differs from stock outside the 16 hook bytes")
    if patched[HOOK - base:HOOK - base + 16] != (HOOK_OLD if mode == "sofonly" else hook_bytes(mode)):
        F("hook bytes differ from the generator's" + (" (sofonly: the dispatcher must stay stock)" if mode == "sofonly" else ""))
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
    parts = [(CAVE, cave)] if mode != "sof" else [(CAVE, cave[:abs_len()]), (sof_addr(), cave[sof_addr() - CAVE:])]
    # (sofonly: the whole tail is the SOF function)
    for fa, fb in parts:
        for i in cs.disasm(fb, fa):
            if i.mnemonic in ("bl", "blx", "bx") and i.op_str not in ("lr",) or i.mnemonic in ("ldr", "adr") and "pc" in i.op_str:
                F(f"unexpected {i.mnemonic} {i.op_str} in the function")
            if i.mnemonic in ("b", "b.w", "beq", "bne", "bge", "blt", "ble", "beq.w", "bne.w", "bge.w", "blt.w", "ble.w") and i.op_str.startswith("#"):
                t = int(i.op_str[1:], 16)
                if not fa <= t < fa + len(fb):
                    F(f"branch at {i.address:#x} leaves the function: {t:#x}")
    # 3. emulation
    patched_map = {HOOK: patched[HOOK - base:HOOK - base + 16], CAVE: cave}
    if mode in ("sof", "sofonly"):
        patched_map[SOF_ISR_SITE] = patched[SOF_ISR_SITE - base:SOF_ISR_SITE - base + 4]
        patched_map[SOF_CB_SITE] = patched[SOF_CB_SITE - base:SOF_CB_SITE - base + len(SOF_CB_OLD)]
    abs_range = (CAVE, CAVE + (abs_len() if mode == "sof" else 0 if mode == "sofonly" else len(cave)))
    sof_range = (sof_addr(mode), CAVE + len(cave)) if mode in ("sof", "sofonly") else (0, 0)
    n, writes = frame_checks(args.stock_hex, patched_map, abs_range, sof_range, mode, F)
    if mode in ("sof", "sofonly"):
        n += sof_checks(args, patched, stock, base, F, mode)
    if writes:
        F(f"stray writes by the function: {[(hex(p), hex(a), s) for p, a, s in writes[:4]]}")
    # 4. the baseline stays inside the (assumed unused, see dongle_ram.md) entry area of queue 6, away from the queue header
    if not (QUEUE6[0] + 0x0C <= BASELINE and BASELINE + 6 <= QUEUE6[0] + 0x0C + 25 * 25):
        F("the baseline is not in the entry area of queue 6")
    print(f"receiver Cpurad hook ({mode}): {n} cases through the real dispatcher and ring queue" + (", the SOF interrupt function and the HID sof callback" if mode in ("sof", "sofonly") else "")
          + f"; code {len(cave)} bytes at {CAVE:#x}")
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
