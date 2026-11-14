#!/usr/bin/env python3
"""rx_probe_patch.py -- a register peek / poke command on the dongle's radio core (plan/17 WP2; the dongle twin of the mouse's `probe` module).

    rx_probe_patch.py spec  IN.hex -o SPEC.json          # IN.hex: any dongle radio core (stock, RXABS*, RXSERVO*, RXFINE*, RXTIMELOG, after relink / coalesce)
    rx_probe_patch.py check IN.hex OUT.hex [--mutations]
    rx_probe_patch.py asm                                # the stored stub against the assembler (needs keystone)

Why: the dongle's "may this core touch that" questions (Q7, Q10, Q15 of plan/17: its TIMER021, a free DPPIC020 channel, RADIO's publish words, the
DWT cycle counter) are answered by script, as the mouse's were by `ko1 cfg chainprobe`. The two images were built with different DPPI masks, so
nothing found on the mouse carries over.

The hook (V, the protocol thread 0x0E0B2D94): a host command for target 0 is copied whole into 0x23006D08 (memset 64, memcpy of the message
length at 0x0E0B231C), the thread puts 0xA0 in [0] and calls the group's handler; group 6 is `bl` at 0x0E0B2E2A (stock: 0x0E0B29B0; RXSERVO:
rs_cmd; RXFINE: rf_cmd). This post-pass points that `bl` at a stub appended behind the image end: cmd 0x6D is the probe, anything else goes on to the
old target with every register as on entry (a `b.w`, so lr still returns to the thread).

Request (group 6, cmd 0x6D): [6] op, [7..10] address LE, [11..14] value LE, [15] tag. Reply: [6] 0x50, [7] op (0xEE refused), [8..11] result LE,
[12] the tag, [13..15] 0. Whether the application core forwards all 16 bytes is U: the tag is the last request byte, so a shortened request shows
as a tag mismatch on the host, never as a wrong answer.
Ops (as the mouse probe, without its op 4): 0 read32; 1 write32 then read back; 2 write8 then read back; 3 with interrupts masked write 1 to the
address, then to the value (two task registers); 5 as 3 on two TASKS_CAPTURE registers, then both CC registers (task + 0x500) read while still
masked: result = low 16 of the first | low 16 of the second << 16. Addresses: 0x5xxxxxxx, 0xE000Exxx (system control) and 0xE0001xxx (DWT);
ops 3 and 5 both addresses 0x5xxxxxxx; words aligned (op 2 any byte). PRIMASK is restored as it was, not just cleared.
Cost: nothing per frame or per report; ~6 instructions in front of every group-6 command. No RAM.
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
SITE_CMD, STOCK_GROUP6 = 0x0E0B2E2A, 0x0E0B29B0
REPLY = 0x23006D08
CMD = 0x6D
OPS = (0, 1, 2, 3, 5)
R32, W32, W8, PAIR, CAP2 = 0, 1, 2, 3, 5
REFUSED, MARK = 0xEE, 0x50
BROKEN = ("noguard", "noalign", "notag", "cmd", "noirq", "primask", "cap", "w8", "dwt")


MRS_R6_PRIMASK, MSR_PRIMASK_R6 = ".short 0xf3ef, 0x8610", ".short 0xf386, 0x8810"   # (keystone has no M-profile special registers): mrs r6, primask; msr primask, r6


def _guard(reg, bad, ok, tmp="r3", t2="r6"):
    """reg in 0x5xxxxxxx, 0xE000Exxx or 0xE0001xxx -> ok, else -> bad."""
    return [f"lsrs {tmp}, {reg}, #28", f"cmp {tmp}, #5", f"beq {ok}", f"lsrs {tmp}, {reg}, #12", f"movw {t2}, #0xe", f"movt {t2}, #0xe", f"cmp {tmp}, {t2}", f"beq {ok}",
            f"subs {t2}, #13", f"cmp {tmp}, {t2}", f"beq {ok}", f"b {bad}"]


def _periph(reg, bad, tmp="r3"):
    """reg must be 0x5xxxxxxx and word aligned."""
    return [f"lsrs {tmp}, {reg}, #28", f"cmp {tmp}, #5", f"bne {bad}", f"tst {reg}, #3", f"bne {bad}"]


def _word(dst, off, tmp="r3"):
    return [f"ldrb {dst}, [r2, #{off}]"] + [x for k in (1, 2, 3) for x in (f"ldrb {tmp}, [r2, #{off + k}]", f"orr {dst}, {dst}, {tmp}, lsl #{8 * k}")]


def lines(broken=None):
    b = broken
    g = _guard("r1", "bad", "ok1")
    if b == "noguard":
        g = ["b ok1"]
    elif b == "dwt":
        g = g[:8] + ["b bad"]
    L = ["rp:", f"movw r2, #{REPLY & 0xFFFF:#x}", f"movt r2, #{REPLY >> 16:#x}", "ldrb r3, [r2, #5]", f"cmp r3, #{(CMD - 1) if b == 'cmd' else CMD:#x}", "beq go",
         "nop", "nop",                                                   # -> b.w the old group-6 handler (encoded at build time)
         "go:", "push {r4, r5, r6, lr}", "ldrb r0, [r2, #6]"] + _word("r1", 7) + _word("r4", 11) + g
    L += ["ok1:", "cmp r0, #2", "beq o2"] + ([] if b == "noalign" else ["tst r1, #3", "bne bad"])
    L += ["cmp r0, #0", "beq o0", "cmp r0, #1", "beq o1", "cmp r0, #3", "beq o3", "cmp r0, #5", "beq o5", "b bad",
          "o0:", "ldr r5, [r1]", "b done",
          "o1:", "str r4, [r1]", "ldr r5, [r1]", "b done",
          "o2:", "str r4, [r1]" if b == "w8" else "strb r4, [r1]", "ldrb r5, [r1]", "b done",
          "o3:"] + _periph("r1", "bad") + _periph("r4", "bad")
    mask = [MRS_R6_PRIMASK] + ([] if b == "noirq" else ["cpsid i"])
    unmask = ["cpsie i"] if b == "primask" else [MSR_PRIMASK_R6]
    L += mask + ["movs r5, #1", "str r5, [r1]", "str r5, [r4]"] + unmask + ["movs r5, #0", "b done",
          "o5:"] + _periph("r1", "bad") + _periph("r4", "bad")
    L += mask + ["movs r5, #1", "str r5, [r1]", "str r5, [r4]", "ldr.w r5, [r1, #0x500]", "ldr.w r3, [r4, #0x500]"] + unmask
    L += ["uxth r5, r5", "lsls r3, r3, #16", "orrs r5, r3"] if b != "cap" else ["uxth r5, r5", "orrs r5, r3"]
    L += ["b done",
          "bad:", f"movs r0, #{REFUSED:#x}", "movs r5, #0",
          "done:", "ldrb r3, [r2, #15]", f"movs r6, #{MARK:#x}", "strb r6, [r2, #6]", "strb r0, [r2, #7]", "strb r5, [r2, #8]", "lsrs r6, r5, #8", "strb r6, [r2, #9]",
          "lsrs r6, r5, #16", "strb r6, [r2, #10]", "lsrs r6, r5, #24", "strb r6, [r2, #11]", "nop" if b == "notag" else "strb r3, [r2, #12]",
          "movs r6, #0", "strb r6, [r2, #13]", "strb r6, [r2, #14]", "strb r6, [r2, #15]", "pop {r4, r5, r6, pc}"]
    return L


STORED_HEX = "46f60852c2f2003253796d2b01d000bf00bf70b59079d179137a41ea0321537a41ea0341937a41ea0361d47a137b44ea0324537b44ea0344937b44ea03640b0f052b0ad00b0b40f20e06c0f20e06b34203d00d3eb34200d047e0022810d011f0030f42d1002806d0012806d003280ad005281ed039e00d6839e00c600d6836e00c700d7833e00b0f052b2ed111f0030f2bd1230f052b28d114f0030f25d1eff3108672b601250d60256086f3108800251de00b0f052b18d111f0030f15d1230f052b12d114f0030f0fd1eff3108672b601250d602560d1f80055d4f8003586f31088adb21b041d4301e0ee200025d37b50269671d07115722e0a56722e0c96722e0ed6721373002656739673d67370bd"
# (the assembled stub, so a build needs no keystone; `rx_probe_patch.py asm` checks it against lines())


def ks_asm(L, addr=0x0E0C8800):
    from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB
    return bytes(Ks(KS_ARCH_ARM, KS_MODE_THUMB).asm("\n".join(L), addr)[0])


def body(broken=None):
    """The stub (position independent: every branch is local, the far one is patched in at build time)."""
    if broken is None and STORED_HEX:
        return bytes.fromhex(STORED_HEX)
    return ks_asm(lines(broken))


FAR_AT = 14                                                                 # the two nops: after movw, movt (4 + 4), ldrb, cmp, beq (2 + 2 + 2)


def load(path):
    base, img = ko1_flash.load_hex(path)
    if base != IMAGE_BASE:
        raise SystemExit(f"{path}: not a dongle radio core (base {base:#x})")
    return bytes(img)


def _rd(data, a, n):
    return bytes(data[a - IMAGE_BASE:a - IMAGE_BASE + n])


def locate(data):
    """-> dict(target, at). Refuses anything it does not recognise."""
    if len(data) < STOCK_LEN:
        raise SystemExit("not a dongle radio core (too short)")
    hw1, hw2 = struct.unpack("<HH", _rd(data, SITE_CMD, 4))
    target = rr.bl_target(hw1, hw2, SITE_CMD)
    if target is None or hw2 & 0xD000 != 0xD000:
        raise SystemExit(f"the group-6 call at {SITE_CMD:#x} is not a bl ({_rd(data, SITE_CMD, 4).hex()})")
    head = body()[:FAR_AT]
    if _rd(data, target, FAR_AT) == head:
        raise SystemExit("already carries the probe")
    if not (target == STOCK_GROUP6 or 0x0E0C8000 <= target < PAGE_END):
        raise SystemExit(f"the group-6 call goes to {target:#x}: neither the stock handler nor a tail in the last page")
    return dict(target=target, at=(IMAGE_BASE + len(data) + 15) & ~15)


def stub(loc, broken=None):
    s = bytearray(body(broken))
    if s[FAR_AT:FAR_AT + 4] != bytes.fromhex("00bf00bf"):
        raise SystemExit("the stub's far-branch slot is not where it is expected")
    s[FAR_AT:FAR_AT + 4] = rr.enc_bw(loc["at"] + FAR_AT, loc["target"])
    return bytes(s)


def edits(data, loc):
    return [(SITE_CMD, _rd(data, SITE_CMD, 4), _bl(SITE_CMD, loc["at"]),
             f"protocol thread, group 6: the probe (cmd {CMD:#x}), then {loc['target']:#x}")]


def _bl(src, dst):
    b = rr.enc_bw(src, dst)
    return b[:2] + struct.pack("<H", struct.unpack("<H", b[2:])[0] | 0x4000)


def build(data, broken=None):
    loc = locate(data)
    s = stub(loc, broken)
    if loc["at"] + len(s) > PAGE_END:
        raise SystemExit(f"no room for the probe stub below {PAGE_END:#x}")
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
        raise SystemExit(f"{path}: no room for the probe stub below {PAGE_END:#x}")
    return {"profile": "RXPROBE", "image_base": f"0x{IMAGE_BASE:08X}", "stock_sha256": hashlib.sha256(open(path, "rb").read()).hexdigest(), "mode": "pass",
            "image_length": len(data),
            "edits": [{"address": f"0x{a:08X}", "expected_old_bytes": o.hex(), "new_bytes": n.hex(), "reason": r} for a, o, n, r in edits(data, loc)],
            "appended": [{"address": f"0x{loc['at']:08X}", "bytes": s.hex(), "length": len(s)}]}


# ------------------------------------------------------------------------------------------------ reference model
def allowed(a):
    return a >> 28 == 5 or a >> 12 in (0xE000E, 0xE0001)


def model(op, a, v, tag, mem):
    """-> (reply bytes [6..16), [(address, value, size)] writes in order, the masked-write flag). mem(address, size) -> what a read returns."""
    def ref(res=0, op_=REFUSED):
        return bytes([MARK, op_]) + struct.pack("<I", res) + bytes([tag, 0, 0, 0]), [], False
    if op not in OPS or not allowed(a):
        return ref()
    if op == W8:
        return bytes([MARK, op]) + struct.pack("<I", v & 0xFF) + bytes([tag, 0, 0, 0]), [(a, v & 0xFF, 1)], False
    if a & 3:
        return ref()
    if op == R32:
        return bytes([MARK, op]) + struct.pack("<I", mem(a, 4)) + bytes([tag, 0, 0, 0]), [], False
    if op == W32:
        return bytes([MARK, op]) + struct.pack("<I", v) + bytes([tag, 0, 0, 0]), [(a, v, 4)], False
    if a >> 28 != 5 or v >> 28 != 5 or v & 3:
        return ref()
    res = 0 if op == PAIR else (mem(a + 0x500, 4) & 0xFFFF) | (mem(v + 0x500, 4) & 0xFFFF) << 16
    return bytes([MARK, op]) + struct.pack("<I", res) + bytes([tag, 0, 0, 0]), [(a, 1, 4), (v, 1, 4)], True


# ------------------------------------------------------------------------------------------------ emulation
class Emu:
    """The patched image in Unicorn (sof_servo_model.DongleCode), the system control space mapped, every write logged with PRIMASK at the time."""

    def __init__(self, img, loc):
        import tempfile
        import sof_servo_model as sm
        from unicorn import UC_HOOK_MEM_WRITE
        import unicorn.arm_const as C
        self.C = C
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "image.hex")
            ko1_flash.write_hex(p, IMAGE_BASE, img)
            self.d = sm.DongleCode(p)
        self.uc = self.d.uc
        self.uc.mem_map(0xE0000000, 0x100000)
        self.loc = loc
        self.uc.mem_write(loc["target"], bytes.fromhex("4ff0ff337047"))      # mvn r3, #0; bx lr: "the old handler ran"
        self.writes = []
        self.uc.hook_add(UC_HOOK_MEM_WRITE, lambda u, acc, a, sz, v, _: self.writes.append((a, v & (2 ** (8 * sz) - 1), sz, u.reg_read(C.UC_ARM_REG_PRIMASK) & 1)))

    def run(self, req, regs=None, primask=0):
        C = self.C
        self.uc.mem_write(REPLY, bytes(64))
        self.uc.mem_write(REPLY, req)
        for k, v in (regs or {}).items():
            self.uc.reg_write(getattr(C, "UC_ARM_REG_" + k.upper()), v)
        self.uc.reg_write(C.UC_ARM_REG_PRIMASK, primask)
        self.writes = []
        self.d.call(self.loc["at"])
        return bytes(self.uc.mem_read(REPLY, 64))

    def reg(self, k):
        return self.uc.reg_read(getattr(self.C, "UC_ARM_REG_" + k.upper()))


def _addr(rng):
    k = rng.randrange(12)
    if k < 4:
        return 0x53029000 + 4 * rng.randrange(0x200)
    if k == 4:
        return 0xE000E000 + 4 * rng.randrange(0x400)
    if k == 5:
        return 0xE0001000 + 4 * rng.randrange(0x40)
    if k == 6:
        return 0x53029000 + rng.choice((1, 2, 3)) + 4 * rng.randrange(0x200)        # unaligned
    return rng.choice((0x23006D08, 0x23028000, 0x0E0B29B0, 0x40000000, 0x60000000, 0xE000F000, 0xE0002000, 0xE0000FFC, 0xF0000000, 0x4FFFFFFC, 0x5FFFF000))


def check_image(base, out, F, cases=500, seed=1):
    """The patched image against the base: only the group-6 call changed plus the stub behind the end; the probe against the model on random requests;
    every other command reaches the old handler untouched."""
    loc = locate(base)
    s = stub(loc)
    n = 0
    want = bytearray(base)
    want[SITE_CMD - IMAGE_BASE:SITE_CMD - IMAGE_BASE + 4] = _bl(SITE_CMD, loc["at"])
    want += b"\xff" * (loc["at"] - IMAGE_BASE - len(want))
    if bytes(out[:len(want)]) != bytes(want):
        diff = [hex(IMAGE_BASE + k) for k in range(min(len(out), len(want))) if out[k] != want[k]][:4]
        F(f"bytes before the stub differ from the base with the one call redirected: {diff}")
    hw1, hw2 = struct.unpack("<HH", _rd(out, SITE_CMD, 4))
    if rr.bl_target(hw1, hw2, SITE_CMD) != loc["at"] or hw2 & 0xD000 != 0xD000:
        F("the group-6 call does not go to the stub")
    far = struct.unpack("<HH", _rd(out, loc["at"] + FAR_AT, 4))
    if far[1] & 0xD000 != 0x9000 or rr.bl_target(far[0], far[1] | 0x4000, loc["at"] + FAR_AT) != loc["target"]:
        F(f"the stub's far branch does not go to the old handler {loc['target']:#x}")
    if loc["at"] + len(s) > PAGE_END:
        F("the stub runs past the page")
    rng = random.Random(seed)
    e = Emu(out, loc)
    keep = {r: rng.getrandbits(32) for r in ("r4", "r5", "r6", "r7", "r8", "r9", "r10", "r11")}
    # every other command: the old handler, with the request and the callee-saved registers untouched, lr back to the thread
    for c in [x for x in range(256) if x != CMD][::7] + [CMD - 1, CMD + 1, 0x6A, 0x6B, 0x6C, 0x68, 0x69]:
        req = bytes([0xA0, 0, 0, rng.randrange(1, 12), 6, c] + [rng.getrandbits(8) for _ in range(12)])
        rep = e.run(req, keep)
        if e.reg("r3") != 0xFFFFFFFF or rep[:len(req)] != req or any(e.reg(r) != v for r, v in keep.items()) or [w for w in e.writes if not 0x2303D000 <= w[0] < 0x2303E000]:
            F(f"cmd {c:#x}: not passed on untouched (r3 {e.reg('r3'):#x}, reply {rep[:len(req)].hex()}, writes {e.writes[:3]})")
        n += 1
    # the real handler behind the stub (RXSERVO / RXFINE commands, the stock group 6): the same reply through the stub as without it
    if loc["target"] != STOCK_GROUP6:
        import tempfile
        import sof_servo_model as sm
        runs = {}
        for name, im, fn in (("base", base, loc["target"]), ("out", out, loc["at"])):
            with tempfile.TemporaryDirectory() as tmp:
                pth = os.path.join(tmp, "image.hex")
                ko1_flash.write_hex(pth, IMAGE_BASE, im)
                dc = sm.DongleCode(pth)
            dc.uc.mem_write(STOCK_GROUP6, bytes.fromhex("4ff0ff337047"))
            got = []
            for c in (0x69, 0x6B, 0x6C, 0x01):
                dc.uc.mem_write(REPLY, bytes(64))
                dc.uc.mem_write(REPLY, bytes([0xA0, 0, 0, 1, 6, c]))
                dc.call(fn)
                got.append(bytes(dc.uc.mem_read(REPLY, 64)))
            runs[name] = got
        if runs["base"] != runs["out"]:
            F(f"the old handler's replies differ through the stub: {[(a.hex()[:24], b.hex()[:24]) for a, b in zip(runs['base'], runs['out']) if a != b][:2]}")
        n += 1
    # the probe
    for k in range(cases):
        op = rng.choice(OPS + OPS + (4, 6, 7, 0xFF))
        a = _addr(rng)
        v = rng.getrandbits(32) if op not in (PAIR, CAP2) or rng.random() < 0.15 else _addr(rng) if rng.random() < 0.3 else 0x53028000 + 4 * rng.randrange(0x18)
        tag = rng.randrange(1, 256)
        pm = rng.choice((0, 0, 1))
        for x in {a, a + 0x500, v & ~3, (v & ~3) + 0x500}:
            if x < 0xFFFFFFF0 and (0x50000000 <= x < 0x60000000 or 0xE0000000 <= x < 0xE0100000):
                e.uc.mem_write(x & ~3, struct.pack("<I", rng.getrandbits(32)))
        mem = lambda x, sz: int.from_bytes(e.uc.mem_read(x, sz), "little")
        want_rep, want_w, masked = model(op, a, v, tag, mem)
        req = bytes([0xA0, 0, 0, 10, 6, CMD, op]) + struct.pack("<II", a, v) + bytes([tag])
        try:
            rep = e.run(req, keep, pm)
        except Exception as x:                                       # a fault in the stub
            F(f"probe op {op} at {a:#x} value {v:#x}: {x}")
            continue
        got_w = [(w[0], w[1], w[2]) for w in e.writes if not (0x2303D000 <= w[0] < 0x2303E000 or REPLY + 6 <= w[0] < REPLY + 16)]
        bad_mask = masked and any(not w[3] for w in e.writes if (w[0], w[1], w[2]) in want_w)
        if rep[6:16] != want_rep or got_w != want_w or bad_mask or e.reg("primask") & 1 != pm or any(e.reg(r) != v_ for r, v_ in keep.items()) or rep[:6] != req[:6]:
            F(f"probe case {k}: op {op} at {a:#x} value {v:#x} tag {tag} primask {pm}: reply {rep[6:16].hex()} want {want_rep.hex()}; writes {got_w[:3]} want {want_w}; "
              f"masked writes ok {not bad_mask}; primask after {e.reg('primask') & 1}")
        n += 1
    return n


def check(inp, outp, quick=False):
    base, out = load(inp), load(outp)
    fails = []
    n = check_image(base, out, fails.append, cases=200 if quick else 800)
    for f in fails[:20]:
        print("  [FAIL]", f)
    if not fails:
        print(f"  [PASS] probe: {n} cases on the real stub; {len(stub(locate(base)))} bytes at {locate(base)['at']:#x}, other commands to {locate(base)['target']:#x}")
    print("RESULT:", "PASS" if not fails else "FAIL")
    return 1 if fails else 0


def mutations(inp):
    base = load(inp)
    missed = 0
    for m in BROKEN:
        img, _, _ = build(base, m)
        fails = []
        try:
            check_image(base, img, fails.append, cases=200)
        except Exception as x:
            fails.append(f"crash: {x}")
        print(f"  mutation {m:8s}: {len(fails):3d} failures" + (f"   ({fails[0][:100]})" if fails else "   <- NOT CAUGHT"))
        missed += not fails or fails[0].startswith("crash")
    return missed


def asm_check():
    got = ks_asm(lines()).hex()
    print(f"  stub: {'ok' if got == STORED_HEX else 'DIFFERS ' + got}")
    return got != STORED_HEX


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("spec", "check", "asm", "build"))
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
    if a.cmd == "build":
        img, loc, s = build(load(a.inp))
        ko1_flash.write_hex(a.output, IMAGE_BASE, img)
        print(f"wrote {a.output}: stub {len(s)} bytes at {loc['at']:#x}")
        return 0
    rc = check(a.inp, a.out)
    if a.mutations:
        rc |= 1 if mutations(a.inp) else 0
    return rc


if __name__ == "__main__":
    sys.exit(main())
