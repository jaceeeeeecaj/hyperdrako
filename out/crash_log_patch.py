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

Hang catcher (crashlog.hang = MS, 0 = off): a hang (a loop or an interrupt storm: the mouse stops answering until a power cycle, and no fault ever
reaches the handler above) becomes a record + reset as well.
  * WHRT, in front of the sensor driver's tick op (its table word 0x0E086494, as pin-poll uses it): arms TIMER022 once (1 us ticks, a compare every
    PERIOD us, cleared by it; IRQ 42 at NVIC level 0, above everything, with its own vector), then on every read tick marks "tick seen" and starts
    the timer (a no-op while it runs). +~12 instructions per read tick.
  * WHNG, vector 42 (direct: LR = EXC_RETURN): was the CPU idle? = it interrupted thread mode (EXC_RETURN bit 3) and the current thread's priority
    (base.prio, int8 at +0xE) is >= 14: the idle thread (15; _kernel.cpu.idle_thread at 0x2300A834, next_up 0x0E07B9C8) or stock's keep-awake
    spinner (14: 0x0E06ABBC busy-waits on 0x2300AA9D by design; first version took it for a hang). Each busy sample counts its context (a thread,
    or the interrupted exception's number from the frame's xPSR) in a 4-entry table, which a hang record keeps in place of r0..r3. Idle: the busy
    count is 0, and with no read tick since the last sample (asleep) the timer stops: nothing runs in sleep. Busy: count + 1; at MS of samples in
    a row (the CPU never idle for MS) the record: reason 100 (hang), the interrupted context's frame (PSP or MSP by EXC_RETURN bit 2: its PC, LR,
    xPSR whose IPSR names the interrupt it was in), and in place of BFAR the first two active interrupts other than 42 (NVIC IABR, + 1 each, low /
    high half), then the same MRAM write and reset as a fault.
  Not covered: a loop with PRIMASK set (cpsid i; Zephyr's irq_lock uses BASEPRI, which level 0 is above), and a hang while asleep before the
  first read tick after wake. RAM: STATS + 148 flags (bit 0 armed, bit 1 tick seen), + 150 busy count (u16): rlock's / plock's bytes, both excluded.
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
BROKEN = ("noew", "nosave", "noreset", "nocount", "noesf", "sum", "nochain", "clear", "hextra", "hclr", "hstop", "hidle", "hcount", "hframe", "hirq", "harm", "htick",
          "hrt", "hticks", "hwin", "hprio", "hbin", "hbinclr", "hbins", "hcombo", "hdump", "hrand", "hdrv")
HGL = sp.STATS + 180                                  # u16: the sample period's pseudo-random sequence (xorshift16; 0 = not seeded yet)
P_MIN, P_SPAN = 1500, 1023                            # sample period = 1500 + (x & 1023) us: never a multiple of a read period, so samples cannot lock
                                                      # onto the read grid (the first version: 2000 us = 8 x 250 us on the same crystal, a false hang every time)
DRV = {"obs": 0x2300BD22, "obs_b": 0x2300BD23, "pending": 0x2300BD2C, "enabled": 0x2300BD2D, "spi_busy": 0x2300AAC7, "fails": 0x2300BD1F,
       "inflight": 0x2300A8F4, "recheck": 0x2300A964}  # the sensor driver's state (tick op 0x0E07CC84): a hang / dump keeps it in words 12, 13
DUMP = 101                                            # the record's reason for a manual dump (left + right held 5 s)
P0IN, P2IN = 0x5F93800C, 0x5F93840C                   # button pins: left NC P0.08 / NO P0.05, right NC P2.10 / NO P2.09 (pressed: NC 1, NO 0)
COMBO_N = 2500                                        # samples (5 s) both buttons held
STOP_N = 30000                                        # idle samples with no read tick (60 s) before the timer stops: a frozen mouse can still be dumped
HGC = sp.STATS + 172                                  # u16: samples in a row with both buttons held
THREADS = (("usbd", 0x230079D0), ("usbd_app", 0x230075E0), ("paw_poll_done", 0x230081E8), ("paw_main", 0x23008278), ("button_main", 0x23006CE0))
                                                      # k_thread objects (from their creation sites); a dump keeps state | prio << 8 | pended_on << 16
DUMP_SLOTS = (24, 28, 32, 36, 40)                     # record offsets of the five thread words (words 6..10)
IDLE_PRIO = 14                                        # a current thread this low counts as idle: the idle thread (15) and stock's keep-awake spinner (14:
                                                      # 0x0E06ABBC spins on 0x2300AA9D, created at 0x0E06AC04 with prio 0xE); nothing that low can starve the mouse
HGT = sp.STATS + 156                                  # 4 x (u16 context + 1, u16 samples): where the busy samples landed (0 = a thread, else the exception number)
RT = sp.REPORT_TIMER                                  # TIMER130, the sensor-read timer: its CC0 (period), PRESCALER, SHORTS go in a hang record
HANG = 100                                            # the record's reason for a hang (Zephyr's own reasons stop at 16 + 28)
T022, IRQ_H = 0x5302A000, 42                          # TIMER022 (radio core, HFXO, 8 CC, 32 bit; unused by stock) and its IRQ
VECTOR_H, VECTOR_OLD = sp.IMAGE_BASE + 4 * (16 + IRQ_H), 0x0E073961   # vector 42: the common wrapper in stock (its table entry is the spurious handler)
TICK_OP, TICK_WORD = 0x0E07CC84, 0x0E086494           # the sensor driver's tick op and its table word (pin_poll_patch)
KERNEL = 0x2300A828                                   # _kernel: cpu.current + 8, cpu.idle_thread + 0xC
HG = sp.STATS + 148                                   # flags (bit 0 armed, bit 1 tick seen); + 1 the record's reason; + 2 busy samples in a row (u16);
                                                      # + 4 read ticks since the last sample (u16); + 6 idle samples with no read tick in a row (u16)
PERIOD = 2000                                         # us between samples


EW_CNT = 176                                          # STATS offset of eager-wake's two counters that page 6 reports (modbuild EW_NEDGE; 140 next to plock)


def set_ram(off=148, compact=False, ew_cnt=176):
    """The hang catcher's RAM block at STATS + off: 148 normally; with rlock (whose RAM is 148..183) at 40 (plock's / clicklog's / motion-edge's
    block, all excluded next to rlock). compact (next to plock, whose RAM is 176..190): the sequence word right behind the block (+26, 28 bytes
    in all, instead of +32). ew_cnt: where eager-wake's counters are (page 6). Sets HG, HGT, HGC, HGL, EW_CNT for what is generated after it."""
    global HG, HGT, HGC, HGL, EW_CNT
    HG = sp.STATS + off
    HGT, HGC, HGL = HG + 8, HG + 24, HG + (26 if compact else 32)
    EW_CNT = ew_cnt
HANG_DEFAULT = 0                                      # ms (off by default: the first version aliased with the read timer, see below)
IABR = 0xE000E300


def _a(r, a):
    return [f"movw {r}, #{a & 0xFFFF:#x}", f"movt {r}, #{a >> 16:#x}"]


def wflt(br=None):
    """WFLT: r0 = reason, r1 = exception frame. Never returns. Record v2 (16 words): magic, count, reason, PC, LR, xPSR, r0, r1, r2, r3, r12 (the
    frame's), the current thread, the two words at the frame's r0 (when r0 is a RAM address: e.g. the timeout node being unlinked), BFAR, checksum."""
    L = ["cpsid i", "mov r5, r0", "mov r6, r1", "mov r7, r2", "mov r8, r3", "mov r9, ip", "sub sp, #64", "mov r4, sp"] + _a("r2", REC) + _a("ip", MAGIC)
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
    L += _a("r2", CURRENT) + ["ldr r3, [r2]", "str r3, [r4, #44]"] + _a("r2", 0xE000ED38) + ["ldr r3, [r2]"]
    L += [] if br == "hextra" else [f"cmp r5, #{HANG}", "beq.w fl_a", f"cmp r5, #{DUMP}", "bne.w fl_b", "fl_a:", "mov r3, r7", "fl_b:"]   # hang / dump: the active interrupts in place of BFAR
    L += ["str r3, [r4, #56]"]
    L += [] if br == "hrt" else [f"cmp r5, #{HANG}", "beq.w fl_q", f"cmp r5, #{DUMP}", "bne.w fl_v", "fl_q:", "str.w r8, [r4, #48]", "str.w r9, [r4, #52]",
         f"cmp r5, #{HANG}", "bne.w fl_v"] + _a("r0", HGT) + [
         "ldr r3, [r0]", "str r3, [r4, #24]", "ldr r3, [r0, #4]", "str r3, [r4, #28]", "ldr r3, [r0, #8]", "str r3, [r4, #32]", "ldr r3, [r0, #12]",
         "str r3, [r4, #36]", "fl_v:"]                      # a hang: the read timer in place of "at r0", the context bins in place of r0..r3
    if br != "hdump":                                       # a dump: the six threads' state | prio << 8 | pended_on << 16
        L += [f"cmp r5, #{DUMP}", "bne.w fl_u"]
        for (_, obj), off in zip(THREADS, DUMP_SLOTS):
            L += _a("r0", obj) + ["ldrb r3, [r0, #0xd]", "ldrb r1, [r0, #0xe]", "orr.w r3, r3, r1, lsl #8", "ldr r1, [r0, #8]", "orr.w r3, r3, r1, lsl #16",
                  f"str r3, [r4, #{off}]"]
        L += ["fl_u:"]
    L += _a("r3", SUMK) + ["movs r2, #0", "fl_s:", "ldr r0, [r4, r2]", "add r3, r0", "adds r2, #4", f"cmp r2, #{56 if br == 'sum' else 60}", "blo.w fl_s", "str r3, [r4, #60]"]
    L += [] if br == "nosave" else _a("r0", REC_OFF) + ["mov r1, r4", "movs r2, #64", f"bl #{MWRITE:#x}"]
    L += ["dsb sy", "movw r0, #0", "movt r0, #2", "fl_w:", "subs r0, #1", "bne.w fl_w"]
    L += ["fl_l:", "b.w fl_l"] if br == "noreset" else [f"bl #{RESET:#x}", "fl_l:", "b.w fl_l"]
    return L


def whrt(br=None):
    """WHRT: the driver's tick op entry (r0..r3 = its arguments, kept): arm TIMER022 once, mark the tick, start the timer, tail-call the tick op."""
    L = ["push {r0, r1}"] + _a("r0", HG) + ["ldrb r1, [r0]", "tst r1, #1", "bne.w hr_a"]
    if br != "harm":
        L += ["orr r1, r1, #1", "strb r1, [r0]"] + _a("r0", T022) + [
              "movs r1, #1", "str r1, [r0, #4]", "str r1, [r0, #0xc]",                     # stop, clear
              "movs r1, #0", "str.w r1, [r0, #0x504]", "movs r1, #3", "str.w r1, [r0, #0x508]", "movs r1, #5", "str.w r1, [r0, #0x510]",   # timer, 32 bit, 1 us
              f"movw r1, #{PERIOD}", "str.w r1, [r0, #0x540]", "movs r1, #1", "str.w r1, [r0, #0x200]",   # CC0 = PERIOD, COMPARE0 -> CLEAR
              "movs r1, #0", "str.w r1, [r0, #0x140]", "mov.w r1, #0x10000", "str.w r1, [r0, #0x304]"] + _a("r0", 0xE000E400) + [
              "movs r1, #0", f"strb.w r1, [r0, #{IRQ_H}]"] + _a("r0", 0xE000E280) + [f"mov.w r1, #{1 << (IRQ_H - 32):#x}", "str r1, [r0, #4]"] \
            + _a("r0", 0xE000E104) + ["str r1, [r0]"] + _a("r0", HG) + ["ldrb r1, [r0]"]     # ICPR1 (0xE000E284), then ISER1 (0xE000E104)
    L += ["hr_a:"] + ([] if br == "htick" else ["orr r1, r1, #2", "strb r1, [r0]"]) + ([] if br == "hticks" else ["ldrh r1, [r0, #4]", "adds r1, #1", "strh r1, [r0, #4]"]) \
        + _a("r0", T022) + ["movs r1, #1", "str r1, [r0]",
          "pop {r0, r1}", f"b.w #{TICK_OP:#x}"]
    return L


def whng(limit, wflt_addr, br=None):
    """WHNG, vector 42 (LR = EXC_RETURN): one sample. limit = busy samples in a row that make a hang. Also: left + right held COMBO_N samples = a
    manual dump (reason 101); idle with no read tick for STOP_N samples in a row (asleep, or a freeze with everything blocked) stops the timer."""
    L = _a("r0", T022) + ([] if br == "hclr" else ["movs r1, #0", "str.w r1, [r0, #0x140]", "ldr.w r1, [r0, #0x140]"])
    if br != "hrand":                                    # the next sample period: 1500 + (xorshift16 & 1023) us (COMPARE0 clears the timer: CC0 is the period)
        L += _a("r2", HGL) + ["ldrh r1, [r2]", "cbnz r1, hr_s", "movw r1, #0xace1", "hr_s:", "eor.w r1, r1, r1, lsl #7", "uxth r1, r1",
              "eor.w r1, r1, r1, lsr #9", "eor.w r1, r1, r1, lsl #8", "uxth r1, r1", "strh r1, [r2]", f"ubfx r1, r1, #0, #10", f"addw r1, r1, #{P_MIN}",
              "str.w r1, [r0, #0x540]"]
    L += _a("r2", HG) + ["ldrb r3, [r2]", "ldrh ip, [r2, #4]"] + ([] if br == "hwin" else ["movs r1, #0", "strh r1, [r2, #4]"])        # ip = read ticks in this window
    if br != "hcombo":                                   # both buttons held (top contact open, bottom closed): count; COMBO_N in a row = the dump
        L += _a("r0", P0IN) + ["ldr r0, [r0]", "and r0, r0, #0x120", "cmp r0, #0x100", "bne.w hc_0"] + _a("r0", P2IN) + ["ldr r0, [r0]",
              "and r0, r0, #0x600", "cmp r0, #0x400", "bne.w hc_0"] + _a("r1", HGC) + ["ldrh r0, [r1]", "adds r0, #1", "strh r0, [r1]",
              f"movw r1, #{COMBO_N}", "cmp r0, r1", "blo.w hc_d", f"movs r0, #{DUMP}", "strb r0, [r2, #1]", "b.w hn_r",
              "hc_0:"] + _a("r1", HGC) + ["movs r0, #0", "strh r0, [r1]", "hc_d:"]
    if br != "hidle":
        test = ["ldr r0, [r1, #8]", "ldr r1, [r1, #0xc]", "cmp r0, r1", "bne.w hn_b"] if br == "hprio" else \
            ["ldr r0, [r1, #8]", "ldrsb.w r1, [r0, #0xe]", f"cmp r1, #{IDLE_PRIO}", "blt.w hn_b"]
        L += ["tst lr, #8", "beq.w hn_b"] + _a("r1", KERNEL) + test + ["movs r1, #0", "strh r1, [r2, #2]"] \
            + ([] if br == "hbinclr" else _a("r0", HGT) + ["str r1, [r0]", "str r1, [r0, #4]", "str r1, [r0, #8]", "str r1, [r0, #12]"])
        L += ["tst r3, #2", "bne.w hn_s", "ldrh r1, [r2, #6]", "adds r1, #1", "strh r1, [r2, #6]", f"movw r0, #{STOP_N}", "cmp r1, r0", "blo.w hn_t"] \
            + ([] if br == "hstop" else _a("r0", T022) + ["movs r1, #1", "str r1, [r0, #4]"]) + ["hn_s:", "movs r1, #0", "strh r1, [r2, #6]",
              "hn_t:", "bic r3, r3, #2", "strb r3, [r2]", "bx lr"]
    L += ["hn_b:", "bic r3, r3, #2", "strb r3, [r2]", "ldrh r1, [r2, #2]"] + ([] if br == "hcount" else ["adds r1, #1"]) + ["strh r1, [r2, #2]"]
    # the context: 0 = a thread (EXC_RETURN bit 3), else the interrupted exception's number (the MSP frame's xPSR; we are on MSP, nothing pushed yet)
    if br != "hbin":
        L += ["tst lr, #8", "bne.w hb_t", "ldr r0, [sp, #0x1c]", "ubfx r0, r0, #0, #9", "adds r0, #1", "b.w hb_k", "hb_t:", "movs r0, #1", "hb_k:"]
        L += _a("r2", HGT) + ["movs r3, #0", "hb_l:", "ldrh r1, [r2, r3]", "cmp r1, r0", "beq.w hb_i", "cmp r1, #0", "beq.w hb_n", "adds r3, #4",
              f"cmp r3, #{12 if br == 'hbins' else 16}", "blo.w hb_l", "b.w hb_e",
              "hb_n:", "strh r0, [r2, r3]", "hb_i:", "add r3, r2", "ldrh r1, [r3, #2]", "adds r1, #1", "strh r1, [r3, #2]", "hb_e:"] + _a("r2", HG) + ["ldrh r1, [r2, #2]"]
    L += [f"movw r3, #{limit}", "cmp r1, r3", "bhs.w hn_h", "bx lr", "hn_h:", f"movs r0, #{HANG}", "strb r0, [r2, #1]", "hn_r:"]
    L += ["mov r1, sp"] if br == "hframe" else ["tst lr, #4", "beq.w hn_m", ".short 0xf3ef", ".short 0x8109", "b.w hn_f", "hn_m:", "mov r1, sp", "hn_f:"]   # mrs r1, psp
    L += ["push {ip}"]                                       # the window's ticks (after the frame: an MSP frame is the entry sp)
    L += ["movs r2, #0", "movs r0, #0", "hs_w:"] + _a("r3", IABR) + ["ldr.w ip, [r3, r0, lsl #2]", "cmp r0, #1", "bne.w hs_b"] \
        + ([] if br == "hirq" else [f"bic ip, ip, #{1 << (IRQ_H - 32):#x}"]) + [
          "hs_b:", "cmp ip, #0", "beq.w hs_n", "rbit r3, ip", "clz r3, r3", "add.w r3, r3, r0, lsl #5", "adds r3, #1", "cmp r2, #0", "bne.w hs_2",
          "mov r2, r3", "sub.w r3, ip, #1", "and.w ip, ip, r3", "b.w hs_b",
          "hs_2:", "orr.w r2, r2, r3, lsl #16", "b.w hs_d",
          "hs_n:", "adds r0, #1", "cmp r0, #16", "blo.w hs_w", "hs_d:"]
    # r3 = obs | obs_b << 8 | pending << 16 | enabled << 24; ip = spi_busy | fails << 8 | inflight (low byte) << 16 | recheck (low byte) << 24
    L += ["pop {ip}", "push {r1, r2}"]
    if br == "hdrv":
        L += ["movs r3, #0", "mov.w ip, #0"]
    else:
        def pack(dst, names):
            out = []
            for k, nm in enumerate(names):
                out += _a("r0", DRV[nm]) + ["ldrb r1, [r0]"] + ([f"mov {dst}, r1"] if k == 0 else [f"orr.w {dst}, {dst}, r1, lsl #{8 * k}"])
            return out
        L += pack("r3", ("obs", "obs_b", "pending", "enabled")) + pack("ip", ("spi_busy", "fails", "inflight", "recheck"))
    L += ["pop {r1, r2}"] + _a("r0", HG) + ["ldrb r0, [r0, #1]", f"bl #{wflt_addr:#x}", "hn_x:", "b.w hn_x"]
    return L


def hang_hooks(old, addrs):
    if old(VECTOR_H, 4) != struct.pack("<I", VECTOR_OLD) or old(TICK_WORD, 4) != struct.pack("<I", TICK_OP | 1):
        raise SystemExit("crashlog.hang: vector 42 or the driver's tick word is not stock")
    return [(VECTOR_H, old(VECTOR_H, 4), struct.pack("<I", addrs["WHNG"] | 1), "CRASHLOG:vector42", "vector 42 (TIMER022) -> WHNG: the hang sample", True),
            (TICK_WORD, old(TICK_WORD, 4), struct.pack("<I", addrs["WHRT"] | 1), "CRASHLOG:tickword", "driver ops + 0x40 -> WHRT: arm / mark / start, then the tick op", True)]


IRQ_NAMES = {37: "radio receive (EGU020)", 40: "radio slot timer (TIMER020)", 41: "TIMER021 (rlock read / click-irq fast press)", 42: "TIMER022 (hang catcher)",
             44: "radio ACK", 105: "button GPIOTE130", 109: "kernel system timer (GRTC)", 134: "USB", 308: "GPIOTE (eager-wake)", 418: "sensor read timer",
             421: "sensor SPI end"}


EW_PAGE = 6                                           # reader page 6 (with eager-wake): STATS + 136, 137 (empty reads, channel + 1), + 176..179 (edges, eager reads),
EW_PAGE7 = 7                                          # page 7 (with eager-wake): TIMER130 CC0 (u16), its count (u16, CAPTURE[3]), the saved re-time period
                                                      # (u16, STATS + 138), driver OBS, pending, enabled, SPI busy, in-flight (low byte), re-check counter
EW_INTEN5 = 0x5F934354                                # GPIOTE130 INTENSET5 (this core's group; the MOTION channel's bit = armed), then 2 zero bytes


def wcrr(nxt=None, br=None, ew=False):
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
            "cr_r:", "cmp r5, #0xfe", "bne.w cr_e", "udf #0x42",                                  # page 0xFE: a deliberate fault (test the catcher end to end)
            "cr_e:"] + (["cmp r5, #%d" % EW_PAGE7, "beq.w cr_7", "cmp r5, #%d" % EW_PAGE, "bne.w cr_q"] + _a("r1", sp.STATS) + ["ldrb r0, [r1, #136]", "strb r0, [r4, #8]", "ldrb r0, [r1, #137]",
            "strb r0, [r4, #9]", f"ldr.w r0, [r1, #{EW_CNT}]"] + _st4(10) + _a("r1", EW_INTEN5) + ["ldr r0, [r1]"] + _st4(14) + ["movs r0, #0", "strb r0, [r4, #18]",
            "strb r0, [r4, #19]", "b.w cr_p",
            "cr_7:"] + _a("r1", RT) + ["ldr.w r0, [r1, #0x540]", "strb r0, [r4, #8]", "lsrs r0, r0, #8", "strb r0, [r4, #9]", "movs r0, #1",
            "str r0, [r1, #0x4c]", "ldr.w r0, [r1, #0x54c]", "strb r0, [r4, #10]", "lsrs r0, r0, #8", "strb r0, [r4, #11]"] + _a("r1", sp.STATS) + [
            "ldrb r0, [r1, #138]", "strb r0, [r4, #12]", "ldrb r0, [r1, #139]", "strb r0, [r4, #13]"] + sum(
            (_a("r1", DRV[k]) + ["ldrb r0, [r1]", f"strb r0, [r4, #{14 + i}]"] for i, k in enumerate(("obs", "pending", "enabled", "spi_busy", "inflight", "recheck"))), []) + [
            "b.w cr_p"] if ew and br != "noew" else []) + [
            "cr_q:", "cmp r5, #5", "bhi.w cr_p", "movs r0, #12", "mul r0, r5, r0"] + _a("r1", REC) + ["add r1, r0", "movs r2, #0",
            "cr_k:", "ldrb r0, [r1, r2]", "add.w r3, r4, r2", "strb r0, [r3, #8]", "adds r2, #1", "cmp r2, #12", "blo.w cr_k",
            "cr_p:", f"movs r0, #{MARK}", "strb r0, [r4, #6]", "strb r5, [r4, #7]", "movs r3, #16", "pop {r4, r5, r6, pc}",
            "cr_c:"] + chain)


def _st4(off):
    """r0 -> 4 bytes at [r4 + off] (little endian; byte stores: the reply buffer is not word aligned)."""
    return [f"strb r0, [r4, #{off}]", "lsrs r0, r0, #8", f"strb r0, [r4, #{off + 1}]", "lsrs r0, r0, #8", f"strb r0, [r4, #{off + 2}]", "lsrs r0, r0, #8",
            f"strb r0, [r4, #{off + 3}]"]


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
    reasons[HANG] = "hang: the CPU was never idle for the hang time (crashlog.hang)"
    reasons[DUMP] = "manual dump: left + right held 5 s (the state of the key threads)"
    act = [v - 1 for v in (w[14] & 0xFFFF, w[14] >> 16) if v] if w[2] == HANG else []
    drv = ({"obs": w[12] & 0xFF, "obs_b": w[12] >> 8 & 0xFF, "pending": w[12] >> 16 & 0xFF, "enabled": w[12] >> 24, "spi_busy": w[13] & 0xFF,
            "fails": w[13] >> 8 & 0xFF, "inflight": w[13] >> 16 & 0xFF, "recheck": w[13] >> 24} if w[2] in (HANG, DUMP) else None)
    bins = [((v & 0xFFFF) - 1, v >> 16) for v in w[6:10] if v & 0xFFFF] if w[2] == HANG else []
    if w[2] == DUMP:
        act = [v - 1 for v in (w[14] & 0xFFFF, w[14] >> 16) if v]
    thr = [(name, w[off // 4] & 0xFF, (w[off // 4] >> 8) & 0xFF, 0x23000000 | (w[off // 4] >> 16)) for (name, _), off in zip(THREADS, DUMP_SLOTS)] if w[2] == DUMP else []
    return {"driver": drv, "threads": thr, "active_irqs": act, "bins": bins,"count": w[1], "reason": w[2], "reason_text": reasons.get(w[2], "?"), "pc": w[3], "lr": w[4], "xpsr": w[5], "ipsr": w[5] & 0x1FF,
            "r0": w[6], "r1": w[7], "r2": w[8], "r3": w[9], "r12": w[10], "thread": w[11], "at_r0": (w[12], w[13]), "bfar": w[14]}


def check(img, addrs, F, ew=False):
    """WFLT on the real code with the MRAM write and the reset stubbed: the record against a model for random reasons, frames (valid / wild),
    fault registers, previous records (valid / none) and current threads; it ends in the reset (never returns). WCRR: every page of a written
    record, the clear (48 zero bytes through the storage write), other lengths to the chain."""
    import random
    import unicorn.arm_const as C
    from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_CODE, UcError
    rng = random.Random(77)
    n = 0

    def emu():
        import gc
        if random.random() < 0.04:
            gc.collect()                                   # (see plock_patch.Emu: emulators in reference cycles)
        uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        uc.mem_map(sp.IMAGE_BASE, (len(img) + 0xFFFF) & ~0xFFFF)
        uc.mem_write(sp.IMAGE_BASE, bytes(img))
        uc.mem_map(0x0E1A7000, 0x1000)
        uc.mem_map(0x23000000, 0x40000)
        uc.mem_map(0xE0000000, 0x100000)
        uc.mem_map(EW_INTEN5 & ~0xFFFF, 0x10000)
        uc.mem_map(RT & ~0xFFFF, 0x10000)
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
        reason = rng.choice((0, 1, 2, 3, 4, HANG, DUMP))
        extra = rng.getrandbits(32)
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
        uc.reg_write(C.UC_ARM_REG_R2, extra)
        h3, hip = rng.getrandbits(32), rng.getrandbits(32)
        hb = [rng.getrandbits(32) for _ in range(4)]
        uc.mem_write(HGT, struct.pack("<4I", *hb))
        tw = []
        for _, obj in THREADS:
            pend, stb, pr = rng.getrandbits(32), rng.getrandbits(8), rng.getrandbits(8)
            uc.mem_write(obj + 8, struct.pack("<I", pend))
            uc.mem_write(obj + 0xD, bytes([stb, pr]))
            tw.append(stb | pr << 8 | (pend & 0xFFFF) << 16)
        uc.reg_write(C.UC_ARM_REG_R3, h3)
        uc.reg_write(C.UC_ARM_REG_R12, hip)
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
        fw = [0] * 8 if wild else [frame[6], frame[5], frame[7]] + frame[:5]
        if reason == HANG:
            fw[3:7] = hb
        if reason == DUMP:
            fw[3:8] = tw[:5]
        w = [MAGIC, (prev + 1 if prev is not None else 1) & 0xFFFFFFFF, reason] + fw \
            + [regs[4]] + ([h3, hip] if reason in (HANG, DUMP) else obj) + [extra if reason in (HANG, DUMP) else regs[3]]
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
    if ew:                                                 # page 6: eager-wake's live state
        for trial in range(20):
            uc, st = emu()
            ram = bytes(rng.getrandbits(8) for _ in range(2)) + bytes(rng.getrandbits(8) for _ in range(4))
            uc.mem_write(sp.STATS + 136, ram[:2])
            uc.mem_write(sp.STATS + EW_CNT, ram[2:])
            inten = rng.getrandbits(32)
            uc.mem_write(EW_INTEN5, struct.pack("<I", inten))
            pkt = bytearray(64)
            pkt[3], pkt[7] = LEN, EW_PAGE
            uc.mem_write(0x23020000, bytes(pkt))
            uc.reg_write(C.UC_ARM_REG_R4, 0x23020000)
            uc.reg_write(C.UC_ARM_REG_SP, 0x23030000)
            uc.reg_write(C.UC_ARM_REG_LR, 0x2303F001)
            uc.emu_start(addrs["WCRR"] | 1, 0x2303F000, count=20000)
            rep = bytes(uc.mem_read(0x23020000, 22))
            want = ram + struct.pack("<I", inten) + b"\0\0"
            n += 1
            if rep[6] != MARK or rep[7] != EW_PAGE or rep[8:20] != want or st["writes"]:
                F(f"crashlog WCRR page 6: reply {rep.hex()} want {want.hex()}")
                break
    if ew:                                                 # page 7: the read timer and the driver, live
        for trial in range(20):
            uc, st = emu()
            cc0, cnt, saved = rng.getrandbits(16), rng.getrandbits(16), rng.getrandbits(16)
            uc.mem_write(RT + 0x540, struct.pack("<I", cc0))
            uc.mem_write(RT + 0x54C, struct.pack("<I", cnt))
            uc.mem_write(sp.STATS + 138, struct.pack("<H", saved))
            drv = {k: rng.getrandbits(8) for k in DRV}
            for k, a_ in DRV.items():
                uc.mem_write(a_, bytes([drv[k]]))
            pkt = bytearray(64)
            pkt[3], pkt[7] = LEN, EW_PAGE7
            uc.mem_write(0x23020000, bytes(pkt))
            uc.reg_write(C.UC_ARM_REG_R4, 0x23020000)
            uc.reg_write(C.UC_ARM_REG_SP, 0x23030000)
            uc.reg_write(C.UC_ARM_REG_LR, 0x2303F001)
            uc.emu_start(addrs["WCRR"] | 1, 0x2303F000, count=20000)
            rep = bytes(uc.mem_read(0x23020000, 22))
            want = struct.pack("<HHH", cc0, cnt, saved) + bytes(drv[k] for k in ("obs", "pending", "enabled", "spi_busy", "inflight", "recheck"))
            n += 1
            if rep[6] != MARK or rep[7] != EW_PAGE7 or rep[8:20] != want or st["writes"]:
                F(f"crashlog WCRR page 7: reply {rep.hex()} want {want.hex()}")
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


def model_whng(st, limit):
    """One WHNG sample. st: flags, count, exc (EXC_RETURN), prio (the current thread's), xpsr (the MSP frame's), bins [[key, n] x 4], iabr[16], psp,
    msp, ticks, rt (CC0, PRESCALER, SHORTS), p0 / p2 (port IN), combo, sleep. Updates st (flags, count, bins, combo, sleep, ticks = 0) in place.
    -> (stop written, record (r0, r1, r2, r3, ip) or None)."""
    st["ticks0"], st["ticks"] = st["ticks"], 0
    x = st["lfsr"] or 0xACE1
    x = (x ^ (x << 7)) & 0xFFFF
    x ^= x >> 9
    x = (x ^ (x << 8)) & 0xFFFF
    st["lfsr"], st["cc0"] = x, P_MIN + (x & 1023)
    both = (st["p0"] & 0x120) == 0x100 and (st["p2"] & 0x600) == 0x400
    st["combo"] = (st["combo"] + 1) & 0xFFFF if both else 0
    reason = DUMP if both and st["combo"] >= COMBO_N else None
    stop = False
    if reason is None:
        if st["exc"] & 8 and st["prio"] >= IDLE_PRIO:
            st["count"], st["bins"] = 0, [[0, 0] for _ in range(4)]
            if st["flags"] & 2:
                st["sleep"] = 0
            else:
                st["sleep"] = (st["sleep"] + 1) & 0xFFFF
                if st["sleep"] >= STOP_N:
                    stop, st["sleep"] = True, 0
            st["flags"] &= ~2
            return stop, None
        st["flags"] &= ~2
        st["count"] = (st["count"] + 1) & 0xFFFF
        key = 1 if st["exc"] & 8 else (st["xpsr"] & 0x1FF) + 1
        for e in st["bins"]:
            if e[0] == key:
                e[1] = (e[1] + 1) & 0xFFFF
                break
            if e[0] == 0:
                e[0], e[1] = key, 1
                break
        if st["count"] < limit:
            return False, None
        reason = HANG
    frame = st["psp"] if st["exc"] & 4 else st["msp"]
    act = []
    for i, w in enumerate(st["iabr"]):
        if i == 1:
            w &= ~(1 << (IRQ_H - 32))
        for bit in range(32):
            if w >> bit & 1 and len(act) < 2:
                act.append(32 * i + bit + 1)
    r2 = (act[0] if act else 0) | ((act[1] << 16) if len(act) > 1 else 0)
    d = st["drv"]
    w12 = d["obs"] | d["obs_b"] << 8 | d["pending"] << 16 | d["enabled"] << 24
    w13 = d["spi_busy"] | d["fails"] << 8 | d["inflight"] << 16 | d["recheck"] << 24
    return False, (reason, frame, r2, w12, w13)


def check_hang(img, addrs, F, limit, sp_slack=0):
    """WHRT and WHNG on the real code. WHRT: the first call arms TIMER022 / NVIC (exact writes), every call marks the tick and starts the timer, keeps
    r0..r3 and lr and tail-calls the tick op. WHNG: random samples (thread / handler, PSP / MSP, idle / busy, tick seen or not, counts around the
    limit, random active-interrupt words) against model_whng; a hang calls WFLT with reason 100, the frame and the interrupt word."""
    import random
    import unicorn.arm_const as C
    from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_CODE, UC_HOOK_MEM_WRITE, UcError
    rng = random.Random(4242)
    n = 0

    def emu():
        import gc
        if random.random() < 0.04:
            gc.collect()                                   # (see plock_patch.Emu: emulators in reference cycles)
        uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        uc.mem_map(sp.IMAGE_BASE, (len(img) + 0xFFFF) & ~0xFFFF)
        uc.mem_write(sp.IMAGE_BASE, bytes(img))
        uc.mem_map(0x23000000, 0x40000)
        uc.mem_map(0x53000000, 0x100000)
        uc.mem_map(RT & ~0xFFFF, 0x10000)
        uc.mem_map(P0IN & ~0xFFFF, 0x10000)
        uc.mem_map(0xE0000000, 0x100000)
        st = {"w": [], "end": None, "regs": None}

        def wr(uc, acc, a, size, v, _):
            if 0x53000000 <= a < 0x53100000 or a >= 0xE0000000:
                st["w"].append((a, v & ((1 << (8 * size)) - 1)))

        def code(uc, a, s, _):
            if a in (TICK_OP, addrs["WFLT"]):
                st["end"] = a
                st["regs"] = [uc.reg_read(getattr(C, f"UC_ARM_REG_R{i}")) for i in range(4)] + [uc.reg_read(C.UC_ARM_REG_LR), uc.reg_read(C.UC_ARM_REG_SP)]
                st["ip"] = uc.reg_read(C.UC_ARM_REG_R12)
                uc.emu_stop()
        uc.hook_add(UC_HOOK_MEM_WRITE, wr)
        uc.hook_add(UC_HOOK_CODE, code)
        return uc, st
    # WHRT
    for armed in (0, 1, 1):
        uc, st = emu()
        fl = rng.getrandbits(8) & ~1 | armed
        tk = rng.getrandbits(16)
        uc.mem_write(HG, bytes([fl, 0, 0, 0]) + struct.pack("<H", tk))
        regs = [rng.getrandbits(32) for _ in range(4)]
        for i, v in enumerate(regs):
            uc.reg_write(getattr(C, f"UC_ARM_REG_R{i}"), v)
        uc.reg_write(C.UC_ARM_REG_SP, 0x23030000)
        uc.reg_write(C.UC_ARM_REG_LR, 0x0E07ABCD)
        try:
            uc.emu_start(addrs["WHRT"] | 1, 0, count=2000)
        except UcError as x:
            F(f"crashlog.hang WHRT: fault {x}")
            return n
        n += 1
        arm = [(T022 + 4, 1), (T022 + 0xC, 1), (T022 + 0x504, 0), (T022 + 0x508, 3), (T022 + 0x510, 5), (T022 + 0x540, PERIOD), (T022 + 0x200, 1),
               (T022 + 0x140, 0), (T022 + 0x304, 0x10000), (0xE000E400 + IRQ_H, 0), (0xE000E284, 1 << (IRQ_H - 32)), (0xE000E104, 1 << (IRQ_H - 32))]
        want = ([] if armed else arm) + [(T022, 1)]
        got_fl = uc.mem_read(HG, 1)[0]
        got_tk = struct.unpack("<H", bytes(uc.mem_read(HG + 4, 2)))[0]
        if got_tk != (tk + 1) & 0xFFFF:
            F(f"crashlog.hang WHRT: tick count {got_tk} want {(tk + 1) & 0xFFFF}")
            return n
        if st["end"] != TICK_OP or st["regs"] != regs + [0x0E07ABCD, 0x23030000] or st["w"] != want or got_fl != fl | 3:
            F(f"crashlog.hang WHRT armed {armed}: end {st['end']}, regs {st['regs']} want {regs}, writes {st['w']} want {want}, flags {got_fl:#x} want {fl | 3:#x}")
            return n
    # WHNG
    for trial in range(600):
        uc, st = emu()
        s = {"flags": rng.getrandbits(8) | 1, "count": rng.choice((0, 1, limit - 2, limit - 1, limit, rng.randrange(limit))),
             "exc": rng.choice((0xFFFFFFFD, 0xFFFFFFF9, 0xFFFFFFF1, 0xFFFFFFED, 0xFFFFFFE1)), "idle": 0x23001000 + 8 * rng.randrange(64),
             "iabr": [0] * 16, "psp": 0x23020000 + 8 * rng.randrange(256), "msp": 0x23010000 + 8 * rng.randrange(256),
             "cur": 0x23001000 + 0x40 * rng.randrange(32), "prio": rng.choice((-16, -8, 0, 2, 7, 13, 14, 15)),
             "xpsr": rng.choice((0x01000000 | (16 + rng.choice((37, 40, 418, 105, 134))), rng.getrandbits(32))),
             "bins": [[0, 0] for _ in range(4)], "ticks": rng.getrandbits(16), "rt": (rng.getrandbits(32), rng.randrange(10), rng.getrandbits(2)),
             "p0": rng.choice((0x100, 0x120, 0, rng.getrandbits(32))) | rng.getrandbits(32) & ~0x120,
             "p2": rng.choice((0x400, 0x600, 0, rng.getrandbits(32))) | rng.getrandbits(32) & ~0x600,
             "combo": rng.choice((0, 1, COMBO_N - 2, COMBO_N - 1, rng.randrange(COMBO_N))), "sleep": rng.choice((0, 1, STOP_N - 2, STOP_N - 1, rng.randrange(STOP_N))),
             "lfsr": rng.choice((0, 1, 0xACE1, rng.getrandbits(16))), "drv": {k: rng.getrandbits(8) for k in DRV}}
        for k in range(rng.randrange(5)):
            s["bins"][k] = [rng.choice((1, 16 + 37 + 1, 16 + 418 + 1, rng.randrange(1, 512))), rng.getrandbits(16)]
        if rng.random() < 0.3 and s["bins"][0][0]:
            s["xpsr"] = s["bins"][0][0] - 1                  # (often a context already counted)
        for _ in range(rng.choice((0, 1, 2, 3))):
            k = rng.choice((37, 40, 42, 42, 44, 105, 109, 134, 418, 421, rng.randrange(471)))
            s["iabr"][k // 32] |= 1 << (k % 32)
        uc.mem_write(HG, struct.pack("<BBHHH", s["flags"], 0, s["count"], s["ticks"], s["sleep"]))
        uc.mem_write(HGC, struct.pack("<H", s["combo"]))
        uc.mem_write(KERNEL + 8, struct.pack("<II", s["cur"], s["idle"]))
        uc.mem_write(s["cur"] + 0xE, struct.pack("<b", s["prio"]))
        uc.mem_write(s["msp"] + 0x1C, struct.pack("<I", s["xpsr"]))
        uc.mem_write(HGT, b"".join(struct.pack("<HH", k, v) for k, v in s["bins"]))
        uc.mem_write(IABR, struct.pack("<16I", *s["iabr"]))
        uc.mem_write(P0IN, struct.pack("<I", s["p0"] & 0xFFFFFFFF))
        uc.mem_write(P2IN, struct.pack("<I", s["p2"] & 0xFFFFFFFF))
        uc.mem_write(T022 + 0x140, struct.pack("<I", 1))
        uc.mem_write(HGL, struct.pack("<H", s["lfsr"]))
        for k, a_ in DRV.items():
            uc.mem_write(a_, bytes([s["drv"][k]]))
        uc.reg_write(C.UC_ARM_REG_SP, s["msp"])
        uc.reg_write(C.UC_ARM_REG_PSP, s["psp"])
        uc.reg_write(C.UC_ARM_REG_LR, s["exc"])
        f = None
        try:
            uc.emu_start(addrs["WHNG"] | 1, 0, count=5000)
        except UcError as x:
            f = x
        pc = uc.reg_read(C.UC_ARM_REG_PC)
        before = {k: (list(map(list, v)) if k == "bins" else v) for k, v in s.items()}
        stop, rec = model_whng(s, limit)
        n += 1
        bad = []
        if rec:
            if st["end"] != addrs["WFLT"] or st["regs"][:4] != list(rec[:4]) or st["ip"] != rec[4] or not s["msp"] - sp_slack <= st["regs"][5] <= s["msp"]:     # (sp_slack: the C version pushes before WFLT, below the frame)
                bad.append(f"record: end {st['end']} regs {st['regs']} ip {st.get('ip')} want {[hex(v) for v in rec]}, sp {st['regs'][5]:#x} vs {s['msp']:#x} - {sp_slack}")

        else:
            if st["end"] is not None or pc & ~1 != s["exc"] & ~1:
                bad.append(f"no record wanted: end {st['end']} pc {pc:#x} fault {f}")
            got = struct.unpack("<BBHHH", bytes(uc.mem_read(HG, 8)))
            if (got[0], got[2], got[3], got[4]) != (s["flags"], s["count"], 0, s["sleep"]):
                bad.append(f"flags / count / ticks / sleep {got} want {(s['flags'], s['count'], 0, s['sleep'])}")
            got_bins = [list(struct.unpack("<HH", bytes(uc.mem_read(HGT + 4 * k, 4)))) for k in range(4)]
            if got_bins != s["bins"]:
                bad.append(f"bins {got_bins} want {s['bins']}")
            if ((T022 + 4, 1) in st["w"]) != stop:
                bad.append(f"timer stop {(T022 + 4, 1) in st['w']} want {stop}")
        if struct.unpack("<H", bytes(uc.mem_read(HGC, 2)))[0] != s["combo"]:
            bad.append(f"combo {struct.unpack('<H', bytes(uc.mem_read(HGC, 2)))[0]} want {s['combo']}")
        if (T022 + 0x140, 0) not in st["w"]:
            bad.append("compare event not cleared")
        if struct.unpack("<H", bytes(uc.mem_read(HGL, 2)))[0] != s["lfsr"] or (T022 + 0x540, s["cc0"]) not in st["w"]:
            bad.append(f"sample period: sequence {struct.unpack('<H', bytes(uc.mem_read(HGL, 2)))[0]:#x} want {s['lfsr']:#x}, CC0 writes "
                       f"{[v for a_, v in st['w'] if a_ == T022 + 0x540]} want {s['cc0']}")
        if bad:
            F(f"crashlog.hang WHNG {before}: " + "; ".join(bad))
            return n
    return n
    return n
