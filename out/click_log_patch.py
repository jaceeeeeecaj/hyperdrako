#!/usr/bin/env python3
"""click_log_patch.py -- module `clicklog` (diagnostic; needs click-core and click-irq): a microsecond log of both switches' contacts, read over the
cable, and the replay that turns one recording into the best fast-mode settings for this switch and this hand.

Firmware (all code in the extension behind the image):
  * WCLG samples the four contact levels (left NC P0.08, left NO P0.05, right NC P2.10, right NO P2.09) on every GPIOTE interrupt (from click-irq's
    WCIQ, before the click core runs) and on every read tick (from click-core's WCLK, so an edge the stock NC channel was not armed for is still seen,
    at tick resolution). When the levels differ from the last logged ones it appends (24-bit TIMER021 microsecond stamp << 8 | levels) to a 19-entry
    ring; a full ring counts an overflow instead. Interrupts are masked for the few instructions of the append.
  * TIMER021 runs free at 1 MHz from click-irq's arming (the first button interrupt), with or without a fast button.
  * WCLR, in front of the GET 0x96 site (`bl WCLR; b REPLY_DONE`, the modules' form; the manifest chains in front of it): request length 10,
    [7] op (0 = pop up to 3 entries, 1 = clear), [8] tag -> reply length 16: [6] 'C', [7] entries in this reply, [8..20) the entries (little endian),
    [20] overflows (saturating), [21] the tag. Any other request goes on to the stock reply.
  RAM: STATS + 0..80 (head, count, overflows, then 19 entries at +4, the last levels at +80): plock's / rlock's / motion-edge's bytes, which is why
  it excludes them (and probe, which owns the GET 0x96 site and TIMER021's vector).

Host: `ko1 cfg clicklog record` (wired) drains the ring while guiding through labelled phases; `ko1 cfg clicklog tune FILE` replays the timeline through
the click core's own reference model (modbuild.fast_model: the tick filter, the timed press, fastguard) for every candidate fast-us and reports, per
setting, the real clicks caught, ghosts (presses in the touch / lift phases, extra presses), dropped holds and the latency against safe mode.
"""
import struct

import stats_patch as sp

N, HEAD, CNT, OVF, ENT, LAST, GAPF = 19, 0, 1, 2, 4, 80, 81   # STATS offsets (GAPF: a change was lost since the last entry: the next entry carries bit 4)
LEN, MARK = 10, 0x43                                     # request length; reply mark 'C'
MRS_IP, MSR_IP = ".short 0xf3ef, 0x8c10", ".short 0xf38c, 0x8810"   # mrs ip, primask / msr primask, ip (encoded: Keystone's Thumb mode has no M-profile registers)
T021 = 0x53029000
P0IN, P2IN = 0x5F938000 + 0xC, 0x5F938400 + 0xC
BROKEN = ("nolast", "noovf", "nomask", "order", "nochain", "notag", "nogap")


def _a(r, a):
    return [f"movw {r}, #{a & 0xFFFF:#x}", f"movt {r}, #{a >> 16:#x}"]


def levels_of(p0, p2):
    """-> 4-bit levels: bit 0 left NC, 1 left NO, 2 right NC, 3 right NO."""
    return (p0 >> 8 & 1) | (p0 >> 5 & 1) << 1 | (p2 >> 10 & 1) << 2 | (p2 >> 9 & 1) << 3


def wclg(br=None):
    """WCLG: keeps every register (returns with pop {.., pc})."""
    L = ["push {r0, r1, r2, r3, r4, lr}"] + _a("r4", sp.STATS)
    L += _a("r0", P0IN) + ["ldr r0, [r0]", "ubfx r1, r0, #8, #1", "ubfx r2, r0, #5, #1", "orr.w r1, r1, r2, lsl #1"]
    L += _a("r0", P2IN) + ["ldr r0, [r0]", "ubfx r2, r0, #10, #1", "orr.w r1, r1, r2, lsl #2", "ubfx r2, r0, #9, #1", "orr.w r1, r1, r2, lsl #3"]
    L += [] if br == "nolast" else [f"ldrb r2, [r4, #{LAST}]", "cmp r1, r2", "beq.w lg_x"]
    L += [] if br == "nomask" else [MRS_IP, "cpsid i"]                  # (irq_lock style: restore what the caller had, never force it on)
    L += [f"strb r1, [r4, #{LAST}]"] + _a("r3", T021) + ["movs r0, #1", "str r0, [r3, #0x4c]", "ldr.w r0, [r3, #0x54c]", "orr.w r0, r1, r0, lsl #8",
          f"ldrb r2, [r4, #{HEAD}]", f"ldrb r3, [r4, #{CNT}]", f"cmp r3, #{N}", "bhs.w lg_o", "adds r3, r2, r3", f"cmp r3, #{N}", "blo.w lg_k", f"subs r3, #{N}",
          "lg_k:", "add.w r3, r4, r3, lsl #2"] + ([] if br == "nogap" else [f"ldrb r2, [r4, #{GAPF}]", "cmp r2, #0", "beq.w lg_g", "orr r0, r0, #0x10",
          "movs r2, #0", f"strb r2, [r4, #{GAPF}]", "lg_g:"]) + [f"str r0, [r3, #{ENT}]", f"ldrb r3, [r4, #{CNT}]", "adds r3, #1", f"strb r3, [r4, #{CNT}]", "b.w lg_d",
          "lg_o:", "movs r3, #1", f"strb r3, [r4, #{GAPF}]"] + ([] if br == "noovf" else [f"ldrb r3, [r4, #{OVF}]", "cmp r3, #0xff", "beq.w lg_d", "adds r3, #1", f"strb r3, [r4, #{OVF}]"]) + [
          "lg_d:"] + ([] if br == "nomask" else [MSR_IP]) + ["lg_x:", "pop {r0, r1, r2, r3, r4, pc}"]
    return L


def wclr(br=None, nxt=None):
    """WCLR, entered by `bl` from the GET 0x96 site with r4 = the packet; returns the reply length in r3 (the site goes on to REPLY_DONE)."""
    pop = ["ldrb r2, [r5, #%d]" % HEAD, "add.w r3, r5, r2, lsl #2", f"ldr r0, [r3, #{ENT}]",
           "add.w r3, r4, r6, lsl #2", "strb r0, [r3, #8]", "lsrs r0, r0, #8", "strb r0, [r3, #9]", "lsrs r0, r0, #8", "strb r0, [r3, #10]", "lsrs r0, r0, #8",
           "strb r0, [r3, #11]"]
    adv = ["adds r2, #1", f"cmp r2, #{N}", "blo.w lr_n", "movs r2, #0", "lr_n:", f"strb r2, [r5, #{HEAD}]", "subs r1, #1", f"strb r1, [r5, #{CNT}]", "adds r6, #1"]
    if br == "order":                                    # (pops the newest instead of the oldest)
        pop = [f"ldrb r2, [r5, #{HEAD}]", "adds r3, r2, r1", "subs r3, #1", f"cmp r3, #{N}", "blo.w lr_w", f"subs r3, #{N}", "lr_w:", "add.w r3, r5, r3, lsl #2",
               f"ldr r0, [r3, #{ENT}]", "add.w r3, r4, r6, lsl #2", "strb r0, [r3, #8]", "lsrs r0, r0, #8", "strb r0, [r3, #9]", "lsrs r0, r0, #8", "strb r0, [r3, #10]",
               "lsrs r0, r0, #8", "strb r0, [r3, #11]"]
        adv = ["subs r1, #1", f"strb r1, [r5, #{CNT}]", "adds r6, #1"]
    chain = ([] if br == "nochain" else [f"bl #{sp.SQUAL_POST:#x}"]) + _a("r3", sp.SQUAL_BYTE) + ["ldrb r3, [r3]", "strb r3, [r4, #6]", "movs r3, #1", "pop {r4, r5, r6, pc}"]
    if nxt:                                              # (S-CMD: not ours -> the dispatcher's NOTMINE, entered as from the site)
        chain = ["pop {r4, r5, r6, lr}", f"b.w #{nxt:#x}"]
    tag = [] if br == "notag" else ["ldrb r0, [r4, #8]", "strb r0, [r4, #21]"]          # (copied first: the entries overwrite byte 8)
    return (["push {r4, r5, r6, lr}", "ldrb r0, [r4, #3]", f"cmp r0, #{LEN}", "bne.w lr_c"] + tag + _a("r5", sp.STATS) + ["movs r6, #0", "ldrb r0, [r4, #7]", "cmp r0, #1", "bne.w lr_r",
            MRS_IP, "cpsid i", "movs r0, #0", f"strb r0, [r5, #{HEAD}]", f"strb r0, [r5, #{CNT}]", f"strb r0, [r5, #{OVF}]", f"strb r0, [r5, #{GAPF}]", MSR_IP, "b.w lr_p",
            "lr_r:", MRS_IP, "cpsid i",
            "lr_l:", f"ldrb r1, [r5, #{CNT}]", "cmp r1, #0", "beq.w lr_e", "cmp r6, #3", "beq.w lr_e"] + pop + adv + ["b.w lr_l",
            "lr_e:", f"ldrb r0, [r5, #{OVF}]", MSR_IP, "strb r0, [r4, #20]",
            "lr_p:", f"movs r0, #{MARK}", "strb r0, [r4, #6]", "strb r6, [r4, #7]"] + [
            "movs r3, #16", "pop {r4, r5, r6, pc}",
            "lr_c:"] + chain)


# ------------------------------------------------------------------------------------------------ checks on the real code
def check(img, addrs, F):
    """WCLG against a ring model (random level sequences, repeats, overflow, timestamps from a scripted TIMER021 capture; registers kept; writes only in its
    RAM and the capture task), WCLR against the same ring (pop order, at most 3, clear, tag, overflow byte, the stock reply for any other length)."""
    import random
    import unicorn.arm_const as C
    from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_CODE, UC_HOOK_MEM_WRITE, UcError
    rng = random.Random(4242)
    n = 0

    def emu():
        uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        uc.mem_map(sp.IMAGE_BASE, (len(img) + 0xFFFF) & ~0xFFFF)
        uc.mem_write(sp.IMAGE_BASE, bytes(img))
        uc.mem_map(0x23000000, 0x40000)
        uc.mem_map(0x53000000, 0x100000)
        uc.mem_map(0x5F900000, 0x100000)
        st = {"stray": [], "now": 0, "squal": 0}

        def w(uc, acc, a, size, v, _):
            if a == T021 + 0x4C and v:
                uc.mem_write(T021 + 0x54C, struct.pack("<I", st["now"] & 0xFFFFFFFF))
            elif a < 0x50000000 and not (sp.STATS <= a < sp.STATS + GAPF + 1 or 0x2302E000 <= a < 0x23030000 or 0x23020000 <= a < 0x23020040):
                st["stray"].append(hex(a))

        def code(uc, a, s, _):
            if a == sp.SQUAL_POST:
                st["squal"] += 1
                uc.reg_write(C.UC_ARM_REG_PC, uc.reg_read(C.UC_ARM_REG_LR) | 1)
            elif a == 0x2303F000:
                uc.emu_stop()
        uc.hook_add(UC_HOOK_MEM_WRITE, w)
        uc.hook_add(UC_HOOK_CODE, code)
        return uc, st

    def run(uc, fn, regs):
        for k, v in regs.items():
            uc.reg_write(getattr(C, f"UC_ARM_REG_{k.upper()}"), v)
        uc.reg_write(C.UC_ARM_REG_SP, 0x23030000)
        uc.reg_write(C.UC_ARM_REG_LR, 0x2303F001)
        try:
            uc.emu_start(fn | 1, 0x2303F000, count=4000)
            return None
        except UcError as x:
            return str(x)

    for trial in range(60):
        uc, st = emu()
        ring, ovf, last, gap = [], 0, rng.choice((0, 0x5, 0xF)), 0
        uc.mem_write(sp.STATS, bytes(GAPF + 1))
        uc.mem_write(sp.STATS + LAST, bytes([last]))
        for step in range(rng.randint(5, 60)):
            if rng.random() < 0.7:                               # a log call
                lv = rng.getrandbits(4) if rng.random() < 0.7 else last
                p0 = rng.getrandbits(32) & ~0x120 | (lv & 1) << 8 | (lv >> 1 & 1) << 5
                p2 = rng.getrandbits(32) & ~0x600 | (lv >> 2 & 1) << 10 | (lv >> 3 & 1) << 9
                uc.mem_write(P0IN, struct.pack("<I", p0))
                uc.mem_write(P2IN, struct.pack("<I", p2))
                st["now"] = rng.getrandbits(32)
                regs = {f"r{i}": rng.getrandbits(32) for i in range(12)}      # (r12 = ip is scratch under the AAPCS: it holds the saved PRIMASK)
                f = run(uc, addrs["WCLG"], regs)
                if lv != last:
                    last = lv
                    if len(ring) < N:
                        ring.append(((st["now"] << 8) | lv | (0x10 if gap else 0)) & 0xFFFFFFFF)
                        gap = 0
                    else:
                        ovf, gap = min(255, ovf + 1), 1
                kept = all(uc.reg_read(getattr(C, f"UC_ARM_REG_{k.upper()}")) == v for k, v in regs.items())
                if f or not kept:
                    F(f"clicklog WCLG: fault {f} or registers not kept")
                    return n
            else:                                                # a read (or a clear) through WCLR
                op, tag = (1 if rng.random() < 0.1 else 0), rng.getrandbits(8)
                pkt = bytearray(64)
                pkt[3], pkt[7], pkt[8] = LEN, op, tag
                uc.mem_write(0x23020000, bytes(pkt))
                f = run(uc, addrs["WCLR"], {"r4": 0x23020000})
                rep = bytes(uc.mem_read(0x23020000, 64))
                r3 = uc.reg_read(C.UC_ARM_REG_R3)
                if op == 1:
                    ring, ovf, gap = [], 0, 0
                    want = (MARK, 0, [])
                else:
                    take, ring = ring[:3], ring[3:]
                    want = (MARK, len(take), take)
                got = (rep[6], rep[7], [struct.unpack_from("<I", rep, 8 + 4 * i)[0] for i in range(rep[7])] if rep[7] <= 3 else None)
                if f or r3 != 16 or got != want or rep[21] != tag or (op == 0 and rep[20] != ovf):
                    F(f"clicklog WCLR op {op}: reply {got} want {want}, length {r3}, tag {rep[21]} want {tag}, overflows {rep[20]} want {ovf} {f}")
                    return n
            if st["stray"]:
                F(f"clicklog: writes outside its RAM {st['stray'][:3]}")
                return n
            n += 1
        if uc.mem_read(sp.STATS + CNT, 1)[0] != len(ring):
            F(f"clicklog: count {uc.mem_read(sp.STATS + CNT, 1)[0]} want {len(ring)}")
    # overflow: 30 changes with no read -> 19 entries kept (the oldest), 11 overflows counted
    uc, st = emu()
    uc.mem_write(sp.STATS, bytes(GAPF + 1))
    want = []
    for k in range(30):
        lv = (k % 15) + 1 if k % 2 else 0
        uc.mem_write(P0IN, struct.pack("<I", (lv & 1) << 8 | (lv >> 1 & 1) << 5))
        uc.mem_write(P2IN, struct.pack("<I", (lv >> 2 & 1) << 10 | (lv >> 3 & 1) << 9))
        st["now"] = 1000 + 7 * k
        run(uc, addrs["WCLG"], {})
        if k:                                                  # (k = 0 repeats the initial levels: not a change)
            want.append(((st["now"] << 8) | lv) & 0xFFFFFFFF)
    got_ovf, got_cnt = uc.mem_read(sp.STATS + OVF, 1)[0], uc.mem_read(sp.STATS + CNT, 1)[0]
    first = struct.unpack("<I", uc.mem_read(sp.STATS + ENT, 4))[0]
    n += 1
    if (got_cnt, got_ovf, first) != (N, len(want) - N, want[0]):
        F(f"clicklog overflow: count {got_cnt} overflows {got_ovf} first {first:#x}, want {N}, {len(want) - N}, {want[0]:#x}")
    uc.mem_write(sp.STATS + CNT, b"\x00")                    # (drained) -> the next change carries the gap mark, and only that one
    for k, lv in enumerate((0b0101, 0b1010)):
        uc.mem_write(P0IN, struct.pack("<I", (lv & 1) << 8 | (lv >> 1 & 1) << 5))
        uc.mem_write(P2IN, struct.pack("<I", (lv >> 2 & 1) << 10 | (lv >> 3 & 1) << 9))
        run(uc, addrs["WCLG"], {})
    h = uc.mem_read(sp.STATS + HEAD, 1)[0]
    e0 = struct.unpack("<I", uc.mem_read(sp.STATS + ENT + 4 * (h % N), 4))[0]
    e1 = struct.unpack("<I", uc.mem_read(sp.STATS + ENT + 4 * ((h + 1) % N), 4))[0]
    n += 1
    if not e0 & 0x10 or e1 & 0x10:
        F(f"clicklog gap mark: first entry after the overflow {e0:#x} (want bit 4), next {e1:#x} (want none)")
    # the append runs with interrupts masked (the read tick and the button interrupt may preempt each other at other IRQ levels)
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
    cs = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
    starts = sorted(v for k, v in addrs.items() if isinstance(v, int) and not k.startswith("_"))
    for fn in ("WCLG", "WCLR"):
        at = addrs.get(fn + "_CODE", addrs[fn])                  # (with S-CMD the reader is run through the dispatcher; its own code is here)
        a0 = at - sp.IMAGE_BASE
        end = next((x for x in starts if x > at), at + 400) - sp.IMAGE_BASE          # (this function only, not the next one's code)
        mn = [i.mnemonic for i in cs.disasm(bytes(img[a0:end]), at)]
        if "cpsid" not in mn or "msr" not in mn or "cpsie" in mn:
            F(f"clicklog {fn}: the ring update is not inside a saved / restored PRIMASK (cpsid ... msr primask)")
    # any other request length: the stock reply (SQUAL)
    for ln in (1, 2, 9, 11):
        uc, st = emu()
        pkt = bytearray(64)
        pkt[3] = ln
        uc.mem_write(0x23020000, bytes(pkt))
        uc.mem_write(sp.SQUAL_BYTE, b"\x5a")
        f = run(uc, addrs["WCLR"], {"r4": 0x23020000})
        n += 1
        if f or st["squal"] != 1 or uc.mem_read(0x23020006, 1)[0] != 0x5A or uc.reg_read(C.UC_ARM_REG_R3) != 1:
            F(f"clicklog WCLR: request length {ln} does not get the stock reply ({f}, squal calls {st['squal']})")
    return n


# ------------------------------------------------------------------------------------------------ host side: decode and replay
def unwrap(entries):
    """[(raw u32)] in order -> [(t_us, levels)] with the 24-bit stamp unwrapped (the host drains far faster than 16.7 s)."""
    out, base, prev = [], 0, None
    for e in entries:
        t24, lv = e >> 8, e & 0x1F                         # (bit 4: a change was lost just before this entry)
        if prev is not None and t24 < prev:
            base += 1 << 24
        prev = t24
        out.append((base + t24, lv))
    return out


def simulate(timeline, b, mode, T, rate, guard, offset=0.0, N=0):
    """Replay one button's contacts through the click core's model (modbuild.fast_model; the safe latch for mode 'safe'): every logged change is an
    interrupt (edge), plus read ticks every 1e6 / rate us from `offset`, plus the timed press at the last NC edge + T. -> [(t, pressed)] reports."""
    import modbuild as mb
    period = 1e6 / rate
    tpms = max(1, int(rate // 1000))
    L = mb.filter_ticks(tpms, T) if mode == "fast" else 1    # (the firmware's tick filter follows fast-us with click-irq)
    if not timeline:
        return []
    t0, t_end = timeline[0][0], timeline[-1][0] + 50000
    ev, tick = [], t0 + offset
    while tick < t_end:
        ev.append((tick, 0, None))
        tick += period
    prev_nc = None
    for t, lv in timeline:
        ev.append((t, 1, lv))
    ev.sort(key=lambda x: (x[0], -x[1]))
    st, c, rfb, nc, no, timer, out = 0, 0, 0, 0, 1, None, []
    i = 0
    while i < len(ev):
        t, kind, lv = ev[i]
        if timer is not None and timer <= t:                      # the TIMER021 compare
            tt, timer = timer, None
            if mode == "fast":
                ns, c, rfb = mb.fast_model(st, c, rfb, nc, no, 2 + b, b, L, N, True, guard)
                if ns != st:
                    out.append((tt, ns))
                    st = ns
            continue
        i += 1
        if kind == 1:
            nnc, nno = lv >> (2 * b) & 1, lv >> (2 * b + 1) & 1
            if (nnc, nno) == (nc, no):
                continue
            nc_edge = nnc != nc
            nc, no = nnc, nno
            if mode == "fast" and nc_edge:                          # WCIQ: a fast button at rest whose NC opened (re)starts the compare; else cancels it
                timer = t + T if (st == 0 and nc == 1) else None
            edge = 1
        else:
            edge = 0
        if mode == "safe":
            ns = nc if nc != no else st
        else:
            ns, c, rfb = mb.fast_model(st, c, rfb, nc, no, edge, b, L, N, True, guard)
        if ns != st:
            out.append((t, ns))
            st = ns
    return out


def pieces_for(timeline, b):
    """The loss-free pieces of a timeline for button b, each starting with the button at rest (a piece that begins mid-press would count that press
    as new)."""
    out = []
    for piece in split_gaps(timeline):
        k = next((i for i, (t, lv) in enumerate(piece) if (lv >> (2 * b) & 3) == 0b10), None)
        if k is not None:
            out.append(cut_open_tail(piece[k:], b))
    return [p for p in out if p]


def split_gaps(timeline):
    """A timeline with gap marks (bit 4) -> the pieces between them: an episode that spans a lost change is unknown, so no piece crosses one."""
    out, cur = [], []
    for t, lv in timeline:
        if lv & 0x10:
            if cur:
                out.append(cur)
            cur = [(t, lv & 0xF)]
        else:
            cur.append((t, lv))
    if cur:
        out.append(cur)
    return out


def cut_open_tail(timeline, b):
    """A top contact that opens and is never seen closing again before the log ends (the phase stopped mid-press, or the change was lost to a full
    ring) is unknown, not a press: the timeline is cut where that last opening starts (the other button's later changes go with it, for this button)."""
    last_close, opened = 0, None
    for i, (t, lv) in enumerate(timeline):
        nc = lv >> (2 * b) & 1
        if nc == 1 and opened is None:
            opened = i
        elif nc == 0:
            opened = None
    return timeline if opened is None else timeline[:opened]


def episodes(timeline, b):
    """Real clicks in a timeline: one per NO closure episode (NO closed, ended only when the leaf is back on NC). -> [t of the first NO closure]."""
    out, armed = [], True
    for t, lv in timeline:
        nc, no = lv >> (2 * b) & 1, lv >> (2 * b + 1) & 1
        if no == 0 and armed:
            out.append(t)
            armed = False
        if nc == 0 and no == 1:
            armed = True
    return out


def tune(rec, rate=None, guard=True, candidates=None):
    """rec: {"rate", "phases": [{"label": click|touch|lift, "timeline": [(t, lv)]}]}. -> rows per candidate and the recommendation."""
    rate = rate or rec.get("rate", 4000)
    candidates = candidates or list(range(100, 1501, 50))
    rows = []
    for T in candidates + ["safe"]:
        mode = "safe" if T == "safe" else "fast"
        res = {"T": T, "clicks": 0, "caught": 0, "missed": 0, "extra": 0, "ghosts": 0, "drops": 0, "gain_us": []}
        for ph in rec["phases"]:
            tl0 = [tuple(x) for x in ph["timeline"]]
            for b, tl in ((b, piece) for b in (0, 1) for piece in pieces_for(tl0, b)):
                for off in (0.0, 0.37, 0.71):                         # a few read-tick phases
                    rep = simulate(tl, b, mode, T if mode == "fast" else 0, rate, guard, off * 1e6 / rate)
                    presses = [t for t, s in rep if s == 1]
                    if ph["label"] == "click":
                        eps = episodes(tl, b)
                        res["clicks"] += len(eps)
                        res["caught"] += min(len(presses), len(eps))
                        res["missed"] += max(0, len(eps) - len(presses))
                        res["extra"] += max(0, len(presses) - len(eps))
                        for e in eps:                                 # latency against the NO closure (what safe reports at best)
                            before = [p for p in presses if p <= e + 50 and p > e - 5000]
                            if before:
                                res["gain_us"].append(e - max(before))
                    else:
                        res["ghosts"] += len(presses)
        res["gain_us"] = round(sum(res["gain_us"]) / len(res["gain_us"]), 1) if res["gain_us"] else 0.0
        rows.append(res)
    safe = rows[-1]
    for r in rows:                                   # what fast mode ADDS: a press that safe mode makes too (a slam reaching NO) is anti-slam's business
        r["ghosts_fast"] = max(0, r["ghosts"] - safe["ghosts"])
        r["extra_fast"] = max(0, r["extra"] - safe["extra"])
        r["missed_fast"] = max(0, r["missed"] - safe["missed"])
    ok = [r for r in rows if r["T"] != "safe" and r["ghosts_fast"] == 0 and r["extra_fast"] == 0 and r["missed_fast"] == 0]
    best = None
    if ok:
        lo = min(r["T"] for r in ok)
        # margin: the next candidate that is clean too, so one more recording's worth of variation does not tip it
        clean_above = [r["T"] for r in ok if r["T"] >= lo]
        best = next((t for t in clean_above if t >= lo + 100), max(clean_above))
    return rows, best


def tune_relfbf(rec, T, rate=None, guard=True, candidates=(0, 1, 2, 3, 4, 5, 6, 7)):
    """The release fallback for fast buttons at fast-us T: per relfbf (ms), the releases it reports while the button is physically held (the top
    contact never closed: false releases; mostly the hold phase), against relfbf 0; plus the longest real release travel with both contacts open
    (the floor for a value that never fires on a working switch). -> (rows, longest_us, recommended ms or None)."""
    rate = rate or rec.get("rate", 4000)
    tpms = max(1, int(rate // 1000))
    longest = 0
    for ph in rec["phases"]:
        for b, tl in ((b, piece) for b in (0, 1) for piece in pieces_for([tuple(x) for x in ph["timeline"]], b)):
            seen_no, both_since = False, None
            for t, lv in tl:
                nc, no = lv >> (2 * b) & 1, lv >> (2 * b + 1) & 1
                if no == 0:
                    seen_no, both_since = True, None
                elif nc == 1 and seen_no:
                    both_since = t if both_since is None else both_since
                elif nc == 0:
                    if both_since is not None:
                        longest = max(longest, t - both_since)
                    seen_no, both_since = False, None
    rows = []
    for ms in candidates:
        false_rel = 0
        for ph in rec["phases"]:
            for b, tlc in ((b, piece) for b in (0, 1) for piece in pieces_for([tuple(x) for x in ph["timeline"]], b)):
                for off in (0.0, 0.37, 0.71):
                    rep = simulate(tlc, b, "fast", T, rate, guard, off * 1e6 / rate, ms * tpms)
                    lv_at = lambda t: next((lv for tt, lv in reversed(tlc) if tt <= t), 0b1010)
                    false_rel += sum(1 for t, s_ in rep if s_ == 0 and (lv_at(t) >> (2 * b) & 1) == 1)
        rows.append({"ms": ms, "false_releases": false_rel})
    base = rows[0]["false_releases"]
    for r in rows:
        r["false_fast"] = max(0, r["false_releases"] - base)
    ok = [r["ms"] for r in rows if r["ms"] and r["false_fast"] == 0 and r["ms"] * 1000 > longest]
    rec_ms = None
    if ok:
        rec_ms = min(ok[-1], min(ok) + 1)                    # one ms of margin above the lowest clean value
    return rows, longest, rec_ms
