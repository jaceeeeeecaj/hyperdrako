#!/usr/bin/env python3
"""rx_fine_patch.py -- the fine servo: hold the frame arrival at a set point with 1 us corrections (profiles RXFINE, RXFINEOFF). AGENT_TASK_phase_alignment.md 1B, README_rxfine.md.

    rx_fine_patch.py spec  STOCK_CPURAD.hex [--off] [-o out/patch_spec_RXFINE_RAD.json]
    rx_fine_patch.py build STOCK_CPURAD.hex [--off] -o patched_RXFINE_RAD.hex [--broken NAME]
    rx_fine_patch.py check STOCK_CPURAD.hex PATCHED_CPURAD.hex [--off] [--mutations]

RXSERVO (--off: RXSERVOOFF) plus four edits, and the fine servo is off until `ko1 cfg rxservo fine on`; no RAM, a power cycle turns it off:
  * band exit: the 8 bytes at 0x230021D8, reached with d <= 74, become `bl <veneer>; b 0x230021B2`. rf_band returns in r3 what goes into the pending flag: 0 is exactly stock (the flag cleared, hits cleared,
    cur = 0xFF), 1 is a correction, byte 1, in this frame's ACK.
  * evaluation entry: the 4 bytes at 0x2300215A become `bl <veneer>`. rf_eval does what they did and, with the fine servo active, first replaces arrival by a capture taken now. Stock refreshes arrival only for frames with
    t <= 51; on the first hardware run most evaluations saw an old one (age median 212), so d wandered. Bonus: this capture is in the same interrupt as the RX log point, so d is close to RX phase. Stock's branches use the fresh d too.
    With no SOF handled since the last evaluation stock sends a blind +50; while the fine servo is active rf_eval skips that and counts it. In the hardware trace jumps came about 9 times a second, 59 % of them fitting one blind +50 plus stock's follow-up.
  * the veneer of sof_sm_start now holds rf_entry, which tells the three callers apart by lr; link-up goes on to rs_gate. With the fine servo set, link-up first clears sof_state, pending, hits and the integrator,
    so a stale state 3 left by an 8 kHz link (sof_timer_stop does not reset it) cannot send blind +50s at a rate that does not restart the servo.
  * group 6: cmd 0x6A set [6]=set point, cmd 0x6B status; anything else goes on to rs_cmd.

The law (sof_servo_model.fine_band is its reference): e = sp - d, clamped to -8..7 and summed; at 64 the sum drops by 64 and one 1 us stretch goes out. So the correction rate follows the error, a sigma-delta on a proportional
law, time constant 64 evaluations. Stock's other branches are untouched: d > sp + 12 clears the sum and leaves the sample to stock, and d >= 75 never gets here. The byte only delays the grid, so a slow mouse rises through
the window and ends in stock's regime; nothing here can act above the set point.

Limits in code: set point 15..50 in d units, checked at the command, and the top again per sample; byte constant 1; 4 kHz only; shift must be 0, since a shift moves d itself.
State (TIMER131, 32 bit, BITMODE 3 at 0x0E0B4B00; CC4 and CC5 are untouched by the image):
    CC5  bit 0 on, 1..7 low bits of the arrival last written, 8..15 shift (rx_servo_patch), 16..23 set point, 24..31 age: ticks from stock's capture to rf_eval, or 0xFF when stock did not refresh arrival for this frame
    CC4  0..7 integrator (signed), 8..15 last d, 16..23 blind +50s skipped, 24..31 correction count; both counts wrap at 256
`rxservo on|off` rewrites CC5 and so turns the fine servo off.
"""
import argparse
import hashlib
import json
import os
import random
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "work"))

import rx_abs_patch as ra  # noqa: E402
import rx_servo_patch as rs  # noqa: E402
import sof_servo_model as sm  # noqa: E402

PROFILE = "RXFINE"
TIMER = rs.TIMER
CC4, CC5 = 0x550, rs.CC5
TASK_CAPTURE0, CC0 = 0x40, 0x540
ARRIVAL, BYTE = sm.V["arrival"], sm.V["byte"]
RAM_DELTA = rs.RAM_DELTA
SITE_BAND = 0x230021D8 - RAM_DELTA
SITE_EVAL = 0x2300215A - RAM_DELTA
EVAL_OLD = bytes.fromhex("2c4a1378")                  # ldr r2, =cur; ldrb r3, [r2]
EVAL_RET = 0x2300215E
CUR = sm.V["cur"]
SKIP_EXIT = 0x230021B8                                # movs r3, #0xff; strb r3, [r2]; b 0x23001E6C: stock's way out of an evaluation that does nothing
BAND_OLD = bytes.fromhex("0028ebd00023e8e7")          # cmp r0, #0; beq 0x230021B4; movs r3, #0; b 0x230021B2
VENEER = 0x23002610                                   # ldr.w pc: the literal is SITE_START
BAND_RET = 0x230021DC
FLAG_STORE = 0x230021B2
CMD_FINE, CMD_FINE_STATUS = 0x6A, 0x6B
BROKEN = ("fresh", "tag", "eval-gate", "blind", "limit", "floor-limit", "sample-limit", "sign", "window", "byte", "threshold", "rate", "shift", "reset", "floor")


def tail_lines(broken=None):
    b = broken
    t = sm.FINE_T + (1 if b == "threshold" else 0)
    win = sm.FINE_WINDOW + 8 if b == "window" else sm.FINE_WINDOW
    i = rs.imm
    return [
        # the veneer's two callers: radio interrupt both. ip is free at both (a veneer may clobber it, and the band path reloads it before use)
        "rf_entry:", *i("ip", BAND_RET | 1), "cmp lr, ip", "beq rf_band", *i("ip", EVAL_RET | 1), "cmp lr, ip", "beq rf_eval",
        *i("r3", TIMER), f"ldr.w r0, [r3, #{CC5:#x}]", "tst r0, #0xff0000", "beq rf_gate",
        f"ldr.w r0, [r3, #{CC4:#x}]", "bfc r0, #0, #8", "nop" if b == "reset" else f"str.w r0, [r3, #{CC4:#x}]", "movs r0, #0", *i("r3", rs.STATE), "nop" if b == "reset" else "strb r0, [r3]",
        *i("r3", rs.PENDING), "strb r0, [r3]", *i("r3", rs.HITS), "strb r0, [r3]", "rf_gate:", "b.w #__RS_GATE__",
        # the evaluation's first instructions, moved here: r2 = &cur, r3 = cur. With the fine servo active, arrival becomes a capture taken now, so a frame stock did not capture is judged on itself.
        "rf_eval:", "push {r4, lr}", *i("r4", TIMER), f"ldr.w r0, [r4, #{CC5:#x}]", "ubfx r3, r0, #16, #8", "cmp r3, #0", "beq rf_ex", f"cmp r3, #{sm.FINE_SP_MAX}", "bhi rf_ex", "tst r0, #0xff00", "bne rf_ex",
        *i("ip", rs.RATE), "ldrb.w ip, [ip]", f"cmp.w ip, #{sm.FINE_RATE:#x}", "nop" if b == "eval-gate" else "bne rf_ex",
        "mov.w ip, #1", f"str.w ip, [r4, #{TASK_CAPTURE0:#x}]", f"ldr.w ip, [r4, #{CC0:#x}]", "uxtb.w ip, ip", *i("r3", ARRIVAL), "ldrb r2, [r3]", "nop" if b == "fresh" else "strb.w ip, [r3]",
        "ubfx lr, r0, #1, #7", "and r3, r2, #0x7f", "cmp r3, lr", "sub.w r3, ip, r2", "nop" if b == "tag" else "bne rf_fr", "nop" if b == "tag" else "movs r3, #0xff", "rf_fr:",
        "bfi r0, r3, #24, #8", "bfi r0, ip, #1, #7", f"str.w r0, [r4, #{CC5:#x}]",
        *i("r2", CUR), "ldrb r3, [r2]", "cmp r3, #0xff", "nop" if b == "blind" else "bne rf_go", *([] if b == "blind" else [f"ldr.w r0, [r4, #{CC4:#x}]", "ubfx r3, r0, #16, #8", "adds r3, #1", "bfi r0, r3, #16, #8", f"str.w r0, [r4, #{CC4:#x}]",
        "pop {r4, lr}", *i("ip", SKIP_EXIT | 1), "bx ip"]), "rf_go:", "pop {r4, pc}",
        "rf_ex:", *i("r2", CUR), "ldrb r3, [r2]", "pop {r4, pc}",
        # one sample in stock's band: r3 = d, r1 = &pending, r2 = &cur, r7 = &hits, all but r3 kept. Returns the pending value in r3.
        "rf_band:", "push {r4, r5, lr}", *i("r4", TIMER), f"ldr.w r5, [r4, #{CC5:#x}]", "ubfx r0, r5, #16, #8", "cmp r0, #0", "beq rf_0", f"cmp r0, #{sm.FINE_SP_MAX}", "nop" if b == "sample-limit" else "bhi rf_0",
        "nop" if b == "shift" else "tst r5, #0xff00", "nop" if b == "shift" else "bne rf_0",
        *i("ip", rs.RATE), "ldrb.w ip, [ip]", f"cmp.w ip, #{sm.FINE_RATE:#x}", "nop" if b == "rate" else "bne rf_0",
        f"ldr.w r5, [r4, #{CC4:#x}]", "bfi r5, r3, #8, #8", "subs r0, r3, r0" if b == "sign" else "subs r0, r0, r3", f"cmn r0, #{win}", "bge rf_in", "bfc r5, #0, #8", "b rf_z",
        "rf_in:", "ssat r0, #4, r0", "sxtb ip, r5", "add ip, r0", *([] if b == "floor" else [f"cmn.w ip, #{sm.FINE_T}", "bge rf_top", f"mvn ip, #{sm.FINE_T - 1}"]),
        "rf_top:", f"cmp.w ip, #{t}", "blt rf_k", f"sub.w ip, ip, #{t}", "add.w r5, r5, #0x1000000", f"movs r0, #{2 if b == 'byte' else sm.FINE_BYTE}", "strb r0, [r1, #-1]", "movs r3, #1", "b rf_w",
        "rf_k:", "movs r3, #0", "rf_w:", "bfi r5, ip, #0, #8", "b rf_s", "rf_z:", "movs r3, #0", "rf_s:", f"str.w r5, [r4, #{CC4:#x}]", "pop {r4, r5, pc}", "rf_0:", "movs r3, #0", "pop {r4, r5, pc}",
        # protocol thread, group 6
        "rf_cmd:", *i("r2", rs.REPLY), "ldrb r3, [r2, #5]", f"cmp r3, #{CMD_FINE:#x}", "beq rf_set", f"cmp r3, #{CMD_FINE_STATUS:#x}", "beq rf_stat", "b.w #__RS_CMD__",
        "rf_set:", "ldrb r0, [r2, #6]", f"cmp r0, #{sm.FINE_SP_MAX}", "nop" if b == "limit" else "bhi rf_bad", *i("r3", TIMER), f"ldr.w r1, [r3, #{CC5:#x}]", "cbz r0, rf_ok", f"cmp r0, #{sm.FINE_SP_MIN}", "nop" if b == "floor-limit" else "blo rf_bad", "tst r1, #0xff00", "bne rf_bad",
        "rf_ok:", "bfi r1, r0, #16, #8", f"str.w r1, [r3, #{CC5:#x}]", "movs r1, #0", f"str.w r1, [r3, #{CC4:#x}]", "bx lr",
        "rf_bad:", "movs r3, #0xa3", "strb r3, [r2]", "bx lr",
        "rf_stat:", *i("r3", TIMER), f"ldr.w r1, [r3, #{CC5:#x}]", "lsrs r0, r1, #16", "strb r0, [r2, #6]", "lsrs r0, r1, #24", "strb r0, [r2, #9]", f"ldr.w r1, [r3, #{CC4:#x}]", "strb r1, [r2, #8]", "lsrs r0, r1, #8", "strb r0, [r2, #7]",
        "lsrs r0, r1, #16", "strb r0, [r2, #10]", "lsrs r0, r1, #24", "strb r0, [r2, #11]", "bx lr",
    ]


def name(default_on):
    return PROFILE if default_on else PROFILE + "OFF"


def stored(default_on=True):
    p = os.path.join(HERE, f"patch_spec_{name(default_on)}_RAD.json")
    return json.load(open(p)) if os.path.exists(p) else None


def rs_parts(default_on):
    code, labels = rs.assemble(default_on=default_on)
    return rs.tail_addr() + len(code), labels


def assemble(default_on=True, broken=None, fresh=False):
    spec = None if broken or fresh else stored(default_on)
    if spec:
        return bytes.fromhex(spec["tail"]["bytes"]), {k: int(v, 16) for k, v in spec["labels"].items()}
    base, rl = rs_parts(default_on)
    lines = [x.replace("__RS_GATE__", hex(rl["rs_gate"])).replace("__RS_CMD__", hex(rl["rs_cmd"])) for x in tail_lines(broken)]
    code = ra.asm(lines, base)
    labels = {l[:-1]: base + rs.tl._prefix_len(code, base, sum(1 for x in lines[:i] if not x.endswith(":"))) for i, l in enumerate(lines) if l.endswith(":")}
    return code, labels


def band_site(veneer=VENEER):
    pc = SITE_BAND + RAM_DELTA
    off = (FLAG_STORE - (pc + 4 + 4)) >> 1
    return ra.bl_bytes(pc, veneer) + struct.pack("<H", 0xE000 | (off & 0x7FF)) + rs.NOP


def build(stock, broken=None, fresh=False, default_on=True):
    img = bytearray(rs.build(stock, default_on=default_on)[0])
    b = ra.IMAGE_BASE
    code, labels = assemble(default_on, broken, fresh)
    rl = rs_parts(default_on)[1]
    base = rs_parts(default_on)[0]
    if base + len(code) > ra.CAVE_END:
        sys.exit("the tail overflows its page")
    edits = []

    def edit(addr, old, new, why):
        o = addr - b
        if bytes(img[o:o + len(old)]) != old:
            sys.exit(f"edit site {addr:#x} holds {bytes(img[o:o + len(old)]).hex()}, expected {old.hex()}")
        img[o:o + len(new)] = new
        edits.append({"address": f"0x{addr:08X}", "expected_old_bytes": old.hex(), "new_bytes": new.hex(), "reason": why})

    edit(SITE_BAND, BAND_OLD, band_site(), "band exit: rf_band decides the pending flag")
    edit(SITE_EVAL, EVAL_OLD, ra.bl_bytes(SITE_EVAL + RAM_DELTA, VENEER), "evaluation entry: rf_eval takes a fresh capture, then does the two instructions this replaces")
    edit(rs.SITE_START, struct.pack("<I", rl["rs_gate"] | 1), struct.pack("<I", labels["rf_entry"] | 1), "veneer literal: rf_entry, by lr the band exit or link-up")
    edit(rs.SITE_CMD, ra.bl_bytes(rs.SITE_CMD, rl["rs_cmd"]), ra.bl_bytes(rs.SITE_CMD, labels["rf_cmd"]), "protocol thread, group 6: the fine commands first")
    img += code
    return bytes(img), edits, code, labels


def spec_for(stock, default_on=True):
    img, edits, code, labels = build(stock, fresh=True, default_on=default_on)
    return {"profile": name(default_on) + "_RAD", "default_on": default_on, "fine_default": "off", "image_base": f"0x{ra.IMAGE_BASE:08X}", "stock_sha256": ra.STOCK_SHA, "base": rs.name(default_on), "edits_over_base": edits,
            "tail": {"address": f"0x{rs_parts(default_on)[0]:08X}", "bytes": code.hex(), "length": len(code)}, "image_sha256": hashlib.sha256(img).hexdigest(), "image_length": len(img),
            "labels": {k: hex(v) for k, v in labels.items()}}


def load(path):
    import ko1_flash
    return ko1_flash.load_hex(path)[1]


def setting(sp=0, shift=0, on=True, default_on=True, tag=0, age=0):
    return (int(on) ^ int(default_on)) | tag << 1 | shift << 8 | sp << 16 | age << 24


def fresh_dongle(fine, cur, hits=0, flag=0, seq=0):
    return sm.Dongle(sof=sm.Sof(state=3, cur=cur, prev=(cur - 125) % 250), hits=hits, flag=flag, seq_down=seq, byte=0x11, fine=fine)


class Rig:
    """The real image; each frame goes through the real radio interrupt, with CC0 advancing by `age` ticks per capture so that the age field is exercised."""

    def __init__(self, img, labels, age=0, guard=False):
        from unicorn import UC_HOOK_MEM_WRITE
        self.e = rs.Emu(img, {**labels, "rs_cmd": labels["rf_cmd"]}, guard=guard)            # commands enter where the patched bl goes
        self.d, self.uc, self.l = self.e.d, self.e.uc, labels
        self.age = age
        self.uc.hook_add(UC_HOOK_MEM_WRITE, self._capture, begin=TIMER + TASK_CAPTURE0, end=TIMER + TASK_CAPTURE0 + 3)

    def _capture(self, uc, access, addr, size, value, _):
        import unicorn.arm_const as C
        if uc.reg_read(C.UC_ARM_REG_PC) < 0x20000000:          # the tail's capture, not stock's arrival capture in the RAM block
            self.d.w(TIMER + CC0, self.d.w(TIMER + CC0) + self.age)

    def frame(self, g, f):
        """g carries a Fine as the expected state before the frame; the CC registers are set from it."""
        c = g.fine
        self.d.b(rs.RATE, c.rate)
        self.d.w(TIMER + CC5, setting(c.sp, c.shift, tag=c.tag, age=c.age))
        self.d.w(TIMER + CC4, c.count << 24 | c.blind << 16 | c.last << 8 | (c.acc & 0xFF))
        h = sm.Dongle(**{k: getattr(g, k) for k in ("arrival", "hits", "byte", "flag", "seq_down", "seq_up", "linked", "miss", "retry", "retry_max")}, sof=sm.replace(g.sof))
        buf = self.d.end(h, f)
        w = self.d.w(TIMER + CC4)
        acc = w & 0xFF
        x = self.d.w(TIMER + CC5)
        return h, sm.Fine(sp=c.sp, shift=c.shift, rate=c.rate, acc=acc - 256 if acc > 127 else acc, last=w >> 8 & 0xFF, count=w >> 24, blind=w >> 16 & 0xFF, tag=x >> 1 & 0x7F, age=x >> 24), buf


def fine_same(a, b):
    return all(getattr(a, k) == getattr(b, k) for k in ("sp", "shift", "rate", "acc", "last", "count", "blind", "tag", "age"))


def check(args, img, verbose=True):
    fails = []
    F = fails.append
    default_on = not getattr(args, "off", False)
    code, labels = assemble(default_on, fresh=stored(default_on) is None)
    labels = getattr(args, "labels", labels)
    n = 0
    # 0. RXSERVO everywhere outside the three sites
    base = rs.build(load(args.stock), default_on=default_on)[0]
    sites = [(SITE_BAND, 8), (SITE_EVAL, 4), (rs.SITE_START, 4), (rs.SITE_CMD, 4)]
    for i in range(len(base)):
        if img[i] != base[i] and not any(a - ra.IMAGE_BASE <= i < a - ra.IMAGE_BASE + k for a, k in sites):
            F(f"differs from the base outside the sites at {ra.IMAGE_BASE + i:#x}")
            break
    rl = rs_parts(default_on)[1]
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
    tail = rs_parts(default_on)[0]
    for i in Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS).disasm(img[tail - ra.IMAGE_BASE:], tail):
        if i.mnemonic.rstrip(".w").startswith(("b", "cb")) and "#" in i.op_str and i.mnemonic not in ("bic", "bics", "bfc", "bfi", "bx", "blx"):
            t = int(i.op_str.split("#")[1], 16)
            if t not in labels.values() and t not in (rl["rs_gate"], rl["rs_cmd"]):        # keystone encodes an out-of-range cbz without a word: every branch must land on a label
                F(f"branch at {i.address:#x} to {t:#x}")
    rig = Rig(img, labels)
    d = rig.d
    # 1. the fine servo off (the default): the whole d grid equals stock's model
    d.w(TIMER + CC5, setting(0))
    d.w(TIMER + CC4, 0)
    n += sm.check_grid_d(d, fails)
    if d.w(TIMER + CC4) or d.w(TIMER + CC5) != setting(0):
        F("the fine servo off still wrote its state")
    # 2. the sample law: every d, in every state class, against the reference
    rng = random.Random(11)
    cur = 60
    for sp in (0, 1, 10, 26, 30, 50, 51, 200):
        for dd in range(0, 125):
            for acc in (-64, -30, -1, 0, 1, 40, 55, 56, 57, 63):
                for hits, flag, seq, shift, rate in ((0, 0, 0, 0, 0x40), (1, 0, 1, 0, 0x40), (0, 1, 0, 0, 0x40), (0, 0, 0, 5, 0x40), (0, 0, 0, 0, 0x80), (0, 0, 0, 0, 0x20)):
                    fine = sm.Fine(sp=sp, shift=shift, rate=rate, acc=acc, last=3, count=rng.choice((0, 7, 0xFF)), blind=rng.choice((0, 3, 0xFF)), tag=rng.randrange(128), age=rng.randrange(256))
                    g = fresh_dongle(fine, cur, hits, flag, seq)
                    g.arrival = rng.randrange(250)                     # what an older frame left
                    f = sm.Frame(timer=(cur + dd) % 250, hdr=0, cc5=rng.choice((25, 25 + 125)))      # on time, or a second-slot frame: stock does not refresh arrival
                    h0 = sm.replace(g, sof=sm.replace(g.sof), fine=sm.replace(fine))
                    sm.on_end(g, f)
                    h, got, buf = rig.frame(h0, f)
                    n += 1
                    if not sm.same(g, h) or not fine_same(g.fine, got):
                        F(f"sp {sp} d {dd} acc {acc} hits {hits} flag {flag} shift {shift} rate {rate:#x}: {sm.diff(g, h)} fine {g.fine} code {got}")
                    if g.flag and (buf[0], buf[2], buf[3]) != (3, 0xAA, g.byte):
                        F(f"ACK {buf.hex()} for d {dd}")
    # 3. a correction is byte 1, always, and only at or below the set point's error
    for sp in range(1, sm.FINE_SP_MAX + 1):
        for dd in range(0, 125):
            f0 = sm.Fine(sp=sp, acc=63)
            b = sm.fine_band(sm.replace(f0), dd)
            n += 1
            if b not in (0, 1) or (b and dd > sp + 1):
                F(f"reference law: sp {sp} d {dd} byte {b}")
    # 4. the age field: on time it is the real gap; a frame stock left alone shows 0xFF, and d comes from this frame, not the old one
    ra_ = Rig(img, labels, age=7)
    g = fresh_dongle(sm.Fine(sp=26, tag=0x55), cur)
    ra_.frame(g, sm.Frame(timer=cur + 26))
    x = ra_.d.w(TIMER + CC5)
    if x >> 24 != 7 or x >> 16 & 0xFF != 26 or x >> 1 & 0x7F != (cur + 33) & 0x7F or ra_.d.b(ARRIVAL) != cur + 33:
        F(f"age on time: CC5 {x:#x} arrival {ra_.d.b(ARRIVAL)}")
    g = fresh_dongle(sm.Fine(sp=26, tag=(cur + 33) & 0x7F), cur)
    g.arrival = cur + 33
    ra_.frame(g, sm.Frame(timer=cur + 90, cc5=150))
    x = ra_.d.w(TIMER + CC5)
    if x >> 24 != sm.FINE_STALE or ra_.d.b(ARRIVAL) != cur + 97:
        F(f"age on a late frame: CC5 {x:#x} arrival {ra_.d.b(ARRIVAL)}")
    # 4b. no SOF handled: active, the blind +50 is skipped and counted, and the exit is stock's; off, or at another rate, it is stock's +50
    for sp, rate, sends in ((26, 0x40, False), (0, 0x40, True), (26, 0x80, True)):
        fine = sm.Fine(sp=sp, rate=rate, blind=0xFF, count=9)
        g = fresh_dongle(fine, cur)
        g.sof.cur = sm.SOF_INVALID
        h0 = sm.replace(g, sof=sm.replace(g.sof), fine=sm.replace(fine))
        f = sm.Frame(timer=cur + 20, cc5=150)
        sm.on_end(g, f)
        h, got, buf = rig.frame(h0, f)
        n += 1
        if not sm.same(g, h) or not fine_same(g.fine, got) or bool(h.flag) != sends or (sends and h.byte != 50):
            F(f"blind sp {sp} rate {rate:#x}: flag {h.flag} byte {h.byte}, fine {got}, model {g.fine}, diff {sm.diff(g, h)}")
    # 5. link-up, the stale state of a link switch
    for c in sorted(sm.RATES):
        for sp in (0, 26):
            for on in (True, False):
                r = Rig(img, labels)
                r.d.w(TIMER + CC5, setting(sp, on=on, default_on=default_on))
                r.d.w(TIMER + CC4, 0x00052A00 | 0x33)
                r.d.b(rs.STATE, 3), r.d.b(rs.PENDING, 1), r.d.b(rs.HITS, 1)
                r.e.link_up(c)
                n += 1
                starts = c == 0x80 or (c == 0x40 and on)
                st, pend = r.d.b(rs.STATE), r.d.b(rs.PENDING)
                if sp:
                    if st != (1 if starts else 0):
                        F(f"reset rate {c:#x} on {on}: state {st}")
                    if r.d.b(rs.HITS) or r.d.w(TIMER + CC4) != 0x00052A00:
                        F(f"reset left hits or the integrator: {r.d.w(TIMER + CC4):#x}")
                elif st != (1 if starts else 3) or r.d.w(TIMER + CC4) != 0x00052A33:
                    F(f"fine off: link-up at {c:#x} is not RXSERVO's: state {st}")
    # 6. commands
    r = Rig(img, labels)
    for sp in (0, 15, 26, sm.FINE_SP_MAX):
        r.d.w(TIMER + CC5, setting(0))
        r.d.w(TIMER + CC4, 0x12345678)
        out = r.e.cmd(CMD_FINE, sp)
        n += 1
        if out[0] == 0xA3 or r.d.w(TIMER + CC5) != setting(sp) or r.d.w(TIMER + CC4):
            F(f"set {sp}: CC5 {r.d.w(TIMER + CC5):#x}")
    for args_ in ((1,), (14,), (51,), (75,), (255,)):
        r.d.w(TIMER + CC5, setting(0))
        out = r.e.cmd(CMD_FINE, *args_)
        n += 1
        if out[0] != 0xA3 or r.d.w(TIMER + CC5) != setting(0):
            F(f"set point {args_} accepted")
    r.d.w(TIMER + CC5, setting(0, shift=5))
    if r.e.cmd(CMD_FINE, 20)[0] != 0xA3:
        F("a set point with a shift accepted")
    if r.e.cmd(CMD_FINE, 0)[0] == 0xA3:
        F("off refused with a shift")
    r.d.w(TIMER + CC5, setting(26) | 9 << 24)
    r.d.w(TIMER + CC4, 0xBEEF << 16 | 41 << 8 | 0xF0)
    st = r.e.cmd(CMD_FINE_STATUS)[6:12]
    if tuple(st) != (26, 41, 0xF0, 9, 0xEF, 0xBE):
        F(f"status {st.hex()}")
    # 7. the servo's own commands still reach rs_cmd
    r.d.b(rs.RATE, 0x40), r.d.b(rs.STATE, 3), r.d.w(TIMER + CC5, setting(0, default_on=default_on))
    st = r.e.cmd(rs.CMD_STATUS)[6:11]
    if (st[0] & 1, st[2], st[3]) != (1, 3, 0x40):
        F(f"rxservo status {st.hex()}")
    r.d.w(TIMER + CC5, setting(26))
    r.e.cmd(rs.CMD_SET, 1, 0)
    if r.d.w(TIMER + CC5) != setting(0, default_on=default_on):
        F("rxservo on left the fine servo on")
    # 8. registers and writes of rf_band
    import unicorn.arm_const as C
    r = Rig(img, labels)
    fl, cu, hi = sm.V["flag"], sm.V["cur"], sm.V["hits"]
    for sp, dd, acc in ((26, 10, 63), (26, 26, 0), (26, 70, 5), (0, 10, 63), (26, 25, 60)):
        r.d.b(rs.RATE, 0x40)
        r.d.w(TIMER + CC5, setting(sp))
        r.d.w(TIMER + CC4, acc)
        regs = {"R0": 1, "R1": fl, "R2": cu, "R3": dd, "R4": 0x44, "R5": 0x55, "R6": 0x66, "R7": hi, "R8": 0x88}
        for k, v in regs.items():
            r.uc.reg_write(getattr(C, "UC_ARM_REG_" + k), v)
        ram, per = bytes(r.uc.mem_read(0x23000000, 0x3D000)), bytes(r.uc.mem_read(TIMER, 0x1000))      # README_testing.md: no global write hook; every RAM byte below the test stack and the timer's page, before and after
        r.d.call(labels["rf_band"])
        n += 1
        ram2, per2 = bytes(r.uc.mem_read(0x23000000, 0x3D000)), bytes(r.uc.mem_read(TIMER, 0x1000))
        for i in range(0, len(ram)):
            if ram[i] != ram2[i] and 0x23000000 + i != BYTE:
                F(f"write guard: rf_band changed RAM {0x23000000 + i:#x}")
        for i in range(0, len(per), 4):
            if per[i:i + 4] != per2[i:i + 4] and i not in (TASK_CAPTURE0, CC0, CC4, CC5):
                F(f"write guard: rf_band changed TIMER131+{i:#x}")
        for k in ("R1", "R2", "R4", "R5", "R6", "R7", "R8"):
            if r.uc.reg_read(getattr(C, "UC_ARM_REG_" + k)) != regs[k]:
                F(f"rf_band clobbered {k}")
    # 9. closed loop on the real interrupt beside the reference: the set point is reached and held, and a slow grid gets no correction above it
    for drift, start, want in ((-0.05, 40.0, True), (-0.05, 12.0, True), (0.05, 20.0, False)):       # within the slew limit, about 0.11 us per frame; the drift is sped up 200 times so that the run stays short
        rc = Rig(img, labels)
        g = sm.Dongle(sof=sm.Sof(state=3), fine=sm.Fine(sp=26))
        h = sm.Dongle(sof=sm.Sof(state=3))
        rc.d.b(rs.RATE, 0x40)
        rc.d.w(TIMER + CC5, setting(26))
        rc.d.w(TIMER + CC4, 0)
        m = sm.Mouse()
        ph, tim, seen, above = start, 0, [], 0
        for k in range(1500):
            tim = (tim + 250) % 250
            g.sof.prev, g.sof.cur = (tim - 125) % 250, tim
            h.sof.prev, h.sof.cur = g.sof.prev, g.sof.cur
            f = sm.Frame(timer=(tim + int(ph)) % 250, hdr=m.seq << 1, cc5=25 if k % 10 == 0 else 150)      # most frames late, as the hardware showed
            sm.on_end(g, f)
            rc.d.end(h, f)
            n += 1
            if not sm.same(sm.replace(g, fine=None), h):
                F(f"closed loop step {k}: {sm.diff(g, h)}")
                break
            step = 0
            if g.flag and sm.mouse_ack(m, sm.ack_header(g), sm.ack_payload(g)):
                step = m.cc3 - m.period
                sm.mouse_restore(m)
                above += step == sm.FINE_BYTE and ph > 26
            ph += drift + step
            ph = ph % 125
            seen.append(ph)
        tailp = seen[-200:]
        if want and not all(20 <= x <= 32 for x in tailp):
            F(f"closed loop drift {drift} start {start}: held {min(tailp):.1f}..{max(tailp):.1f}")
        if rc.d.w(TIMER + CC4) >> 24 != g.fine.count:
            F(f"closed loop count {rc.d.w(TIMER + CC4) >> 24} model {g.fine.count}")
        if above:
            F(f"closed loop drift {drift}: {above} corrections above the set point")
    if verbose:
        print(f"{name(default_on)}: {n} cases; code {len(code)} bytes at {tail:#x}, {ra.CAVE_END - tail - len(code)} free behind it")
        for f in fails[:20]:
            print("FAIL:", f)
        print("RESULT:", "PASS" if not fails else f"FAIL ({len(fails)})")
    return fails


def mutations(args):
    bad = 0
    for mut in BROKEN:
        img, _, _, labels = build(load(args.stock), mut, default_on=not args.off)
        args.labels = labels
        try:
            fails = check(args, img, verbose=False)
        except Exception as e:
            fails = [str(e)]
        print(f"mutation {mut:13s}: {len(fails):5d} failures" + ("" if fails else "   <- NOT CAUGHT"))
        bad += not fails
    return bad


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("spec")
    p.add_argument("stock")
    p.add_argument("--off", action="store_true")
    p.add_argument("-o", "--output")
    p = sub.add_parser("build")
    p.add_argument("stock")
    p.add_argument("--off", action="store_true")
    p.add_argument("-o", "--output")
    p.add_argument("--broken", choices=BROKEN)
    p = sub.add_parser("check")
    p.add_argument("stock")
    p.add_argument("patched")
    p.add_argument("--off", action="store_true")
    p.add_argument("--mutations", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "spec":
        out = a.output or os.path.join(HERE, f"patch_spec_{name(not a.off)}_RAD.json")
        open(out, "w").write(json.dumps(spec_for(load(a.stock), not a.off), indent=1) + "\n")
        print("wrote", out)
        return 0
    if a.cmd == "build":
        import ko1_flash
        img = build(load(a.stock), a.broken, default_on=not a.off)[0]
        out = a.output or f"patched_{name(not a.off)}_RAD.hex"
        ko1_flash.write_hex(out, ra.IMAGE_BASE, img)
        print(f"wrote {out}  sha256 {hashlib.sha256(img).hexdigest()}  ({len(img)} bytes)")
        return 0
    fails = check(a, load(a.patched))
    if a.mutations and not fails:
        fails = mutations(a)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
