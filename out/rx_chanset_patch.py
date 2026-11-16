#!/usr/bin/env python3
"""rx_chanset_patch.py -- the dongle's link channels chosen by a setting (dongle feature `chanset`; plan/20 H2, the static mode of §6c).

    rx_chanset_patch.py build IN.hex -o OUT.hex [--channels 2404,2424,2444,2459,2474 | --channels 2478]   # IN.hex: any dongle radio core, before rxspaceprobe
    rx_chanset_patch.py check IN.hex OUT.hex [--mutations]
    rx_chanset_patch.py asm                              # the stored code against the assembler (needs keystone)

What stock does (out/analysis/hop_static.md S1, V): at every link start and every connect request, the generator 0x23000E90 (RAM-resident; its flash
copy at 0x0E0C4BAC) fills the 5-entry hop table 0x230083C6 with one channel per fixed sub-band, picked by a Park-Miller generator seeded with the
pairing address: the same set every time. The set reaches the mouse in the 0xAD connect reply, and the mouse takes whatever arrives, so this is a
dongle-only change. Stock hopping (on silence) is unchanged: only WHICH 5 channels it walks.
What this does:
  * The generator's first 8 bytes (push.w, movs, mov) become `ldr.w pc, [pc]` + the address of GEN, our wrapper. GEN runs the stock generator
    unchanged first (the 8 bytes relocated, then back into it: every side effect of stock stays, the seed write-back included), then replaces the
    table with the configured set if there is one and it is valid.
  * The set: the run-time override in RAM (OVR: magic "CHAN" + 5 channels, set with group 6 cmd 0x78; lost at power-off) if present, else the set
    built in (--channels; none built in = stock unless overridden).
  * Valid (checked again in the dongle, the same as `ko1`): each value 2..80 (2402..2480 MHz), and none within 2 MHz of the active pair of search
    channels (0x23002EA7 + 2 * mode for the search mode [0x23006DE6] 0 or 1; no check for another mode, as stock). Invalid -> the stock table stays.
    Duplicates and neighbours closer than 22 MHz are refused / warned about by `ko1`, not by the dongle.
  * GEN records what it did in OVR+12 (0 stock, 1 built-in set, 2 override, 3 refused) and counts its calls in OVR+13.
  * Group 6 cmd 0x78: [6] op. 0 = read, 1 = set the override from [7..12), 2 = clear it. Reply [6] 'C', [7] status (0 ok, 0xEE bad op),
    [8..14) the built-in config (flag, 5 channels), [14..30) OVR (16 bytes), [30..35) the hop table, [35..39) the 4 search channels, [39] the search
    mode (32 bytes from [8], as every group-6 reply). The new set takes effect at the next link-up (switch the mouse off and on).
RAM: OVR = 0x23028180..0x23028190 (behind linkstat's block, in the 16 KiB proved by RXTIMELOG; plan/19 §9 keeps 0x23028200.. for the tracer).
Cost: none on a hot path. GEN runs at link start (thread) and on a connect request (radio interrupt, once per link-up): ~60 instructions on top of
the generator.
"""
import argparse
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
RAM_DELTA = 0x14F3C2E4                                   # dongle RAM-resident block: RAM = flash + delta
GEN_RAM = 0x23000E90                                     # the stock channel generator
GEN_FLASH = GEN_RAM - RAM_DELTA                          # 0x0E0C4BAC: its copy in the image
GEN_HEAD = bytes.fromhex("2de9f74f00221646")             # push.w {r0, r1, r2, r4-r11, lr}; movs r2, #0; mov r6, r2
HOP_TAB, SEARCH, SMODE, HOP_IDX = 0x230083C6, 0x23002EA7, 0x23006DE6, 0x2300800A
SITE_CMD, STOCK_GROUP6, REPLY, CMD = 0x0E0B2E2A, 0x0E0B29B0, 0x23006D08, 0x78
MARK, REFUSED = 0x43, 0xEE                               # 'C'
OVR, OVR_LEN, MAGIC = 0x23028180, 16, 0x4E414843         # "CHAN"
O_CH, O_ST, O_N = 4, 12, 13                              # OVR: magic u32, 5 channels at +4, status at +12, call count at +13
ST_STOCK, ST_BUILTIN, ST_OVR, ST_REFUSED = 0, 1, 2, 3
CH_MIN, CH_MAX, GUARD = 2, 80, 2
BROKEN = ("nostock", "noguard", "range", "pair", "nomagic", "noconf", "copy4", "nostatus", "noclear", "cmdcopy")


def _i(r, v):
    return [f"movw {r}, #{v & 0xFFFF:#x}", f"movt {r}, #{v >> 16:#x}"]


def gen_lines(b=None):
    """GEN: r4 = the source of the set, r0 = the status to record. The stock generator first (GTR), then validation and the copy."""
    L = ["gen:", "push {r4, r5, r6, lr}"]
    L += [] if b == "nostock" else ["bl gtr"]
    L += _i("r6", OVR) + ["ldrb r3, [r6, #13]", "adds r3, #1", "strb r3, [r6, #13]"]
    L += ["ldr r3, [r6]"] + _i("r2", MAGIC) + ["cmp r3, r2"] + (["b.w gfl"] if b == "nomagic" else ["bne.w gfl"])
    L += ["adds r4, r6, #4", f"movs r0, #{ST_OVR}", "b.w gval",
          "gfl:", "adr r4, conf", "ldrb r3, [r4]", "cmp r3, #1"] + (["b.w gok"] if b == "noconf" else ["bne.w gstk"])
    L += ["gok:", "adds r4, #1", f"movs r0, #{ST_BUILTIN}",
          "gval:", "movs r1, #0",
          "gl:", "ldrb r2, [r4, r1]"]
    if b != "range":
        L += [f"cmp r2, #{CH_MIN}", "blo.w gref", f"cmp r2, #{CH_MAX}", "bhi.w gref"]
    if b != "noguard":
        L += _i("r3", SMODE) + ["ldrb r3, [r3]", "cmp r3, #1", "bhi.w gnx"]
        L += _i("r5", SEARCH) + (["add.w r5, r5, r3"] if b == "pair" else ["add.w r5, r5, r3, lsl #1"])
        L += ["ldrb r3, [r5]", "subs r3, r2, r3", "it mi", "negmi r3, r3", f"cmp r3, #{GUARD}", "bls.w gref",
              "ldrb r3, [r5, #1]", "subs r3, r2, r3", "it mi", "negmi r3, r3", f"cmp r3, #{GUARD}", "bls.w gref"]
    L += ["gnx:", "adds r1, #1", "cmp r1, #5", "blo.w gl"] + _i("r2", HOP_TAB) + ["movs r1, #0",
          "gcp:", "ldrb r3, [r4, r1]", "strb r3, [r2, r1]", "adds r1, #1", f"cmp r1, #{4 if b == 'copy4' else 5}", "blo.w gcp", "b.w gst",
          "gref:", f"movs r0, #{ST_REFUSED}", "b.w gst",
          "gstk:", f"movs r0, #{ST_STOCK}",
          "gst:"] + ([] if b == "nostatus" else ["strb r0, [r6, #12]"]) + ["pop {r4, r5, r6, pc}",
          "gtr:", "push.w {r0, r1, r2, r4, r5, r6, r7, r8, sb, sl, fp, lr}", "movs r2, #0", "mov r6, r2", "ldr.w pc, gret",
          ".align 2", "gret:", ".word 0x23000E99",
          "conf:", ".word 0", ".word 0"]                                   # flag, 5 channels, pad (filled at build)
    return L


def cmd_lines(b=None):
    """Group 6 cmd 0x78; anything else -> the old handler (b.w patched into the two nops)."""
    L = ["lc:"] + _i("r2", REPLY) + ["ldrb r3, [r2, #5]", f"cmp r3, #{CMD:#x}", "beq lgo", "nop", "nop",
         "lgo:", "push {r4, r5, lr}", "ldrb r0, [r2, #6]", "movs r5, #0"] + _i("r4", OVR)     # r5 = the status (written after the request is read)
    L += ["cmp r0, #1", "beq.w lset", "cmp r0, #2", "beq.w lclr", "cmp r0, #0", "beq.w lrd", f"movs r5, #{REFUSED:#x}", "b.w lrd",
          "lset:", "movs r1, #0",
          "ls:", "adds r3, r2, r1", "ldrb r3, [r3, #7]", "adds r0, r4, r1", "strb r3, [r0, #4]", "adds r1, #1", "cmp r1, #5", "blo.w ls"]
    L += _i("r3", MAGIC) + ["str r3, [r4]", "b.w lrd",
                            "lclr:"] + ([] if b == "noclear" else ["movs r3, #0", "str r3, [r4]"])
    L += ["lrd:", f"movs r3, #{MARK:#x}", "strb r3, [r2, #6]", "strb r5, [r2, #7]", "adr r1, conf2", "ldr r1, [r1]", "movs r3, #0",                              # the built-in config's address (a literal set at build)
          "l1:", "ldrb r0, [r1, r3]", "adds r5, r2, r3", "strb r0, [r5, #8]", "adds r3, #1", "cmp r3, #6", "blo.w l1",
          "movs r3, #0",
          "l2:", "ldrb r0, [r4, r3]", "adds r5, r2, r3", "strb r0, [r5, #14]", "adds r3, #1", f"cmp r3, #{OVR_LEN - (1 if b == 'cmdcopy' else 0)}", "blo.w l2"]
    L += _i("r1", HOP_TAB) + ["movs r3, #0",
          "l3:", "ldrb r0, [r1, r3]", "adds r5, r2, r3", "strb r0, [r5, #30]", "adds r3, #1", "cmp r3, #5", "blo.w l3"]
    L += _i("r1", SEARCH) + ["ldr r0, [r1]", "strb r0, [r2, #35]", "lsrs r0, r0, #8", "strb r0, [r2, #36]", "lsrs r0, r0, #8", "strb r0, [r2, #37]",
                             "lsrs r0, r0, #8", "strb r0, [r2, #38]"]
    L += _i("r1", SMODE) + ["ldrb r0, [r1]", "strb r0, [r2, #39]", "pop {r4, r5, pc}",
          ".align 2", "conf2:", ".word 0"]
    return L


FAR_AT = 14                                               # the command stub's two nops (movw, movt, ldrb, cmp, beq)
STORED = {                                               # name -> the assembled part (the build needs no keystone; `asm` checks them)
    "CMD": "46f60852c2f200325379782b01d000bf00bf30b59079002548f28014c2f20234012800f00980022800f01680002800f01580ee2500f012b800215318db796018037101310529fff4f8af44f64303c4f64163236000f002b80023236043239371d5711ba109680023c85cd51828720133062bfff4f9af0023e05cd518a8730133102bfff4f9af48f2c631c2f200310023c85cd518a8770133052bfff4f9af42f6a761c2f20031086882f82300000a82f82400000a82f82500000a82f8260046f6e651c2f20031087882f8270030bd00bf00000000",
    "GEN": "70b500f055f848f28016c2f20236737b01337373336844f64302c4f64162934240f00480341d022000f007b824a42378012b40f03a80013401200021625c022ac0f03080502a00f22d8046f6e653c2f200331b78012b00f2148042f6a765c2f2003505eb43052b78d31a48bf5b42022b40f218806b78d31a48bf5b42022b40f2118001310529fff4d9af48f2c632c2f200320021635c535401310529fff4faaf00f004b8032000f001b80020307370bd2de9f74f00221646dff800f0990e00230000000000000000",
}


def ks_asm(L, addr=0x0E0C8800):
    from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB
    return bytes(Ks(KS_ARCH_ARM, KS_MODE_THUMB).asm("\n".join(L), addr)[0])


PARTS = (("CMD", cmd_lines), ("GEN", gen_lines))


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


def parse_channels(text):
    """'2404,2424,...' (MHz) or '4,24,...' (offsets) -> 5 offsets; ValueError with the reason. One channel ('2478') -> that channel 5 times: every
    stock hop (both ends) then lands on the same frequency, so the link never changes channel (single-channel mode; the search mode after a link
    loss still uses the two search channels). The dongle's run-time guard against the search
    channels is not checked here (the search pair depends on the pairing address); ko1 checks it against a reading (`ko1 link channels`)."""
    vals = [int(x) for x in str(text).replace(" ", "").split(",") if x]
    vals = [v - 2400 if v >= 2400 else v for v in vals]
    if len(vals) == 1:
        vals = vals * 5
    elif len(vals) != 5:
        raise ValueError(f"1 channel (single-channel mode) or 5 channels are needed, got {len(vals)}")
    if any(not CH_MIN <= v <= CH_MAX for v in vals):
        raise ValueError(f"every channel must be 2402..2480 MHz: {[2400 + v for v in vals]}")
    if len(set(vals)) not in (1, 5):
        raise ValueError(f"the 5 channels must differ (or give one channel for single-channel mode): {[2400 + v for v in vals]}")
    return vals


def spacing_warnings(vals):
    """Neighbours in the hop order (cyclic) closer than 22 MHz: a retry can land in the same Wi-Fi channel (plan/20 §4.2)."""
    w = []
    if vals and len(set(vals)) == 1:
        return [f"single channel {2400 + vals[0]} MHz: no frequency diversity, a busy Wi-Fi channel there stalls the link for whole bursts (plan/20 §3, scheme A)"]
    for k in range(len(vals)):
        a, b = vals[k], vals[(k + 1) % len(vals)]
        if abs(a - b) < 22:
            w.append(f"{2400 + a} -> {2400 + b} MHz are only {abs(a - b)} MHz apart")
    return w


def guard_ok(vals, search, mode):
    """The dongle's run-time rule (the stock generator's own rule for its picks)."""
    if mode > 1:
        return True
    pair = search[2 * mode:2 * mode + 2]
    return all(abs(v - s) > GUARD for v in vals for s in pair)


def locate(data):
    if len(data) < STOCK_LEN:
        raise SystemExit("not a dongle radio core (too short)")
    if _rd(data, GEN_FLASH, 8) != GEN_HEAD:
        raise SystemExit(f"the channel generator's entry at {GEN_FLASH:#x} is not stock ({_rd(data, GEN_FLASH, 8).hex()}): the image carries chanset already")
    hw1, hw2 = struct.unpack("<HH", _rd(data, SITE_CMD, 4))
    target = rr.bl_target(hw1, hw2, SITE_CMD)
    if target is None or hw2 & 0xD000 != 0xD000:
        raise SystemExit(f"the group-6 call at {SITE_CMD:#x} is not a bl ({_rd(data, SITE_CMD, 4).hex()})")
    if not (target == STOCK_GROUP6 or 0x0E0C8000 <= target < PAGE_END):
        raise SystemExit(f"the group-6 call goes to {target:#x}: neither the stock handler nor a tail stub")
    return dict(target=target, at=(IMAGE_BASE + len(data) + 15) & ~15)


def _find(blob, word, start=0):
    i = blob.find(word, start)
    if i < 0 or i % 4:
        raise SystemExit("a literal slot is not where it is expected")
    return i


def code(loc, channels=None, broken=None):
    """-> (bytes, {name: address, 'conf': address})."""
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
    g = addrs["GEN"] - loc["at"]
    ret = _find(out, struct.pack("<I", 0x23000E99), g)
    conf = ret + 4
    if out[conf:conf + 8] != bytes(8):
        raise SystemExit("the config slot is not where it is expected")
    if channels:
        out[conf:conf + 6] = bytes([1] + list(channels))
    addrs["conf"] = loc["at"] + conf
    lit = c + len(part("CMD", broken)) - 4                   # CMD's conf2 literal: its last word
    if out[lit:lit + 4] != bytes(4):
        raise SystemExit("the command's config literal is not where it is expected")
    out[lit:lit + 4] = struct.pack("<I", addrs["conf"])
    return bytes(out), addrs


def edits(data, addrs):
    thunk = bytes.fromhex("dff800f0") + struct.pack("<I", addrs["GEN"] | 1)      # ldr.w pc, [pc, #0]; .word GEN (0x23000E90 is 4-aligned)
    return [(SITE_CMD, _rd(data, SITE_CMD, 4), _bl(SITE_CMD, addrs["CMD"]), f"protocol thread, group 6: the channel setting (cmd {CMD:#x}), then the old handler"),
            (GEN_FLASH, _rd(data, GEN_FLASH, 8), thunk, "the channel generator's entry (RAM 0x23000E90): GEN, which runs the stock generator and then the setting")]


def build(data, channels=None, broken=None):
    loc = locate(data)
    blob, addrs = code(loc, channels, broken)
    if loc["at"] + len(blob) > PAGE_END:
        raise SystemExit(f"no room for chanset below {PAGE_END:#x}")
    img = bytearray(data)
    for a, _, new, _ in edits(data, addrs):
        img[a - IMAGE_BASE:a - IMAGE_BASE + len(new)] = new
    img += b"\xff" * (loc["at"] - IMAGE_BASE - len(img)) + blob
    return bytes(img), loc, addrs


def built_in(data):
    """-> the built-in channel list of a chanset image, or None (stock unless overridden)."""
    if _rd(data, GEN_FLASH, 4) != bytes.fromhex("dff800f0"):
        raise SystemExit("not a chanset image")
    gen = struct.unpack("<I", _rd(data, GEN_FLASH + 4, 4))[0] & ~1
    blob = _rd(data, gen, 0x200)
    conf = gen + _find(blob, struct.pack("<I", 0x23000E99)) + 4
    c = _rd(data, conf, 6)
    return list(c[1:6]) if c[0] == 1 else None


# ------------------------------------------------------------------------------------------------ reference model
def model(stock_table, ovr, conf, search, mode):
    """-> (table, status, ovr after) for one GEN call: ovr = the 16 OVR bytes before, conf = (flag, 5 channels)."""
    o = bytearray(ovr)
    o[O_N] = (o[O_N] + 1) & 0xFF
    if struct.unpack_from("<I", o, 0)[0] == MAGIC:
        src, st = list(o[O_CH:O_CH + 5]), ST_OVR
    elif conf[0] == 1:
        src, st = list(conf[1:6]), ST_BUILTIN
    else:
        o[O_ST] = ST_STOCK
        return list(stock_table), ST_STOCK, bytes(o)
    if any(not CH_MIN <= v <= CH_MAX for v in src) or not guard_ok(src, search, mode):
        o[O_ST] = ST_REFUSED
        return list(stock_table), ST_REFUSED, bytes(o)
    o[O_ST] = st
    return src, st, bytes(o)


# ------------------------------------------------------------------------------------------------ checks on the real image
def _emu(img):
    import tempfile
    import sof_servo_model as sm
    with tempfile.TemporaryDirectory() as tmp:
        p = os.path.join(tmp, "image.hex")
        ko1_flash.write_hex(p, IMAGE_BASE, img)
        return sm.DongleCode(p)


SEARCH_TABLE = (11, 12, 13, 16, 17, 18, 21, 22, 23, 26, 27, 28, 31, 32, 33, 37, 38, 39, 41, 42, 43, 46, 47, 48, 51, 52, 53, 56, 57, 58, 61, 62, 63,
                66, 67, 68, 71, 72, 73)                  # the stock 39-entry table at 0x23002E80 (flash 0x0E0C6B9C), plan/04
SENTINEL = None                                           # set from sof_servo_model on first use
SIDE = ((0x23006DB4, 4), (0x23002A80, 4), (HOP_TAB, 5))     # what the stock generator writes


def check_image(base, out, F, steps=1500, seed=11, exact=True, channels=None):
    """Byte layout; then the real generator on random seeds, search pairs and modes, in the stock image (the reference) and through the patched entry
    (GEN), with random override RAM: the table equal to the model on top of the stock table, the stock side effects (seed word, 0x23002A80) equal,
    r4..r11 kept, no write outside the generator's own variables, OVR and the stack. Then the command: read / set / clear / a bad op, every reply
    byte, and every other command passed on. Returns (cases, instruction counts)."""
    from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_WRITE
    import unicorn.arm_const as C
    loc = locate(base)
    blob, addrs = code(loc, channels)
    if exact:
        want = bytearray(base)
        for a, _, new, _ in edits(base, addrs):
            want[a - IMAGE_BASE:a - IMAGE_BASE + len(new)] = new
        want += b"\xff" * (loc["at"] - IMAGE_BASE - len(want)) + blob
        if bytes(out) != bytes(want):
            F("the image is not the base + the edits + the code behind the end")
    if _rd(out, GEN_FLASH, 4) != bytes.fromhex("dff800f0"):
        F("the generator's entry is not the thunk")
        return 0, {}
    gen = struct.unpack("<I", _rd(out, GEN_FLASH + 4, 4))[0] & ~1
    conf_at = gen + _find(_rd(out, gen, 0x200), struct.pack("<I", 0x23000E99)) + 4
    conf = _rd(out, conf_at, 6)
    import sof_servo_model as sm
    global SENTINEL
    SENTINEL = sm.SENTINEL
    ref, d = _emu(base), _emu(out)
    uc = d.uc
    writes, cnt = [], [0]
    uc.hook_add(UC_HOOK_MEM_WRITE, lambda u, acc, a, sz, v, _: writes.append(a))
    hi = loc["at"] + len(blob)
    uc.hook_add(UC_HOOK_CODE, lambda u, a, s, _: cnt.__setitem__(0, cnt[0] + 1), begin=loc["at"], end=hi)
    rng = random.Random(seed)
    keep = {f"r{j}": 0x1000 * j + 3 for j in range(4, 12)}
    allowed = [(a, a + n) for a, n in SIDE] + [(OVR, OVR + OVR_LEN), (0x2303D000, 0x2303E000)]
    costs, n = {}, 0
    for k in range(steps):
        s = rng.getrandbits(32) if rng.random() < 0.7 else rng.choice((0, 1, 0x7FFFFFFF, 0x80000000, 0xFFFFFFFF))
        search = [rng.choice(SEARCH_TABLE) for _ in range(4)]          # the search pair always comes from the 39-entry table (S1)
        mode = rng.choice((0, 0, 1, 1, 2, 7))
        ovr = bytearray(rng.randbytes(OVR_LEN))
        r = rng.random()
        if r < 0.45:                                       # a set override: often valid, sometimes near a search channel or out of range
            struct.pack_into("<I", ovr, 0, MAGIC)
            vals = rng.sample(range(2, 81), 5) if rng.random() < 0.85 else [rng.randrange(2, 81)] * 5     # 5 channels, or single-channel mode
            if rng.random() < 0.25:
                vals[rng.randrange(5)] = search[2 * min(mode, 1) + rng.randrange(2)] + rng.choice((-2, -1, 0, 1, 2, 3))
            if rng.random() < 0.15:
                vals[rng.randrange(5)] = rng.choice((0, 1, 81, 127, 255))
            ovr[O_CH:O_CH + 5] = bytes(v & 0xFF for v in vals)
        for e in (ref, d):
            e.w(0x23006DB4, s)
            e.w(0x23006DDC + 0xC, s)
            e.uc.mem_write(SEARCH, bytes(search))
            e.b(SMODE, mode)
            e.uc.mem_write(HOP_TAB, bytes(5))
            e.w(0x23002A80, 0)
        uc.mem_write(OVR, bytes(ovr))
        try:
            ref.call(GEN_RAM, count=200000)
        except Exception as x:
            F(f"step {k}: the stock generator faulted in the reference: {x}")
            break
        if ref.uc.reg_read(C.UC_ARM_REG_PC) & ~1 != SENTINEL:
            F(f"step {k}: the stock generator did not return in the reference (seed {s:#x}, search {search}, mode {mode})")
            break
        stock_table = bytes(ref.uc.mem_read(HOP_TAB, 5))
        writes.clear()
        cnt[0] = 0
        for rn, v in keep.items():
            uc.reg_write(getattr(C, "UC_ARM_REG_" + rn.upper()), v)
        try:
            d.call(GEN_RAM, count=200000)
        except Exception as x:
            F(f"step {k}: fault {x}")
            break
        if uc.reg_read(C.UC_ARM_REG_PC) & ~1 != SENTINEL:
            F(f"step {k}: GEN did not return")
            break
        table, st, ovr_after = model(stock_table, ovr, conf, search, mode)
        bad = []
        got = bytes(uc.mem_read(HOP_TAB, 5))
        if got != bytes(table):
            bad.append(f"table {got.hex()} want {bytes(table).hex()} (stock {stock_table.hex()}, status {st})")
        if bytes(uc.mem_read(OVR, OVR_LEN)) != ovr_after:
            bad.append(f"OVR {bytes(uc.mem_read(OVR, OVR_LEN)).hex()} want {ovr_after.hex()}")
        for a, ln in SIDE[:2]:
            if bytes(uc.mem_read(a, ln)) != bytes(ref.uc.mem_read(a, ln)):
                bad.append(f"stock side effect at {a:#x} differs")
        if any(uc.reg_read(getattr(C, "UC_ARM_REG_" + rn.upper())) != v for rn, v in keep.items()):
            bad.append("r4..r11 not kept")
        stray = [hex(a) for a in writes if not any(lo <= a < hi_ for lo, hi_ in allowed)]
        if stray:
            bad.append(f"stray writes {stray[:3]}")
        if bad:
            F(f"step {k}: " + "; ".join(bad))
            break
        costs.setdefault(("stock", "built-in", "override", "refused")[st], []).append(cnt[0])
        n += 1
    # the command
    uc.mem_write(loc["target"], bytes.fromhex("4ff0ff337047"))           # the old handler: mvn r3, #0; bx lr
    for op in (0, 1, 2, 0, 1, 3, 0x7F, 2):
        chans = rng.sample(range(2, 81), 5)
        before = bytes(uc.mem_read(OVR, OVR_LEN))
        uc.mem_write(REPLY, bytes(64))
        uc.mem_write(REPLY, bytes([0xA0, 0, 0, 7, 6, CMD, op] + chans))
        uc.reg_write(C.UC_ARM_REG_R3, 0)
        d.call(addrs["CMD"])
        rep = bytes(uc.mem_read(REPLY, 64))
        o = bytearray(before)
        if op == 1:
            struct.pack_into("<I", o, 0, MAGIC)
            o[O_CH:O_CH + 5] = bytes(chans)
        elif op == 2:
            struct.pack_into("<I", o, 0, 0)
        want = (bytes([MARK, 0 if op in (0, 1, 2) else REFUSED]) + conf + bytes(o) + bytes(uc.mem_read(HOP_TAB, 5)) + bytes(uc.mem_read(SEARCH, 4))
                + bytes(uc.mem_read(SMODE, 1)))
        if bytes(uc.mem_read(OVR, OVR_LEN)) != bytes(o):
            F(f"cmd op {op}: OVR {bytes(uc.mem_read(OVR, OVR_LEN)).hex()} want {bytes(o).hex()}")
        if rep[6:6 + len(want)] != want or uc.reg_read(C.UC_ARM_REG_R3) == 0xFFFFFFFF:
            F(f"cmd op {op}: reply {rep[6:6 + len(want)].hex()} want {want.hex()}")
        n += 1
    for c in [x for x in range(256) if x != CMD][::9] + [CMD - 1, CMD + 1, 0x74, 0x75, 0x76, 0x77]:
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
    n, costs = check_image(base, out, fails.append, steps=600 if quick else 1500, channels=built_in(out))
    for f in fails[:20]:
        print("  [FAIL]", f)
    if not fails:
        print(f"  [PASS] chanset: {n} cases on the real generator and wrapper; instructions in GEN per outcome (ours, min..max): "
              + ", ".join(f"{k} {a}..{b}" for k, (a, b) in sorted(costs.items())))
    print("RESULT:", "PASS" if not fails else "FAIL")
    return 1 if fails else 0


def mutations(inp, channels=(4, 24, 44, 59, 74)):
    base = load(inp)
    missed = 0
    for m in BROKEN:
        img, _, _ = build(base, list(channels) if m != "noconf" else None, m)
        fails = []
        try:
            check_image(base, img, fails.append, steps=400, exact=False, channels=list(channels))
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
    ap.add_argument("--channels", default=None, help="the built-in set, e.g. 2404,2424,2444,2459,2474 (default: none, stock unless overridden)")
    ap.add_argument("--mutations", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "asm":
        return 1 if asm_check() else 0
    if a.cmd == "build":
        ch = parse_channels(a.channels) if a.channels else None
        for w in spacing_warnings(ch or []):
            print("  warning:", w)
        img, loc, addrs = build(load(a.inp), ch)
        ko1_flash.write_hex(a.output, IMAGE_BASE, img)
        print(f"wrote {a.output}: code {len(img) - (loc['at'] - IMAGE_BASE)} bytes at {loc['at']:#x} ({', '.join(f'{k} {v:#x}' for k, v in addrs.items())})")
        return 0
    rc = check(a.inp, a.out)
    if a.mutations:
        rc |= 1 if mutations(a.inp) else 0
    return rc


if __name__ == "__main__":
    sys.exit(main())
