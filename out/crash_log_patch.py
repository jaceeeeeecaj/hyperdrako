#!/usr/bin/env python3
"""crash_log_patch.py -- module `crashlog`: a fatal error leaves a record in MRAM and resets the mouse instead of hanging until a power cycle.

Stock (V, read 2026-11-18): every fatal error (HardFault, MemManage, BusFault, UsageFault -> z_arm_fault 0x0E0734E4; k_oops / k_panic / asserts through
SVC) reaches k_sys_fatal_error_handler 0x0E08288A, whose first call is arch_system_halt 0x0E08287A: BASEPRI 0x60, then `b .` for ever. The mouse
stops dead until its power is cut, and nothing says why.

This module replaces that one call (`bl 0x0E08287A` at 0x0E08288C) with WFLT:
  1. interrupts off;
  2. a 64-byte record (v2): magic "KCR1", crash count (the previous record's + 1), reason (r0: 0 CPU exception, 1 spurious IRQ, 2 stack check,
     3 oops, 4 panic), the faulting PC, LR and xPSR from the exception frame (r1, read only if it lies in RAM), CFSR, HFSR, MMFAR, BFAR, the
     current thread (_kernel.cpu.current), a checksum (sum of the first 11 words + 0x5A5A5A5A);
  3. written to MRAM 0x1A7840 through the firmware's own storage write (0x0E070F88: a memcpy into the memory-mapped MRAM, no lock, no thread;
     the old click build kept its block at 0x1A7800 in the same unused part of the page; the settings image is 0x1A7000..0x1A7290), so the record
     survives a reset AND a power cycle;
  4. a short wait, then the firmware's own NVIC_SystemReset (0x0E074370, which the stock code calls too).
Reader: GET 0x96 of request length 12, [7] = page 0..3 (12 bytes each) or 0xFF (clear the record) -> reply length 16: [6] 'X', [7] page, [8..20);
[7] = 0xFE executes an undefined instruction (`ko1 cfg crash --test`: the catcher end to end on the device).
Chained in front of clicklog's reader when both are selected, else in front of the stock reply. `ko1 cfg crash [--clear]`.
Cost: nothing until a crash; the GET handler +4 instructions for other requests.
"""
import struct

import stats_patch as sp

SITE, HALT, HANDLER = 0x0E08288C, 0x0E08287A, 0x0E08288A
MWRITE, RESET = 0x0E070F88, 0x0E074370
REC_OFF = 0x1A7840
REC = 0x0E000000 + REC_OFF
MAGIC, SUMK = 0x3152434B, 0x5A5A5A5A
CURRENT = 0x2300A830                                  # _kernel.cpu.current (0x2300A828 + 8)
LEN, MARK = 12, 0x58                                  # request length; reply mark 'X'
BROKEN = ("nosave", "noreset", "nocount", "noesf", "sum", "nochain", "clear")


def _a(r, a):
    return [f"movw {r}, #{a & 0xFFFF:#x}", f"movt {r}, #{a >> 16:#x}"]


def wflt(br=None):
    """WFLT: r0 = reason, r1 = exception frame. Never returns. Record v2 (16 words): magic, count, reason, PC, LR, xPSR, r0, r1, r2, r3, r12 (the
    frame's), the current thread, the two words at the frame's r0 (when r0 is a RAM address: e.g. the timeout node being unlinked), BFAR, checksum."""
    L = ["cpsid i", "mov r5, r0", "mov r6, r1", "sub sp, #64", "mov r4, sp"] + _a("r2", REC) + _a("ip", MAGIC)
    L += ["ldr r3, [r2]", "cmp r3, ip", "beq.w fl_h", "movs r3, #0", "b.w fl_c", "fl_h:", "ldr r3, [r2, #4]", "fl_c:"]
    L += [] if br == "nocount" else ["adds r3, #1"]
    L += ["str.w ip, [r4]", "str r3, [r4, #4]", "str r5, [r4, #8]", "movs r3, #0"] + [f"str r3, [r4, #{o}]" for o in range(12, 60, 4)]
    if br != "noesf":                                   # the frame only if it is a word-aligned RAM address (a wild pointer must not fault in here)
        L += ["lsrs r3, r6, #18", "movw r2, #0x8c0", "cmp r3, r2", "bne.w fl_n", "tst r6, #3", "bne.w fl_n",
              "ldr r3, [r6, #0x18]", "str r3, [r4, #12]", "ldr r3, [r6, #0x14]", "str r3, [r4, #16]", "ldr r3, [r6, #0x1c]", "str r3, [r4, #20]",
              "ldr r3, [r6]", "str r3, [r4, #24]", "ldr r3, [r6, #4]", "str r3, [r4, #28]", "ldr r3, [r6, #8]", "str r3, [r4, #32]",
              "ldr r3, [r6, #0xc]", "str r3, [r4, #36]", "ldr r3, [r6, #0x10]", "str r3, [r4, #40]",
              "ldr r0, [r6]", "lsrs r3, r0, #18", "cmp r3, r2", "bne.w fl_n", "tst r0, #3", "bne.w fl_n",            # the object the frame's r0 points at
              "ldr r3, [r0]", "str r3, [r4, #48]", "ldr r3, [r0, #4]", "str r3, [r4, #52]", "fl_n:"]
    L += _a("r2", CURRENT) + ["ldr r3, [r2]", "str r3, [r4, #44]"] + _a("r2", 0xE000ED38) + ["ldr r3, [r2]", "str r3, [r4, #56]"]
    L += _a("r3", SUMK) + ["movs r2, #0", "fl_s:", "ldr r0, [r4, r2]", "add r3, r0", "adds r2, #4", f"cmp r2, #{56 if br == 'sum' else 60}", "blo.w fl_s", "str r3, [r4, #60]"]
    L += [] if br == "nosave" else _a("r0", REC_OFF) + ["mov r1, r4", "movs r2, #64", f"bl #{MWRITE:#x}"]
    L += ["dsb sy", "movw r0, #0", "movt r0, #2", "fl_w:", "subs r0, #1", "bne.w fl_w"]
    L += ["fl_l:", "b.w fl_l"] if br == "noreset" else [f"bl #{RESET:#x}", "fl_l:", "b.w fl_l"]
    return L


def wcrr(nxt=None, br=None):
    """WCRR, entered by `bl` from the GET 0x96 site with r4 = the packet; returns the reply length in r3. Other lengths: tail to `nxt` (clicklog's
    reader, entered the same way) or the stock reply."""
    if nxt:
        chain = ["pop {r4, r5, r6, lr}", f"b.w #{nxt:#x}"]
    else:
        chain = ([] if br == "nochain" else [f"bl #{sp.SQUAL_POST:#x}"]) + _a("r3", sp.SQUAL_BYTE) + ["ldrb r3, [r3]", "strb r3, [r4, #6]", "movs r3, #1", "pop {r4, r5, r6, pc}"]
    clr = ([] if br == "clear" else ["sub sp, #64", "movs r0, #0", "movs r1, #0", "cr_z:", "str r0, [sp, r1]", "adds r1, #4", "cmp r1, #64", "blo.w cr_z"]
           + _a("r0", REC_OFF) + ["mov r1, sp", "movs r2, #64", f"bl #{MWRITE:#x}", "add sp, #64"])
    return (["push {r4, r5, r6, lr}", "ldrb r0, [r4, #3]", f"cmp r0, #{LEN}", "bne.w cr_c", "ldrb r5, [r4, #7]", "cmp r5, #0xff", "bne.w cr_r"] + clr + [
            "movs r5, #0xff", "b.w cr_p",
            "cr_r:", "cmp r5, #0xfe", "bne.w cr_q", "udf #0x42",                                  # page 0xFE: a deliberate fault (test the catcher end to end)
            "cr_q:", "cmp r5, #5", "bhi.w cr_p", "movs r0, #12", "mul r0, r5, r0"] + _a("r1", REC) + ["add r1, r0", "movs r2, #0",
            "cr_k:", "ldrb r0, [r1, r2]", "add.w r3, r4, r2", "strb r0, [r3, #8]", "adds r2, #1", "cmp r2, #12", "blo.w cr_k",
            "cr_p:", f"movs r0, #{MARK}", "strb r0, [r4, #6]", "strb r5, [r4, #7]", "movs r3, #16", "pop {r4, r5, r6, pc}",
            "cr_c:"] + chain)


def hooks(old, addrs):
    if old(SITE, 4) != sp.assemble([f"bl #{HALT:#x}"], SITE):
        raise SystemExit("crashlog: k_sys_fatal_error_handler does not start with the stock halt call")
    return [(SITE, old(SITE, 4), sp.assemble([f"bl #{addrs['WFLT']:#x}"], SITE), "CRASHLOG:fatal", "fatal error: save a record in MRAM and reset (stock: halt for ever)", False)]


def decode(raw):
    """64 record bytes (v2) -> dict, or None if there is no valid record."""
    w = struct.unpack("<16I", raw[:64])
    if w[0] != MAGIC or (sum(w[:15]) + SUMK) & 0xFFFFFFFF != w[15]:
        return None
    reasons = {0: "CPU exception", 1: "spurious interrupt", 2: "stack check failed", 3: "kernel oops", 4: "kernel panic"}
    arm = ("memory fault", "memory fault while stacking", "memory fault while unstacking", "memory fault on a data access", "memory fault on an instruction fetch",
           "memory fault (FP lazy state)", "bus fault", "bus fault while stacking", "bus fault while unstacking", "precise data bus fault",
           "imprecise data bus fault", "instruction bus fault", "bus fault (FP lazy state)", "usage fault", "divide by zero", "unaligned access",
           "stack overflow", "no coprocessor", "illegal exception return", "illegal EPSR (Thumb bit)", "undefined instruction", "secure fault",
           "secure: entry point", "secure: integrity signature", "secure: exception return", "secure: attribution unit", "secure: transition",
           "secure: lazy state preservation", "secure: lazy state error")
    reasons.update({16 + i: t for i, t in enumerate(arm)})          # Zephyr's k_fatal_error_reason_arch (K_ERR_ARCH_START = 16); 36 confirmed on the mouse (udf)
    return {"count": w[1], "reason": w[2], "reason_text": reasons.get(w[2], "?"), "pc": w[3], "lr": w[4], "xpsr": w[5], "ipsr": w[5] & 0x1FF,
            "r0": w[6], "r1": w[7], "r2": w[8], "r3": w[9], "r12": w[10], "thread": w[11], "at_r0": (w[12], w[13]), "bfar": w[14]}


def check(img, addrs, F):
    """WFLT on the real code with the MRAM write and the reset stubbed: the record against a model for random reasons, frames (valid / wild),
    fault registers, previous records (valid / none) and current threads; it ends in the reset (never returns). WCRR: every page of a written
    record, the clear (48 zero bytes through the storage write), other lengths to the chain."""
    import random
    import unicorn.arm_const as C
    from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_CODE, UcError
    rng = random.Random(77)
    n = 0

    def emu():
        uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        uc.mem_map(sp.IMAGE_BASE, (len(img) + 0xFFFF) & ~0xFFFF)
        uc.mem_write(sp.IMAGE_BASE, bytes(img))
        uc.mem_map(0x0E1A7000, 0x1000)
        uc.mem_map(0x23000000, 0x40000)
        uc.mem_map(0xE0000000, 0x100000)
        st = {"writes": [], "reset": False, "squal": 0, "nxt": False}

        def code(uc, a, s, _):
            if a == MWRITE:
                off, src, ln = (uc.reg_read(getattr(C, f"UC_ARM_REG_R{i}")) for i in range(3))
                st["writes"].append((off, bytes(uc.mem_read(src, ln))))
                uc.reg_write(C.UC_ARM_REG_R0, 0)
                uc.reg_write(C.UC_ARM_REG_PC, uc.reg_read(C.UC_ARM_REG_LR) | 1)
            elif a == RESET:
                st["reset"] = True
                uc.emu_stop()
            elif a == sp.SQUAL_POST:
                st["squal"] += 1
                uc.reg_write(C.UC_ARM_REG_PC, uc.reg_read(C.UC_ARM_REG_LR) | 1)
            elif a in (0x2303F000, addrs.get("WCLR", -1)):
                st["nxt"] = a != 0x2303F000
                uc.emu_stop()
        uc.hook_add(UC_HOOK_CODE, code)
        return uc, st

    for trial in range(200):
        uc, st = emu()
        prev = rng.choice((None, rng.getrandbits(32)))
        if prev is not None:
            uc.mem_write(REC, struct.pack("<II", MAGIC, prev))
        reason = rng.choice((0, 1, 2, 3, 4))
        wild = rng.random() < 0.25
        esf = rng.choice((0x12345679, 0x40000000, 0)) if wild else 0x2300F000 + 8 * rng.randrange(256)
        frame = [rng.getrandbits(32) for _ in range(8)]
        if rng.random() < 0.5:                             # r0 often a RAM object (a timeout node), sometimes wild
            frame[0] = 0x23006000 + 4 * rng.randrange(512)
            uc.mem_write(frame[0], struct.pack("<II", rng.getrandbits(32), rng.getrandbits(32)))
        if not wild:
            uc.mem_write(esf, struct.pack("<8I", *frame))
        regs = [rng.getrandbits(32) for _ in range(5)]
        uc.mem_write(0xE000ED28, struct.pack("<II", regs[0], regs[1]))
        uc.mem_write(0xE000ED34, struct.pack("<II", regs[2], regs[3]))
        uc.mem_write(CURRENT, struct.pack("<I", regs[4]))
        uc.reg_write(C.UC_ARM_REG_R0, reason)
        uc.reg_write(C.UC_ARM_REG_R1, esf)
        uc.reg_write(C.UC_ARM_REG_SP, 0x23030000)
        uc.reg_write(C.UC_ARM_REG_LR, 0x2303F001)
        f = None
        try:
            uc.emu_start(addrs["WFLT"] | 1, 0x2303F000, count=300000)
        except UcError as x:
            f = str(x)
        obj = [0, 0]
        if not wild and 0x23000000 <= frame[0] < 0x23040000 and frame[0] % 4 == 0:
            obj = list(struct.unpack("<II", bytes(uc.mem_read(frame[0], 8))))
        w = [MAGIC, (prev + 1 if prev is not None else 1) & 0xFFFFFFFF, reason] + ([0] * 8 if wild else [frame[6], frame[5], frame[7]] + frame[:5]) \
            + [regs[4]] + obj + [regs[3]]
        w.append((sum(w) + SUMK) & 0xFFFFFFFF)
        want = (REC_OFF, struct.pack("<16I", *w))
        n += 1
        if f or not st["reset"] or st["writes"] != [want]:
            F(f"crashlog WFLT reason {reason} frame {esf:#x} prev {prev}: fault {f}, reset {st['reset']}, writes {[(hex(o), d.hex()) for o, d in st['writes']][:1]} want {want[1].hex()}")
            break
        if decode(want[1]) is None:
            F("crashlog: decode rejects a record WFLT wrote")
            break
    # the reader
    for trial in range(40):
        uc, st = emu()
        rec = bytes(rng.getrandbits(8) for _ in range(72))
        uc.mem_write(REC, rec)
        page = rng.choice((0, 1, 2, 3, 4, 5, 6, 0xFF))     # (0xFE is the deliberate fault: checked below)
        pkt = bytearray(64)
        pkt[3], pkt[7] = LEN, page
        uc.mem_write(0x23020000, bytes(pkt))
        uc.reg_write(C.UC_ARM_REG_R4, 0x23020000)
        uc.reg_write(C.UC_ARM_REG_SP, 0x23030000)
        uc.reg_write(C.UC_ARM_REG_LR, 0x2303F001)
        try:
            uc.emu_start(addrs["WCRR"] | 1, 0x2303F000, count=20000)
        except UcError as x:
            F(f"crashlog WCRR fault {x}")
            break
        rep = bytes(uc.mem_read(0x23020000, 22))
        n += 1
        ok = rep[6] == MARK and rep[7] == page and uc.reg_read(C.UC_ARM_REG_R3) == 16
        if page <= 5:
            ok = ok and rep[8:20] == rec[12 * page:12 * page + 12] and not st["writes"]
        elif page == 0xFF:
            ok = ok and st["writes"] == [(REC_OFF, bytes(64))]
        if not ok:
            F(f"crashlog WCRR page {page}: reply {rep.hex()} writes {st['writes'][:1]}")
            break
    uc, st = emu()                                         # page 0xFE: an undefined instruction (the deliberate fault)
    pkt = bytearray(64)
    pkt[3], pkt[7] = LEN, 0xFE
    uc.mem_write(0x23020000, bytes(pkt))
    uc.reg_write(C.UC_ARM_REG_R4, 0x23020000)
    uc.reg_write(C.UC_ARM_REG_SP, 0x23030000)
    uc.reg_write(C.UC_ARM_REG_LR, 0x2303F001)
    try:
        uc.emu_start(addrs["WCRR"] | 1, 0x2303F000, count=20000)
        F("crashlog WCRR page 0xFE: no fault")
    except UcError:
        pass
    n += 1
    uc, st = emu()
    pkt = bytearray(64)
    pkt[3] = 2
    uc.mem_write(0x23020000, bytes(pkt))
    uc.reg_write(C.UC_ARM_REG_R4, 0x23020000)
    uc.reg_write(C.UC_ARM_REG_SP, 0x23030000)
    uc.reg_write(C.UC_ARM_REG_LR, 0x2303F001)
    uc.emu_start(addrs["WCRR"] | 1, 0x2303F000, count=20000)
    n += 1
    if not (st["nxt"] if "WCLR" in addrs else st["squal"] == 1):
        F("crashlog WCRR: another request length does not reach the next handler")
    return n
