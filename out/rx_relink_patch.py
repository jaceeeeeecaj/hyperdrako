#!/usr/bin/env python3
"""rx_relink_patch.py -- the dongle forgets the abs baseline at link-up, so a mouse reset no longer makes the cursor jump (plan/archive/tasks/AGENT_TASK_rx_abs_correctness.md).

    rx_relink_patch.py spec  IN.hex -o SPEC.json         # IN.hex: a dongle radio core with abs (RXABS, RXABSSOF, RXSERVO[OFF], RXFINE[OFF], RXTIMELOG)
    rx_relink_patch.py check IN.hex OUT.hex [--mutations]
    rx_relink_patch.py asm                               # the stored stub bodies against the assembler (needs keystone)

The problem (V, out/abs_patch.py `dongle`): the baseline (0x23007EE4: valid byte, x, y) outlives a mouse reset. The mouse's totals restart at 0, so the first
totals frame hands on new - old baseline unless a step of 16384 resyncs.

The fix: the radio interrupt's link-up block (0x23001F24) runs once per link, on the first accepted frame after the linked flag (rf_cb_table+0x40, 0x23006E1C)
was cleared by the link start / loss path (0x23001480) (V). Its last call, `bl 0x23001F4C`, goes through the sof_sm_start veneer 0x23002610. Stock gates that
call to 8 kHz (`bne` 0x23001F4A); RXSERVO already moved the gate into rs_gate and RXFINE puts rf_entry in front (told apart by lr). This post-pass points
the veneer's literal at a stub appended behind the image end:
    gate  (RXABS, RXABSSOF, RXTIMELOG: literal = sof_sm_start, bne in place): bne -> nop; stub: valid = 0, then stock's test (rate 0x80 -> sof_sm_start).
    chain (RXSERVO, RXFINE: literal in the tail page, bne already a nop):     stub: valid = 0 only when lr is the link-up call's (0x23001F51), then on to
                                                                              the old target with registers and flags as on entry.
The radio interrupt is level 1 and the receive interrupt that dispatches the frame is level 3 (V, irq_connect), so the first frame of the new link finds the
baseline invalid and only sets it (delta 0). H: every mouse reset passes through a link loss and a new link (the rebooted mouse must re-acquire).
Cost: ~8 instructions once per link; nothing per frame. No RAM other than the existing valid byte. Applied before xtal / the clock variant.
Not a timer: with the link up the totals are continuous, and a resync after a pause would drop the first frame's counts (the check shows the dispatcher keeps them).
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

IMAGE_BASE, STOCK_LEN = 0x0E0B1000, 94212
OLD_PAGE_END = 0x0E0C9000                           # the end of the 4 KiB page the stock image ends in: every dongle pass's limit until 2026-11-15
PAGE_END = 0x0E0DE000                               # the proven code end (M 2026-11-15, rxspaceprobe: markers written and run up to 0x0E0DE020); one limit for
                                                    # every dongle post-pass (plan/19 T0a). Past it the flash is erased to 0x0E0E2000 but unproven
RAM_DELTA = 0x14F3C2E4
BLOCK_FLASH, BLOCK_RAM, BLOCK_LEN = 0x0E0C44BC, 0x230007A0, 0x3B48
VENEER_OP = bytes.fromhex("5ff800f0")              # ldr.w pc, [pc, #-0]
BASELINE, RATE = 0x23007EE4, 0x2300841D
ABS_HOOK, ABS_HOOK_OLD = 0x0E0C4A60, bytes.fromhex("bdf81330adf80a30bdf81530adf80c30")
VENEER = 0x23002610
LIT = VENEER + 4 - RAM_DELTA                       # = rx_servo_patch.SITE_START
BNE = 0x23001F4A - RAM_DELTA                       # = rx_servo_patch.SITE_BNE
CALL, CALL_LR = 0x23001F4C, 0x23001F51
START_FN = 0x0E0B4A74
BNE_OLD, NOP = bytes.fromhex("01d1"), bytes.fromhex("00bf")

GATE = ["push {r0, r1}", f"movw r0, #{BASELINE & 0xFFFF:#x}", f"movt r0, #{BASELINE >> 16:#x}", "movs r1, #0", "strb r1, [r0]",
        f"movw r0, #{RATE & 0xFFFF:#x}", f"movt r0, #{RATE >> 16:#x}", "ldrb r0, [r0]", "cmp r0, #0x80", "pop {r0, r1}", "bne ret", "nop", "nop", "ret:", "bx lr"]
CHAIN = ["push {r0, r1}", f"movw r0, #{CALL_LR & 0xFFFF:#x}", f"movt r0, #{CALL_LR >> 16:#x}", "cmp lr, r0", "bne go",
         f"movw r0, #{BASELINE & 0xFFFF:#x}", f"movt r0, #{BASELINE >> 16:#x}", "movs r1, #0", "strb r1, [r0]", "go:", "pop {r0, r1}", "nop", "nop"]
STORED = {"gate": "03b447f6e460c2f200300021017048f21d40c2f200300078802803bc01d100bf00bf7047",
          "chain": "03b441f65170c2f20030864505d147f6e460c2f200300021017003bc00bf00bf"}
BROKEN = ("noclear", "nogate", "nolr", "addr")


def _mutate(lines, broken):
    if broken == "noclear":
        return [x if x != "strb r1, [r0]" else "nop" for x in lines]
    if broken == "nogate":
        return [x if x != "bne ret" else "nop" for x in lines]
    if broken == "nolr":
        return [x if x != "bne go" else "nop" for x in lines]
    if broken == "addr":
        return [x.replace(f"#{BASELINE & 0xFFFF:#x}", f"#{(BASELINE + 2) & 0xFFFF:#x}") for x in lines]
    return lines


def ks_asm(lines, addr=0x0E0C8800):
    from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB
    return bytes(Ks(KS_ARCH_ARM, KS_MODE_THUMB).asm("\n".join(lines), addr)[0])


def body(mode, broken=None):
    if broken is None:
        return bytes.fromhex(STORED[mode])
    return ks_asm(_mutate(GATE if mode == "gate" else CHAIN, broken))


def bl_target(hw1, hw2, addr):
    if hw1 & 0xF800 != 0xF000 or hw2 & 0x9000 != 0x9000:
        return None
    s = (hw1 >> 10) & 1
    j1, j2 = (~(hw2 >> 13) ^ s) & 1, (~(hw2 >> 11) ^ s) & 1
    imm = (s << 24) | (j1 << 23) | (j2 << 22) | ((hw1 & 0x3FF) << 12) | ((hw2 & 0x7FF) << 1)
    return (addr + 4 + imm - ((1 << 25) if s else 0)) & 0xFFFFFFFF


def enc_bw(addr, target):
    off = target - (addr + 4)
    if off % 2 or not -(1 << 24) <= off < (1 << 24):
        raise SystemExit(f"b.w from {addr:#x} to {target:#x} is out of range")
    s, i1, i2 = (off >> 24) & 1, (off >> 23) & 1, (off >> 22) & 1
    j1, j2 = (~(i1 ^ s)) & 1, (~(i2 ^ s)) & 1
    return struct.pack("<HH", 0xF000 | (s << 10) | ((off >> 12) & 0x3FF), 0x9000 | (j1 << 13) | (j2 << 11) | ((off >> 1) & 0x7FF))


def veneer_callers(data):
    blk = data[BLOCK_FLASH - IMAGE_BASE:BLOCK_FLASH - IMAGE_BASE + BLOCK_LEN]
    out = []
    for o in range(0, len(blk) - 4, 2):
        hw1, hw2 = struct.unpack_from("<HH", blk, o)
        if hw2 & 0xD000 == 0xD000 and bl_target(hw1, hw2, BLOCK_RAM + o) == VENEER:
            out.append(BLOCK_RAM + o)
    return out


def _rd(data, a, n):
    return bytes(data[a - IMAGE_BASE:a - IMAGE_BASE + n])


def load(path):
    base, img = ko1_flash.load_hex(path)
    if base != IMAGE_BASE:
        raise SystemExit(f"{path}: not a dongle radio core (base {base:#x})")
    return bytes(img)


def locate(data):
    """-> dict(mode, target, at). Refuses anything it does not recognise."""
    if len(data) < STOCK_LEN:
        raise SystemExit("not a dongle radio core (too short)")
    if _rd(data, ABS_HOOK, 16) == ABS_HOOK_OLD:
        raise SystemExit("relink needs abs: the dispatcher's dx / dy copy is stock (no baseline)")
    if _rd(data, VENEER - RAM_DELTA, 4) != VENEER_OP:
        raise SystemExit("the link-up veneer 0x23002610 is not a veneer")
    target = struct.unpack("<I", _rd(data, LIT, 4))[0] & ~1
    bne, callers = _rd(data, BNE, 2), veneer_callers(data)
    head = {m: bytes.fromhex(STORED[m])[:bytes.fromhex(STORED[m]).rfind(bytes.fromhex("00bf00bf"))] for m in STORED}      # up to the far branch
    if any(_rd(data, target, len(h)) == h for h in head.values()):
        raise SystemExit("already carries relink")
    if target == START_FN and bne == BNE_OLD and callers == [CALL]:
        mode = "gate"
    elif 0x0E0C8000 <= target < PAGE_END and bne == NOP and CALL in callers:
        mode = "chain"
    else:
        raise SystemExit(f"link-up call in an unknown state (literal {target:#x}, bne {bne.hex()}, callers {[hex(c) for c in callers]})")
    return dict(mode=mode, target=target, at=(IMAGE_BASE + len(data) + 15) & ~15)


def stub(loc, broken=None):
    b = bytearray(body(loc["mode"], broken))
    k = b.rfind(bytes.fromhex("00bf00bf"))
    b[k:k + 4] = enc_bw(loc["at"] + k, START_FN if loc["mode"] == "gate" else loc["target"])
    return bytes(b)


def edits(data, loc):
    E = []
    if loc["mode"] == "gate":
        E.append((BNE, BNE_OLD, NOP, "link-up: the 8 kHz test moves into the relink stub"))
    E.append((LIT, _rd(data, LIT, 4), struct.pack("<I", loc["at"] | 1), f"link-up veneer: relink stub (abs baseline invalid), then {'the stock gate' if loc['mode'] == 'gate' else hex(loc['target'])}"))
    return E


def build(data, broken=None):
    loc = locate(data)
    s = stub(loc, broken)
    if loc["at"] + len(s) > PAGE_END:
        raise SystemExit(f"no room for the relink stub below {PAGE_END:#x}")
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
        raise SystemExit(f"{path}: no room for the relink stub below {PAGE_END:#x}")
    return {"profile": "RELINK", "image_base": f"0x{IMAGE_BASE:08X}", "stock_sha256": hashlib.sha256(open(path, "rb").read()).hexdigest(), "mode": "pass",
            "image_length": len(data),
            "edits": [{"address": f"0x{a:08X}", "expected_old_bytes": o.hex(), "new_bytes": n.hex(), "reason": r} for a, o, n, r in edits(data, loc)],
            "appended": [{"address": f"0x{loc['at']:08X}", "bytes": s.hex(), "length": len(s)}]}


# ------------------------------------------------------------------------------------------------ emulation
def _code(img):
    import tempfile
    import sof_servo_model as sm
    with tempfile.TemporaryDirectory() as tmp:
        p = os.path.join(tmp, "image.hex")
        ko1_flash.write_hex(p, IMAGE_BASE, img)
        return sm.DongleCode(p)


def _end(img, rate, cc5, link_up, sofstate=0, arrival=0):
    """The real radio interrupt (sof_servo_model.DongleCode.end): link_up = the first accepted frame of a link."""
    import sof_servo_model as sm
    d = _code(img)
    d.b(0x230083C5, 1)
    d.uc.mem_write(BASELINE, struct.pack("<BxHH", 1, 0x1234, 0x5678))
    d.w(0x5F9A3000 + 0x554, cc5)
    d.b(RATE, rate)
    d.b(0x230083C2, sofstate)
    if link_up:
        g = sm.Dongle(sof=sm.Sof(state=sofstate, counting=d.b(0x230083C4), cur=0, prev=0, count=0))
    else:
        g = sm.Dongle(sof=sm.Sof(state=sofstate, cur=100, prev=225), hits=1, linked=1)
    d.end(g, sm.Frame(timer=arrival), link_up=link_up)
    ram = bytearray(d.uc.mem_read(0x23000000, 0x3D000))
    return bytes(ram[BASELINE - 0x23000000:BASELINE - 0x23000000 + 6]), ram, bytes(d.uc.mem_read(0x5F9A3000, 0x1000))


def _dispatcher(img):
    import tempfile
    import dongle_emu
    with tempfile.TemporaryDirectory() as tmp:
        p = os.path.join(tmp, "image.hex")
        ko1_flash.write_hex(p, IMAGE_BASE, img)
        return dongle_emu.Dongle(p)


def _send(d, x, y):
    d.put_frame(bytes([7, 0x0A, 0, x & 0xFF, (x >> 8) & 0xFF, y & 0xFF, (y >> 8) & 0xFF]))
    ent = [p for t, p in d.dispatch()[1] if t == 2]
    return struct.unpack_from("<hh", ent[0], 2) if ent else None


def reset_case(img, invalidate, seed=7, trials=16):
    """Session 1 leaves a baseline; the mouse resets (totals from 0); `invalidate` = what link-up leaves in the valid byte (relink: 0, without: untouched).
    -> (trials with a jump on the first frame, trials where the later deltas did not equal the motion)."""
    rng = random.Random(seed)
    jumps = wrong = 0
    for _ in range(trials):
        d = _dispatcher(img)
        tx = ty = 0
        for _ in range(rng.randint(3, 30)):
            tx, ty = (tx + rng.randint(-900, 900)) & 0xFFFF, (ty + rng.randint(-900, 900)) & 0xFFFF
            _send(d, tx, ty)
        if invalidate:
            d.uc.mem_write(BASELINE, b"\x00")
        tx = ty = 0
        got, moved = [0, 0], [0, 0]
        for k in range(rng.randint(5, 30)):
            sx, sy = rng.randint(-300, 300), rng.randint(-300, 300)
            tx, ty = (tx + sx) & 0xFFFF, (ty + sy) & 0xFFFF
            r = _send(d, tx, ty)
            if k == 0:
                jumps += r != (0, 0)
                continue
            moved[0] += sx
            moved[1] += sy
            got[0] += r[0]
            got[1] += r[1]
        wrong += got != moved
    return jumps, wrong


def check_image(base, out, F, broken=None, quick=False):
    import sof_servo_model as sm
    loc = locate(base)
    s = stub(loc, broken)
    n = 0
    sites = set()
    for a, _, new, _ in edits(base, loc):
        sites.update(range(a - IMAGE_BASE, a - IMAGE_BASE + len(new)))
        if out[a - IMAGE_BASE:a - IMAGE_BASE + len(new)] != new:
            F(f"edit at {a:#x} not applied")
    if any(out[i] != base[i] for i in range(len(base)) if i not in sites):
        F("bytes differ from the base outside the edit sites")
    if out[len(base):] != b"\xff" * (loc["at"] - IMAGE_BASE - len(base)) + s:
        F("behind the base image: not 0xFF fill then exactly the stub")
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
    tgt = START_FN if loc["mode"] == "gate" else loc["target"]
    for i in Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS).disasm(s, loc["at"]):
        if i.mnemonic.startswith(("b", "cb")) and "#" in i.op_str and i.mnemonic not in ("bx", "blx", "bic", "bics"):
            t = int(i.op_str.split("#")[1], 16)
            if not (loc["at"] <= t < loc["at"] + len(s) or t == tgt):
                F(f"stub branch at {i.address:#x} to {t:#x}")
    rates = (0x40, 0x80, 0x20) if quick else sorted(sm.RATES)
    code_ram = [a + RAM_DELTA - 0x23000000 + k for a, _, new, _ in edits(base, loc) for k in range(len(new))]       # the edited code's RAM-block copy

    def mask(ram):
        for i in code_ram:
            ram[i] = 0
        return ram
    # link-up: baseline invalid, x / y kept, all other RAM and the SOF timer as the base leaves them (so the servo / fine gates are unchanged)
    for rate in rates:
        for cc5 in (0, 1, (30 << 16) | 1):
            for st in (0, 3):
                bb, rb, tb = _end(base, rate, cc5, True, st)
                bo, ro, to = _end(out, rate, cc5, True, st)
                n += 1
                if bo != b"\x00" + bb[1:]:
                    F(f"link-up rate {rate:#x} cc5 {cc5:#x} state {st}: baseline {bo.hex()}, want 00{bb[1:].hex()}")
                rb[BASELINE - 0x23000000] = ro[BASELINE - 0x23000000] = 0
                if mask(rb) != mask(ro) or tb != to:
                    F(f"link-up rate {rate:#x} cc5 {cc5:#x} state {st}: RAM or SOF timer differ from the base")
    # an ordinary frame end with the servo state running (RXFINE's evaluation reaches the same veneer with another lr): nothing differs, baseline kept
    for rate in (0x40, 0x80):
        for cc5 in (0, 1, (30 << 16) | 1):
            for arrival in ((40,) if quick else (5, 40, 90)):
                bb, rb, tb = _end(base, rate, cc5, False, 3, arrival)
                bo, ro, to = _end(out, rate, cc5, False, 3, arrival)
                n += 1
                if bo != bb or bo[0] != 1 or mask(rb) != mask(ro) or tb != to:
                    F(f"frame end rate {rate:#x} cc5 {cc5:#x} arrival {arrival}: differs from the base (baseline {bo.hex()})")
    # the reset scenario on the real dispatcher: no jump, exact deltas afterwards
    if not quick:
        j, w = reset_case(out, invalidate=True)
        n += 1
        if j or w:
            F(f"mouse reset after link-up: {j} jumps, {w} wrong sums")
    return n


def check(inp, outp, quick=False):
    base, out = load(inp), load(outp)
    fails = []
    n = check_image(base, out, fails.append, quick=quick)
    loc = locate(base)
    for f in fails[:20]:
        print("  [FAIL]", f)
    if not fails:
        print(f"  [PASS] relink ({loc['mode']}): {n} cases on the real radio interrupt and dispatcher; stub {len(stub(loc))} bytes at {loc['at']:#x}")
    print("RESULT:", "PASS" if not fails else "FAIL")
    return 1 if fails else 0


def mutations(inp):
    base = load(inp)
    mode = locate(base)["mode"]
    missed = 0
    for m in BROKEN:
        if (m == "nogate" and mode != "gate") or (m == "nolr" and mode != "chain"):
            continue
        img, _, _ = build(base, m)
        fails = []
        try:
            check_image(base, img, fails.append, broken=None, quick=True)
        except Exception as e:                                # a crash in emulation counts as caught
            fails.append(str(e))
        print(f"  mutation {m:8s}: {len(fails):3d} failures" + ("" if fails else "   <- NOT CAUGHT"))
        missed += not fails
    return missed


def asm_check():
    bad = 0
    for mode, lines in (("gate", GATE), ("chain", CHAIN)):
        got = ks_asm(lines).hex()
        print(f"  {mode}: {'ok' if got == STORED[mode] else 'DIFFERS ' + got}")
        bad += got != STORED[mode]
    return bad


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("spec", "check", "asm", "reset-demo"))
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
    if a.cmd == "reset-demo":
        img = load(a.inp)
        print("without relink (baseline kept across the reset): jumps %d, wrong sums %d" % reset_case(img, invalidate=False))
        print("with relink    (baseline invalid after link-up): jumps %d, wrong sums %d" % reset_case(img, invalidate=True))
        return 0
    rc = check(a.inp, a.out)
    if a.mutations:
        rc |= 1 if mutations(a.inp) else 0
    return rc


if __name__ == "__main__":
    sys.exit(main())
