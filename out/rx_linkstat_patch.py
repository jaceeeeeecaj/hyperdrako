#!/usr/bin/env python3
"""rx_linkstat_patch.py -- link counters on the dongle radio core (dongle feature `linkstat`; plan/19 T2, the first layer of the link telemetry).

    rx_linkstat_patch.py build IN.hex -o OUT.hex          # IN.hex: any dongle radio core (stock or patched), before rxspaceprobe
    rx_linkstat_patch.py check IN.hex OUT.hex [--mutations]
    rx_linkstat_patch.py asm                              # the stored code against the assembler (needs keystone)

(Not out/rx_link_patch.py: that is the mouse's `rx` dock-status feature.)

What it counts (out/analysis/link_telemetry.md has the facts it rests on, V):
  * Every received frame (the radio interrupt with EVENTS_END pending in the frame-side slot state 6), per channel bucket: the dongle's hop index
    [0x2300800A] when the table entry 0x230083C6[index] is the FREQUENCY in use, else bucket 5 ("other": search mode, a table being rewritten):
    good (CRCSTATUS 1 and RXMATCH = the link address [0x23008417]), CRC error, address mismatch; the RSSI (RSSISAMPLE, -dBm) of good frames (sum,
    best, worst) and the RSSI sum of bad ones (interference shows as errors at good RSSI, a weak link as errors at poor RSSI).
  * Per slot phase (the slot count mod 16: 2 ms at 125 us slots, the grid of the measured 2 ms loss cycle): good frames, bad frames, slot ends
    with no frame. At 4 kHz the retry slot is normally empty and an idle mouse sends nothing, so "empty" is a pattern, not a loss count.
  * Slot ends, hops (FREQUENCY changed between two received frames), the current and longest run of empty slots.
How (no edit inside stock code):
  * W44 replaces the literal 0x230019D9 that vector 44's shim (0x0E0B4AB0) calls through (at 0x0E0B4AC8): it sets SHORTS.ADDRESS_RSSISTART (bit 4;
    every running-time SHORTS write in stock is a read-modify-write of other bits, link_telemetry.md 2), counts the frame if one ended, then calls the
    stock radio interrupt with r0 = 0 as the shim does.
  * W40 replaces the literal 0x230023B5 of vector 40's shim (at 0x0E0B4AFC): at TIMER020 COMPARE[2] (the slot end the stock missed-slot logic runs on,
    0x230023B4 -> 0x230010D8) it closes the slot (empty or not), then calls the stock slot interrupt with r0 = 0.
  * Group 6 cmd 0x75 [6] = page 0..7 -> [6] 'L', [7] page, [8..40) 32 bytes of the block; another page -> [7] 0xEE. Chained like the probe.
RAM: BLOCK = 0x23028080..0x23028180 (in the 16 KiB RXTIMELOG proved, behind fine 0x00..3F, the ruler 0x40..5B and coalesce 0x60..77; conflicts with
timelog). Starts with a magic word; W44 zeroes the block when the magic is missing; W40 counts only once it is set.
Concurrency: W40 (level 0) can preempt W44 (level 1). Shared: `seen` (W44 sets it last; a slot end in between moves that frame to the next slot)
and the slot count (one aligned word). The command reads the block from the protocol thread: a page can be torn between two fields; the host reads
deltas and tolerates it.
Cost (MRAM code, counted in the check): see COST.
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

IMAGE_BASE, STOCK_LEN, PAGE_END = rr.IMAGE_BASE, rr.STOCK_LEN, rr.PAGE_END
RADIO, T020 = 0x5302C000, 0x53028000
LIT44, ISR44 = 0x0E0B4AC8, 0x230019D9                    # vector 44's shim calls [LIT44] with r0 = 0; stock: the radio interrupt (RAM)
LIT40, ISR40 = 0x0E0B4AFC, 0x230023B5                    # vector 40's shim: the slot-timer interrupt (RAM)
SLOT, ST_FRAME = 0x23006E18 + 0x189, 6                   # the slot state; 6 = the frame side (sof_servo.md)
HOP_IDX, HOP_TAB, LINK_ADDR, LINK_VARS = 0x2300800A, 0x230083C6, 0x23008417, 0x23008000
SITE_CMD, STOCK_GROUP6, REPLY, CMD = 0x0E0B2E2A, 0x0E0B29B0, 0x23006D08, 0x75
MARK, REFUSED = 0x4C, 0xEE
BLOCK, BLOCK_LEN, MAGIC, VERSION = 0x23028080, 256, 0x4B4E494C, 1   # "LINK"
O_VER, O_LASTF, O_SEEN, O_SLOTS, O_HOPS, O_RUN, O_MAXRUN = 4, 5, 6, 8, 12, 16, 18
O_BUCK, NBUCK, BUCK = 32, 6, 16                          # bucket: good u32, crc u16, addr u16, rssi_good_sum u32, best u8, worst u8, rssi_bad_sum u16
B_GOOD, B_CRC, B_ADDR, B_RSUM, B_BEST, B_WORST, B_RBAD = 0, 4, 6, 8, 12, 13, 14
O_PH, NPH, PH = 128, 16, 8                               # phase: good u16, bad u16, empty u16, (pad u16)
P_GOOD, P_BAD, P_EMPTY = 0, 2, 4
PAGES = BLOCK_LEN // 32
BROKEN = ("post", "noshort", "nostate", "nocrc", "noaddr", "nobucket", "nobest", "noworst", "nohop", "noempty", "norun", "nophase", "noseen", "noinit", "page")


def _i(r, v):
    return [f"movw {r}, #{v & 0xFFFF:#x}", f"movt {r}, #{v >> 16:#x}"]


def _inc(base, off, size, t="r3"):
    ld, st = ("ldr", "str") if size == 4 else ("ldrh", "strh")
    return [f"{ld} {t}, [{base}, #{off}]", f"adds {t}, #1", f"{st} {t}, [{base}, #{off}]"]


def w44_lines(b=None):
    """Before the stock interrupt only a snapshot (it prepares the ACK: nothing may delay it more than needed): r5 = FREQUENCY | 0x100 (a frame) |
    the hop index << 16, or 0 (not a frame); r6 = RSSISAMPLE, r7 = CRCSTATUS, r8 = RXMATCH. After it: SHORTS bit 4, then the counting.
    r4 = RADIO, r2 = the block, r1 = the bucket, r0 = the phase entry, r3 / ip scratch."""
    L = ["w44:", "push {r4, r5, r6, r7, r8, lr}"] + _i("r4", RADIO) + ["movs r5, #0", "ldr.w r3, [r4, #0x218]", "cmp r3, #1", "bne.w wc"]
    if b != "nostate":
        L += _i("r2", SLOT) + ["ldrb r3, [r2]", f"cmp r3, #{ST_FRAME}", "bne.w wc"]
    snap = (["ldr.w r5, [r4, #0x708]", "and r5, r5, #0x7f", "orr r5, r5, #0x100"] + _i("r2", HOP_IDX) + ["ldrb r3, [r2]", "orr r5, r5, r3, lsl #16",
            "ldr.w r6, [r4, #0x718]", "ldr.w r7, [r4, #0xe0c]", "ldr.w r8, [r4, #0xe10]"])
    call = ["wc:", "movs r0, #0"] + _i("r3", ISR44) + ["blx r3"]
    if b == "post":                                                          # the snapshot taken after the stock interrupt (what the scramble catches)
        L += ["movs r5, #1", "b.w wc"]
        L += call + ["cmp r5, #0", "beq.w wpz"] + snap + ["wpz:"]
    else:
        L += snap + call
    if b != "noshort":
        L += ["ldr.w r3, [r4, #0x400]", "orr r3, r3, #0x10", "str.w r3, [r4, #0x400]"]
    L += ["cmp r5, #0", "beq.w wr"] + _i("r2", BLOCK) + ["ldr r3, [r2]"] + _i("r1", MAGIC) + ["cmp r3, r1", "beq.w wi"]
    if b != "noinit":
        L += ["movs r3, #0", f"movs r0, #{BLOCK_LEN // 4}", "mov ip, r2", "wz:", "str r3, [ip], #4", "subs r0, #1", "bne.w wz", "str r1, [r2]",
              f"movs r3, #{VERSION}", f"strb r3, [r2, #{O_VER}]"]
    L += ["wi:", "and r0, r5, #0x7f"]                                            # r0 = the frame's channel
    if b != "nohop":
        L += [f"ldrb r3, [r2, #{O_LASTF}]", "cmp r3, r0", "beq.w wh", f"strb r0, [r2, #{O_LASTF}]"] + _inc("r2", O_HOPS, 4) + ["wh:"]
    if b == "nobucket":
        L += [f"movs r1, #{NBUCK - 1}"]
    else:
        L += ["lsrs r1, r5, #16", f"cmp r1, #{NBUCK - 1}", "bhs.w wo"] + _i("r3", HOP_TAB) + ["ldrb r3, [r3, r1]", "cmp r3, r0", "beq.w wb",
              "wo:", f"movs r1, #{NBUCK - 1}"]
    L += ["wb:", "add.w r1, r2, r1, lsl #4", f"adds r1, #{O_BUCK}"]
    L += ["movs r0, #0"] if b == "nophase" else [f"ldr r0, [r2, #{O_SLOTS}]", "and r0, r0, #15"]
    L += ["add.w r0, r2, r0, lsl #3", f"adds r0, #{O_PH}", "and r6, r6, #0x7f"]
    L += [] if b == "nocrc" else ["cmp r7, #1", "bne.w wcr"]
    L += [] if b == "noaddr" else _i("r3", LINK_ADDR) + ["ldrb r3, [r3]", "cmp r8, r3", "bne.w wad"]
    L += _inc("r1", B_GOOD, 4) + _inc("r0", P_GOOD, 2) + [f"ldr r3, [r1, #{B_RSUM}]", "add r3, r6", f"str r3, [r1, #{B_RSUM}]"]
    L += [] if b == "nobest" else [f"ldrb r3, [r1, #{B_BEST}]", "cbz r3, wbs", "cmp r6, r3", "bhs.w wbx", "wbs:", f"strb r6, [r1, #{B_BEST}]", "wbx:"]
    L += [] if b == "noworst" else [f"ldrb r3, [r1, #{B_WORST}]", "cmp r6, r3", "bls.w wwx", f"strb r6, [r1, #{B_WORST}]", "wwx:"]
    L += ["b.w wsn",
          "wcr:"] + _inc("r1", B_CRC, 2) + ["b.w wbad",
          "wad:"] + _inc("r1", B_ADDR, 2) + [
          "wbad:"] + _inc("r0", P_BAD, 2) + [f"ldrh r3, [r1, #{B_RBAD}]", "add r3, r6", f"strh r3, [r1, #{B_RBAD}]",
          "wsn:"] + ([] if b == "noseen" else ["movs r3, #1", f"strb r3, [r2, #{O_SEEN}]"])
    L += ["wr:", "pop {r4, r5, r6, r7, r8, pc}"]
    return L


def w40_lines(b=None):
    """r4 = TIMER020, r2 = the block, r1 = the phase entry of the slot that ends."""
    L = ["w40:", "push {r4, lr}"] + _i("r4", T020) + ["ldr.w r3, [r4, #0x148]", "cmp r3, #1", "bne.w xc"] + _i("r2", BLOCK) + ["ldr r3, [r2]"] + _i("r1", MAGIC)
    L += ["cmp r3, r1", "bne.w xc", f"ldr r3, [r2, #{O_SLOTS}]", "adds r0, r3, #1", f"str r0, [r2, #{O_SLOTS}]"]
    L += ["movs r1, #0"] if b == "nophase" else ["and r1, r3, #15"]
    L += ["add.w r1, r2, r1, lsl #3", f"adds r1, #{O_PH}", f"ldrb r0, [r2, #{O_SEEN}]", "cmp r0, #0", "bne.w xh"]
    L += [] if b == "noempty" else _inc("r1", P_EMPTY, 2)
    L += [] if b == "norun" else [f"ldrh r3, [r2, #{O_RUN}]", "adds r3, #1", f"strh r3, [r2, #{O_RUN}]", f"ldrh r0, [r2, #{O_MAXRUN}]", "cmp r3, r0", "bls.w xc",
                                  f"strh r3, [r2, #{O_MAXRUN}]"]
    L += ["b.w xc",
          "xh:", "movs r3, #0", f"strh r3, [r2, #{O_RUN}]", f"strb r3, [r2, #{O_SEEN}]",
          "xc:", "movs r0, #0"] + _i("r3", ISR40) + ["blx r3", "pop {r4, pc}"]
    return L


def cmd_lines(b=None):
    """Group 6 cmd 0x75: [6] page -> [6] 'L', [7] page, [8..40) 32 bytes: pages 0..7 the block, 8 the hop table (0x230083C6..), 9 the link variables
    (0x23008000.., the hop index at +0x0A); another page -> [7] 0xEE. Anything else -> the old handler (b.w patched in)."""
    np = PAGES + 2 + (1 if b == "page" else 0)
    return (["lc:"] + _i("r2", REPLY) + ["ldrb r3, [r2, #5]", f"cmp r3, #{CMD:#x}", "beq lgo", "nop", "nop",
            "lgo:", "push {r4, lr}", "ldrb r0, [r2, #6]", f"movs r3, #{MARK:#x}", "strb r3, [r2, #6]", f"cmp r0, #{np}", "bhs.w lbad", "strb r0, [r2, #7]",
            f"cmp r0, #{PAGES}", "beq.w lt", f"cmp r0, #{PAGES + 1}", "beq.w lv"]
            + _i("r1", BLOCK) + ["add.w r1, r1, r0, lsl #5", "b.w lcp",
               "lt:"] + _i("r1", HOP_TAB) + ["b.w lcp",
               "lv:"] + _i("r1", LINK_VARS) + [
               "lcp:", "movs r3, #0",
               "ll:", "ldrb r0, [r1, r3]", "add.w r4, r2, r3", "strb r0, [r4, #8]", "adds r3, #1", "cmp r3, #32", "blo.w ll", "pop {r4, pc}",
               "lbad:", f"movs r3, #{REFUSED:#x}", "strb r3, [r2, #7]", "pop {r4, pc}"])


FAR_AT = 14                                               # the command stub's two nops (movw, movt, ldrb, cmp, beq)
STORED = {                                               # name -> the assembled part (the build needs no keystone; `asm` checks them)
    "CMD": "46f60852c2f200325379752b01d000bf00bf10b590794c2393710a2880f02380d071082800f00b80092800f00e8048f28001c2f2023101eb401100f00ab848f2c631c2f2003100f004b848f20001c2f200310023c85c02eb030420720133202bfff4f8af10bdee23d37110bd",
    "W44": "2de9f0414cf20004c5f202340025d4f81832012b40f01b8046f6a172c2f200321378062b40f01380d4f8085705f07f0545f4807548f20a02c2f20032137845ea0345d4f81867d4f80c7ed4f8108e002041f6d913c2f200339847d4f8003443f01003c4f80034002d00f06a8048f28002c2f20232136844f64c11c4f64e318b4200f00b800023402094464cf8043b01387ff4fbaf11600123137105f07f005379834200f004805071d3680133d360290c052980f0088048f2c633c2f200335b5c834200f00180052102eb01112031906800f00f0002ebc000803006f07f06012f40f01e8048f21743c2f200331b78984540f01b800b6801330b600388013303808b6833448b600b7b13b19e4280f001800e734b7b9e4240f201804e7300f00eb88b8801338b8000f003b8cb880133cb80438801334380cb893344cb8101239371bde8f081",
    "W40": "10b548f20004c5f20234d4f84831012b40f0288048f28002c2f20232136844f64c11c4f64e318b4240f01c809368581c906003f00f0102ebc10180319079002840f00d808b8801338b80138a01331382508a834240f20680538200f003b8002313829371002042f2b533c2f20033984710bd",
}


def ks_asm(L, addr=0x0E0C8800):
    from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB
    return bytes(Ks(KS_ARCH_ARM, KS_MODE_THUMB).asm("\n".join(L), addr)[0])


PARTS = (("CMD", cmd_lines), ("W44", w44_lines), ("W40", w40_lines))


def part(name, broken=None):
    if broken is None and STORED.get(name):
        return bytes.fromhex(STORED[name])
    return ks_asm(dict(PARTS)[name](broken))


def load(path):
    base, img = ko1_flash.load_hex(path)
    if base != IMAGE_BASE:
        raise SystemExit(f"{path}: not a dongle radio core (base {base:#x})")
    return bytes(img)


def _rd(data, a, n):
    return bytes(data[a - IMAGE_BASE:a - IMAGE_BASE + n])


def _bl(src, dst):
    b = rr.enc_bw(src, dst)
    return b[:2] + struct.pack("<H", struct.unpack("<H", b[2:])[0] | 0x4000)


def locate(data):
    """-> dict(target, at): the group-6 target to chain to, where the code goes. Refuses an image whose shim literals are not stock or that has it."""
    if len(data) < STOCK_LEN:
        raise SystemExit("not a dongle radio core (too short)")
    if _rd(data, LIT44, 4) != struct.pack("<I", ISR44) or _rd(data, LIT40, 4) != struct.pack("<I", ISR40):
        raise SystemExit("the radio / slot-timer shim literals are not stock (another pass wraps them, or the image already carries linkstat)")
    hw1, hw2 = struct.unpack("<HH", _rd(data, SITE_CMD, 4))
    target = rr.bl_target(hw1, hw2, SITE_CMD)
    if target is None or hw2 & 0xD000 != 0xD000:
        raise SystemExit(f"the group-6 call at {SITE_CMD:#x} is not a bl ({_rd(data, SITE_CMD, 4).hex()})")
    if not (target == STOCK_GROUP6 or 0x0E0C8000 <= target < PAGE_END):
        raise SystemExit(f"the group-6 call goes to {target:#x}: neither the stock handler nor a tail stub")
    return dict(target=target, at=(IMAGE_BASE + len(data) + 15) & ~15)


def code(loc, broken=None):
    """-> (bytes, {name: address}): CMD (its far branch to the old group-6 handler patched in), W44, W40, each 4-aligned."""
    out, addrs = bytearray(), {}
    for name, _ in PARTS:
        while len(out) % 4:
            out += b"\x00\xbf"
        addrs[name] = loc["at"] + len(out)
        out += part(name, broken)
    c = addrs["CMD"] - loc["at"]
    if out[c + FAR_AT:c + FAR_AT + 4] != bytes.fromhex("00bf00bf"):
        raise SystemExit("the command stub's far-branch slot is not where it is expected")
    out[c + FAR_AT:c + FAR_AT + 4] = rr.enc_bw(addrs["CMD"] + FAR_AT, loc["target"])
    return bytes(out), addrs


def edits(data, addrs):
    return [(SITE_CMD, _rd(data, SITE_CMD, 4), _bl(SITE_CMD, addrs["CMD"]), f"protocol thread, group 6: the link counters (cmd {CMD:#x}), then the old handler"),
            (LIT44, _rd(data, LIT44, 4), struct.pack("<I", addrs["W44"] | 1), "vector 44's shim: W44 (count the frame) instead of the radio interrupt, which W44 calls"),
            (LIT40, _rd(data, LIT40, 4), struct.pack("<I", addrs["W40"] | 1), "vector 40's shim: W40 (close the slot) instead of the slot-timer interrupt, which W40 calls")]


def build(data, broken=None):
    loc = locate(data)
    blob, addrs = code(loc, broken)
    if loc["at"] + len(blob) > PAGE_END:
        raise SystemExit(f"no room for linkstat below {PAGE_END:#x}")
    img = bytearray(data)
    for a, _, new, _ in edits(data, addrs):
        img[a - IMAGE_BASE:a - IMAGE_BASE + len(new)] = new
    img += b"\xff" * (loc["at"] - IMAGE_BASE - len(img)) + blob
    return bytes(img), loc, addrs


# ------------------------------------------------------------------------------------------------ reference model (the block, byte for byte)
class Model:
    def __init__(self, block=None):
        self.b = bytearray(block if block is not None else bytes(BLOCK_LEN))

    def _g(self, off, n):
        return int.from_bytes(self.b[off:off + n], "little")

    def _s(self, off, n, v):
        self.b[off:off + n] = (v & (2 ** (8 * n) - 1)).to_bytes(n, "little")

    def _add(self, off, n, v=1):
        self._s(off, n, self._g(off, n) + v)

    def ok(self):
        return self._g(0, 4) == MAGIC

    def frame(self, state, freq, idx, table, crc, rxmatch, link_addr, rssi):
        """W44 with EVENTS_END pending."""
        if state != ST_FRAME:
            return
        if not self.ok():
            self.b[:] = bytes(BLOCK_LEN)
            self._s(0, 4, MAGIC)
            self.b[O_VER] = VERSION
        f = freq & 0x7F
        if self.b[O_LASTF] != f:
            self.b[O_LASTF] = f
            self._add(O_HOPS, 4)
        k = idx if idx < NBUCK - 1 and table[idx] == f else NBUCK - 1
        bk = O_BUCK + BUCK * k
        ph = O_PH + PH * (self._g(O_SLOTS, 4) & 15)
        r = rssi & 0x7F
        if crc != 1 or rxmatch != link_addr:
            self._add(bk + (B_CRC if crc != 1 else B_ADDR), 2)
            self._add(ph + P_BAD, 2)
            self._add(bk + B_RBAD, 2, r)
        else:
            self._add(bk + B_GOOD, 4)
            self._add(ph + P_GOOD, 2)
            self._add(bk + B_RSUM, 4, r)
            if self.b[bk + B_BEST] == 0 or r < self.b[bk + B_BEST]:
                self.b[bk + B_BEST] = r
            if r > self.b[bk + B_WORST]:
                self.b[bk + B_WORST] = r
        self.b[O_SEEN] = 1

    def slot_end(self):
        """W40 with COMPARE[2] pending."""
        if not self.ok():
            return
        s = self._g(O_SLOTS, 4)
        self._s(O_SLOTS, 4, s + 1)
        ph = O_PH + PH * (s & 15)
        if self.b[O_SEEN]:
            self._s(O_RUN, 2, 0)
            self.b[O_SEEN] = 0
        else:
            self._add(ph + P_EMPTY, 2)
            self._add(O_RUN, 2)
            if self._g(O_RUN, 2) > self._g(O_MAXRUN, 2):
                self._s(O_MAXRUN, 2, self._g(O_RUN, 2))


# ------------------------------------------------------------------------------------------------ checks on the real image
def _emu(out):
    import tempfile
    import sof_servo_model as sm
    with tempfile.TemporaryDirectory() as tmp:
        p = os.path.join(tmp, "image.hex")
        ko1_flash.write_hex(p, IMAGE_BASE, out)
        return sm.DongleCode(p)


def check_image(base, out, F, steps=4000, seed=7, exact=True):
    """Byte layout (only the three words changed, the code behind the end); then random sequences of radio interrupts (a frame ending in or out of
    the frame-side state, CRC / address good or bad, any channel / hop index / table, any RSSI, other radio events) and slot-timer interrupts (the
    slot end or another compare) through the shims' literals, on the real wrappers: the block equal to the model after every step; the stock
    interrupt called exactly once per entry with r0 = 0; SHORTS bit 4 set and its other bits kept; r4..r11 kept; no write outside the block, the
    stack and SHORTS. Then the command on every page and every other command passed on. Returns (cases, instruction counts per path)."""
    from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_WRITE
    import unicorn.arm_const as C
    loc = locate(base)
    blob, addrs = code(loc)
    if exact:
        want = bytearray(base)
        for a, _, new, _ in edits(base, addrs):
            want[a - IMAGE_BASE:a - IMAGE_BASE + 4] = new
        want += b"\xff" * (loc["at"] - IMAGE_BASE - len(want)) + blob
        if bytes(out) != bytes(want):
            F("the image is not the base + the three words + the code behind the end")
    w44 = struct.unpack("<I", _rd(out, LIT44, 4))[0] & ~1
    w40 = struct.unpack("<I", _rd(out, LIT40, 4))[0] & ~1
    d = _emu(out)
    uc = d.uc
    uc.mem_write(ISR44 & ~1, b"\x70\x47")
    uc.mem_write(ISR40 & ~1, b"\x70\x47")
    calls, writes, cnt = [], [], [0]
    srng = random.Random(seed + 1)

    def stock44(u, a, s, _):                               # the real interrupt clears END, may hop, starts the ACK: whatever it leaves must not be counted
        calls.append((44, u.reg_read(C.UC_ARM_REG_R0)))
        for reg in (0x708, 0x718, 0xE0C, 0xE10):
            u.mem_write(RADIO + reg, struct.pack("<I", srng.getrandbits(32)))
        u.mem_write(RADIO + 0x218, bytes(4))
        u.mem_write(HOP_IDX, bytes([srng.getrandbits(8)]))
        u.mem_write(SLOT, bytes([srng.choice((1, 4, 6, 8))]))
    uc.hook_add(UC_HOOK_CODE, stock44, begin=ISR44 & ~1, end=ISR44 & ~1)
    uc.hook_add(UC_HOOK_CODE, lambda u, a, s, _: calls.append((40, u.reg_read(C.UC_ARM_REG_R0))), begin=ISR40 & ~1, end=ISR40 & ~1)
    uc.hook_add(UC_HOOK_MEM_WRITE, lambda u, acc, a, sz, v, _: writes.append(a))
    hi = loc["at"] + len(blob)
    uc.hook_add(UC_HOOK_CODE, lambda u, a, s, _: cnt.__setitem__(0, cnt[0] + 1), begin=loc["at"], end=hi)
    rng = random.Random(seed)
    m = Model(rng.randbytes(BLOCK_LEN))                     # whatever RAM holds after power-up (no magic): the first frame zeroes it
    uc.mem_write(BLOCK, bytes(m.b))
    table = [rng.choice((4, 6, 15, 29, 44, 55, 74, 77)) for _ in range(5)]
    uc.mem_write(HOP_TAB, bytes(table))
    uc.mem_write(LINK_ADDR, bytes([2]))
    keep = {f"r{j}": 0x1000 * j + 3 for j in range(4, 12)}
    costs = {}
    n = 0
    for k in range(steps):
        kind = rng.choice(("frame", "frame", "frame", "rad", "slot", "slot", "tim"))
        if rng.random() < 0.02:
            table = [rng.randrange(80) for _ in range(5)]
            uc.mem_write(HOP_TAB, bytes(table))
        shorts = rng.getrandbits(32) & ~0x10 if rng.random() < 0.3 else 0x1
        uc.mem_write(RADIO + 0x400, struct.pack("<I", shorts))
        calls.clear(), writes.clear()
        cnt[0] = 0
        for r, v in keep.items():
            uc.reg_write(getattr(C, "UC_ARM_REG_" + r.upper()), v)
        if kind in ("frame", "rad"):
            state = ST_FRAME if rng.random() < 0.9 else rng.choice((1, 4, 8))
            freq = rng.choice(table) if rng.random() < 0.9 else rng.randrange(128)
            idx = rng.randrange(5) if rng.random() < 0.9 else rng.randrange(5, 256)
            if rng.random() < 0.8 and idx < 5:
                freq = table[idx]
            crc = 1 if rng.random() < 0.85 else rng.choice((0, 2))
            rxm = 2 if rng.random() < 0.95 else rng.choice((0, 1, 3))
            rssi = rng.getrandbits(32) if rng.random() < 0.1 else rng.randrange(20, 110)
            uc.mem_write(RADIO + 0x218, struct.pack("<I", 1 if kind == "frame" else 0))
            uc.mem_write(SLOT, bytes([state]))
            uc.mem_write(RADIO + 0x708, struct.pack("<I", freq | (rng.getrandbits(1) << 8)))
            uc.mem_write(HOP_IDX, bytes([idx & 0xFF]))
            uc.mem_write(RADIO + 0xE0C, struct.pack("<I", crc))
            uc.mem_write(RADIO + 0xE10, struct.pack("<I", rxm))
            uc.mem_write(RADIO + 0x718, struct.pack("<I", rssi))
            if kind == "frame":
                m.frame(state, freq, idx, table, crc, rxm, 2, rssi)
            entry, isr = w44, 44
            path = "frame" if kind == "frame" and state == ST_FRAME else "radio other"
        else:
            uc.mem_write(T020 + 0x148, struct.pack("<I", 1 if kind == "slot" else 0))
            if kind == "slot":
                m.slot_end()
            entry, isr = w40, 40
            path = "slot end" if kind == "slot" and m.ok() else "timer other"
        try:
            d.call(entry)
        except Exception as x:
            F(f"step {k} ({kind}): fault {x}")
            break
        costs.setdefault(path, []).append(cnt[0])
        got = bytes(uc.mem_read(BLOCK, BLOCK_LEN))
        sh = struct.unpack("<I", uc.mem_read(RADIO + 0x400, 4))[0]
        stray = [hex(a) for a in writes if not (BLOCK <= a < BLOCK + BLOCK_LEN or 0x2303D000 <= a < 0x2303E000 or a == RADIO + 0x400)]
        bad = []
        if got != bytes(m.b):
            diff = [i for i in range(BLOCK_LEN) if got[i] != m.b[i]][:4]
            bad.append(f"block differs from the model at {diff}")
        if calls != [(isr, 0)]:
            bad.append(f"stock calls {calls}, want [({isr}, 0)]")
        if isr == 44 and sh != shorts | 0x10:
            bad.append(f"SHORTS {sh:#x}, want {shorts | 0x10:#x}")
        if isr == 40 and sh != shorts:
            bad.append("W40 touched SHORTS")
        if any(uc.reg_read(getattr(C, "UC_ARM_REG_" + r.upper())) != v for r, v in keep.items()):
            bad.append("r4..r11 not kept")
        if stray:
            bad.append(f"stray writes {stray[:3]}")
        if bad:
            F(f"step {k} ({kind}): " + "; ".join(bad))
            break
        n += 1
    # the command
    uc.mem_write(loc["target"], bytes.fromhex("4ff0ff337047"))           # the old handler: mvn r3, #0; bx lr
    blk = bytes(uc.mem_read(BLOCK, BLOCK_LEN))
    for page in list(range(PAGES + 4)) + [0x7F, 0xFF]:
        uc.mem_write(REPLY, bytes(64))
        uc.mem_write(REPLY, bytes([0xA0, 0, 0, 2, 6, CMD, page]))
        uc.reg_write(C.UC_ARM_REG_R3, 0)
        d.call(addrs["CMD"])
        rep = bytes(uc.mem_read(REPLY, 64))
        src = {PAGES: HOP_TAB, PAGES + 1: LINK_VARS}.get(page)
        body = blk[32 * page:32 * page + 32] if page < PAGES else bytes(uc.mem_read(src, 32)) if src else None
        want = bytes([MARK, page]) + body if body is not None else bytes([MARK, REFUSED])
        if rep[6:6 + len(want)] != want or uc.reg_read(C.UC_ARM_REG_R3) == 0xFFFFFFFF:
            F(f"cmd {CMD:#x} page {page}: reply {rep[6:14].hex()}.., want {want[:8].hex()}..")
        n += 1
    for c in [x for x in range(256) if x != CMD][::9] + [CMD - 1, CMD + 1, 0x74, 0x6D, 0x6F, 0x70]:
        req = bytes([0xA0, 0, 0, 3, 6, c, 1, 2, 3])
        uc.mem_write(REPLY, bytes(64))
        uc.mem_write(REPLY, req)
        d.call(addrs["CMD"])
        if uc.reg_read(C.UC_ARM_REG_R3) != 0xFFFFFFFF or bytes(uc.mem_read(REPLY, len(req))) != req:
            F(f"cmd {c:#x}: not passed on untouched")
        n += 1
    return n, {k: (min(v), max(v)) for k, v in costs.items()}


def check(inp, outp, quick=False):
    base, out = load(inp), load(outp)
    fails = []
    n, costs = check_image(base, out, fails.append, steps=1500 if quick else 4000)
    for f in fails[:20]:
        print("  [FAIL]", f)
    if not fails:
        print(f"  [PASS] linkstat: {n} cases on the real wrappers; instructions per path (ours, min..max): "
              + ", ".join(f"{k} {a}..{b}" for k, (a, b) in sorted(costs.items())))
    print("RESULT:", "PASS" if not fails else "FAIL")
    return 1 if fails else 0


def mutations(inp):
    base = load(inp)
    missed = 0
    for m in BROKEN:
        img, _, _ = build(base, m)
        fails = []
        try:
            check_image(base, img, fails.append, steps=1500, exact=False)
        except Exception as x:
            fails.append(f"crash: {x}")
        print(f"  mutation {m:9s}: {len(fails):3d} failures" + (f"   ({fails[0][:110]})" if fails else "   <- NOT CAUGHT"))
        missed += not fails
    return missed


def asm_check():
    bad = 0
    for name, f in PARTS:
        got = ks_asm(f()).hex()
        ok = got == STORED.get(name)
        print(f"  {name}: {'ok' if ok else 'DIFFERS ' + got}")
        bad += not ok
    return bad


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("check", "asm", "build"))
    ap.add_argument("inp", nargs="?")
    ap.add_argument("out", nargs="?")
    ap.add_argument("-o", "--output")
    ap.add_argument("--mutations", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "asm":
        return 1 if asm_check() else 0
    if a.cmd == "build":
        img, loc, addrs = build(load(a.inp))
        ko1_flash.write_hex(a.output, IMAGE_BASE, img)
        print(f"wrote {a.output}: code {len(img) - (loc['at'] - IMAGE_BASE)} bytes at {loc['at']:#x} ({', '.join(f'{k} {v:#x}' for k, v in addrs.items())})")
        return 0
    rc = check(a.inp, a.out)
    if a.mutations:
        rc |= 1 if mutations(a.inp) else 0
    return rc


if __name__ == "__main__":
    sys.exit(main())
