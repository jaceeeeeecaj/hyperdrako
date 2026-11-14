#!/usr/bin/env python3
"""rx_ruler_patch.py -- the fine servo's ruler on TIMER021, with the frame's arrival captured in hardware (plan/17 WP5; dongle feature `ruler`).

    rx_ruler_patch.py spec  IN.hex -o SPEC.json          # IN.hex: an RXFINE / RXFINEOFF radio core (after the --fine-setpoint variant, before relink / coalesce / rxprobe)
    rx_ruler_patch.py check IN.hex OUT.hex [--mutations]
    rx_ruler_patch.py asm                                # the stored stubs against the assembler (needs keystone)

Why. v8 samples d = now - SOF in the radio interrupt, with both on TIMER131 (slow global domain, FLL16M; its capture registers carry upper bits that are not
the count). `now` is a software capture inside the evaluation, so every sample carries the radio interrupt's latency. On the dongle the radio core's own
TIMER021 is free and usable, and a RADIO event can be captured on it through DPPIC020 channel 10 (M, 2026-11-13, `rxprobe`).
**The event is CRCOK (PUBLISH_CRCOK +0x32C, unwritten by stock), not ADDRESS.** ADDRESS publishes on stock's channel 2, which stock enables at link start,
after a missed slot (slot-timer interrupt 0x2300226A) and in the radio interrupt, to clear TIMER020 at the next frame in hardware (V). The first ruler
re-pointed ADDRESS to channel 10 and so broke that re-alignment: the link crashed at 8 kHz (M, 2026-11-13). CRCOK fires on reception only (never for the
ACK) and only for good frames, the only ones evaluated, at a fixed point after the frame's end.

What changes (three edits, three stubs behind the image end; v8's estimator, gates and law are untouched):
  * the evaluation: the 16 bytes that compute d and the SOF-pair gap from TIMER131 (rf_eval, `subs r2, r1, r2` .. `uxtb r0, r0`) start with a b.w to
    rr_eval. It reads A = TIMER021 CC3 (the ADDRESS capture) and now = a TIMER021 capture, age = now - A, and keeps K, a slow mean of age (+-1/16 us a
    sample). E = A + K is the evaluation time without its jitter. (A is the CRCOK capture.) d = E - S, where S is the last SOF at or before E (TIMER021 CC1, else CC2), at full
    width; gap = CC1 - CC2. So d means what v8's set points always meant (the evaluation against the SOF), minus the interrupt's spread. Then back to the
    instruction after the old block. A route not armed (a link start rewrites the words) or an age outside AGE_MIN..AGE_MAX (a stale capture, or the
    ACK's own ADDRESS) goes back with gap 0: v8 itself finds the sample unusable (its unusable-SOF count), never a wrong d.
  * the USB interrupt's SOF branch: the call goes to rr_sof first, which keeps the last two SOF times on TIMER021 (CC2 = CC1, TASKS_CAPTURE[1]), then
    goes on to the old SOF function (TIMER131 keeps its captures: stock's servo and v9 read them).
  * group 6: cmd 0x6E is the ruler's status, anything else goes on to the old handler.
Arming (in rr_eval, whenever PUBLISH_CRCOK is not ours): RADIO PUBLISH_CRCOK = ch 10, TIMER021 SUBSCRIBE_CAPTURE[3] = ch 10, DPPIC020 CHENSET ch 10;
TIMER021 set up and started once per power-up (marker in its CC5); the RAM block initialised behind its magic word. Stock's ADDRESS word and channel 2
are never touched (the check fails on any write to them).

CRCOK is a receive event, so the ACK cannot overwrite the capture. The age gate (0..250 us) still turns a stale capture into an unusable sample, and the
age range seen is in the status (min, max).

RAM: RB = 0x23028040, 28 bytes (behind fine's 64 at 0x23028000): +0 magic "RULR", +4 re-arms, +6 age rejects, +8 samples, +10 K (Q4 us), +12 age min, +14 age
max, +16 last age, +18 longest gap between evaluated arrivals (us, saturating at 65535), +20 gaps >= 5 ms, +22 the last such (u16 each), +24 the previous arrival (u32). Cost: SOF interrupt +5 instructions; an evaluation with v8 set about 45 instead of 9.
Ledger (plan/17 section 1b): production (L1). The status command and the age statistics are diagnostic inside production.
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

IMAGE_BASE, PAGE_END = rr.IMAGE_BASE, rr.PAGE_END
T021, RADIO, DPPI = 0x53029000, 0x5302C000, 0x53022000
PUB_ADDRESS = RADIO + 0x30C                             # stock's: ADDRESS -> ch 2 -> TIMER020 CLEAR + CAPTURE[4]. Never touched (see the docstring)
PUB_CRCOK = RADIO + 0x32C                               # unwritten by stock (V, fwir touch RADIO): the ruler's event
CH = 10
WORD = 0x80000000 | CH
MARK = 0x52554C52                                       # TIMER021 CC5 once set up ("RULR"); a count it is never compared against matters not: no shorts, no interrupt, no publish
RB, RB_LEN, RB_MAGIC = 0x23028040, 28, 0x524C5552        # "RULR"
O_REARM, O_REJ, O_USED, O_K, O_MIN, O_MAX, O_LAST = 4, 6, 8, 10, 12, 14, 16
O_GMAX, O_NLONG, O_GLAST, O_PREV = 18, 20, 22, 24          # inter-arrival: longest (us, saturating), gaps >= LONG_GAP, the last such, the previous arrival (u32)
LONG_GAP = 5000
AGE_MIN, AGE_MAX, K0 = 0, 250, 6                        # us; K starts at 6 (CRCOK -> evaluation, from the ADDRESS run's 27 us minus the frame's rest, H) and walks to the measured mean
SITE_OLD = bytes.fromhex("8a1a00d5fa32884238bf801f401ac0b2")   # rf_eval: subs r2,r1,r2; bpl; adds r2,#250; cmp r0,r1; it lo; sublo r0,#6; subs r0,r0,r1; uxtb r0,r0
SOF_SITE, SITE_CMD, STOCK_GROUP6 = 0x0E0B80CE, 0x0E0B2E2A, 0x0E0B29B0
REPLY, CMD = 0x23006D08, 0x6E
BROKEN = ("nogate", "noarm", "k", "s0", "gap", "sofcopy", "magic", "noch", "kupd", "pass", "addr", "glong")      # addr: the first version's route (stock's ADDRESS word)


def _i(r, v):
    return [f"movw {r}, #{v & 0xFFFF:#x}", f"movt {r}, #{v >> 16:#x}"]


def _inc(off, base="r4", t="r3"):
    return [f"ldrh {t}, [{base}, #{off}]", f"adds {t}, #1", f"strh {t}, [{base}, #{off}]"]


def eval_lines(b=None):
    """Entered by b.w from rf_eval (r0..r3, ip free; r4..r7 rf_eval's: kept). Leaves r0 = d, r2 = gap at the far branch 'back', or goes to 'inv'."""
    L = ["rr_eval:", "push {r4, r5}"] + _i("ip", T021) + _i("r1", PUB_ADDRESS if b == "addr" else PUB_CRCOK) + ["ldr r3, [r1]"] + _i("r2", WORD) + ["cmp r3, r2", "bne rr_arm"]
    L += _i("r4", RB) + ["ldr r3, [r4]"] + _i("r5", RB_MAGIC) + ["cmp r3, r5", "nop" if b == "magic" else "bne rr_arm"]
    L += ["movs r3, #1", "str.w r3, [ip, #0x40]", "ldr.w r3, [ip, #0x540]", "ldr.w r1, [ip, #0x54c]", "subs r3, r3, r1"]
    L += [] if b == "nogate" else [f"cmp r3, #{AGE_MIN}", "blt rr_bad", f"cmp r3, #{AGE_MAX}", "bgt rr_bad"]
    # the gap since the previous evaluated arrival (diagnostic: is the 10.7 ms dropout on the radio side?)
    L += [f"ldr r5, [r4, #{O_PREV}]", f"str r1, [r4, #{O_PREV}]", "cmp r5, #0", "beq rr_g3", "subs r0, r1, r5", "movw r5, #0xffff", "cmp r0, r5", "bls rr_g1", "mov r0, r5",
          "rr_g1:", f"ldrh r5, [r4, #{O_GMAX}]", "cmp r0, r5", "bls rr_g2", f"strh r0, [r4, #{O_GMAX}]", "rr_g2:", f"movw r5, #{LONG_GAP + (1 if b == 'glong' else 0)}", "cmp r0, r5", "blo rr_g3",
          f"strh r0, [r4, #{O_GLAST}]", f"ldrh r5, [r4, #{O_NLONG}]", "adds r5, #1", f"strh r5, [r4, #{O_NLONG}]", "rr_g3:"]
    L += [f"strh r3, [r4, #{O_LAST}]", f"ldrh r5, [r4, #{O_MIN}]", "cmp r3, r5", "bhs rr_n1", f"strh r3, [r4, #{O_MIN}]", "rr_n1:",
          f"ldrh r5, [r4, #{O_MAX}]", "cmp r3, r5", "bls rr_n2", f"strh r3, [r4, #{O_MAX}]", "rr_n2:",
          f"ldrh r5, [r4, #{O_K}]", "add.w r1, r1, r5, lsr #4" if b != "k" else "add.w r1, r1, r5, lsr #3",
          "lsls r3, r3, #4", "cmp r3, r5", "beq rr_k0", "bhi rr_ku", "subs r5, #1", "b rr_k0", "rr_ku:", "nop" if b == "kupd" else "adds r5, #1",
          "rr_k0:", f"strh r5, [r4, #{O_K}]"] + _inc(O_USED)
    L += ["ldr.w r2, [ip, #0x544]", "ldr.w r3, [ip, #0x548]", "subs r0, r1, r2"] + (["b rr_s1"] if b == "s0" else ["bpl rr_s1"]) + ["subs r0, r1, r3", "rr_s1:"]
    L += ["subs r2, r2, r3" if b != "gap" else "subs r2, r3, r2", "rr_out:", "pop {r4, r5}", "rr_back:", "nop", "nop",   # -> b.w the instruction after the old block
          # refused: back the same way with gap 0, so v8 itself finds the sample unusable after its stretch-in-flight block (which runs for every sample)
          "rr_bad:"] + _inc(O_REJ) + ["rr_no:", "movs r0, #0", "movs r2, #0", "b rr_out",
          "rr_arm:"]
    L += [] if b == "noarm" else ["str r2, [r1]"]
    L += ["str.w r2, [ip, #0xcc]"] + _i("r3", DPPI) + (["mov.w r1, #0x800"] if b == "noch" else [f"mov.w r1, #{1 << CH:#x}"]) + ["str.w r1, [r3, #0x504]",
          "ldr.w r3, [ip, #0x554]"] + _i("r1", MARK) + ["cmp r3, r1", "beq rr_a1",
          "movs r3, #1", "str.w r3, [ip, #4]", "movs r3, #5", "str.w r3, [ip, #0x510]", "movs r3, #3", "str.w r3, [ip, #0x508]", "movs r3, #1", "str.w r3, [ip, #0xc]",
          "str.w r3, [ip]", "str.w r1, [ip, #0x554]",
          "rr_a1:"] + _i("r4", RB) + ["ldr r3, [r4]"] + _i("r5", RB_MAGIC) + ["cmp r3, r5", "beq rr_a2", "movs r3, #0", "str r3, [r4, #4]", "str r3, [r4, #8]",
          "str r3, [r4, #16]", "str r3, [r4, #20]", "str r3, [r4, #24]", f"movs r3, #{K0 * 16 & 0xFF:#x}" if K0 * 16 < 256 else f"mov.w r3, #{K0 * 16}", f"strh r3, [r4, #{O_K}]", "movw r3, #0xffff",
          f"strh r3, [r4, #{O_MIN}]", "movs r3, #0", f"strh r3, [r4, #{O_MAX}]", "str r5, [r4]",
          "rr_a2:"] + _inc(O_REARM) + ["b rr_no"]
    return L


def sof_lines(b=None):
    """In front of the old SOF function (same registers: r3, ip free at its entry)."""
    return ["rr_sof:"] + _i("ip", T021) + ([] if b == "sofcopy" else ["ldr.w r3, [ip, #0x544]", "str.w r3, [ip, #0x548]"]) + ["movs r3, #1", "str.w r3, [ip, #0x44]",
            "rr_sof_go:", "nop", "nop"]                                                                                  # -> b.w the old SOF function


def cmd_lines(b=None):
    return (["rr_cmd:"] + _i("r2", REPLY) + ["ldrb r3, [r2, #5]", f"cmp r3, #{CMD - 1 if b == 'pass' else CMD:#x}", "beq rr_st", "rr_cmd_go:", "nop", "nop",   # -> b.w the old handler
            "rr_st:", "movs r3, #0x52", "strb r3, [r2, #6]"] + _i("r1", PUB_CRCOK) + ["ldr r3, [r1]"] + _i("r1", WORD) + ["cmp r3, r1", "bne rr_s0", "movs r3, #1", "b rr_s9",
            "rr_s0:", "movs r3, #0", "rr_s9:", "strb r3, [r2, #7]"] + _i("r1", RB) + ["movs r3, #0", "rr_sl:", "ldrb r0, [r1, r3]", "add.w ip, r2, r3", "strb.w r0, [ip, #8]",
            "adds r3, #1", f"cmp r3, #{RB_LEN}", "blo rr_sl", "bx lr"])


def lines(b=None):
    return eval_lines(b) + sof_lines(b) + cmd_lines(b)


STORED_HEX = "30b449f2000cc5f2023c4cf22c31c5f202310b6840f20a02c8f20002934254d148f24004c2f20234236845f25255c5f24c25ab4249d10123ccf84030dcf84035dcf84c155b1a002b39dbfa2b37dca569a161002d11d0481b4ff6ff75a84200d92846658aa84200d9608241f28835a84203d3e082a58a0135a5822382a589ab4200d2a381e589ab4200d9e381658901eb15111b01ab4203d001d8013d00e001356581238901332381dcf84425dcf84835881a00d5c81ad21a30bc00bf00bfe3880133e38000200022f6e70a60ccf8cc2042f20003c5f202334ff48061c3f80415dcf8543544f65241c5f255218b420fd00123ccf804300523ccf810350323ccf808350123ccf80c30ccf80030ccf8541548f24004c2f20234236845f25255c5f24c25ab420dd000236360a36023616361a361602363814ff6ff73a3810023e3812560a3880133a380bce749f2000cc5f2023cdcf84435ccf848350123ccf8443000bf00bf46f60852c2f2003253796e2b01d000bf00bf522393714cf22c31c5f202310b6840f20a01c8f200018b4201d1012300e00023d37148f24001c2f202310023c85c02eb030c8cf8080001331c2bf7d37047"
#                                        # filled by `asm` (the build needs no keystone)


def ks_asm(L, addr=0x0E0C8800):
    from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB
    return bytes(Ks(KS_ARCH_ARM, KS_MODE_THUMB).asm("\n".join(L), addr)[0])


def _labels(L, code, base):
    """label -> offset in code (assembling the prefixes; every stub branch is local)."""
    out, k = {}, 0
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
    sizes = [i.size for i in Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS).disasm(code, base)]
    n = 0
    for x in L:
        if x.endswith(":"):
            out[x[:-1]] = k
        else:
            k += sizes[n]
            n += 1
    return out


def body(b=None):
    L = lines(b)
    code = bytes.fromhex(STORED_HEX) if (b is None and STORED_HEX) else ks_asm(L)
    return code, _labels(L, code, 0x0E0C8800)


def load(path):
    base, img = ko1_flash.load_hex(path)
    if base != IMAGE_BASE:
        raise SystemExit(f"{path}: not a dongle radio core (base {base:#x})")
    return bytes(img)


def _rd(d, a, n):
    return bytes(d[a - IMAGE_BASE:a - IMAGE_BASE + n])


def _bl(src, dst):
    b = rr.enc_bw(src, dst)
    return b[:2] + struct.pack("<H", struct.unpack("<H", b[2:])[0] | 0x4000)


def _bl_target(d, a):
    hw1, hw2 = struct.unpack("<HH", _rd(d, a, 4))
    return rr.bl_target(hw1, hw2, a) if hw2 & 0xD000 == 0xD000 else None


def locate(data):
    """-> dict(site, back, inv, sof_old, cmd_old, at, default_on). Refuses anything but an RXFINE family radio core."""
    import rx_fine_patch as fp
    for on in (True, False):
        code, L = fp.assemble(on)
        base = fp.rs_parts(on)[0]
        site = L["rf8_g"] - 6
        if _rd(data, L["rf_eval"], 16) == code[L["rf_eval"] - base:L["rf_eval"] - base + 16]:
            if _rd(data, site, 16) != SITE_OLD:
                if _rd(data, site, 4)[1:2] in (b"\xf0", b"\xf1", b"\xf2", b"\xf3", b"\xf4", b"\xf5", b"\xf6", b"\xf7"):
                    raise SystemExit("already carries the ruler")
                raise SystemExit(f"the evaluation block at {site:#x} is not v8's ({_rd(data, site, 16).hex()})")
            sof_old, cmd_old = _bl_target(data, SOF_SITE), _bl_target(data, SITE_CMD)
            if sof_old != fp.rs_parts(on)[1]["rs_sof"]:
                raise SystemExit(f"the SOF call goes to {sof_old}, not RXSERVO's SOF function")
            if cmd_old is None or not (cmd_old == STOCK_GROUP6 or 0x0E0C8000 <= cmd_old < PAGE_END):
                raise SystemExit(f"the group-6 call goes to {cmd_old}")
            return dict(site=site, back=site + 16, inv=L["rf8_inv"], sof_old=sof_old, cmd_old=cmd_old, at=(IMAGE_BASE + len(data) + 15) & ~15, default_on=on)
    raise SystemExit("not an RXFINE / RXFINEOFF radio core: the ruler is the fine servo's")


def stub(loc, b=None):
    code, lab = body(b)
    s = bytearray(code)
    for name, dst in (("rr_back", loc["back"]), ("rr_sof_go", loc["sof_old"]), ("rr_cmd_go", loc["cmd_old"])):
        o = lab[name]
        if s[o:o + 4] != bytes.fromhex("00bf00bf"):
            raise SystemExit(f"far-branch slot {name} not where expected")
        s[o:o + 4] = rr.enc_bw(loc["at"] + o, dst)
    return bytes(s), {k: loc["at"] + v for k, v in lab.items()}


def edits(data, loc, labels):
    return [(loc["site"], SITE_OLD[:4], rr.enc_bw(loc["site"], labels["rr_eval"]), "rf_eval: d and the SOF-pair gap from TIMER021 (the ruler)"),
            (SOF_SITE, _rd(data, SOF_SITE, 4), _bl(SOF_SITE, labels["rr_sof"]), "USB interrupt, SOF branch: the TIMER021 SOF pair, then the old SOF function"),
            (SITE_CMD, _rd(data, SITE_CMD, 4), _bl(SITE_CMD, labels["rr_cmd"]), f"protocol thread, group 6: the ruler status (cmd {CMD:#x}), then the old handler")]


def build(data, b=None):
    loc = locate(data)
    s, labels = stub(loc, b)
    if loc["at"] + len(s) > PAGE_END:
        raise SystemExit(f"no room for the ruler below {PAGE_END:#x}")
    img = bytearray(data)
    for a, _, new, _ in edits(data, loc, labels):
        img[a - IMAGE_BASE:a - IMAGE_BASE + len(new)] = new
    img += b"\xff" * (loc["at"] - IMAGE_BASE - len(img)) + s
    return bytes(img), loc, labels


def make_spec(path):
    data = load(path)
    loc = locate(data)
    s, labels = stub(loc)
    return {"profile": "RULER", "image_base": f"0x{IMAGE_BASE:08X}", "stock_sha256": hashlib.sha256(open(path, "rb").read()).hexdigest(), "mode": "pass",
            "image_length": len(data),
            "edits": [{"address": f"0x{a:08X}", "expected_old_bytes": o.hex(), "new_bytes": n.hex(), "reason": r} for a, o, n, r in edits(data, loc, labels)],
            "appended": [{"address": f"0x{loc['at']:08X}", "bytes": s.hex(), "length": len(s)}]}


# ------------------------------------------------------------------------------------------------ reference model of the stub
def model_eval(t, rb, routed):
    """t: TIMER021 values {A, now, S1, S0, cc5}; rb: the RAM block dict. -> ('ok', d, gap) | ('inv', None, None), rb updated in place, writes [(addr, value)]."""
    w = []
    if not routed or rb.get("magic") != RB_MAGIC:
        w += [(PUB_CRCOK, WORD), (T021 + 0xCC, WORD), (DPPI + 0x504, 1 << CH)]
        if t["cc5"] != MARK:
            w += [(T021 + 4, 1), (T021 + 0x510, 5), (T021 + 0x508, 3), (T021 + 0xC, 1), (T021, 1), (T021 + 0x554, MARK)]
        if rb.get("magic") != RB_MAGIC:
            rb.update(magic=RB_MAGIC, rearm=0, rej=0, used=0, last=0, k=K0 * 16, min=0xFFFF, max=0, gmax=0, nlong=0, glast=0, prev=0)
        rb["rearm"] = (rb["rearm"] + 1) & 0xFFFF
        return ("inv", None, None), w
    w += [(T021 + 0x40, 1)]
    age = (t["now"] - t["A"]) & 0xFFFFFFFF
    age = age - (1 << 32) if age >> 31 else age
    if not AGE_MIN <= age <= AGE_MAX:
        rb["rej"] = (rb["rej"] + 1) & 0xFFFF
        return ("inv", None, None), w
    if rb["prev"]:
        g = min((t["A"] - rb["prev"]) & 0xFFFFFFFF, 0xFFFF)
        rb["gmax"] = max(rb["gmax"], g)
        if g >= LONG_GAP:
            rb["glast"], rb["nlong"] = g, (rb["nlong"] + 1) & 0xFFFF
    rb["prev"] = t["A"]
    rb["last"] = age
    rb["min"] = min(rb["min"], age)
    rb["max"] = max(rb["max"], age)
    k = rb["k"]
    E = (t["A"] + (k >> 4)) & 0xFFFFFFFF
    rb["k"] = k if age * 16 == k else (k + 1 if age * 16 > k else k - 1) & 0xFFFF
    rb["used"] = (rb["used"] + 1) & 0xFFFF
    d = (E - t["S1"]) & 0xFFFFFFFF
    if d >> 31:
        d = (E - t["S0"]) & 0xFFFFFFFF
    return ("ok", d, (t["S1"] - t["S0"]) & 0xFFFFFFFF), w


RB_FIELDS = (("magic", 0, 4), ("rearm", 4, 2), ("rej", 6, 2), ("used", 8, 2), ("k", 10, 2), ("min", 12, 2), ("max", 14, 2), ("last", 16, 2), ("gmax", 18, 2),
             ("nlong", 20, 2), ("glast", 22, 2), ("prev", 24, 4))


def rb_pack(rb):
    out = bytearray(RB_LEN)
    for k, o, n in RB_FIELDS:
        out[o:o + n] = int(rb.get(k, 0)).to_bytes(n, "little")
    return bytes(out)


def rb_unpack(raw):
    return {k: int.from_bytes(raw[o:o + n], "little") for k, o, n in RB_FIELDS}


# ------------------------------------------------------------------------------------------------ checks
def check_image(base, out, F, cases=2000, seed=4):
    """(1) bytes: only the three call sites changed plus the stubs; (2) the real radio interrupt on the ruler image against v8's model fed the same d and
    gap, and against the stub's model for TIMER021, the RAM block and the arming writes; (3) the SOF stub; (4) the status command and the pass-through."""
    import rx_fine_patch as fp
    import sof_servo_model as sm
    loc = locate(base)
    s, labels = stub(loc)
    n = 0
    want = bytearray(base)
    for a, _, new, _ in edits(base, loc, labels):
        want[a - IMAGE_BASE:a - IMAGE_BASE + len(new)] = new
    want += b"\xff" * (loc["at"] - IMAGE_BASE - len(want)) + s
    if bytes(out) != bytes(want):
        diff = [hex(IMAGE_BASE + k) for k in range(min(len(out), len(want))) if out[k] != want[k]][:4]
        F(f"the image is not the base with the three calls redirected and the stubs appended: {diff} (lengths {len(out)} / {len(want)})")
    flabels = fp.assemble(loc["default_on"])[1]
    rig = fp.Rig(out, flabels, loc["default_on"])
    d_, uc = rig.d, rig.uc
    writes = []
    from unicorn import UC_HOOK_MEM_WRITE
    # only the peripheral range: a global write hook upsets Unicorn near a store followed by a read of the same page (README_testing.md; it showed here too)
    uc.hook_add(UC_HOOK_MEM_WRITE, lambda u, acc, a, sz, v, _: writes.append((a, v & (2 ** (8 * sz) - 1))), None, 0x50000000, 0x5FFFFFFF)
    rng = random.Random(seed)
    bad = 0
    for it in range(cases):
        sp = rng.choice((15, 26, 30, 50))
        rate = rng.choice((0x40, 0x80, 0x80, 0x40))
        cur = rng.randrange(250)
        g_m = rng.choice((125, 125, 125, 120, 130, 119, 131, 0, 60))
        prev = (cur - g_m) % 250
        dd = rng.choice((rng.randrange(125), rng.randrange(125), 0, 124, 125, 200))
        f8 = fp.rand_f8(rng, sp, rate)
        fp.near_phi(rng, f8, dd if dd < 125 else 0)
        g = sm.Dongle(sof=sm.Sof(state=3, cur=cur, prev=prev), hits=rng.randrange(3), flag=rng.randrange(2), seq_down=rng.randrange(2), byte=0x11, fine8=f8)
        g.arrival = rng.randrange(250)
        kind = rng.choice(("ok", "ok", "ok", "ok", "s0", "age", "arm", "magic"))
        pend, psof = rng.random() < 0.1, rng.random() < 0.5
        fr = sm.Frame(timer=(cur + dd) % 250, hdr=rng.randrange(4), cc5=rng.choice((25, 150)), cc1=cur, cc2=prev, usb_pending=pend, usb_sof=psof)
        # the d and gap v8 would see from TIMER131 (stock's byte arithmetic), to reproduce on TIMER021
        r0 = fr.timer - (6 if fr.timer < cur else 0)
        d_m, gap_m = (r0 - cur) & 0xFF, (cur - prev) % 250
        k16 = rng.choice((K0 * 16, 0, 16 * 37 + 5, 16 * 80, 16 * 3 + 15))
        age = rng.choice((rng.randint(AGE_MIN, AGE_MAX), AGE_MIN, AGE_MAX, 40, k16 >> 4))
        S0 = rng.getrandbits(32)
        if kind == "s0" and d_m < gap_m:
            x = gap_m - d_m
            S1, E = (S0 + gap_m) & 0xFFFFFFFF, (S0 + d_m) & 0xFFFFFFFF
            assert (E - S1) & 0xFFFFFFFF == (-x) & 0xFFFFFFFF
        else:
            S1 = (S0 + gap_m) & 0xFFFFFFFF
            E = (S1 + d_m) & 0xFFFFFFFF
        A = (E - (k16 >> 4)) & 0xFFFFFFFF
        now = (A + (rng.choice((AGE_MIN - 1, AGE_MAX + 1, -5, 2000)) if kind == "age" else age)) & 0xFFFFFFFF
        t = dict(A=A, now=now, S1=S1, S0=S0, cc5=rng.choice((MARK, MARK, 0)))
        rb = dict(magic=RB_MAGIC, rearm=rng.getrandbits(16), rej=rng.getrandbits(16), used=rng.getrandbits(16), k=k16, min=rng.choice((0xFFFF, 30, 60)),
                  max=rng.choice((0, 50, 90)), last=rng.getrandbits(16), gmax=rng.choice((0, 300, 9000)), nlong=rng.getrandbits(16), glast=rng.getrandbits(16),
                  prev=rng.choice((0, (A - rng.choice((125, 250, 4999, 5000, 10750, 70000))) & 0xFFFFFFFF)))
        if kind == "magic":
            rb["magic"] = 0x11111111
        routed = kind != "arm"
        uc.mem_write(PUB_CRCOK, struct.pack("<I", WORD if routed else 0))
        uc.mem_write(PUB_ADDRESS, struct.pack("<I", 0x80000002))
        uc.mem_write(RB, rb_pack(rb))
        for off, key in ((0x54C, "A"), (0x544, "S1"), (0x548, "S0"), (0x554, "cc5")):
            uc.mem_write(T021 + off, struct.pack("<I", t[key]))
        uc.mem_write(T021 + 0x540, struct.pack("<I", now))                  # (the capture task is a memory write here: CC0 holds `now` already)
        mrb = dict(rb)
        res, mw = model_eval(t, mrb, routed)
        # v8's expectation: the same frame, with the sample unusable where the stub refuses it (shown to the model as a SOF still pending)
        frm = sm.replace(fr, usb_pending=True, usb_sof=True) if res[0] == "inv" else fr
        h0 = sm.replace(g, sof=sm.replace(g.sof), fine8=sm.replace(f8))
        out_ = sm.on_end(g, frm)[1]
        if out_ is None or out_ == "acked":                     # the interrupt does not reach the evaluation: the stub does not run
            mrb, mw = dict(rb), []
        writes.clear()
        h, got, mg, buf = rig.frame(h0, fr)
        n += 1
        tw = [w for w in writes if T021 <= w[0] < T021 + 0x1000 or w[0] in (PUB_CRCOK, PUB_ADDRESS) or (w[0] == DPPI + 0x504 and w[1] >> CH & 1)]
        if bytes(uc.mem_read(PUB_ADDRESS, 4)) != struct.pack("<I", 0x80000002):
            F(f"case {it}: stock's ADDRESS publish word was changed")
        grb = rb_unpack(bytes(uc.mem_read(RB, RB_LEN)))
        if not sm.same(g, h) or not fp.f8_same(g.fine8, got) or grb != mrb or tw != mw:
            F(f"case {it} ({kind}, d {d_m} gap {gap_m} K16 {k16} age {(now - A) & 0xFFFFFFFF}): stock {sm.diff(g, h)} fine8 {fp.f8_diff(g.fine8, got)} "
              f"rb { {k: (grb[k], mrb.get(k)) for k in grb if grb[k] != mrb.get(k)} } writes {tw[:8]} want {mw[:8]}")
            bad += 1
            if bad > 20:
                break
    # the SOF stub: CC2 = CC1, TASKS_CAPTURE[1], then the old SOF function with its registers as on entry (entered where the image's own calls go)
    sof_at, cmd_at = _bl_target(out, SOF_SITE), _bl_target(out, SITE_CMD)
    if sof_at is None or cmd_at is None or not loc["at"] <= sof_at < PAGE_END or not loc["at"] <= cmd_at < PAGE_END:
        F(f"the SOF / group-6 calls do not go into the stubs ({sof_at}, {cmd_at})")
        return n
    mark = bytes.fromhex("4ff0ff337047")
    for k in range(50):
        c1 = rng.getrandbits(32)
        uc.mem_write(T021 + 0x544, struct.pack("<I", c1))
        uc.mem_write(T021 + 0x548, struct.pack("<I", 0))
        saved = bytes(uc.mem_read(loc["sof_old"], 6))
        uc.mem_write(loc["sof_old"], mark)
        writes.clear()
        d_.call(sof_at)
        uc.mem_write(loc["sof_old"], saved)
        import unicorn.arm_const as C
        tw = [w for w in writes if T021 <= w[0] < T021 + 0x1000]
        if tw != [(T021 + 0x548, c1), (T021 + 0x44, 1)] or uc.reg_read(C.UC_ARM_REG_R3) != 0xFFFFFFFF:
            F(f"SOF stub: writes {tw}, old function reached {uc.reg_read(C.UC_ARM_REG_R3) == 0xFFFFFFFF}")
            break
        n += 1
    # the status command and the pass-through
    uc.mem_write(RB, bytes(range(1, 1 + RB_LEN)))
    uc.mem_write(PUB_CRCOK, struct.pack("<I", WORD))
    uc.mem_write(REPLY, bytes(64))
    uc.mem_write(REPLY, bytes([0xA0, 0, 0, 1, 6, CMD]))
    d_.call(cmd_at)
    rep = bytes(uc.mem_read(REPLY, 8 + RB_LEN))
    if rep[6:8] != b"\x52\x01" or rep[8:] != bytes(range(1, 1 + RB_LEN)):
        F(f"status reply {rep.hex()}")
    saved = bytes(uc.mem_read(loc["cmd_old"], 6))
    uc.mem_write(loc["cmd_old"], mark)
    for c in (0x6A, 0x6B, 0x6C, 0x6D, 0x69, 0x01):
        uc.mem_write(REPLY, bytes([0xA0, 0, 0, 1, 6, c]) + bytes(10))
        d_.call(cmd_at)
        if uc.reg_read(C.UC_ARM_REG_R3) != 0xFFFFFFFF or bytes(uc.mem_read(REPLY, 16)) != bytes([0xA0, 0, 0, 1, 6, c]) + bytes(10):
            F(f"cmd {c:#x} not passed on untouched")
        n += 1
    uc.mem_write(loc["cmd_old"], saved)
    return n


def check(inp, outp, quick=False):
    base, out = load(inp), load(outp)
    fails = []
    n = check_image(base, out, fails.append, cases=600 if quick else 3000)
    for f in fails[:20]:
        print("  [FAIL]", f)
    if not fails:
        loc = locate(base)
        print(f"  [PASS] ruler: {n} cases on the real radio interrupt, SOF stub and command chain; stubs at {loc['at']:#x}")
    print("RESULT:", "PASS" if not fails else "FAIL")
    return 1 if fails else 0


def mutations(inp):
    base = load(inp)
    missed = 0
    for m in BROKEN:
        img, _, _ = build(base, m)
        fails = []
        try:
            check_image(base, img, fails.append, cases=400)
        except Exception as x:
            fails.append(f"crash: {x}")
        real = [f for f in fails if not f.startswith("the image is not")]
        print(f"  mutation {m:8s}: {len(real):3d} failures" + (f"   ({real[0][:100]})" if real else "   <- NOT CAUGHT (beyond the byte check)"))
        missed += not real
    return missed


def asm_check():
    got = ks_asm(lines()).hex()
    print(f"  stubs: {'ok' if got == STORED_HEX else 'DIFFERS ' + got}")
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
        print(f"wrote {a.output}")
        return 0
    if a.cmd == "build":
        img, loc, _ = build(load(a.inp))
        ko1_flash.write_hex(a.output, IMAGE_BASE, img)
        print(f"wrote {a.output}: stubs at {loc['at']:#x}")
        return 0
    rc = check(a.inp, a.out)
    if a.mutations:
        rc |= 1 if mutations(a.inp) else 0
    return rc


if __name__ == "__main__":
    sys.exit(main())
