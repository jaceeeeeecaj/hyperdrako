#!/usr/bin/env python3
"""rx_coalesce_patch.py -- the dongle merges a new motion report into the last QUEUED HID report (never the one in flight), so a backlog after a missed
host poll stops growing (AGENT_TASK_rx_abs_correctness.md, 3 C).

    rx_coalesce_patch.py spec  IN.hex -o SPEC.json         # IN.hex: the stock dongle radio core or any patched one (not already carrying this)
    rx_coalesce_patch.py check IN.hex OUT.hex [--mutations]
    rx_coalesce_patch.py asm                               # the stored stub body against the assembler (needs keystone)
    rx_coalesce_patch.py backlog IN.hex                    # stock against coalesce on a host stall, on the real code

The path (V, out/analysis/dongle_flow.md and this file's checks): the dispatcher hands each motion frame on as an 8-byte entry {buttons, wheel s8, dx s16,
dy s16, 0, 0}; the cooperative consumer hid_msg_consumer (0x23000998) puts it into HID ring 2 (0x23005DDC + 2 * 0x280: 25 entries of 25 bytes, init
0x0E0B2220) through report_builder(2) and submits the oldest entry when the endpoint is idle. The entry stays in the ring while it is on the bus;
hid_in_complete (usbd, cooperative) pops it when the host has collected it and submits the next. So the ring's oldest entry is the one in flight, and
every newer one waits a full poll per entry ahead of it. Nothing else touches ring 2 (V: the other report_builder caller 0x0E0B1DF8 builds types 5 and 7,
ring 4; the flash veneers to peek/pop are used for ring 4 only); both threads are cooperative, so a merge cannot interleave with a pop.

The change: the 14 bytes of the consumer's type-2 case (0x230009CE: flag 0x230080B9 = 1, report_builder(2, msg + 6)) become movw/movt/blx to a stub
appended behind the image end. The stub sets the flag as before, then merges the new entry into the NEWEST ring-2 entry when all of these hold:
    the ring holds two entries or more (the newest is not the oldest, so it is not in flight and not about to be submitted);
    the newest entry is a motion report (length 16, kind 3);
    the button bits are equal (a button edge always gets its own report), bytes 6..7 are 0 in both;
    wheel (int8), dx and dy (int16) sums all fit (otherwise the report is queued as stock does).
A merge adds wheel, dx and dy into that entry and makes the wake call report_builder makes after a put (0x0E0B1DCC). Anything else goes to report_builder
unchanged. So with the host polling on time (ring depth 0..1) every byte equals stock; counts are never lost or duplicated (a sum that does not fit is not
merged); in stock a full ring (25) DROPS reports, here a mergeable report is never dropped.
Status (plan/17 WP3, 2026-11-14): a 24-byte block at 0x23028060 (behind the ruler's, in the block fine and the ruler use on hardware) counts motion
reports, the ones that arrived with a report already waiting or on the bus, merges, refusals (button edge / sum too big) and the deepest ring; group 6
cmd 0x6F returns it ('C', 1, the block), chained in front of whatever handled group 6 (stock, the ruler, the probe). `ko1 cfg rxcoalesce`.
WP3 is this module: its design D1 (an accumulator closed by button edges, submitted when the endpoint frees) is exactly this merge, so no second
implementation was written. Checked bound: plain motion through host stalls never queues more than the report on the bus plus one.
Cost: about 30..40 instructions per motion message when the ring holds 0..1 entries (the common case; the counters are ~12 of them), ~80 on a merge;
consumer thread only, no interrupt.
Not proven (H): that the merge improves anything a user can feel; the ring depth after a missed poll is what the timing log (README_rxlog.md) can show.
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
import ko1_flash  # noqa: E402
import rx_relink_patch as rr  # noqa: E402

IMAGE_BASE, STOCK_LEN, PAGE_END = 0x0E0B1000, 94212, rr.PAGE_END
RAM_DELTA = 0x14F3C2E4
BLOCK_FLASH, BLOCK_RAM, BLOCK_LEN = 0x0E0C44BC, 0x230007A0, 0x3B48
SITE = 0x230009CE                                   # consumer, type-2 case (RAM address; flash = SITE - RAM_DELTA)
SITE_OLD = bytes.fromhex("01215c4b1970811d0220fff75eff")    # movs r1,#1; ldr r3,=0x230080B9; strb r1,[r3]; adds r1,r0,#6; movs r0,#2; bl report_builder
SITE_LIT, FLAG = 0x23000B44, 0x230080B9
CONSUMER, IN_COMPLETE, BUILDER = 0x23000998, 0x23000838, 0x23000898
RINGS, RING, RING_INIT = 0x23005DDC, 0x23005DDC + 2 * 0x280, 0x0E0B2220
RING_LITS = (0x0E0C491C, 0x0E0C4964, 0x0E0C49A0)    # ring_put / ring_peek / ring_pop literal pools: = RINGS
WAKE = 0x0E0B1DCC
CAP = 25
V_QGET, V_FREE, V_HIDAPI = 0x23002608, 0x23002688, 0x230026B8      # RAM veneers: k_queue_get, free, HID device API write
BUSY, TXBUF = 0x23006D4C, 0x23005DC8

# status block (WP3's counters; RAM behind the ruler's 0x23028040..5B, in fine's block 0x23028000..: no static reference, used on hardware by fine and the ruler)
CB, CB_LEN, CB_MAGIC = 0x23028060, 24, 0x4C414F43        # "COAL"
O_SEEN, O_MERGED, O_BEHIND, O_EDGE, O_OVF, O_MAXD = 4, 8, 12, 16, 18, 20     # u32 motion reports, u32 merged, u32 arrived with the endpoint busy, u16 refused
                                                          # (button edge / bytes 6..7 / not a motion entry), u16 refused (a sum would not fit), u8 deepest ring
SITE_CMD, STOCK_GROUP6, REPLY, CMD = 0x0E0B2E2A, 0x0E0B29B0, 0x23006D08, 0x6F           # group 6: the status (the ruler's 0x6E and the probe's 0x6D chain the same way)


def _i(r, v):
    return [f"movw {r}, #{v & 0xFFFF:#x}", f"movt {r}, #{v >> 16:#x}"]


STUB = (["push {r4, r5, r6, r7, lr}", "mov r4, r0"] + _i("r3", FLAG) + ["movs r1, #1", "strb r1, [r3]", "adds r5, r4, #6"] + _i("r6", RING) + _i("r7", CB)
        + ["ldr r0, [r7]"] + _i("r1", CB_MAGIC) + ["cmp r0, r1", "beq ci", "movs r0, #0", "str r0, [r7, #4]", "str r0, [r7, #8]", "str r0, [r7, #12]",
           "str r0, [r7, #16]", "str r0, [r7, #20]", "str r1, [r7]",
           "ci:", "ldr r0, [r7, #4]", "adds r0, #1", "str r0, [r7, #4]",
           "ldrb r0, [r6, #1]", "cmp r0, #0", "bne stock",
           "ldrb r1, [r6, #2]", "ldrb r2, [r6, #3]", "ldrb r3, [r6, #4]",
           "ldrb r0, [r6]", "cmp r0, #0", "beq dp", "mov r0, r3", "b dq",
           "dp:", "subs r0, r1, r2", "bpl dq", "add r0, r3",
           "dq:", "ldrb.w ip, [r7, #20]", "cmp r0, ip", "bls dr", "strb r0, [r7, #20]",
           "dr:", "ldr r0, [r7, #12]", "adds r0, #1", "str r0, [r7, #12]",
           "cmp r1, #0", "bne dec", "mov r1, r3", "dec:", "subs r1, #1",
           "cmp r1, r2", "beq stock",
           "movs r0, #25", "mla r7, r1, r0, r6", "adds r7, #0xc",
           "ldrb r0, [r7]", "cmp r0, #0x10", "bne edge",
           "ldrb r0, [r7, #2]", "cmp r0, #3", "bne edge",
           "adds r7, #4",
           "ldrb r0, [r7]", "ldrb r1, [r5]", "cmp r0, r1", "bne edge",
           "ldrh r0, [r7, #6]", "ldrh r1, [r5, #6]", "orrs r0, r1", "bne edge",
           "ldrsb r0, [r7, #1]", "ldrsb r1, [r5, #1]", "add r0, r1", "sxtb r1, r0", "cmp r1, r0", "bne ovf",
           "ldrsh r1, [r7, #2]", "ldrsh r2, [r5, #2]", "add r1, r2", "sxth r2, r1", "cmp r2, r1", "bne ovf",
           "ldrsh r2, [r7, #4]", "ldrsh r3, [r5, #4]", "add r2, r3", "sxth r3, r2", "cmp r3, r2", "bne ovf",
           "strb r0, [r7, #1]", "strh r1, [r7, #2]", "strh r2, [r7, #4]"] + _i("r3", CB) + ["ldr r0, [r3, #8]", "adds r0, #1", "str r0, [r3, #8]"]
        + _i("ip", WAKE | 1) + ["blx ip", "movs r0, #1", "pop {r4, r5, r6, r7, pc}",
           "edge:"] + _i("r3", CB) + ["ldrh r0, [r3, #16]", "adds r0, #1", "strh r0, [r3, #16]", "b stock",
           "ovf:"] + _i("r3", CB) + ["ldrh r0, [r3, #18]", "adds r0, #1", "strh r0, [r3, #18]",
           "stock:", "adds r1, r4, #6", "movs r0, #2", "pop.w {r4, r5, r6, r7, lr}"] + _i("ip", BUILDER | 1) + ["bx ip"])
# the status command: group 6 cmd 0x6F -> 'C', 1, the block; anything else -> the handler that was there (stock, or the ruler's / probe's stub)
CMD_STUB = (["co_cmd:"] + _i("r2", REPLY) + ["ldrb r3, [r2, #5]", f"cmp r3, #{CMD:#x}", "beq co_st", "co_go:", "nop", "nop",
            "co_st:", "movs r3, #0x43", "strb r3, [r2, #6]", "movs r3, #1", "strb r3, [r2, #7]"] + _i("r1", CB)
            + ["movs r3, #0", "co_l:", "ldrb r0, [r1, r3]", "add.w ip, r2, r3", "strb.w r0, [ip, #8]", "adds r3, #1", f"cmp r3, #{CB_LEN}", "blo co_l", "bx lr"])
STORED_HEX = "f0b5044648f2b903c2f2003301211970a51d46f2dc26c2f2003648f26007c2f20237386844f64371c4f64141884206d000207860b860f8603861786139607868013078607078002863d1b178f27833793078002801d0184602e0881a00d5184497f814c0604500d93875f8680130f860002900d11946013991424ad0192001fb00670c373878102834d1b878032831d104373878297888422cd1f888e988084328d197f9010095f90110084441b2814228d1b7f90210b5f9022011440ab28a4220d1b7f90420b5f904301a4413b2934218d178707980ba8048f26003c2f2023398680130986041f6cd5cc0f60b6ce0470120f0bd48f26003c2f20233188a0130188206e048f26003c2f20233588a01305882a11d0220bde8f04040f6990cc2f2003c6047"   # (`asm` checks both against the assembler; the build needs no keystone)
STORED_CMD_HEX = "46f60852c2f2003253796f2b01d000bf00bf432393710123d37148f26001c2f202310023c85c02eb030c8cf808000133182bf7d37047"
BROKEN = ("inflight", "buttons", "nosat", "noadd", "nowake", "addr", "nomerged", "nodepth", "nocmd")


def _mutate(lines, broken):
    out = list(lines)
    if broken == "inflight":                         # merges into the oldest entry too (the one on the bus): its counts are lost at pop
        out[out.index("cmp r1, r2") + 1] = "nop"
    elif broken == "buttons":                        # merges across a button edge
        out[out.index("ldrb r1, [r5]") + 2] = "nop"
    elif broken == "nosat":                          # dx sum not range-checked
        k = out.index("sxth r2, r1")
        out[k + 2] = "nop"
    elif broken == "noadd":                          # the new dx replaces the queued one instead of adding to it
        out[out.index("add r1, r2")] = "mov r1, r2"
    elif broken == "nowake":
        out[out.index("blx ip")] = "nop"
    elif broken == "addr":                           # ring 4 instead of ring 2
        out = [x.replace(f"#{RING & 0xFFFF:#x}", f"#{(RINGS + 4 * 0x280) & 0xFFFF:#x}") for x in out]
    elif broken == "nomerged":                       # the merge is not counted
        k = out.index("ldr r0, [r3, #8]")
        out[k + 2] = "nop"
    elif broken == "nodepth":                        # the deepest ring is not kept
        out[out.index("strb r0, [r7, #20]")] = "nop"
    elif broken == "nocmd":                          # the status command answers another code
        out = [x.replace(f"#{CMD:#x}", f"#{CMD + 1:#x}") for x in out]
    return out


def ks_asm(lines, addr=0x0E0C8800):
    from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB
    return bytes(Ks(KS_ARCH_ARM, KS_MODE_THUMB).asm("\n".join(lines), addr)[0])


def body(broken=None):
    """-> (consumer stub, command stub, offset of the command stub's far-branch slot). The command stub follows the consumer stub (16-byte aligned)."""
    if broken is None and STORED_HEX:
        main, cmd = bytes.fromhex(STORED_HEX), bytes.fromhex(STORED_CMD_HEX)
    else:
        main = ks_asm(_mutate(STUB, None if broken == "nocmd" else broken))
        cmd = ks_asm(_mutate(CMD_STUB, broken if broken == "nocmd" else None))
    return main, cmd, _slot(cmd)


def _slot(cmd):
    """Offset of the `nop; nop` slot in the command stub (the b.w to the old handler goes there)."""
    k = cmd.find(bytes.fromhex("00bf00bf"))
    if k < 0:
        raise SystemExit("command stub: no far-branch slot")
    return k


def _bl(src, dst):
    b = rr.enc_bw(src, dst)
    return b[:2] + struct.pack("<H", struct.unpack("<H", b[2:])[0] | 0x4000)


def _bl_target(d, a):
    hw1, hw2 = struct.unpack("<HH", _rd(d, a, 4))
    return rr.bl_target(hw1, hw2, a) if hw2 & 0xD000 == 0xD000 else None


def enc_movw_movt(rd, value):
    def one(op, imm16):
        i, imm4, imm3, imm8 = (imm16 >> 11) & 1, imm16 >> 12, (imm16 >> 8) & 7, imm16 & 0xFF
        return struct.pack("<HH", op | (i << 10) | imm4, (imm3 << 12) | (rd << 8) | imm8)
    return one(0xF240, value & 0xFFFF) + one(0xF2C0, value >> 16)


def site_bytes(at):
    return enc_movw_movt(12, at | 1) + bytes.fromhex("e047") + bytes.fromhex("00bf00bf")      # movw/movt ip; blx ip; nop; nop


def _rd(data, a, n):
    return bytes(data[a - IMAGE_BASE:a - IMAGE_BASE + n])


def _ram(a):
    return a - RAM_DELTA


def load(path):
    base, img = ko1_flash.load_hex(path)
    if base != IMAGE_BASE:
        raise SystemExit(f"{path}: not a dongle radio core (base {base:#x})")
    return bytes(img)


def locate(data):
    """-> dict(at). Refuses anything it does not recognise."""
    if len(data) < STOCK_LEN:
        raise SystemExit("not a dongle radio core (too short)")
    cur = _rd(data, _ram(SITE), len(SITE_OLD))
    if cur != SITE_OLD:
        if cur[8:] == site_bytes(0)[8:]:
            raise SystemExit("already carries coalesce (the consumer's type-2 case is a call into the tail)")
        raise SystemExit(f"the consumer's type-2 case is not stock ({cur.hex()})")
    if struct.unpack("<I", _rd(data, _ram(SITE_LIT), 4))[0] != FLAG:
        raise SystemExit("the type-2 case's literal is not the flag 0x230080B9")
    if any(struct.unpack("<I", _rd(data, a, 4))[0] != RINGS for a in RING_LITS):
        raise SystemExit("the ring functions do not use the ring array 0x23005DDC")
    if _rd(data, RING_INIT, 0x18) != bytes.fromhex("4ff420734ff480715843034bc218195041f6191393807047"):
        raise SystemExit("the ring init 0x0E0B2220 is not stock (capacity 25, entry 25)")
    cmd_old = _bl_target(data, SITE_CMD)
    if cmd_old is None or not (cmd_old == STOCK_GROUP6 or 0x0E0C8000 <= cmd_old < PAGE_END):
        raise SystemExit(f"the group-6 call at {SITE_CMD:#x} goes to {cmd_old}, not stock's handler or a chained stub")
    return dict(at=(IMAGE_BASE + len(data) + 15) & ~15, cmd_old=cmd_old)


def stub(loc, broken=None):
    """The appended bytes: the consumer stub, 0xFF to 16-byte alignment, the command stub with its b.w to the old group-6 handler."""
    main, cmd, slot = body(broken)
    pad = (-len(main)) % 16
    loc["cmd_at"] = loc["at"] + len(main) + pad
    cmd = bytearray(cmd)
    cmd[slot:slot + 4] = rr.enc_bw(loc["cmd_at"] + slot, loc["cmd_old"])
    return main + b"\xff" * pad + bytes(cmd)


def edits(data, loc):
    if "cmd_at" not in loc:
        stub(loc)
    return [(_ram(SITE), SITE_OLD, site_bytes(loc["at"]), "consumer type-2 case: coalesce stub (merge into the newest queued report, else report_builder)"),
            (SITE_CMD, _rd(data, SITE_CMD, 4), _bl(SITE_CMD, loc["cmd_at"]), f"protocol thread, group 6: the coalesce status (cmd {CMD:#x}), then the old handler")]


def build(data, broken=None):
    loc = locate(data)
    s = stub(loc, broken)
    if loc["at"] + len(s) > PAGE_END:
        raise SystemExit(f"no room for the coalesce stub below {PAGE_END:#x}")
    img = bytearray(data)
    for a, _, new, _ in edits(data, loc):
        img[a - IMAGE_BASE:a - IMAGE_BASE + len(new)] = new
    img += b"\xff" * (loc["at"] - IMAGE_BASE - len(img)) + s
    return bytes(img), loc, s


def make_spec(path):
    data = load(path)
    loc = locate(data)
    s = stub(loc)
    if loc["at"] + len(s) > PAGE_END:
        raise SystemExit(f"{path}: no room for the coalesce stub below {PAGE_END:#x}")
    return {"profile": "COALESCE", "image_base": f"0x{IMAGE_BASE:08X}", "stock_sha256": hashlib.sha256(open(path, "rb").read()).hexdigest(), "mode": "pass",
            "image_length": len(data),
            "edits": [{"address": f"0x{a:08X}", "expected_old_bytes": o.hex(), "new_bytes": n.hex(), "reason": r} for a, o, n, r in edits(data, loc)],
            "appended": [{"address": f"0x{loc['at']:08X}", "bytes": s.hex(), "length": len(s)}]}


# ------------------------------------------------------------------------------------------------ reference model
class Model:
    """The ring, the busy flag and the two threads as the stock code runs them (V), with or without the merge."""

    def __init__(self, merge):
        self.merge, self.ring, self.busy, self.sent, self.wakes, self.dropped = merge, [], False, [], 0, 0
        self.c = {"seen": 0, "merged": 0, "behind": 0, "edge": 0, "ovf": 0, "maxd": 0}

    @staticmethod
    def mergeable(old, new):
        if old[0] != new[0] or old[6:8] != b"\0\0" or new[6:8] != b"\0\0":
            return None
        w = struct.unpack_from("<b", old, 1)[0] + struct.unpack_from("<b", new, 1)[0]
        x = struct.unpack_from("<h", old, 2)[0] + struct.unpack_from("<h", new, 2)[0]
        y = struct.unpack_from("<h", old, 4)[0] + struct.unpack_from("<h", new, 4)[0]
        if not (-128 <= w < 128 and -32768 <= x < 32768 and -32768 <= y < 32768):
            return None
        return bytes([old[0]]) + struct.pack("<bhh", w, x, y) + b"\0\0"

    def report(self, rep):
        m = None
        if self.merge:
            c = self.c
            c["seen"] += 1
            if self.ring:
                c["maxd"] = max(c["maxd"], len(self.ring))
                c["behind"] += 1
                if len(self.ring) >= 2:
                    old = self.ring[-1]
                    if old[0] != rep[0] or old[6:8] != b"\0\0" or rep[6:8] != b"\0\0":
                        c["edge"] = (c["edge"] + 1) & 0xFFFF
                    else:
                        m = self.mergeable(old, rep)
                        if m is None:
                            c["ovf"] = (c["ovf"] + 1) & 0xFFFF
                        else:
                            c["merged"] += 1
        if m is not None:
            self.ring[-1] = m
            self.wakes += 1
        elif len(self.ring) < CAP:
            self.ring.append(rep)
            self.wakes += 1
        else:
            self.dropped += 1
        if self.ring and not self.busy:
            self.sent.append(self.ring[0])
            self.busy = True

    def poll(self):
        if not self.busy:
            return
        self.ring.pop(0)
        if self.ring:
            self.sent.append(self.ring[0])
        else:
            self.busy = False


# ------------------------------------------------------------------------------------------------ emulation
MSG = 0x23030100


class Code:
    """The real consumer, ring code and IN-complete callback of an image (Unicorn); the kernel queue, the free and the HID device write are stubbed."""

    def __init__(self, img, guard=None):
        import tempfile
        from emu_harness import Machine, profile
        p = dict(profile("dock_rad"))
        p["ram_code"] = [[f"{BLOCK_FLASH:#x}", f"{BLOCK_RAM:#x}", f"{BLOCK_LEN:#x}"]]
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "image.hex")
            ko1_flash.write_hex(path, IMAGE_BASE, img)
            self.m = Machine(p, path)
        m = self.m
        for q in (2, 4):
            m.call(RING_INIT, r0=q)
        self.sent, self.wakes, self.n = [], 0, 0
        m.stub(V_QGET, self._qget)
        m.stub(V_FREE, ret=0)
        m.stub(WAKE, self._wake)
        m.stub(V_HIDAPI, self._write)
        if guard is not None:
            m.watch_writes(0x23000000, 0x23040000, guard)

    def _qget(self, m, *_):
        self.n += 1
        return MSG if self.n == 1 else None

    def _wake(self, m, *_):
        self.wakes += 1
        return 0

    def _write(self, m, r0, r1, r2, r3):
        self.sent.append(m.mem(r2, r1 & 0xFFFF))
        return 0

    def report(self, rep):
        self.n = 0
        self.m.poke(MSG, bytes(0x18))
        self.m.poke(MSG + 4, bytes([8, 2]) + rep)
        self.m.call(CONSUMER)

    def poll(self):
        self.m.call(IN_COMPLETE)

    def ring(self):
        hdr = self.m.mem(RING, 6)
        if hdr[1]:
            return []
        n = CAP if hdr[0] else (hdr[2] - hdr[3]) % CAP
        return [self.m.mem(RING + 0xC + 25 * ((hdr[3] + k) % CAP) + 4, 8) for k in range(n)]


def rand_report(rng, buttons):
    big = rng.random() < 0.15
    lim = 32767 if big else 900
    w = rng.choice((0, 0, 0, 0, 1, -1, 2, -2, 3)) if not big else rng.randint(-128, 127)
    return bytes([buttons]) + struct.pack("<bhh", w, rng.randint(-lim, lim), rng.randint(-lim, lim)) + b"\0\0"


def trace(rng, n):
    """Random reports (button edges, large values, the odd non-zero byte 6) interleaved with host polls; stalls of 0..40 polls."""
    ev, buttons = [], 0
    while len(ev) < n:
        if rng.random() < 0.06:
            buttons ^= 1 << rng.randrange(5)
        r = rand_report(rng, buttons)
        if rng.random() < 0.02:
            r = r[:6] + bytes([rng.randrange(1, 256), 0])
        ev.append(("r", r))
        p = rng.random()
        if p < 0.55:
            ev.append(("p", None))
        elif p < 0.62:
            ev.extend([("r", rand_report(rng, buttons)) for _ in range(rng.randint(1, 40))])
        elif p < 0.7:
            ev.extend([("p", None)] * rng.randint(1, 6))
    return ev


def run(img, events, guard=None):
    c = Code(img, guard)
    for k, v in events:
        c.report(v) if k == "r" else c.poll()
    return c


def totals(reports):
    t = [0, 0, 0]
    for r in reports:
        w, x, y = struct.unpack_from("<bhh", r, 1)
        t[0] += w
        t[1] += x
        t[2] += y
    return t


def delivered(c):
    """Reports collected or still queued: the in-flight one is both in `sent` and the ring's oldest entry while the endpoint is busy."""
    ring = c.ring()
    return c.sent + (ring[1:] if ring and c.m.mem(BUSY, 1)[0] else ring)


def edges(reports):
    out = []
    for r in reports:
        if not out or out[-1] != r[0]:
            out.append(r[0])
    return out


def counters(c):
    b = c.m.mem(CB, CB_LEN)
    if struct.unpack_from("<I", b, 0)[0] != CB_MAGIC:
        return None
    return {"seen": struct.unpack_from("<I", b, O_SEEN)[0], "merged": struct.unpack_from("<I", b, O_MERGED)[0], "behind": struct.unpack_from("<I", b, O_BEHIND)[0],
            "edge": struct.unpack_from("<H", b, O_EDGE)[0], "ovf": struct.unpack_from("<H", b, O_OVF)[0], "maxd": b[O_MAXD]}


def check_cmd(out, loc, F):
    """The status command on the real code: 0x6F answers 'C', 1 and the block; any other code goes on to the old handler, untouched."""
    import tempfile
    from emu_harness import Machine, profile
    n = 0
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "image.hex")
        ko1_flash.write_hex(path, IMAGE_BASE, out)
        for code in (CMD, 0x6E, 0x6D, 0x6A, 0x01, CMD + 1):
            m = Machine(dict(profile("dock_rad")), path)
            hit = []
            m.stub(loc["cmd_old"], lambda mm, *a: (hit.append(1), 0)[1])
            blk = struct.pack("<I", CB_MAGIC) + bytes(range(1, CB_LEN - 3))
            m.poke(CB, blk)
            m.poke(REPLY, bytes([0, 0, 0, 0, 0, code]) + bytes(40))
            m.call(loc["cmd_at"])
            rep = m.mem(REPLY, 8 + CB_LEN)
            if code == CMD:
                if rep[6:8] != b"\x43\x01" or rep[8:8 + CB_LEN] != blk or hit:
                    F(f"status command: reply {rep[6:8].hex()} block {rep[8:8 + CB_LEN].hex()} (want 4301 {blk.hex()}), old handler called {len(hit)}")
            elif len(hit) != 1 or rep[6:] != bytes(len(rep) - 6):
                F(f"group-6 code {code:#x}: old handler called {len(hit)} times, reply bytes touched {rep[6:14].hex()}")
            n += 1
    if _bl_target(out, SITE_CMD) != loc["cmd_at"]:
        F("the group-6 call does not go to the status stub")
    return n


def check_image(base, out, F, quick=False, broken=None):
    """broken: the mutation the image was built with (its stub is what the bytes are compared with, so only behaviour can catch it)."""
    loc = locate(base)
    s = stub(loc, broken)
    n = 0
    sites = set()
    for a, _, new, _ in edits(base, loc):
        sites.update(range(a - IMAGE_BASE, a - IMAGE_BASE + len(new)))
        if out[a - IMAGE_BASE:a - IMAGE_BASE + len(new)] != new:
            F(f"edit at {a:#x} not applied")
    if any(out[i] != base[i] for i in range(len(base)) if i not in sites):
        F("bytes differ from the base outside the edit site")
    if out[len(base):] != b"\xff" * (loc["at"] - IMAGE_BASE - len(base)) + s:
        F("behind the base image: not 0xFF fill then exactly the stub")
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
    for i in Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS).disasm(s, loc["at"]):
        if i.mnemonic.startswith(("b", "cb")) and "#" in i.op_str and i.mnemonic not in ("bx", "blx", "bic", "bics"):
            t = int(i.op_str.split("#")[1], 16)
            if not loc["at"] <= t < loc["at"] + len(s):
                F(f"stub branch at {i.address:#x} to {t:#x}")
    # write guard: the stub writes only the flag, the newest ring-2 entry's wheel / dx / dy and its own stack
    stub_lo, stub_hi = loc["at"], loc["at"] + len(s)
    stray = []

    def guard(a, size, pc):
        if not stub_lo <= pc < stub_hi:
            return True
        if a == FLAG or 0x2302F000 <= a < 0x23030000 or CB <= a < CB + CB_LEN:
            return True
        if RING + 0xC <= a < RING + 0xC + 25 * CAP and ((a - RING - 0xC) % 25) in range(5, 10):
            return True
        stray.append((a, size, pc))
        return False
    rng = random.Random(11)
    n_merged = [0]
    # 1. host on time (ring depth 0..1): every submitted byte, the ring and the wake calls equal the base image
    for t in range(4 if quick else 12):
        ev = []
        buttons = 0
        for _ in range(60):
            if rng.random() < 0.1:
                buttons ^= 1 << rng.randrange(5)
            ev += [("r", rand_report(rng, buttons)), ("p", None)]
            if rng.random() < 0.3:
                ev += [("r", rand_report(rng, buttons)), ("p", None), ("p", None)]
        cb, co = run(base, ev), run(out, ev, guard)
        n += 1
        if cb.sent != co.sent or cb.ring() != co.ring() or cb.wakes != co.wakes:
            F(f"on-time trace {t}: differs from the base image ({len(cb.sent)} / {len(co.sent)} reports)")
        rb, ro = bytearray(cb.m.mem(0x23000000, 0x2F000)), bytearray(co.m.mem(0x23000000, 0x2F000))
        for a in list(range(SITE, SITE + len(SITE_OLD))) + list(range(CB, CB + CB_LEN)):     # the edited code's RAM-block copy; the status block
            rb[a - 0x23000000] = ro[a - 0x23000000] = 0
        if rb != ro:                                                   # (the stack, 0x2302F000.., is outside the compared range)
            F(f"on-time trace {t}: RAM differs from the base image")
    # 2. stalls and bursts: the emulated image equals the reference model; counts, button edges and the in-flight report are kept
    for t in range(6 if quick else 30):
        ev = trace(rng, 120 if quick else 300)
        cb, co = run(base, ev), run(out, ev, guard)
        mb, mo = Model(False), Model(True)
        for k, v in ev:
            (mb.report(v), mo.report(v)) if k == "r" else (mb.poll(), mo.poll())
        n += 1
        if cb.sent != mb.sent or cb.ring() != mb.ring:
            F(f"trace {t}: the base image does not match the stock model (harness)")
        if co.sent != mo.sent or co.ring() != mo.ring or co.wakes != mo.wakes:
            F(f"trace {t}: coalesce image != model ({len(co.sent)} / {len(mo.sent)} reports, ring {len(co.ring())} / {len(mo.ring)})")
        if counters(co) != mo.c:
            F(f"trace {t}: status block {counters(co)} != model {mo.c}")
        given = [v for k, v in ev if k == "r"]
        if not mo.dropped and totals(delivered(co)) != totals(given):
            F(f"trace {t}: counts not conserved")
        if not mb.dropped and edges(delivered(co)) != edges(delivered(cb)):
            F(f"trace {t}: button state sequence differs from stock")
        n_merged[0] += len(given) - len(delivered(co)) - mo.dropped
    # 3. the in-flight report is never touched: a deep stall, then every collected report equals what was on the bus when it was submitted
    ev = [("r", rand_report(rng, 0))] + [("r", rand_report(rng, 0)) for _ in range(50)] + [("p", None)] * 5
    co = run(out, ev, guard)
    n += 1
    first = [v for k, v in ev if k == "r"][0]
    if co.sent[0] != first:
        F("deep stall: the in-flight report changed")
    if totals(delivered(co)) != totals([v for k, v in ev if k == "r"]):
        F("deep stall: counts not conserved")
    if not n_merged[0]:
        F("the stall traces never merged a report (the checks above did not exercise the merge)")
    # 4. WP3's bound: plain motion (one button state, sums that fit) through host stalls of up to 40 polls never queues more than the report on the
    #    bus plus one merged report; the status block's deepest ring says the same
    for t in range(3 if quick else 8):
        b = rng.randrange(32)
        ev = []
        for _ in range(40):
            ev += [("r", bytes([b]) + struct.pack("<bhh", rng.randint(-2, 2), rng.randint(-300, 300), rng.randint(-300, 300)) + b"\0\0") for _ in range(rng.randint(1, 40))]
            ev += [("p", None)] * rng.randint(1, 3)
        cc = Code(out, guard)
        deepest = 0
        for k, v in ev:
            cc.report(v) if k == "r" else cc.poll()
            deepest = max(deepest, len(cc.ring()))
        n += 1
        if deepest > 2 or (counters(cc) or {}).get("maxd", 99) > 2:
            F(f"plain-motion stall trace {t}: ring depth reached {deepest} (status {counters(cc)}): more than the report on the bus plus one")
    if stray:
        F(f"stub wrote outside the flag, the ring-2 entry fields, the status block and its stack: {[(hex(a), z, hex(p)) for a, z, p in stray[:4]]}")
    return n + check_cmd(out, loc, F)


def backlog(img_path):
    """A host that misses 20 polls while the mouse keeps sending, then polls on time: queued depth and the age of the newest count."""
    stock = load(img_path)
    out = build(stock)[0]
    rng = random.Random(3)
    ev = []
    for _ in range(30):
        ev += [("r", rand_report(rng, 0)), ("p", None)]
    ev += [("r", rand_report(rng, 0)) for _ in range(20)]
    for _ in range(30):
        ev += [("r", rand_report(rng, 0)), ("p", None)]
    for name, img in (("stock", stock), ("coalesce", out)):
        c = run(img, ev)
        depths = []
        cc = Code(img)
        for k, v in ev:
            cc.report(v) if k == "r" else cc.poll()
            depths.append(len(cc.ring()))
        print(f"  {name:9s}: reports on the bus {len(c.sent):3d}, max ring depth {max(depths):2d}, depth at the end {depths[-1]}, counts {totals(delivered(c))}")
    return 0


def check(inp, outp, quick=False):
    base, out = load(inp), load(outp)
    fails = []
    n = check_image(base, out, fails.append, quick=quick)
    loc = locate(base)
    for f in fails[:20]:
        print("  [FAIL]", f)
    if not fails:
        print(f"  [PASS] coalesce: {n} traces on the real consumer, ring and IN-complete code; stub {len(stub(loc))} bytes at {loc['at']:#x}")
    print("RESULT:", "PASS" if not fails else "FAIL")
    return 1 if fails else 0


def mutations(inp):
    base = load(inp)
    missed = 0
    for m in BROKEN:
        img, _, _ = build(base, m)
        fails = []
        try:
            check_image(base, img, fails.append, quick=True, broken=m)
        except Exception as e:                                # a crash in emulation counts as caught
            fails.append(str(e))
        print(f"  mutation {m:8s}: {len(fails):3d} failures" + (f"   ({fails[0][:90]})" if fails else "   <- NOT CAUGHT"))
        missed += not fails
    return missed


def asm_check():
    got, cmd = ks_asm(STUB).hex(), ks_asm(CMD_STUB).hex()
    print(f"  stub: {'ok' if got == STORED_HEX else 'DIFFERS ' + got}")
    print(f"  command stub: {'ok' if cmd == STORED_CMD_HEX else 'DIFFERS ' + cmd}")
    return got != STORED_HEX or cmd != STORED_CMD_HEX


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("spec", "check", "asm", "backlog"))
    ap.add_argument("inp", nargs="?")
    ap.add_argument("out", nargs="?")
    ap.add_argument("-o", "--output")
    ap.add_argument("--mutations", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "asm":
        return 1 if asm_check() else 0
    if a.cmd == "spec":
        s = make_spec(a.inp)
        with open(a.output, "w") as f:
            json.dump(s, f, indent=1)
        print(f"wrote {a.output}: {s['edits'][-1]['reason']}")
        return 0
    if a.cmd == "backlog":
        return backlog(a.inp)
    rc = check(a.inp, a.out)
    if a.mutations:
        rc |= 1 if mutations(a.inp) else 0
    return rc


if __name__ == "__main__":
    sys.exit(main())
