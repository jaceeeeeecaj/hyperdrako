#!/usr/bin/env python3
"""rx_timelog_patch.py -- the dongle timing log (profile RXTIMELOG): a measurement build, no behaviour change. Plan piece 3 step 1, plan/archive/tasks/AGENT_TASK_usb_submit_phase.md deliverable D.

    rx_timelog_patch.py spec  STOCK_CPURAD.hex [-o out/patch_spec_RXTIMELOG_RAD.json]
    rx_timelog_patch.py build STOCK_CPURAD.hex -o patched_RXTIMELOG_RAD.hex [--broken NAME]
    rx_timelog_patch.py check STOCK_CPURAD.hex PATCHED_CPURAD.hex [--mutations]

The radio core of RXABSSOF (absolute positions + SOF capture in the USB interrupt) plus seven timestamps, written to a RAM block by code behind the stock image.
Evidence for every hook is in out/analysis/rxlog_build.md. Everything is decided by a 32-bit magic word in the block: with it absent each hook costs a dozen instructions and changes nothing.

Events (bit in the mask, where, context, TIMER131 capture register):
    SOF     0  USB interrupt, SOF branch (the RXABSSOF hook)            level 4   CC1 (RXABSSOF's own capture)
    RX      1  f23000FEC, the EGU trigger in the radio interrupt        level 1   CC5
    DISP    2  the dispatcher hook (IRQ 37)                             level 6   CC6
    SUBMIT  3  literal of the veneer report_submit -> HID write         thread    CC7
    ARM     4  bl at 0x0E0C1682 in the dwc2 driver thread               thread    CC7
    COLLECT 5  IN-endpoint branch of the USB interrupt (GINTSTS bit 18) level 4   CC4
    DONE    6  literal of the veneer -> hid_in_complete                 thread    CC7
A capture register belongs to one context, so a capture/read pair cannot be split by a user of the same register (the race dongle_flow.md found on CC0). The threads are cooperative.

The block (BLOCK, 16 KiB, above every static object of the image, see rxlog_build.md; it is not proven free, so `probe` comes first):
    +0 magic  +4 mask  +5 div  +6 count  +7 open  +8 last SOF capture  +12 next record  +16 we started the timer  +0x40.. records
Record, one word: bits 0..15 timer, 16..23 event, 24..31 (timer - last SOF) & 0xFF. The block stops at N records; `show` reads it after that.
mask bit 7: a decimated log. Every div-th RX opens the chain (RX to DONE) and the others are skipped; the log then spans seconds and shows a sweep.

Commands: target 0, group 6 (a feature report to the receiver itself, handled by `Protocol cmd process Thread`; the stock group 6 only knows cmds 0x00 and 0x80, 0x60..0x64 answer 0xA3 in stock):
    0x60 start [6]=mask [7]=div    0x61 stop    0x62 status    0x63 read [6..7]=record -> [8..] 14 records    0x64 probe: sum and OR of the block, read only
The timer: at 8 kHz the stock SOF state machine owns it (250 tick wrap); at the other rates it is stopped, and start runs it free (clear + start, no shortcut) until stop.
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

PROFILE = "RXTIMELOG"
BLOCK = 0x23028000
RECORDS = 0x40
N = 4080                                              # (0x4000 - 0x40) / 4
MAGIC = 0x4C4F4731                                    # "1GOL"
TIMER = ra.SOF_TIMER
SOF, RX, DISP, SUBMIT, ARM, COLLECT, DONE = range(7)
NAMES = ("SOF", "RX", "DISP", "SUBMIT", "ARM", "COLLECT", "DONE")
MASK_DEFAULT = 0x7E                                   # everything but SOF: the phase field in each record already refers to the last SOF
MASK_GROUP = 0x80
CMD_GROUP = 6
CMD_START, CMD_STOP, CMD_STATUS, CMD_READ, CMD_PROBE = 0x60, 0x61, 0x62, 0x63, 0x64
READ_RECS = 14
REPLY = 0x23006D08
SOF_STATE = 0x230083C2
RATE_CODE = 0x2300841D
EGU_TASK = 0x53025000
RAM_DELTA = 0x14F3C2E4
ISR_SOF_SITE = ra.SOF_ISR_SITE
SITE_DISP = ra.HOOK
SITE_RX = 0x23000FEC - RAM_DELTA                      # movs r2, #1; ldr r3, [pc, #4]; str r2, [r3]; bx lr; .word EGU020
SITE_RX_OLD = bytes.fromhex("0122014b1a60704700500253")
SITE_SUBMIT = 0x230026BC - RAM_DELTA                  # the literal of the veneer report_submit uses for the HID write
SUBMIT_OLD = 0x0E0BFF3D
SITE_DONE = 0x0E0C31BC                                # the literal of the veneer to hid_in_complete
DONE_OLD = 0x23000839
SITE_ARM = 0x0E0C1682                                 # dwc2 thread, new-transfer path: bl dwc2_handle_xfer_next
ARM_OLD_TARGET = 0x0E0C0CF4
SITE_COLLECT = 0x0E0B817C                             # IN-endpoint branch: ldr r3, [r4, #4]; ldr r7, [r3, #0x10]
COLLECT_OLD = bytes.fromhex("63681f69")
SITE_CMD = 0x0E0B2E2A                                 # protocol thread, group 6: bl f0e0b29b0
CMD_OLD_TARGET = 0x0E0B29B0
CAPTURE = {SOF: 1, RX: 5, DISP: 6, SUBMIT: 7, ARM: 7, COLLECT: 4, DONE: 7}
BROKEN = ("capture", "phase", "bound", "submit", "guard", "displaced")


def tail_lines(broken=None):
    """The code behind the RXABSSOF tail. Names are local labels; the caller places it at an address."""
    sofa = ra.sof_addr()
    cap = {"capture": 0x1C}.get(broken)
    lo, hi = BLOCK & 0xFFFF, BLOCK >> 16
    ev = lambda typ, cc: [f"movs r0, #{typ}", f"movs r1, #{(cc * 4) if cap is None else cap:#x}", "bl tl_ev"]
    L = [
        # ---- the SOF hook: RXABSSOF's function, then the last-SOF word. Same exit registers as the plain hook (r2, r3 as the displaced instructions leave them, ip clobbered).
        "tl_sof:", "push {lr}", f"bl #{sofa:#x}", "push {r0, r1, r2, r3}",
        f"movw ip, #{lo:#x}", f"movt ip, #{hi:#x}",
        "ldr r2, [ip]", f"movw r3, #{MAGIC & 0xFFFF:#x}", f"movt r3, #{MAGIC >> 16:#x}", "cmp r2, r3", "bne tl_sof_x",
        f"movw r3, #{TIMER & 0xFFFF:#x}", f"movt r3, #{TIMER >> 16:#x}", f"ldr.w r2, [r3, #{ra.SOF_CC1:#x}]", "str r2, [ip, #8]",
        "ldrb r3, [ip, #4]", "tst r3, #1", "beq tl_sof_x", "movs r0, #0", "movs r3, #0", "bl tl_put",
        "tl_sof_x:", "pop {r0, r1, r2, r3}", "pop {pc}",
        # ---- the dispatcher hook: everything live, the abs function expects the dispatcher's sp
        "tl_disp:", "push {r0, r1, r2, r3, lr}", *ev(DISP, 6), "pop {r0, r1, r2, r3, lr}", f"b.w #{ra.CAVE:#x}",
        # ---- the EGU trigger: the stock function leaves r2 = 1, r3 = EGU020; r0, r1 unchanged
        "tl_rx:", "push {r0, r1, ip, lr}", *ev(RX, 5), "pop {r0, r1, ip, lr}", "movs r2, #1", f"movw r3, #{EGU_TASK & 0xFFFF:#x}", f"movt r3, #{EGU_TASK >> 16:#x}", "str r2, [r3]", "bx lr",
        # ---- the veneers: arguments live; the veneer itself clobbers nothing, ip is free at a call
        "tl_submit:", "push {r0, r1, r2, r3, lr}", *ev(SUBMIT, 7), "pop {r0, r1, r2, r3, lr}", f"movw ip, #{SUBMIT_OLD & 0xFFFF:#x}", f"movt ip, #{SUBMIT_OLD >> 16:#x}", "bx ip",
        "tl_done:", "push {r0, r1, r2, r3, lr}", *ev(DONE, 7), "pop {r0, r1, r2, r3, lr}", f"movw ip, #{DONE_OLD & 0xFFFF:#x}", f"movt ip, #{DONE_OLD >> 16:#x}", "bx ip",
        "tl_arm:", "push {r0, r1, r2, r3, lr}", *ev(ARM, 7), "pop {r0, r1, r2, r3, lr}", f"b.w #{ARM_OLD_TARGET:#x}",
        # ---- the IN-endpoint branch: the two displaced loads, everything else as it was
        "tl_collect:", "push {r0, r1, r2, ip, lr}", *ev(COLLECT, 4), "pop {r0, r1, r2, ip, lr}", "ldr r3, [r4, #4]", "bx lr" if broken == "displaced" else "ldr r7, [r3, #0x10]", "bx lr",
        # ---- r0 = event, r1 = capture register * 4. Clobbers r0..r3, ip.
        "tl_ev:", f"movw ip, #{lo:#x}", f"movt ip, #{hi:#x}",
        "ldr r2, [ip]", f"movw r3, #{MAGIC & 0xFFFF:#x}", f"movt r3, #{MAGIC >> 16:#x}", "cmp r2, r3", "bne tl_ret" if broken != "guard" else "nop",
        "ldrb r2, [ip, #4]", "movs r3, #1", "lsls r3, r0", "tst r2, r3", "beq tl_ret",
        "tst r2, #0x80", "beq tl_cap",
        "cmp r0, #1", "bne tl_chk",                   # (decimated) RX decides for the chain behind it
        "ldrb r2, [ip, #6]", "adds r2, #1", "ldrb r3, [ip, #5]", "cmp r2, r3", "ite hs", "movhs r3, #1", "movlo r3, #0", "strb r3, [ip, #7]", "it hs", "movhs r2, #0", "strb r2, [ip, #6]",
        "tl_chk:", "ldrb r3, [ip, #7]", "cbz r3, tl_ret",
        "tl_cap:", f"movw r3, #{TIMER & 0xFFFF:#x}", f"movt r3, #{TIMER >> 16:#x}", "add r3, r1", "movs r2, #1", "str r2, [r3, #0x40]", "ldr.w r2, [r3, #0x540]",
        # ---- r0 = event, r2 = timer. Append one record.
        "tl_put:", "add.w r1, ip, #12",
        "tl_again:", "ldrex r3, [r1]", f"cmp.w r3, #{0x1000 if broken == 'bound' else N:#x}", "bhs tl_full", "adds r3, #1", "strex ip, r3, [r1]", "cmp.w ip, #0", "bne tl_again",
        f"movw ip, #{lo:#x}", f"movt ip, #{hi:#x}",
        "subs r3, #1", "add.w r3, ip, r3, lsl #2", "ldr r1, [ip, #8]", "subs r1, r2, r1" if broken != "phase" else "subs r1, r1, r2", "lsls r1, r1, #24", "orr.w r1, r1, r0, lsl #16", "uxth r2, r2", "orrs r1, r2",
        f"str.w r1, [r3, #{RECORDS:#x}]", "bx lr",
        "tl_full:", "clrex", "tl_ret:", "bx lr",
        # ---- group 6 of the protocol thread: our command range, else the stock handler
        "tl_cmd:", f"movw r2, #{REPLY & 0xFFFF:#x}", f"movt r2, #{REPLY >> 16:#x}", "ldrb r3, [r2, #5]", f"cmp r3, #{CMD_START:#x}", "blo tl_stock", f"cmp r3, #{CMD_PROBE:#x}", "bls tl_ours",
        "tl_stock:", f"b.w #{CMD_OLD_TARGET:#x}",
        "tl_ours:", f"movw ip, #{lo:#x}", f"movt ip, #{hi:#x}", f"movw r1, #{TIMER & 0xFFFF:#x}", f"movt r1, #{TIMER >> 16:#x}",
        f"cmp r3, #{CMD_START:#x}", "beq tl_start", f"cmp r3, #{CMD_STOP:#x}", "beq tl_stop", f"cmp r3, #{CMD_STATUS:#x}", "beq tl_stat", f"cmp r3, #{CMD_READ:#x}", "beq tl_read",
        # probe: read only
        "tl_probe:", "push {r4, r5}", "movs r3, #0", "movs r4, #0", "mov r0, ip", f"add.w r1, ip, #{(RECORDS + N * 4) & 0xFF00:#x}", f"adds r1, #{(RECORDS + N * 4) & 0xFF:#x}" if (RECORDS + N * 4) & 0xFF else "nop",
        "tl_p1:", "ldr r5, [r0], #4", "add r3, r5", "orrs r4, r5", "cmp r0, r1", "blo tl_p1", "str.w r3, [r2, #6]", "str.w r4, [r2, #10]", "pop {r4, r5}", "bx lr",
        "tl_start:", "movs r3, #0", "str.w r3, [ip]", "str.w r3, [ip, #12]", "str.w r3, [ip, #16]", "ldrb r0, [r2, #6]", "strb.w r0, [ip, #4]", "ldrb r0, [r2, #7]", "strb.w r0, [ip, #5]", "strb.w r3, [ip, #6]", "movs r0, #1", "strb.w r0, [ip, #7]",
        f"movw r3, #{SOF_STATE & 0xFFFF:#x}", f"movt r3, #{SOF_STATE >> 16:#x}", "ldrb r3, [r3]", "cmp r3, #3", "beq tl_go",
        "str r0, [r1, #0xc]", "str r0, [r1]", "strb.w r0, [ip, #16]",
        "tl_go:", f"movw r3, #{MAGIC & 0xFFFF:#x}", f"movt r3, #{MAGIC >> 16:#x}", "str.w r3, [ip]", "bx lr",
        "tl_stop:", "movs r3, #0", "str.w r3, [ip]", "ldrb.w r3, [ip, #16]", "cbz r3, tl_s2", "movs r0, #1", "str r0, [r1, #4]", "movs r3, #0", "strb.w r3, [ip, #16]", "tl_s2:", "bx lr",
        "tl_stat:", "ldr.w r3, [ip, #12]", "str.w r3, [r2, #6]", "ldrh.w r3, [ip, #4]", "strh.w r3, [r2, #10]", "ldrb.w r3, [ip, #16]", "strb r3, [r2, #12]", "ldr.w r3, [ip]", f"movw r0, #{MAGIC & 0xFFFF:#x}", f"movt r0, #{MAGIC >> 16:#x}", "subs r3, r3, r0", "it ne", "movne r3, #1", "strb r3, [r2, #13]",
        f"movw r3, #{SOF_STATE & 0xFFFF:#x}", f"movt r3, #{SOF_STATE >> 16:#x}", "ldrb r3, [r3]", "strb r3, [r2, #14]", f"movw r3, #{RATE_CODE & 0xFFFF:#x}", f"movt r3, #{RATE_CODE >> 16:#x}", "ldrb r3, [r3]", "strb r3, [r2, #15]", "bx lr",
        "tl_read:", "ldrh.w r3, [r2, #6]", f"movw r1, #{N - READ_RECS:#x}", "cmp r3, r1", "bhi tl_bad", "add.w r3, ip, r3, lsl #2", f"adds r3, #{RECORDS:#x}", "add.w r2, r2, #8", f"movs r1, #{READ_RECS}",
        "tl_r1:", "ldr r0, [r3], #4", "str r0, [r2], #4", "subs r1, #1", "bne tl_r1", "bx lr",
        "tl_bad:", "movs r3, #0xa3", "strb r3, [r2]", "bx lr",
    ]
    if broken == "submit":
        i = L.index("tl_submit:")
        L[i + 2:i + 2] = ["movs r0, #9"]
        del L[i + 1]
        L.insert(i + 1, "push {r0, r1, r3, lr}")
        j = L.index("pop {r0, r1, r2, r3, lr}", i)
        L[j] = "pop {r0, r1, r3, lr}"
    return L


def tail_addr():
    return (ra.CAVE + len(ra.cave_bytes("sof")) + 3) & ~3


def prebuilt():
    """The stored spec: building and checking must work without an assembler (plan/09 rule 4; the tests regenerate it and compare)."""
    path = os.path.join(HERE, f"patch_spec_{PROFILE}_RAD.json")
    return json.load(open(path)) if os.path.exists(path) else None


def assemble_exact(broken=None, fresh=False):
    """The code and {label: address}: keystone gives no symbol table, so a label's address is the length of the instructions in front of it, decoded back from the assembled bytes."""
    spec = None if broken or fresh else prebuilt()
    if spec:
        return bytes.fromhex(spec["tail"]["bytes"]), {k: int(v, 16) for k, v in spec["labels"].items()}
    lines = tail_lines(broken)
    base = tail_addr()
    whole = ra.asm(lines, base)
    labels = {}
    for i, l in enumerate(lines):
        if not l.endswith(":"):
            continue
        name = l[:-1]
        labels[name] = base + _prefix_len(whole, base, sum(1 for x in lines[:i] if not x.endswith(":")))
    return whole, labels


def _prefix_len(code, base, n):
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
    cs = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
    pos = 0
    for _ in range(n):
        ins = next(cs.disasm(code[pos:pos + 4], base + pos, count=1))
        pos += ins.size
    return pos


def build(stock, broken=None, fresh=False):
    """Stock image -> (image, spec edits, appended tail, labels). fresh: from the assembler, not the stored spec."""
    img = bytearray(ra.build_image(stock, "sof"))
    b = ra.IMAGE_BASE
    spec = None if broken or fresh else prebuilt()
    if spec:
        for e in spec["edits_over_rxabssof"]:
            o, old = int(e["address"], 16) - b, bytes.fromhex(e["expected_old_bytes"])
            if bytes(img[o:o + len(old)]) != old:
                sys.exit(f"edit site {e['address']} does not hold the expected bytes")
            img[o:o + len(old)] = bytes.fromhex(e["new_bytes"])
        code = bytes.fromhex(spec["tail"]["bytes"])
        img += b"\xff" * (tail_addr() - b - len(img)) + code
        if hashlib.sha256(img).hexdigest() != spec["image_sha256"]:
            sys.exit("the image does not match the spec's hash")
        return bytes(img), spec["edits_over_rxabssof"], code, {k: int(v, 16) for k, v in spec["labels"].items()}
    code, labels = assemble_exact(broken, fresh)
    base = tail_addr()
    if base + len(code) > ra.CAVE_END:
        sys.exit("the tail overflows its page")
    t = lambda name: labels[name]
    edits = []

    def edit(addr, old, new, why):
        o = addr - b
        if bytes(img[o:o + len(old)]) != old:
            sys.exit(f"edit site {addr:#x} holds {bytes(img[o:o + len(old)]).hex()}, expected {old.hex()}")
        img[o:o + len(new)] = new
        edits.append({"address": f"0x{addr:08X}", "expected_old_bytes": old.hex(), "new_bytes": new.hex(), "reason": why})

    hook_new = ra.asm([f"movw ip, #{(t('tl_disp') | 1) & 0xFFFF:#x}", f"movt ip, #{(t('tl_disp') | 1) >> 16:#x}", "blx ip", "nop", "nop", "nop"], ra.HOOK)
    edit(ra.HOOK, bytes(img[ra.HOOK - b:ra.HOOK - b + 16]), hook_new, "dispatcher hook: through the timestamp to the abs function")
    edit(ISR_SOF_SITE, bytes(img[ISR_SOF_SITE - b:ISR_SOF_SITE - b + 4]), ra.bl_bytes(ISR_SOF_SITE, t("tl_sof")), "SOF interrupt: the SOF capture, then the last-SOF word")
    rx_new = bytes.fromhex("dff804f0" "00bf" "00bf") + struct.pack("<I", t("tl_rx") | 1)     # ldr.w pc, [pc, #4]; nop; nop; .word tl_rx
    edit(SITE_RX, SITE_RX_OLD, rx_new, "EGU trigger in the radio interrupt: through the timestamp; the code behind it does the EGU write")
    edit(SITE_SUBMIT, struct.pack("<I", SUBMIT_OLD), struct.pack("<I", t("tl_submit") | 1), "veneer literal: report_submit -> HID write goes through the timestamp")
    edit(SITE_DONE, struct.pack("<I", DONE_OLD), struct.pack("<I", t("tl_done") | 1), "veneer literal: hid_in_complete goes through the timestamp")
    edit(SITE_ARM, ra.bl_bytes(SITE_ARM, ARM_OLD_TARGET), ra.bl_bytes(SITE_ARM, t("tl_arm")), "dwc2 thread: the endpoint-arm call goes through the timestamp")
    edit(SITE_COLLECT, COLLECT_OLD, ra.bl_bytes(SITE_COLLECT, t("tl_collect")), "USB interrupt, IN-endpoint branch: timestamp plus the two displaced loads")
    edit(SITE_CMD, ra.bl_bytes(SITE_CMD, CMD_OLD_TARGET), ra.bl_bytes(SITE_CMD, t("tl_cmd")), "protocol thread, group 6: the log commands, else the stock handler")
    img += b"\xff" * (base - b - len(img))
    img += code
    return bytes(img), edits, code, labels


def spec_for(stock):
    img, edits, code, labels = build(stock, fresh=True)
    return {"profile": PROFILE + "_RAD", "image_base": f"0x{ra.IMAGE_BASE:08X}", "stock_sha256": ra.STOCK_SHA, "mode": "timelog", "base": "RXABSSOF",
            "edits_over_rxabssof": edits, "tail": {"address": f"0x{tail_addr():08X}", "bytes": code.hex(), "length": len(code)},
            "image_sha256": hashlib.sha256(img).hexdigest(), "image_length": len(img), "block": f"0x{BLOCK:08X}", "labels": {k: hex(v) for k, v in labels.items()}}


# ------------------------------------------------------------------------------------------------ reference model
class Model:
    """What the log must hold."""

    def __init__(self):
        self.mask = self.div = self.count = self.open = 0
        self.on = False
        self.recs = []
        self.last = 0

    def start(self, mask, div):
        self.mask, self.div, self.count, self.open, self.on, self.recs = mask, div, 0, 1, True, []

    def stop(self):
        self.on = False

    def ev(self, typ, t):
        if not self.on:
            return
        if typ == SOF:
            self.last = t
            if not self.mask & 1:
                return
        elif not self.mask >> typ & 1:
            return
        elif self.mask & MASK_GROUP:
            if typ == RX:
                self.count = (self.count + 1) & 0xFF
                self.open = 1 if self.count >= self.div else 0
                if self.open:
                    self.count = 0
            if not self.open:
                return
        if len(self.recs) < N:
            self.recs.append((t & 0xFFFF) | typ << 16 | ((t - self.last) & 0xFF) << 24 if typ != SOF else (t & 0xFFFF) | SOF << 16)


def decode_record(w):
    return w & 0xFFFF, (w >> 16) & 0xFF, (w >> 24) & 0xFF


# ------------------------------------------------------------------------------------------------ the checker
class Emu:
    """The patched image with the RAM block at its run address and peripherals as memory; the timer's capture tasks copy a counter into the CC register."""

    def __init__(self, img):
        from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_MEM_WRITE
        self.uc = uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        uc.mem_map(ra.IMAGE_BASE & ~0xFFF, 0x20000)
        uc.mem_write(ra.IMAGE_BASE, img)
        uc.mem_map(0x23000000, 0x40000)
        uc.mem_map(0x50000000, 0x10000000)
        uc.mem_write(0x230007A0, img[0x0E0C44BC - ra.IMAGE_BASE:0x0E0C44BC - ra.IMAGE_BASE + 0x3B48])
        self.t, self.writes, self.guard = 0, [], False
        uc.hook_add(UC_HOOK_MEM_WRITE, self._write)
        uc.mem_write(0x2303F000, b"\x00\xbf\x00\xbf")

    def _write(self, uc, access, addr, size, value, _):
        if TIMER + 0x40 <= addr < TIMER + 0x60 and size == 4 and value == 1:
            uc.mem_write(TIMER + 0x540 + (addr - TIMER - 0x40), struct.pack("<I", self.t))
        if self.guard:
            from unicorn.arm_const import UC_ARM_REG_PC
            self.writes.append((uc.reg_read(UC_ARM_REG_PC), addr, size))

    def rw(self, a):
        return struct.unpack("<I", self.uc.mem_read(a, 4))[0]

    def ww(self, a, v):
        self.uc.mem_write(a, struct.pack("<I", v & 0xFFFFFFFF))

    def call(self, fn, regs=None, count=6000):
        import unicorn.arm_const as C
        self.uc.reg_write(C.UC_ARM_REG_SP, 0x2303E000)
        self.uc.reg_write(C.UC_ARM_REG_LR, 0x2303F001)
        for k, v in (regs or {}).items():
            self.uc.reg_write(getattr(C, "UC_ARM_REG_" + k.upper()), v)
        self.uc.emu_start(fn | 1, 0x2303F000, count=count)

    def regs(self):
        import unicorn.arm_const as C
        return {r: self.uc.reg_read(getattr(C, "UC_ARM_REG_" + r.upper())) for r in ("r0", "r1", "r2", "r3", "r4", "r5", "r6", "r7", "r8", "sb", "sl", "fp", "ip", "sp", "lr")}

    def cmd(self, c, *args):
        self.uc.mem_write(REPLY, bytes(64))
        self.uc.mem_write(REPLY, bytes([0xA0, 0, 0, len(args), CMD_GROUP, c, *args]))
        self.call(self.labels["tl_cmd"], count=200000)
        return bytes(self.uc.mem_read(REPLY, 64))


def fire(e, labels, typ):
    """One event through its real entry point: the instruction the stock path reaches, so the edit at the site is exercised too."""
    if typ == SOF:
        e.call(labels["tl_sof"], regs={"r4": 0x23020000})
    elif typ == RX:
        e.call(0x23000FEC)
    elif typ == DISP:
        e.call(labels["tl_disp"], regs={"r0": 1})
    elif typ == SUBMIT:
        e.call(0x230026B8, regs={"r0": 0x23020100, "r1": 8, "r2": 0x23005DC8})
    elif typ == ARM:
        e.call(labels["tl_arm"], regs={"r0": 0x23020200, "r1": 0x23020300})
    elif typ == COLLECT:
        e.call(labels["tl_collect"], regs={"r4": 0x23020000})
    elif typ == DONE:
        e.call(0x0E0C31B8)


def prepare(e):
    """Stubs at the addresses the hooks hand on to; the dev struct for the SOF and IN branches."""
    for a in (0x0E0BFF3C, 0x23000838, 0x0E0C0CF4, ra.CAVE, 0x0E0B29B0):
        e.uc.mem_write(a, bytes.fromhex("7047"))      # bx lr
    e.ww(0x23020000 + 0x04, 0x23020400)
    e.ww(0x23020400 + 0x10, 0x23020500)
    e.ww(0x23020000 + 0x10, 0x23020600)


def check(args, img, spec_edits=None, verbose=True):
    fails = []
    F = fails.append
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
    code, labels = assemble_exact()
    base_rx = ra.build_image(open_stock(args.stock), "sof")
    tail = tail_addr()
    # 1. bytes: differs from RXABSSOF only at the sites, the gap is erased flash, the tail is the generator's
    sites = [(ra.HOOK, 16), (ISR_SOF_SITE, 4), (SITE_RX, 12), (SITE_SUBMIT, 4), (SITE_DONE, 4), (SITE_ARM, 4), (SITE_COLLECT, 4), (SITE_CMD, 4)]
    for i in range(min(len(base_rx), len(img))):
        if img[i] != base_rx[i] and not any(a - ra.IMAGE_BASE <= i < a - ra.IMAGE_BASE + n for a, n in sites):
            F(f"differs from RXABSSOF outside the edit sites at {ra.IMAGE_BASE + i:#x}")
            break
    if img[len(base_rx):tail - ra.IMAGE_BASE] != b"\xff" * (tail - ra.IMAGE_BASE - len(base_rx)):
        F("the gap before the tail is not 0xFF")
    if img[tail - ra.IMAGE_BASE:] != code and not getattr(args, "mutant", False):
        F("the tail differs from the generator's")
    if tail + len(code) > ra.CAVE_END:
        F("the tail leaves its page")
    # 2. the tail's branches stay inside it or go to a listed target
    cs = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
    ok_targets = {ra.sof_addr(), ra.CAVE, ARM_OLD_TARGET, CMD_OLD_TARGET}
    for i in cs.disasm(img[tail - ra.IMAGE_BASE:], tail):
        if i.mnemonic in ("bl", "b.w", "b", "beq", "bne", "bhs", "blo", "bls", "bhi", "cbz", "cbnz") and "#" in i.op_str:
            t = int(i.op_str.split("#")[1], 16)
            if not (tail <= t < tail + len(code) or t in ok_targets):
                F(f"branch at {i.address:#x} to {t:#x}")
        if i.mnemonic in ("blx",):
            F(f"unexpected {i.mnemonic} at {i.address:#x}")
    # 3. disabled: every hook equals RXABSSOF: registers and memory, whatever the block's garbage says
    rng = random.Random(3)
    n = 0
    e = Emu(img)
    e.labels = labels
    prepare(e)
    for typ in range(7):
        for garbage in (0, 0xFFFFFFFF, MAGIC ^ 1, rng.getrandbits(32)):
            e.ww(BLOCK, garbage)
            e.ww(BLOCK + 4, 0xFFFFFFFF)
            e.ww(BLOCK + 12, 0)
            before = bytes(e.uc.mem_read(BLOCK, 0x4000))
            e.guard = True
            e.writes.clear()
            fire(e, labels, typ)
            e.guard = False
            n += 1
            for pc, a, sz in e.writes:
                if not (0x2303D000 <= a < 0x2303E000 or a == EGU_TASK or a in (TIMER + ra.SOF_CC2, TIMER + ra.SOF_CAPTURE1)):
                    F(f"disabled event {NAMES[typ]}: write to {a:#x} at {pc:#x}")
            if bytes(e.uc.mem_read(BLOCK, 0x4000)) != before:
                F(f"disabled event {NAMES[typ]}: the block changed")
    # 4. register preservation at each hook, enabled and disabled
    for en in (False, True):
        e.ww(BLOCK, MAGIC if en else 0)
        e.ww(BLOCK + 4, 0x7F)
        e.ww(BLOCK + 12, 0)
        for typ, keep in ((RX, ("r0", "r1", "r4", "r5", "r6", "r7", "r8", "ip")), (COLLECT, ("r0", "r1", "r2", "r4", "r5", "r6", "r8", "ip")), (SOF, ("r0", "r1", "r4", "r5", "r6", "r7", "r8")),
                          (DISP, ("r0", "r1", "r2", "r3", "r4", "r5")), (ARM, ("r0", "r1", "r4", "r5"))):
            import unicorn.arm_const as C
            init = {"r0": 0x10101010, "r1": 0x11111111, "r2": 0x12121212, "r3": 0x13131313, "r4": 0x23020000, "r5": 0x15151515, "r6": 0x16161616, "r7": 0x17171717, "r8": 0x18181818, "ip": 0x1C1C1C1C}
            entry = {RX: 0x23000FEC, COLLECT: labels["tl_collect"], SOF: labels["tl_sof"], DISP: labels["tl_disp"], ARM: labels["tl_arm"]}[typ]
            e.call(entry, regs=init)
            got = e.regs()
            n += 1
            for k in keep:
                if got[k] != init[k]:
                    F(f"event {NAMES[typ]} (enabled {en}): {k} = {got[k]:#x}, want {init[k]:#x}")
            if got["sp"] != 0x2303E000:
                F(f"event {NAMES[typ]}: sp {got['sp']:#x}")
            if typ == RX and (got["r2"], got["r3"]) != (1, EGU_TASK):
                F(f"RX exit registers r2 {got['r2']:#x} r3 {got['r3']:#x}")
            if typ == RX and e.rw(EGU_TASK) != 1:
                F("RX: the EGU task was not written")
            if typ == COLLECT and (got["r3"], got["r7"]) != (0x23020400, 0x23020500):
                F(f"COLLECT displaced loads: r3 {got['r3']:#x} r7 {got['r7']:#x}")
            if typ == SOF and (got["r3"], got["r2"]) != (5, 0x23020600):
                F(f"SOF exit registers: r3 {got['r3']:#x} r2 {got['r2']:#x}")
            e.ww(EGU_TASK, 0)
    # 5. enabled: random event streams against the model, under the write guard
    for trial in range(60):
        e2 = Emu(img)
        e2.labels = labels
        prepare(e2)
        m = Model()
        mask = rng.choice((MASK_DEFAULT, 0x7F, 0x7F | MASK_GROUP, MASK_DEFAULT | MASK_GROUP, 1 << RX, (1 << RX) | (1 << COLLECT) | MASK_GROUP))
        div = rng.choice((1, 2, 3, 64)) if mask & MASK_GROUP else 1
        e2.uc.mem_write(SOF_STATE, b"\x03" if trial % 2 else b"\x00")
        e2.cmd(CMD_START, mask, div)
        m.start(mask, div)
        started = e2.rw(TIMER + 0x0C) if not trial % 2 else 0
        if (not trial % 2) and (started != 1 or e2.rw(TIMER) != 1):
            F("start did not clear and run the stopped timer")
        if trial % 2 and (e2.rw(TIMER + 0x0C) or e2.rw(TIMER)):
            F("start touched the timer the SOF state machine owns")
        t = rng.getrandbits(20)
        e2.guard = True
        for k in range(rng.randrange(40, 200)):
            typ = rng.randrange(7)
            t += rng.randrange(1, 40)
            e2.t = t
            e2.writes.clear()
            fire(e2, labels, typ)
            m.ev(typ, t)
            n += 1
            for pc, a, sz in e2.writes:
                okb = BLOCK <= a < BLOCK + 0x4000
                okt = a in ((TIMER + 0x40 + 4 * CAPTURE[typ],) + ((TIMER + ra.SOF_CC2,) if typ == SOF else ()))   # each context has its own capture register
                if not (okb or okt or 0x2303D000 <= a < 0x2303E000 or a == EGU_TASK):
                    F(f"write guard: {NAMES[typ]} wrote {a:#x} at {pc:#x}")
        e2.guard = False
        got = [e2.rw(BLOCK + RECORDS + 4 * i) for i in range(e2.rw(BLOCK + 12))]
        if got != m.recs:
            at = next((i for i, (x, y) in enumerate(zip(got, m.recs)) if x != y), min(len(got), len(m.recs)))
            F(f"records differ (mask {mask:#x} div {div}, {len(got)} vs {len(m.recs)}) at {at}: {got[at:at + 2]} vs {m.recs[at:at + 2]}")
        # status, read, stop
        st = e2.cmd(CMD_STATUS)
        if struct.unpack_from("<I", st, 6)[0] != len(m.recs) or st[10] != mask or st[11] != div or st[13] != 0:
            F(f"status {st[:16].hex()}")
        rd = e2.cmd(CMD_READ, 0, 0)
        if list(struct.unpack_from(f"<{READ_RECS}I", rd, 8))[:min(READ_RECS, len(got))] != got[:READ_RECS]:
            F("read of the first records differs")
        e2.cmd(CMD_STOP)
        if not trial % 2 and e2.rw(TIMER + 4) != 1:
            F("stop did not stop the timer it started")
        if trial % 2 and e2.rw(TIMER + 4):
            F("stop touched the SOF state machine's timer")
        nrec = e2.rw(BLOCK + 12)
        fire(e2, labels, RX)
        if e2.rw(BLOCK + 12) != nrec:
            F("records after stop")
    # 6. the bound: never past the block; a read past the end is refused
    e = Emu(img)
    e.labels = labels
    prepare(e)
    e.ww(BLOCK + 0x4000, 0xA5A5A5A5)
    e.cmd(CMD_START, MASK_DEFAULT, 1)
    e.ww(BLOCK + 12, N - 2)
    for k in range(6):
        fire(e, labels, RX)
    if e.rw(BLOCK + 12) != N or e.rw(BLOCK + 0x4000) != 0xA5A5A5A5:
        F(f"the bound: index {e.rw(BLOCK + 12)}, guard word {e.rw(BLOCK + 0x4000):#x}")
    if e.cmd(CMD_READ, (N & 0xFF), N >> 8)[0] != 0xA3:
        F("a read past the end was not refused")
    # 7. probe is read only and adds the block; the stock commands still reach the stock handler
    e = Emu(img)
    e.labels = labels
    prepare(e)
    e.uc.mem_write(0x0E0B29B0, bytes.fromhex("4ff0ff33" "7047"))
    words = [rng.getrandbits(32) for _ in range((RECORDS + N * 4) // 4)]
    e.uc.mem_write(BLOCK, struct.pack(f"<{len(words)}I", *words))
    before = bytes(e.uc.mem_read(BLOCK, 0x4000))
    r = e.cmd(CMD_PROBE)
    if struct.unpack_from("<I", r, 6)[0] != sum(words) & 0xFFFFFFFF:
        F("probe sum")
    orr = 0
    for w in words:
        orr |= w
    if struct.unpack_from("<I", r, 10)[0] != orr:
        F("probe or")
    if bytes(e.uc.mem_read(BLOCK, 0x4000)) != before:
        F("probe changed the block")
    for c in (0x00, 0x80, 0x5F, 0x65, 0x7F):
        e.uc.mem_write(REPLY, bytes(64))
        e.uc.mem_write(REPLY + 5, bytes([c]))
        e.call(labels["tl_cmd"], regs={"r3": 0})
        if e.regs()["r3"] != 0xFFFFFFFF:
            F(f"cmd {c:#x} did not reach the stock handler")
    # 8. the literal and bl edits lead where they should
    o = lambda a: a - ra.IMAGE_BASE
    if struct.unpack_from("<I", img, o(SITE_SUBMIT))[0] != labels["tl_submit"] | 1 or struct.unpack_from("<I", img, o(SITE_DONE))[0] != labels["tl_done"] | 1:
        F("veneer literals")
    if img[o(SITE_ARM):o(SITE_ARM) + 4] != ra.bl_bytes(SITE_ARM, labels["tl_arm"]) or img[o(SITE_CMD):o(SITE_CMD) + 4] != ra.bl_bytes(SITE_CMD, labels["tl_cmd"]):
        F("bl sites")
    if verbose:
        print(f"RXTIMELOG: {n} cases through the hooks, against the model; code {len(code)} bytes at {tail:#x}, block {BLOCK:#x}")
        for f in fails[:20]:
            print("FAIL:", f)
        print("RESULT:", "PASS" if not fails else f"FAIL ({len(fails)})")
    return fails


def open_stock(path):
    import ko1_flash
    return ko1_flash.load_hex(path)[1]


def cmd_mutations(args):
    bad = 0
    args.mutant = True
    for name in BROKEN:
        img = build(open_stock(args.stock), name)[0]
        try:
            fails = check(args, img, verbose=False)
        except Exception as e:                        # a mutant that crashes the emulated code has failed too
            fails = [f"emulation stopped: {e}"]
        print(f"mutation {name:10s}: {len(fails):4d} failures" + ("" if fails else "   <- NOT CAUGHT"))
        bad += not fails
    return bad


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("spec")
    p.add_argument("stock")
    p.add_argument("-o", "--output")
    p = sub.add_parser("build")
    p.add_argument("stock")
    p.add_argument("-o", "--output")
    p.add_argument("--broken", choices=BROKEN)
    p = sub.add_parser("check")
    p.add_argument("stock")
    p.add_argument("patched")
    p.add_argument("--mutations", action="store_true")
    a = ap.parse_args(argv)
    stock = open_stock(a.stock)
    if a.cmd == "spec":
        out = a.output or os.path.join(HERE, f"patch_spec_{PROFILE}_RAD.json")
        open(out, "w").write(json.dumps(spec_for(stock), indent=1) + "\n")
        print("wrote", out)
        return 0
    if a.cmd == "build":
        import ko1_flash
        img = build(stock, a.broken)[0]
        out = a.output or f"patched_{PROFILE}_RAD.hex"
        ko1_flash.write_hex(out, ra.IMAGE_BASE, img)
        print(f"wrote {out}  sha256 {hashlib.sha256(img).hexdigest()}  ({len(img)} bytes)")
        return 0
    img = open_stock(a.patched)
    fails = check(a, img)
    if a.mutations:
        fails = fails or cmd_mutations(a)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
