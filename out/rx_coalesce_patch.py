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
Cost: 18..26 instructions per motion message when the ring holds 0..1 entries (the common case), ~65 on a merge; consumer thread only, no interrupt, no RAM.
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

IMAGE_BASE, STOCK_LEN, PAGE_END = 0x0E0B1000, 94212, 0x0E0C9000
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

STUB = ["push {r4, r5, r6, r7, lr}", "mov r4, r0",
        f"movw r3, #{FLAG & 0xFFFF:#x}", f"movt r3, #{FLAG >> 16:#x}", "movs r1, #1", "strb r1, [r3]",
        "adds r5, r4, #6",
        f"movw r6, #{RING & 0xFFFF:#x}", f"movt r6, #{RING >> 16:#x}",
        "ldrb r0, [r6, #1]", "cmp r0, #0", "bne stock",
        "ldrb r1, [r6, #2]", "ldrb r2, [r6, #3]", "ldrb r3, [r6, #4]",
        "cmp r1, #0", "bne dec", "mov r1, r3", "dec:", "subs r1, #1",
        "cmp r1, r2", "beq stock",
        "movs r0, #25", "mla r7, r1, r0, r6", "adds r7, #0xc",
        "ldrb r0, [r7]", "cmp r0, #0x10", "bne stock",
        "ldrb r0, [r7, #2]", "cmp r0, #3", "bne stock",
        "adds r7, #4",
        "ldrb r0, [r7]", "ldrb r1, [r5]", "cmp r0, r1", "bne stock",
        "ldrh r0, [r7, #6]", "ldrh r1, [r5, #6]", "orrs r0, r1", "bne stock",
        "ldrsb r0, [r7, #1]", "ldrsb r1, [r5, #1]", "add r0, r1", "sxtb r1, r0", "cmp r1, r0", "bne stock",
        "ldrsh r1, [r7, #2]", "ldrsh r2, [r5, #2]", "add r1, r2", "sxth r2, r1", "cmp r2, r1", "bne stock",
        "ldrsh r2, [r7, #4]", "ldrsh r3, [r5, #4]", "add r2, r3", "sxth r3, r2", "cmp r3, r2", "bne stock",
        "strb r0, [r7, #1]", "strh r1, [r7, #2]", "strh r2, [r7, #4]",
        f"movw ip, #{(WAKE | 1) & 0xFFFF:#x}", f"movt ip, #{WAKE >> 16:#x}", "blx ip",
        "movs r0, #1", "pop {r4, r5, r6, r7, pc}",
        "stock:", "adds r1, r4, #6", "movs r0, #2", "pop.w {r4, r5, r6, r7, lr}",
        f"movw ip, #{(BUILDER | 1) & 0xFFFF:#x}", f"movt ip, #{BUILDER >> 16:#x}", "bx ip"]
STORED_HEX = ("f0b5044648f2b903c2f2003301211970a51d46f2dc26c2f20036707800283dd1b178f2783379002900d119460139914234d0192001fb00670c3738781028"
              "2dd1b87803282ad1043738782978884225d1f888e988084321d197f9010095f90110084441b2814219d1b7f90210b5f9022011440ab28a4211d1b7f90420"
              "b5f904301a4413b2934209d178707980ba8041f6cd5cc0f60b6ce0470120f0bda11d0220bde8f04040f6990cc2f2003c6047")
BROKEN = ("inflight", "buttons", "nosat", "noadd", "nowake", "addr")


def _mutate(lines, broken):
    out = list(lines)
    if broken == "inflight":                         # merges into the oldest entry too (the one on the bus): its counts are lost at pop
        out[out.index("beq stock")] = "nop"
    elif broken == "buttons":                        # merges across a button edge
        k = out.index("cmp r0, r1")
        out[k + 1] = "nop"
    elif broken == "nosat":                          # dx sum not range-checked
        k = out.index("sxth r2, r1")
        out[k + 2] = "nop"
    elif broken == "noadd":                          # the new dx replaces the queued one instead of adding to it
        out[out.index("add r1, r2")] = "mov r1, r2"
    elif broken == "nowake":
        out[out.index("blx ip")] = "nop"
    elif broken == "addr":                           # ring 4 instead of ring 2
        out = [x.replace(f"#{RING & 0xFFFF:#x}", f"#{(RINGS + 4 * 0x280) & 0xFFFF:#x}") for x in out]
    return out


def ks_asm(lines, addr=0x0E0C8800):
    from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB
    return bytes(Ks(KS_ARCH_ARM, KS_MODE_THUMB).asm("\n".join(lines), addr)[0])


def body(broken=None):
    if broken is None:
        return bytes.fromhex(STORED_HEX)
    return ks_asm(_mutate(STUB, broken))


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
    return dict(at=(IMAGE_BASE + len(data) + 15) & ~15)


def stub(loc, broken=None):
    return body(broken)


def edits(data, loc):
    return [(_ram(SITE), SITE_OLD, site_bytes(loc["at"]), "consumer type-2 case: coalesce stub (merge into the newest queued report, else report_builder)")]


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
        m = self.mergeable(self.ring[-1], rep) if self.merge and len(self.ring) >= 2 else None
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


def check_image(base, out, F, quick=False, expect=None):
    """expect: the stub the bytes are compared with (default: the stored one; a mutation run passes the broken one, so only behaviour can catch it)."""
    loc = locate(base)
    s = stub(loc) if expect is None else expect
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
        if a == FLAG or 0x2302F000 <= a < 0x23030000:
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
        for a in range(SITE, SITE + len(SITE_OLD)):                    # the edited code's RAM-block copy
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
    if stray:
        F(f"stub wrote outside the flag, the ring-2 entry fields and its stack: {[(hex(a), z, hex(p)) for a, z, p in stray[:4]]}")
    return n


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
            check_image(base, img, fails.append, quick=True, expect=body(m))
        except Exception as e:                                # a crash in emulation counts as caught
            fails.append(str(e))
        print(f"  mutation {m:8s}: {len(fails):3d} failures" + (f"   ({fails[0][:90]})" if fails else "   <- NOT CAUGHT"))
        missed += not fails
    return missed


def asm_check():
    got = ks_asm(STUB).hex()
    print(f"  stub: {'ok' if got == STORED_HEX else 'DIFFERS ' + got}")
    return got != STORED_HEX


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
