#!/usr/bin/env python3
"""rx_servo_patch.py -- the stock host-SOF servo at 4 kHz, as a live setting (profile RXSERVO). out/analysis/usb_submit_phase_design.md, rxlog_results_20261031.md.

    rx_servo_patch.py spec  STOCK_CPURAD.hex [--off] [-o out/patch_spec_RXSERVO_RAD.json]
    rx_servo_patch.py build STOCK_CPURAD.hex [--off] -o patched_RXSERVO_RAD.hex [--broken NAME]
    rx_servo_patch.py check STOCK_CPURAD.hex PATCHED_CPURAD.hex [--off] [--mutations]

Two variants: RXSERVO, the servo on from power-up (main dongle build), and RXSERVOOFF (--off), off from power-up. `ko1 cfg rxservo` overrides either until the next power-up.

RXABSSOF plus three things, and no logging:
  * link-up gate: `bne` at 0x23001F4A becomes a nop and the literal of the veneer to sof_sm_start points at rs_gate, which starts the SOF state machine for code 0x80 (stock) and, with the
    setting on, for 0x40. So a link that drops and comes back re-arms the servo; a plain start from the host would leave state 3 with a stopped timer.
  * SOF hook: adds the shift to CC1, mod 250. cur and prev carry it, so d reads `shift` lower and the band moves `shift` us later (250 - n: n us earlier).
  * group 6, cmd 0x68 set [6]=on [7]=shift, cmd 0x69 status. Target 0, handled by the receiver.
The setting lives in TIMER131 CC5: (on != the build's default) | shift << 8. Reset value 0 = the build's default, no RAM is used; lost at power-off. CC4 and CC5 exist on TIMER131 (CC_NUM 6) and the image does not touch them.
This is the main dongle build (ko1.MAIN_DONGLE). Only code 0x40 is affected: the mouse's apply and restore path for that rate is the one run in emulation (mode byte 1).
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
import rx_timelog_patch as tl  # noqa: E402

PROFILE = "RXSERVO"
BASE = "sof"                                        # the radio-core base the servo sits on: "sof" (RXABSSOF, with abs: RXSERVO) or "sofonly" (RXSOF, no abs: RXSOFSERVO);
                                                    # set by --base (2026-11-02: the dongle split, so a mouse that sends deltas costs nothing in the dispatcher)
TIMER = ra.SOF_TIMER
CC1, CC2, CC5 = 0x544, 0x548, 0x554
RAM_DELTA = 0x14F3C2E4
SITE_BNE = 0x23001F4A - RAM_DELTA
BNE_OLD = bytes.fromhex("01d1")
NOP = bytes.fromhex("00bf")
SITE_START = 0x23002614 - RAM_DELTA                   # the literal of the veneer to sof_sm_start
START_FN = 0x0E0B4A74
STOP_FN = 0x0E0B4ACC
STOCK_GROUP6 = 0x0E0B29B0
SITE_CMD = 0x0E0B2E2A
REPLY = 0x23006D08
RATE, STATE, PENDING, HITS, LINKED = 0x2300841D, 0x230083C2, 0x2300841C, 0x2300841A, 0x23006E1C
SERVO_CODE = 0x40
CMD_SET, CMD_STATUS = 0x68, 0x69
BROKEN = ("rate", "modulo", "pending", "gate", "range")


def imm(reg, v):
    return [f"movw {reg}, #{v & 0xFFFF:#x}", f"movt {reg}, #{v >> 16:#x}"]


def tail_lines(broken=None, default_on=True):
    code = 0x20 if broken == "rate" else SERVO_CODE
    mod = 256 if broken == "modulo" else 250
    return [
        # SOF hook, level 4: as RXABSSOF, then the shift. Exit registers as the plain hook; ip clobbered.
        "rs_sof:", "push {lr}", f"bl #{ra.sof_addr(BASE):#x}", "push {r0, r1}", *imm("ip", TIMER), f"ldr.w r0, [ip, #{CC5:#x}]", "lsrs r0, r0, #8", "beq rs_x",
        f"ldr.w r1, [ip, #{CC1:#x}]", "add r1, r0", f"cmp.w r1, #{mod}", "blo rs_y", f"sub.w r1, r1, #{mod}", "rs_y:", f"str.w r1, [ip, #{CC1:#x}]", "rs_x:", "pop {r0, r1}", "pop {pc}",
        # link-up, radio interrupt: only reached once per link
        "rs_gate:", *imm("r3", RATE), "ldrb r3, [r3]", "cmp r3, #0x80", "beq rs_go", f"cmp r3, #{code:#x}", "bne rs_ret", *imm("r3", TIMER), f"ldr.w r3, [r3, #{CC5:#x}]",
        "tst r3, #1", "nop" if broken == "gate" else ("bne rs_ret" if default_on else "beq rs_ret"), "rs_go:", f"b.w #{START_FN:#x}", "rs_ret:", "bx lr",
        # protocol thread, group 6
        "rs_cmd:", *imm("r2", REPLY), "ldrb r3, [r2, #5]", f"cmp r3, #{CMD_SET:#x}", "beq rs_set", f"cmp r3, #{CMD_STATUS:#x}", "beq rs_stat", f"b.w #{STOCK_GROUP6:#x}",
        "rs_set:", "ldrb r0, [r2, #7]", "nop" if broken == "range" else "cmp r0, #250", "nop" if broken == "range" else "bhs rs_bad", "ldrb r1, [r2, #6]", "cmp r1, #1", "bhi rs_bad",
        *imm("r3", TIMER), "lsls r0, r0, #8", "orrs r0, r1", "eor r0, r0, #1" if default_on else "nop", f"str.w r0, [r3, #{CC5:#x}]",
        *imm("r3", RATE), "ldrb r3, [r3]", f"cmp r3, #{code:#x}", "bne rs_ret", "cbz r1, rs_off",
        *imm("r3", STATE), "ldrb r3, [r3]", "cmp r3, #3", "beq rs_ret", "cmp r3, #1", "beq rs_ret", "cmp r3, #2", "beq rs_ret", *imm("r3", LINKED), "ldrb r3, [r3]", "cmp r3, #0", "beq rs_ret", f"b.w #{START_FN:#x}",
        "rs_off:", "movs r0, #0", *imm("r3", STATE), "strb r0, [r3]", *imm("r3", PENDING), "nop" if broken == "pending" else "strb r0, [r3]", *imm("r3", HITS), "strb r0, [r3]", f"b.w #{STOP_FN:#x}",
        "rs_bad:", "movs r3, #0xa3", "strb r3, [r2]", "bx lr",
        "rs_stat:", *imm("r3", TIMER), f"ldr.w r3, [r3, #{CC5:#x}]", "eor r0, r3, #1" if default_on else "mov r0, r3", "strb r0, [r2, #6]", "lsrs r3, r3, #8", "strb r3, [r2, #7]", *imm("r3", STATE), "ldrb r3, [r3]", "strb r3, [r2, #8]",
        *imm("r3", RATE), "ldrb r3, [r3]", "strb r3, [r2, #9]", *imm("r3", PENDING), "ldrb r3, [r3]", "strb r3, [r2, #10]", "bx lr",
    ]


def tail_addr():
    return tl.tail_addr() if BASE == "sof" else (ra.CAVE + len(ra.cave_bytes("sofonly")) + 3) & ~3


def name(default_on):
    p = PROFILE if BASE == "sof" else "RXSOFSERVO"
    return p if default_on else p + "OFF"


def stored(default_on=True):
    p = os.path.join(HERE, f"patch_spec_{name(default_on)}_RAD.json")
    return json.load(open(p)) if os.path.exists(p) else None


def assemble(broken=None, fresh=False, default_on=True):
    spec = None if broken or fresh else stored(default_on)
    if spec:
        return bytes.fromhex(spec["tail"]["bytes"]), {k: int(v, 16) for k, v in spec["labels"].items()}
    lines = tail_lines(broken, default_on)
    base = tail_addr()
    code = ra.asm(lines, base)
    labels = {l[:-1]: base + tl._prefix_len(code, base, sum(1 for x in lines[:i] if not x.endswith(":"))) for i, l in enumerate(lines) if l.endswith(":")}
    return code, labels


def build(stock, broken=None, fresh=False, default_on=True):
    img = bytearray(ra.build_image(stock, BASE))
    b = ra.IMAGE_BASE
    code, labels = assemble(broken, fresh, default_on)
    if tail_addr() + len(code) > ra.CAVE_END:
        sys.exit("the tail overflows its page")
    edits = []

    def edit(addr, old, new, why):
        o = addr - b
        if bytes(img[o:o + len(old)]) != old:
            sys.exit(f"edit site {addr:#x} holds {bytes(img[o:o + len(old)]).hex()}, expected {old.hex()}")
        img[o:o + len(new)] = new
        edits.append({"address": f"0x{addr:08X}", "expected_old_bytes": old.hex(), "new_bytes": new.hex(), "reason": why})

    edit(ra.SOF_ISR_SITE, ra.bl_bytes(ra.SOF_ISR_SITE, ra.sof_addr(BASE)), ra.bl_bytes(ra.SOF_ISR_SITE, labels["rs_sof"]), "SOF interrupt: the capture, then the shift")
    edit(SITE_BNE, BNE_OLD, NOP, "link-up: the rate test moves into rs_gate")
    edit(SITE_START, struct.pack("<I", START_FN | 1), struct.pack("<I", labels["rs_gate"] | 1), "veneer literal: link-up goes through rs_gate")
    edit(SITE_CMD, ra.bl_bytes(SITE_CMD, STOCK_GROUP6), ra.bl_bytes(SITE_CMD, labels["rs_cmd"]), "protocol thread, group 6: the setting, else the stock handler")
    img += b"\xff" * (tail_addr() - b - len(img)) + code
    return bytes(img), edits, code, labels


def spec_for(stock, default_on=True):
    img, edits, code, labels = build(stock, fresh=True, default_on=default_on)
    return {"profile": name(default_on) + "_RAD", "default_on": default_on, "image_base": f"0x{ra.IMAGE_BASE:08X}", "stock_sha256": ra.STOCK_SHA, "base": "RXABSSOF" if BASE == "sof" else "RXSOF", "edits_over_rxabssof": edits,
            "tail": {"address": f"0x{tail_addr():08X}", "bytes": code.hex(), "length": len(code)}, "image_sha256": hashlib.sha256(img).hexdigest(), "image_length": len(img),
            "labels": {k: hex(v) for k, v in labels.items()}}


def load(path):
    import ko1_flash
    return ko1_flash.load_hex(path)[1]


class Emu:
    """The image with the RAM block in place, peripherals as memory, the real sof_sm_start and sof_timer_stop."""

    def __init__(self, img, labels, guard=True):
        import sof_servo_model as sm
        from unicorn import UC_HOOK_MEM_WRITE
        self.sm = sm
        import ko1_flash
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "image.hex")
            ko1_flash.write_hex(path, ra.IMAGE_BASE, img)
            self.d = sm.DongleCode(path)
        self.l = labels
        self.uc = self.d.uc
        self.writes = []
        self.uc.mem_write(STOCK_GROUP6, bytes.fromhex("4ff0ff337047"))        # mvn r3, #0; bx lr: a marker for "the stock handler ran"
        if guard:                                     # README_testing.md: a global write hook can upset Unicorn near a store followed by a read of the same page; the evaluation runs without it
            self.uc.hook_add(UC_HOOK_MEM_WRITE, lambda u, a, ad, sz, v, _: self.writes.append((ad, sz)))
        self.d.b(0x230083C5, 1)

    def cmd(self, c, *args):
        self.uc.mem_write(REPLY, bytes(64))
        self.uc.mem_write(REPLY, bytes([0xA0, 0, 0, 2, 6, c, *args]))
        self.d.call(self.l["rs_cmd"])
        return bytes(self.uc.mem_read(REPLY, 16))

    def link_up(self, code):
        """The real radio interrupt, first frame of a link."""
        self.d.b(RATE, code)
        self.d.b(LINKED, 0)
        self.d.end(self.sm.Dongle(sof=self.sm.Sof(state=self.d.b(STATE), counting=self.d.b(0x230083C4), cur=0, prev=0, count=0)), self.sm.Frame(), link_up=True)


def check(args, img, verbose=True):
    import sof_servo_model as sm
    import unicorn.arm_const as C
    fails = []
    F = fails.append
    default_on = not getattr(args, "off", False)
    setting = lambda on, shift=0: (int(on) ^ int(default_on)) | shift << 8      # what CC5 holds for that state
    code, labels = assemble(fresh=getattr(args, "mutant", None) is None and stored(default_on) is None, default_on=default_on)
    labels = getattr(args, "labels", labels)
    base_img = ra.build_image(load(args.stock), BASE)
    sites = [(ra.SOF_ISR_SITE, 4), (SITE_BNE, 2), (SITE_START, 4), (SITE_CMD, 4)]
    for i in range(len(base_img)):
        if img[i] != base_img[i] and not any(a - ra.IMAGE_BASE <= i < a - ra.IMAGE_BASE + n for a, n in sites):
            F(f"differs from {'RXABSSOF' if BASE == 'sof' else 'RXSOF'} outside the sites at {ra.IMAGE_BASE + i:#x}")
            break
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
    tail = tail_addr()
    size = len(img) - (tail - ra.IMAGE_BASE)
    for i in Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS).disasm(img[tail - ra.IMAGE_BASE:], tail):      # keystone mis-encodes `beq.w #absolute`: every target is checked
        if i.mnemonic.rstrip(".w").startswith(("b", "cb")) and "#" in i.op_str and i.mnemonic not in ("bic", "bics", "bfc", "bfi", "bx", "blx"):
            t = int(i.op_str.split("#")[1], 16)
            if not (tail <= t < tail + size or t in (ra.sof_addr(BASE), START_FN, STOP_FN, STOCK_GROUP6)):
                F(f"branch at {i.address:#x} to {t:#x}")
    n = 0
    d = Emu(img, labels, guard=False).d
    # 0. the build's default: reset value of CC5, a cold link
    for c in sorted(sm.RATES):
        e2 = Emu(img, labels)
        e2.d.b(STATE, 0)
        e2.link_up(c)
        n += 1
        if (e2.d.b(STATE) == 1) != (c == 0x80 or (c == 0x40 and default_on)):
            F(f"cold link, code {c:#x}: state {e2.d.b(STATE)}")
    # 1. setting off: the link-up gate is stock's for every code, and neither timer state nor CC5 moves for other codes
    for c in sorted(sm.RATES):
        e2 = Emu(img, labels)
        e2.d.w(TIMER + CC5, setting(False))
        e2.d.b(STATE, 0)
        e2.link_up(c)
        n += 1
        if (e2.d.b(STATE) == 1) != (c == 0x80):
            F(f"setting off, code {c:#x}: state {e2.d.b(STATE)}")
    # 2. setting on: 0x40 joins 0x80, nothing else
    for c in sorted(sm.RATES):
        e2 = Emu(img, labels)
        e2.d.w(TIMER + CC5, setting(True))
        e2.d.b(STATE, 0)
        e2.link_up(c)
        n += 1
        if (e2.d.b(STATE) == 1) != (c in (0x80, 0x40)):
            F(f"setting on, code {c:#x}: state {e2.d.b(STATE)}")
    # 3. a stale state 3 with a stopped timer re-arms at the next 4 kHz link-up
    e2 = Emu(img, labels)
    e2.d.w(TIMER + CC5, setting(True))
    e2.d.b(STATE, 3)
    e2.link_up(0x40)
    if e2.d.b(STATE) != 1 or e2.d.w(TIMER) != 1:
        F("link-up did not re-arm the servo")
    # 4. commands
    for rate, on, st, linked, starts in ((0x40, 1, 0, 1, True), (0x40, 1, 0, 0, False), (0x40, 1, 3, 1, False), (0x40, 1, 1, 1, False), (0x20, 1, 0, 1, False), (0x80, 1, 0, 1, False)):
        e2 = Emu(img, labels)
        e2.d.b(RATE, rate), e2.d.b(STATE, st), e2.d.b(LINKED, linked)
        e2.cmd(CMD_SET, on, 245)
        n += 1
        if e2.d.w(TIMER + CC5) != setting(True, 245):
            F(f"set: CC5 {e2.d.w(TIMER + CC5):#x}")
        if (e2.d.b(STATE) == 1 and st != 1) != starts:
            F(f"set rate {rate:#x} state {st} linked {linked}: state {e2.d.b(STATE)}")
    e2 = Emu(img, labels)
    e2.d.b(RATE, 0x40), e2.d.b(STATE, 3), e2.d.b(PENDING, 1), e2.d.b(HITS, 1), e2.d.w(TIMER + CC5, setting(True))
    e2.cmd(CMD_SET, 0, 0)
    if (e2.d.b(STATE), e2.d.b(PENDING), e2.d.b(HITS), e2.d.w(TIMER + 4), e2.d.w(TIMER + CC5)) != (0, 0, 0, 1, setting(False)):
        F("off left the servo armed")
    e2 = Emu(img, labels)
    e2.d.b(RATE, 0x80), e2.d.b(STATE, 3), e2.d.b(PENDING, 1)
    e2.cmd(CMD_SET, 0, 0)
    if e2.d.b(STATE) != 3 or e2.d.b(PENDING) != 1:
        F("off touched the stock 8 kHz servo")
    for bad in ((2, 0), (1, 250), (1, 255)):
        e2 = Emu(img, labels)
        e2.d.w(TIMER + CC5, 0x1234)
        r = e2.cmd(CMD_SET, *bad)
        n += 1
        if r[0] != 0xA3 or e2.d.w(TIMER + CC5) != 0x1234:
            F(f"bad arguments {bad} accepted")
    e2 = Emu(img, labels)
    e2.d.b(RATE, 0x40), e2.d.b(STATE, 3), e2.d.b(PENDING, 1), e2.d.w(TIMER + CC5, setting(True, 7))
    st = e2.cmd(CMD_STATUS)[6:11]
    if (st[0] & 1, *st[1:]) != (1, 7, 3, 0x40, 1):
        F("status")
    for c in (0x00, 0x80, 0x60, 0x67, 0x6A):
        e2.uc.mem_write(REPLY, bytes(64))
        e2.uc.mem_write(REPLY + 5, bytes([c]))
        e2.uc.reg_write(C.UC_ARM_REG_R3, 0)
        e2.d.call(labels["rs_cmd"])
        if e2.uc.reg_read(C.UC_ARM_REG_R3) != 0xFFFFFFFF:
            F(f"cmd {c:#x} missed the stock handler")
    # 5. the SOF hook: every capture and shift; registers; writes
    e2 = Emu(img, labels)
    e2.d.w(0x23020010, 0x23020600)
    for cap in range(0, 250, 3):
        for shift in (0, 1, 5, 124, 125, 245, 249):
            e2.d.w(TIMER + CC1, cap)
            e2.d.w(TIMER + CC5, shift << 8)
            e2.writes.clear()
            for r_, v in (("R0", 0x10), ("R1", 0x11), ("R4", 0x23020000), ("R5", 0x15), ("R6", 0x16), ("R7", 0x17)):
                e2.uc.reg_write(getattr(C, "UC_ARM_REG_" + r_), v)
            e2.d.call(labels["rs_sof"])
            n += 1
            if e2.d.w(TIMER + CC1) != (cap + shift) % 250:
                F(f"shift cap {cap} shift {shift}: CC1 {e2.d.w(TIMER + CC1)}")
            got = [e2.uc.reg_read(getattr(C, "UC_ARM_REG_" + r_)) for r_ in ("R0", "R1", "R3", "R2")]
            if got != [0x10, 0x11, 5, 0x23020600]:
                F(f"SOF hook registers {got}")
            for a, sz in e2.writes:
                if not (0x2303D000 <= a < 0x2303E000 or a in (TIMER + 0x44, TIMER + CC1, TIMER + CC2)):
                    F(f"write guard: SOF hook wrote {a:#x}")
            if not fails and shift == 0 and any(a == TIMER + CC1 for a, _ in e2.writes):
                F("shift 0 still writes CC1")
    # 6. the shift moves the band: the real evaluation, the model's d - shift
    for shift in (0, 10, 240):
        for arrival in range(0, 250, 7):
            g = sm.Dongle(sof=sm.Sof(state=3, cur=(100 + shift) % 250, prev=(225 + shift) % 250), hits=1)
            h = sm.Dongle(sof=sm.Sof(state=3, cur=(100 + shift) % 250, prev=(225 + shift) % 250), hits=1)
            f = sm.Frame(timer=arrival)
            sm.on_end(g, f)
            d.end(h, f)
            n += 1
            if not sm.same(g, h):
                F(f"evaluation with shift {shift}: {sm.diff(g, h)}")
    if verbose:
        print(f"{name(default_on)}: {n} cases; code {len(code)} bytes at {tail_addr():#x}")
        for f in fails[:20]:
            print("FAIL:", f)
        print("RESULT:", "PASS" if not fails else f"FAIL ({len(fails)})")
    return fails


def mutations(args):
    bad = 0
    for mut in BROKEN:
        img, _, _, labels = build(load(args.stock), mut, default_on=not args.off)
        args.labels, args.mutant = labels, mut
        try:
            fails = check(args, img, verbose=False)
        except Exception as e:
            fails = [str(e)]
        print(f"mutation {mut:8s}: {len(fails):4d} failures" + ("" if fails else "   <- NOT CAUGHT"))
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
    for p_ in sub.choices.values():
        p_.add_argument("--base", choices=("sof", "sofonly"), default="sof", help="sof: on RXABSSOF (RXSERVO); sofonly: on RXSOF, no abs (RXSOFSERVO)")
    a = ap.parse_args(argv)
    global BASE
    BASE = a.base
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
