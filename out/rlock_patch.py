#!/usr/bin/env python3
"""rlock_patch.py -- the sensor read on a radio-domain timer (plan/16 section 2; module `rlock` of out/modbuild.py).

The stock read timer (TIMER130) counts FLL16M in the slow global domain; the radio slot grid (TIMER020) counts the crystal. plock held the two together
with a loop. TIMER021 sits next to TIMER020: same crystal, same domain, free in the stock image, and usable from this core (M, 2026-11-12, `ko1 cfg
chainprobe`: registers hold, 1 MHz, offset to TIMER020 steady within 1 us over 60 captures, IRQ 41 delivered, and TIMER020's frame-build compare is
captured on it through DPPIC020 with 0 us of spread). So the read is moved onto TIMER021 and needs no loop:

  * TIMER021 runs with period R (the report period) on CC1; the read fires at CC0 = R - lead/2 (IRQ 41, its own vector, at the read chain's level).
  * TIMER020 COMPARE[6] (the frame build, 10 us before each slot boundary; unpublished in stock) is published to DPPI channel 10 and captured into
    TIMER021 CC3 in hardware. In a timer that is in place every build lands on count T = lead/2 (mod the slot period).
  * At each read the handler looks at that capture (one register read, no interrupt-latency in it). Zero deviation: nothing. A deviation d (the dongle
    stretched a slot by d, or the first reads after the hand-over): this one period becomes R + d. The next read is exact. That is a one-step
    correction of a move that was measured exactly, not a control loop: no gain, no filter, no deadband, nothing to tune.
  * No capture since the last read (link down, radio stopped): the period stays R (holdover). Eight in a row, a rate change, or 32 corrections in a
    row hand the read back to the stock timer (fault), from where it is taken over again when the grid is alive.

Hand-over (WRTK, in the stock read tick, every 16th tick while not locked; WRHO): the route is armed, a capture has arrived, the transport is
wireless, the report divider is 1, the rate is 1 / 2 / 4 / 8 kHz and TIMER020's period is that rate's slot. Then TIMER021 is set up, IRQ 41 gets IRQ 418's
priority byte and the stock timer's interrupt is switched off. Wired mode never passes the test, so it stays on the stock timer.
8 kHz: one read per 125 us slot, locked (stock reads every 115 us, unlocked; plock left that alone).

Slot end, radio and ACK paths: +0 (nothing is hooked there). The stock read tick: a few RAM instructions while not locked.

    rlock_patch.py check STOCK.hex        # build the module alone and run every check, the closed loop and the mutations
    rlock_patch.py late STOCK.hex [LEAD] [SEEDS]   # the known limitation below, reproduced: read gaps over R + 60 us with 25 % of reads 15..45 us late

Corrections and late handlers (fixed 2026-11-14; chain_sync_static.md section 10). A correction (CC1 != R) lasts one period. The first version restored
CC1 = R at the next read unconditionally, so a late next read either applied it twice (it started past the wrap) or wrote CC1 below the count (the timer
ran on to CC2): one read period up to a slot long, with no fault and no counter. Now BLANK is the pending state: 0 none, 1 written before the wrap of the
period the handler started in, 2 written after it. The next read compares that with whether it started past its own wrap (x = CC4 < CC0): the next
period -> restore R; the same period -> keep; it ran twice -> undo with R + fold(-d). Every CC1 write is at least the entry count + MARGIN (qap), so
it is never below the count; a clamped write is itself a pending correction. Gate (`late`, 25 % of reads 15..45 us late, 24 seeds): 0 lost reads at
leads 64..92 (before: 4 of 12 seeds at 80). At 48: 1 (before: 8). At 32 the fold room (M = 4) is too small for that lateness (17; before 11): the
option's floor is 48.
"""
import os
import random
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, ROOT, os.path.join(ROOT, "work")]
import stats_patch as sp  # noqa: E402

IMAGE_BASE, STATS = sp.IMAGE_BASE, sp.STATS
T020, T021, DPPI, RT = 0x53028000, 0x53029000, 0x53022000, sp.REPORT_TIMER
NVIC_ISER1, NVIC_ICER1, NVIC_IPR = 0xE000E104, 0xE000E184, 0xE000E400
IRQ, IRQ_RT = 41, 418
CH = 10                                                    # DPPIC020 channel (stock uses 0..4; nrfx's allocator mask is 0x3F)
WORD = 0x80000000 | CH
SENT = 0x00FFFFFF                                          # CC3 between captures: a count the timer never reaches
TICK, ISR_AFTER_TICK, ISR_EXIT, ISR_TICK_SITE = sp.LAT_DRIVER_TICK, 0x0E06C0C6, 0x0E06C10C, 0x0E06C0C2   # the stock read interrupt 0x0E06C0A8: its tick call and what follows
STOP_FN, STOP_BACK, STOP_OLD = 0x0E06C1E0, 0x0E06C1E4, bytes.fromhex("38b50024")        # read-timer stop: `push {r3, r4, r5, lr}; movs r4, #0`
VECTOR, VECTOR_OLD = IMAGE_BASE + 4 * (16 + IRQ), 0x0E073961                            # vector 41: the common wrapper (the table entry behind it is the spurious handler)
GET_SITE, REPLY_DONE, SQUAL_POST, SQUAL_BYTE = 0x0E06F66C, sp.REPLY_DONE, sp.SQUAL_POST, sp.SQUAL_BYTE
TRANSPORT, AE8A_DIV, AACB_TPMS = sp.LAT_TRANSPORT, sp.AE8A_DIV, sp.AACB_TPMS
# RAM: STATS + 148..179 (zero at power-up). 176..179 are plock's bytes too: plock and rlock cannot be selected together
BASE = 148
ST, OFF, LEAD, R_, S_, T_, M_, BLANK, HOLD, RUN, TPMS, NCORR, NHOLD, NFAULT, NHAND, LASTD, POLL, ARM = (148, 149, 150, 152, 154, 156, 158, 160, 161, 162, 163, 164, 166, 168, 170, 172, 174, 175)
NLATE, MAXLAT = 176, 178                                   # reads whose handler started after their frame build (entry >= lead after the compare); the largest entry delay, us
XS, WS, SK = 180, 182, 183                                 # scratch of one read: the entry count, wrapped (1) or not, skip the measurement (plock's bytes too; the two conflict)
END = 184
# motion-edge (diagnostic module of out/modbuild.py, WP6): STATS + 0..79 (plock's diagnostic block; plock and rlock cannot be selected together).
# +0 mode (0 off, 1 filling, 2 full: waiting for the host), +1 entries, +2 reads since the last entry (saturating), +3 edges while not locked (saturating),
# +4 reads counted while on (u32), +8 that count at the first entry (u32), +12.. entries (u16): TIMER021 count at the edge (low 10 bits) | reads since the
# entry before (high 6 bits, saturating at 63)
ME_DM, ME_N, ME_GAP, ME_NLK, ME_RIDX, ME_FIRST, ME_ENT, ME_NMAX, ME_END = 0, 1, 2, 3, 4, 8, 12, 34, 80
ME_NV, ME_PLO, ME_PHI = 80, 82, 84                         # diagnostics (u16, STATS + 80..85, plock's calibration bytes): GPIOTE interrupts through the wrapper; reads (mode on)
                                                           # that saw the MOTION pin low / high
ME_CHUNKS = 6                                              # GET 0x96 codes 0xD0..0xD4: the block, 0xD5: STATS + 80..95 (the diagnostics), 16 bytes each; 0xD7 the live GPIOTE
                                                           # registers; 0xD8 start (a new snapshot), 0xD9 stop
# strobe mode (3 filling, 4 full; 0xDA starts it): no edge interrupt exists on this core (IRQ 308 is not connected: M 2026-11-15), so each read samples the
# MOTION level right after its own transfer (low = a frame with motion ended in the short window since the transfer released the pin) into a bitstream:
# bytes 2..3 the bit count (u16), +8 the read count at bit 0, +12.. ME_SBITS bits (LSB first)
ME_SBITS = 8 * (ME_END - ME_ENT)
ME_IRQ = 308                                               # 0xD6: NVIC ISER / ISPR words of IRQ 308 (GPIOTE130, eager-wake's vector), GPIOTE INTPEND of this core's group (INTENSET + 8), the priority word of 308..311
ME_VER = 0x93                                              # 0xD7 byte 3: 0x91 the corrected CONFIG (eager_wake.md 13); 0x92 + start enables IRQ 308; 0x93 + strobe mode
MARGIN = 6                                                 # a CC1 written is at least the entry count + 6 us: the handler's own time until the write, with room (V: ~40 instructions)
# BLANK is the pending-correction state: 0 none (CC1 = R); 1 a CC1 != R written for the period the handler started in, before its wrap; 2 written after
# the wrap, for the period that wrap began. The next read restores (it is the next period), keeps (still the same period) or undoes (the correction
# ran twice) by comparing that with whether it started past its own wrap.
LEAD_DEFAULT, LEAD_MIN, LEAD_ROOM, NEG_GUARD = 92, 24, 32, 12          # default 92 since 0.4.5 (the user's choice; 80 before)
LEAD_OPT_MIN, LEAD_OPT_MAX = 48, 92                        # option rlock.lead: 92 = the largest lead the 125 us slot keeps unclamped (2 * ((125 - 32) // 2)); below 48
                                                           # (M = T - 12 < 12) an undo of a twice-applied correction folds into a slot when reads run late (`late`)   # lead <= S - 32 (the read must sit between two frame builds, with room for the handler before the wrap); a shortened period must still end 12 us after the read fired
HOLD_MAX, RUN_MAX, POLL_MASK = 8, 32, 15
RATES = {1: 1000, 2: 500, 4: 250, 8: 125}                 # report ticks per ms -> R; S = 125 at 8 kHz, R / 2 otherwise
BROKEN = ("noskip", "nosent", "nofold", "norestore", "noprio", "nort", "wired", "nostop", "norate", "nohold", "noarm", "nodiv", "nolat", "nowrap", "late1",
          "noclamp", "noundo", "nokeep")


def slot_of(R):
    return 125 if R == 125 else R // 2


def lead_of(lead, R, default=LEAD_DEFAULT):
    lead = lead or default
    return max(LEAD_MIN, min(lead, slot_of(R) - LEAD_ROOM))


def _a(r, a):
    return [f"movw {r}, #{a & 0xFFFF:#x}", f"movt {r}, #{a >> 16:#x}"]


def _inc16(off, base="r2", t="r1"):
    return [f"ldrh {t}, [{base}, #{off}]", f"adds {t}, #1", f"strh {t}, [{base}, #{off}]"]


def wroff():
    """Hand the read back to the stock timer (only when locked). Leaf; uses r0-r2. Interrupts off across it: it runs in the read interrupt, in the stop
    path and in the command thread."""
    return (_a("r0", STATS) + ["cpsid i", f"ldrb r1, [r0, #{ST}]", "cmp r1, #0", "beq.w fo", "movs r1, #0", f"strb r1, [r0, #{ST}]"]
            + _a("r2", T021) + ["mvn r1, #0", "str.w r1, [r2, #0x308]", "movs r1, #1", "str r1, [r2, #4]"] + ["mvn r1, #0xff000000"] + ["str.w r1, [r2, #0x54c]"]
            + _a("r2", NVIC_ICER1) + [f"mov.w r1, #{1 << (IRQ - 32):#x}", "str r1, [r2]"]
            + _a("r2", RT) + ["mov.w r1, #0x10000", "str.w r1, [r2, #0x304]", "fo:", "cpsie i", "bx lr"])


def wrtk(wrho, wroff_at, broken=None):
    """In place of the stock read interrupt's tick call. Locked while the stock timer still ticks (it was started again): hand back, so two timers never
    read. Not locked and on: every 16th tick, the hand-over test. Then the stock tick."""
    return (_a("r3", STATS) + [f"ldrb r0, [r3, #{ST}]", "cmp r0, #0", "bne.w tl", f"ldrb r0, [r3, #{OFF}]", "cmp r0, #0", "bne.w tt",
                               f"ldrb r0, [r3, #{POLL}]", "adds r0, #1", f"strb r0, [r3, #{POLL}]", f"tst r0, #{POLL_MASK}", "bne.w tt", f"b.w #{wrho:#x}",
                               "tl:", "push {r3, lr}", f"bl #{wroff_at:#x}", "pop {r3, lr}", "tt:", f"b.w #{TICK:#x}"])


def wrho(broken=None, lead_default=LEAD_DEFAULT):
    """The hand-over test and the hand-over (cold: every 16th stock tick while not locked). Ends in the stock tick either way."""
    b = broken
    L = ["push {r3, r4, r5, r6, r7, lr}"] + _a("r4", STATS) + _a("r5", T021)
    L += [] if b == "noarm" else [f"ldrb r0, [r4, #{ARM}]", "cmp r0, #0", "beq.w harm"]
    L += ["ldr.w r0, [r5, #0x54c]"] + ["mvn r1, #0xff000000"] + ["cmp r0, r1", "beq.w harm"]
    L += [] if b == "wired" else [f"bl #{TRANSPORT:#x}", "cmp r0, #1", "bne.w harm"]
    L += [] if b == "nodiv" else _a("r1", AE8A_DIV) + ["ldrb r1, [r1]", "cmp r1, #1", "bne.w harm"]
    L += _a("r1", AACB_TPMS) + ["ldrb r6, [r1]", "mov.w r7, #1000", "cmp r6, #1", "beq.w hr", "mov.w r7, #500", "cmp r6, #2", "beq.w hr",
                                "movs r7, #250", "cmp r6, #4", "beq.w hr", "movs r7, #125", "cmp r6, #8", "bne.w harm",
                                "hr:", "lsrs r0, r7, #1", "cmp r7, #125", "bne.w hs", "movs r0, #125", "hs:"]
    L += ["sub.w r1, r5, #0x1000", "ldr.w r2, [r1, #0x54c]", "cmp r2, r0", "bne.w harm",                       # (TIMER020 = TIMER021 - 0x1000)          # the grid runs at this rate's slot (not searching, no stretch in flight)
                           f"strh r7, [r4, #{R_}]", f"strh r0, [r4, #{S_}]", f"strb r6, [r4, #{TPMS}]",
                           f"ldrh r2, [r4, #{LEAD}]", "cmp r2, #0", "bne.w hl", f"movs r2, #{lead_default}", "hl:", f"sub.w r3, r0, #{LEAD_ROOM}", "cmp r2, r3", "bls.w hm", "mov r2, r3",
                           "hm:", f"cmp r2, #{LEAD_MIN}", "bhs.w hn", f"movs r2, #{LEAD_MIN}", "hn:", "lsrs r2, r2, #1", f"strh r2, [r4, #{T_}]",
                           f"sub.w r3, r2, #{NEG_GUARD}", f"strh r3, [r4, #{M_}]",
                           # TIMER021: stopped, cleared, 1 us ticks, 32 bit, CC1 = R, CC2 = R + S (a missed CC1 can never let it run on), CC0 = R - T
                           "movs r1, #1", "str r1, [r5, #4]", "str r1, [r5, #0xc]", "movs r3, #5", "str.w r3, [r5, #0x510]", "movs r3, #3", "str.w r3, [r5, #0x508]",
                           "str.w r7, [r5, #0x544]", "adds r3, r7, r0", "str.w r3, [r5, #0x548]", "movs r3, #6", "str.w r3, [r5, #0x200]",
                           "subs r3, r7, r2", "str.w r3, [r5, #0x540]", "mvn r3, #0", "str.w r3, [r5, #0x308]", "movs r3, #0", "str.w r3, [r5, #0x140]",
                           f"strb r3, [r4, #{BLANK}]", f"strb r3, [r4, #{HOLD}]", f"strb r3, [r4, #{RUN}]", "mov.w r3, #0x10000", "str.w r3, [r5, #0x304]"]
    L += ["mvn r3, #0xff000000"] + ["str.w r3, [r5, #0x54c]"]
    L += _a("r1", NVIC_IPR) + ([] if b == "noprio" else [f"ldrb.w r3, [r1, #{IRQ_RT}]", f"strb.w r3, [r1, #{IRQ}]"])
    L += _a("r1", NVIC_ISER1) + [f"mov.w r3, #{1 << (IRQ - 32):#x}", "str r3, [r1]"]
    L += [] if b == "nort" else _a("r1", RT) + ["mov.w r3, #0x10000", "str.w r3, [r1, #0x308]"]
    L += ["movs r3, #1", f"strb r3, [r4, #{ST}]"] + _inc16(NHAND, "r4", "r3") + ["movs r1, #1", "str r1, [r5]", "b.w hout",
          # not yet: (re)arm the capture route (the stock link teardown clears the publish word) and wait for a capture
          "harm:", "sub.w r1, r5, #0x1000"] + _a("r3", WORD) + ["str.w r3, [r5, #0xcc]", "str.w r3, [r1, #0x1d8]"] + _a("r1", DPPI) + [f"mov.w r3, #{1 << CH:#x}", "str.w r3, [r1, #0x504]"]
    L += ["mvn r3, #0xff000000"] + ["str.w r3, [r5, #0x54c]", "movs r3, #1", f"strb r3, [r4, #{ARM}]", "hout:", "pop {r3, r4, r5, r6, r7, lr}", f"b.w #{TICK:#x}"]
    return L


def wriq(wroff_at, broken=None, diag=False):
    """Vector 41 (a direct interrupt, the stock read interrupt's own prologue; it ends in the stock one's code after its tick call)."""
    b = broken
    L = ["mov r0, sp", "bic r1, r0, #7", "mov sp, r1", "push {r0, r3, r4, lr}"] + _a("r3", T021)
    L += [] if b == "nolat" else ["movs r4, #1", "str.w r4, [r3, #0x50]"]          # TASKS_CAPTURE[4]: the count at entry (a local-domain capture lands at once)
    L += ["movs r4, #0", "str.w r4, [r3, #0x140]"] + _a("r2", STATS)
    L += [f"ldrb r0, [r2, #{ST}]", "cmp r0, #0", "beq.w qx"]
    L += [] if b == "norate" else [f"subw ip, r2, #{STATS - AACB_TPMS}", "ldrb.w r0, [ip]", f"ldrb r1, [r2, #{TPMS}]", "cmp r0, r1", "bne.w qf"]     # (the ticks-per-ms byte, addressed from STATS)
    # entry: x = CC4 (the count when the handler started), w = it started past the wrap (x < CC0). Entry delay = x - CC0, or + the CC1 that ended the period.
    # At or above 2T (= lead) the frame build after the read has already happened: the read missed it (NLATE)
    L += ["ldr.w r0, [r3, #0x550]", f"strh r0, [r2, #{XS}]", "ldr.w r1, [r3, #0x540]", "movs r4, #0", "subs r0, r0, r1", "bge.w ql"]
    L += ["movs r4, #1"]
    if diag:                                               # option rlock.diag (a measurement build; ledger: diagnostic inside production, off by default)
        L += [] if b == "nowrap" else ["ldr.w r1, [r3, #0x544]", "adds r0, r0, r1", "blt.w qm"]
        L += ["ql:", f"ldrh r1, [r2, #{MAXLAT}]", "cmp r0, r1", "bls.w qn", f"strh r0, [r2, #{MAXLAT}]", "qn:", f"ldrh r1, [r2, #{T_}]",
              "cmp.w r0, r1" if b == "late1" else "cmp.w r0, r1, lsl #1", "blo.w qm"] + _inc16(NLATE) + ["qm:"]
    else:
        L += ["ql:"]
    L += [f"strb r4, [r2, #{WS}]"]
    # the pending correction: restore, keep or undo, as the period it was written for says; then the measurement is skipped this read
    L += [f"ldrb r0, [r2, #{BLANK}]", "cmp r0, #0", "beq.w qp0", "movs r1, #1", f"strb r1, [r2, #{SK}]", f"ldrb r1, [r2, #{WS}]", "cmp r0, #2", "beq.w qp2",
          "cmp r1, #0", "beq.w qpr"]
    if b == "noundo":
        L += ["b.w qpr"]
    else:                                                  # written on time, and this handler started past the wrap: it ran twice. Undo: R + fold(-d)
        L += [f"ldrsh.w r0, [r2, #{LASTD}]", "negs r0, r0", "bl qfo", f"ldrh r1, [r2, #{R_}]", "adds r0, r0, r1", "bl qap", "b.w qpd"]
    L += ["qp2:", "cmp r1, #0", "bne.w qpr"]
    L += ["b.w qpr"] if b == "nokeep" else [f"ldrsh.w r0, [r2, #{LASTD}]", f"ldrh r1, [r2, #{R_}]", "adds r0, r0, r1", "bl qap", "b.w qpd"]   # written past the wrap, this one on time: the same period, keep
    L += ["qpr:"] + (["b.w qpd"] if b == "norestore" else [f"ldrh r0, [r2, #{R_}]", "bl qap", "b.w qpd"])                       # the next period: back to R
    L += ["qp0:", "movs r1, #0", f"strb r1, [r2, #{SK}]", "qpd:", "movs r4, #0"]
    # the capture
    L += ["ldr.w r0, [r3, #0x54c]"] + ["mvn ip, #0xff000000"] + ([] if b == "nosent" else ["str.w ip, [r3, #0x54c]"]) + ["cmp r0, ip", "beq.w qh", f"strb r4, [r2, #{HOLD}]"]
    L += [] if b == "noskip" else [f"ldrb r1, [r2, #{SK}]", "cmp r1, #0", "bne.w qg"]
    L += [f"ldrh r1, [r2, #{T_}]", "subs r0, r0, r1", "bl qfo"]
    L += ["cmp r0, #0", "beq.w qz", f"ldrh r1, [r2, #{R_}]", "adds r0, r0, r1", "bl qap"]
    L += _inc16(NCORR) + [f"ldrb r1, [r2, #{RUN}]", "adds r1, #1", f"strb r1, [r2, #{RUN}]", f"cmp r1, #{RUN_MAX}", "bhs.w qf", "b.w qg",
                          "qz:", "movs r1, #0", f"strb r1, [r2, #{RUN}]", "b.w qg",
                          "qh:"] + _inc16(NHOLD)
    L += ["b.w qg"] if b == "nohold" else [f"ldrb r1, [r2, #{HOLD}]", "adds r1, #1", f"strb r1, [r2, #{HOLD}]", f"cmp r1, #{HOLD_MAX}", "bhs.w qf", "b.w qg"]
    L += ["qf:"] + _inc16(NFAULT) + [f"bl #{wroff_at:#x}", "qg:", "movs r4, #0", f"bl #{TICK:#x}", f"b.w #{ISR_AFTER_TICK:#x}", "qx:", f"b.w #{ISR_EXIT:#x}"]
    # qfo: r0 into [-M, S - M) (uses r1, ip, r4)
    L += ["qfo:", f"ldrh r1, [r2, #{S_}]", f"ldrh.w ip, [r2, #{M_}]"] + ([] if b == "nofold" else ["sub.w r4, r1, ip", "q1:", "cmp r0, r4", "blt.w q2", "subs r0, r0, r1", "b.w q1",
                                   "q2:", "add.w r4, r0, ip", "cmp r4, #0", "bge.w q3", "adds r0, r0, r1", "b.w q2", "q3:"]) + ["bx lr"]
    # qap: CC1 = max(r0, x + MARGIN) for the current period; LASTD = CC1 - R; BLANK = 0 if that is R, else 1 + w. Uses r0, r1 (r2, r3 kept)
    L += ["qap:", f"ldrh r1, [r2, #{XS}]", f"adds r1, #{MARGIN}"] + ([] if b == "noclamp" else ["cmp r0, r1", "bhi.w qa1", "mov r0, r1"])
    L += ["qa1:", "str.w r0, [r3, #0x544]", f"ldrh r1, [r2, #{R_}]", "subs r0, r0, r1", f"strh r0, [r2, #{LASTD}]", "cmp r0, #0", "beq.w qa0",
          f"ldrb r1, [r2, #{WS}]", "adds r1, #1", f"strb r1, [r2, #{BLANK}]", "bx lr", "qa0:", "movs r1, #0", f"strb r1, [r2, #{BLANK}]", "bx lr"]
    return L


def wrsp(wroff_at, broken=None):
    """The read timer's stop function: hand back first, then its own code."""
    return ["push {r3, r4, r5, lr}"] + ([] if broken == "nostop" else [f"bl #{wroff_at:#x}"]) + ["movs r4, #0", f"b.w #{STOP_BACK:#x}"]


def _wrgt_me(me):
    """motion-edge's commands in WRGT (r0 = the code, r4 = the packet, r5 = STATS; jumps to lc / rep of wrgt). me = (EW_CH offset, GPIOTE, INTENCLR, mutation, EW_IDLE offset, P0 IN, INTENSET)."""
    ch, g, clr, br, idle, p0in, inten = me
    sh = 3 if br == "chunk" else 4

    def st32(off):                                         # r3 -> packet bytes off..off+3 (byte stores: the packet's alignment is not known)
        return [f"strb r3, [r4, #{off}]", "lsrs r3, r3, #8", f"strb r3, [r4, #{off + 1}]", "lsrs r3, r3, #8", f"strb r3, [r4, #{off + 2}]",
                "lsrs r3, r3, #8", f"strb r3, [r4, #{off + 3}]"]
    regs = (["mrg:", f"ldrb r2, [r5, #{ch}]", "strb r2, [r4, #6]", f"ldrb r3, [r5, #{idle}]", "strb r3, [r4, #7]"] + _a("r1", p0in)
            + ["ldr r3, [r1]", "ubfx r3, r3, #9, #1", "strb r3, [r4, #8]", f"movs r3, #{ME_VER:#x}", "strb r3, [r4, #9]"] + _a("r1", g)
            + [f"ldr.w r3, [r1, #{inten:#x}]"] + st32(10) + ["movs r0, #0", "movs r3, #0", "subs r2, #1", "cmp r2, #8", "bhs.w mrz",
               "add.w r1, r1, r2, lsl #2", "ldr.w r0, [r1, #0x510]", "ldr.w r3, [r1, #0x100]",
               "mrz:", "mov r2, r3", "mov r3, r0"] + st32(14) + ["mov r3, r2"] + st32(18) + ["movs r3, #16", "pop {r4, r5, r6, pc}"])
    # IRQ 308 is enabled by stock only around sleep (0x0E0699CC sets its priority and enables it, 0x0E0697EC disables it; awake: priority 0, off, M
    # 2026-11-15): start enables it at the read interrupt's priority (as WRHO does for IRQ 41), stop disables it again
    irq_on = [] if br == "noirq" else (_a("r1", NVIC_IPR) + [f"ldrb.w r2, [r1, #{IRQ_RT}]", f"strb.w r2, [r1, #{ME_IRQ}]"] + _a("r1", NVIC_ISER1 - 4)
                                       + [f"mov.w r2, #{1 << (ME_IRQ % 32):#x}", f"str.w r2, [r1, #{4 * (ME_IRQ // 32):#x}]"])
    irq_off = _a("r1", NVIC_ICER1 - 4) + [f"mov.w r2, #{1 << (ME_IRQ % 32):#x}", f"str.w r2, [r1, #{4 * (ME_IRQ // 32):#x}]"]
    stop = ([] if br == "nostopclr" else
            [f"ldrb r0, [r5, #{ME_DM}]", "cbz r0, msq"]) + ["movs r0, #0", f"strb r0, [r5, #{ME_DM}]"] + ([] if br == "nostopclr" else
            irq_off + [f"ldrb r1, [r5, #{ch}]", "subs r1, #1", "cmp r1, #8", "bhs.w msq", "movs r2, #1", "lsls r2, r1"] + _a("r1", g) + [f"str.w r2, [r1, #{clr:#x}]"])
    nvic = ["mnv:"] + _a("r1", 0xE000E000) + [f"ldr.w r3, [r1, #{0x100 + 4 * (ME_IRQ // 32):#x}]"] + st32(6) + [f"ldr.w r3, [r1, #{0x200 + 4 * (ME_IRQ // 32):#x}]"] + st32(10) \
        + [f"ldr.w r3, [r1, #{0x400 + (ME_IRQ & ~3):#x}]"] + st32(18) + _a("r1", g) + [f"ldr.w r3, [r1, #{inten + 8:#x}]"] + st32(14) + ["movs r3, #16", "pop {r4, r5, r6, pc}"]
    sstart = ["mss:", "movs r0, #0", f"add.w r1, r5, #{ME_ENT}", f"movs r2, #{(ME_END - ME_ENT) // 4}", "mssl:", "str r0, [r1], #4", "subs r2, #1", "bne.w mssl",
              f"strh r0, [r5, #{ME_GAP}]", f"strb r0, [r5, #{ME_N}]", "movs r0, #3", f"strb r0, [r5, #{ME_DM}]", "movs r0, #1", "b.w rep"]
    if br == "noclear":
        sstart = sstart[:1] + [f"movs r0, #0", f"strh r0, [r5, #{ME_GAP}]", f"strb r0, [r5, #{ME_N}]", "movs r0, #3", f"strb r0, [r5, #{ME_DM}]", "movs r0, #1", "b.w rep"]
    return (["cmp r0, #0xd8", "beq.w mst", "cmp r0, #0xd9", "beq.w msp", "cmp r0, #0xda", "beq.w mss", "cmp r0, #0xd7", "beq.w mrg", "cmp r0, #0xd6", "beq.w mnv", "cmp r0, #0xd0", "blo.w nme", f"cmp r0, #{0xd0 + ME_CHUNKS - 1:#x}", "bhi.w nme",
             "subs r0, #0xd0", f"add.w r1, r5, r0, lsl #{sh}", "adds r2, r4, #6", "movs r3, #16", "b.w lc",
             "mst:", "movs r0, #0", f"strb r0, [r5, #{ME_N}]", f"strb r0, [r5, #{ME_GAP}]", "movs r0, #1", f"strb r0, [r5, #{ME_DM}]"] + irq_on + ["movs r0, #1", "b.w rep",
             "msp:"] + stop + ["msq:", "movs r0, #0", "b.w rep"] + regs + nvic + sstart + ["nme:"])


def wrgt(wroff_at, lead_default=LEAD_DEFAULT, me=None, nxt=None):
    """GET 0x96, request length 2 (r4 = the packet; reply length in r3), with the lock builds' codes so `ko1 cfg lock` / `lock-lead` work unchanged:
    0xFC on, 0xFB off, 0xFA query ([6] on, [7..8] lead), 0x80 + lead / 4 set the lead (0 = the flash-time default; re-acquires), 0xDE / 0xDF the
    status block (16 bytes each from STATS + 148). With motion-edge (me): 0xD0..0xD4 its block, 0xD8 start, 0xD9 stop. Anything else: the stock reply."""
    return (["push {r4, r5, r6, lr}", "ldrb r0, [r4, #3]", "cmp r0, #2", "bne.w stock", "ldrb r0, [r4, #7]"] + _a("r5", STATS)
            + ["cmp r0, #0xfc", "beq.w lon", "cmp r0, #0xfb", "beq.w loff", "cmp r0, #0xfa", "beq.w lq", "cmp r0, #0xde", "beq.w lst", "cmp r0, #0xdf", "beq.w lst",
               ] + (_wrgt_me(me) if me else []) + ["cmp r0, #0x80", "blo.w stock", "cmp r0, #0xbf", "bhi.w stock",
               "subs r6, r0, #0x80", "lsls r0, r6, #2", f"strh r0, [r5, #{LEAD}]", f"bl #{wroff_at:#x}", "mov r0, r6", "b.w rep",
               "lon:", "movs r0, #0", f"strb r0, [r5, #{OFF}]", "movs r0, #1", "b.w rep",
               "loff:", "movs r0, #1", f"strb r0, [r5, #{OFF}]", f"bl #{wroff_at:#x}", "movs r0, #0", "b.w rep",
               "lq:", f"ldrb r0, [r5, #{OFF}]", "eor r0, r0, #1", f"ldrh r2, [r5, #{LEAD}]", "cmp r2, #0", "bne.w lq2", f"movs r2, #{lead_default}",
               "lq2:", "strb r0, [r4, #6]", "strb r2, [r4, #7]", "lsrs r2, r2, #8", "strb r2, [r4, #8]", "movs r3, #3", "pop {r4, r5, r6, pc}",
               "lst:", "subs r0, #0xde", f"add.w r1, r5, #{BASE}", "add.w r1, r1, r0, lsl #4", "adds r2, r4, #6", "movs r3, #16",
               "lc:", "ldrb r0, [r1], #1", "strb r0, [r2], #1", "subs r3, #1", "bne.w lc", "movs r3, #16", "pop {r4, r5, r6, pc}",
               "rep:", "strb r0, [r4, #6]", "movs r3, #1", "pop {r4, r5, r6, pc}",
               "stock:"] + (["pop {r4, r5, r6, lr}", f"b.w #{nxt:#x}"] if nxt else      # (nxt: crashlog's reader, entered as from the GET site)
                            [f"bl #{SQUAL_POST:#x}"] + _a("r3", SQUAL_BYTE) + ["ldrb r3, [r3]", "strb r3, [r4, #6]", "movs r3, #1", "pop {r4, r5, r6, pc}"]))


def functions(addrs, broken=None, lead=LEAD_DEFAULT, diag=False, me=None, nxt=None):
    """lead: the flash-time default (option rlock.lead), used while the live setting (STATS + 150) is 0. diag: the entry-delay counters (option rlock.diag).
    me: motion-edge's commands in WRGT (see _wrgt_me)."""
    off = addrs.get("WROF", sp.CAVE)
    return [("WROF", wroff()), ("WRTK", wrtk(addrs.get("WRHO", sp.CAVE), off, broken)), ("WRHO", wrho(broken, lead)), ("WRIQ", wriq(off, broken, diag)),
            ("WRSP", wrsp(off, broken)), ("WRGT", wrgt(off, lead, me, nxt))]


def hooks(old, addrs):
    """[(address, old, new, fn, reason, data)]."""
    if old(VECTOR, 4) != struct.pack("<I", VECTOR_OLD) or old(STOP_FN, 4) != STOP_OLD:
        sys.exit("rlock: vector 41 or the stop function is not stock")
    return [(ISR_TICK_SITE, old(ISR_TICK_SITE, 4), sp.assemble([f"bl #{addrs['WRTK']:#x}"], ISR_TICK_SITE), "RLOCK:tick", "stock read interrupt: tick call -> WRTK (hand-over test, then the tick)", False),
            (VECTOR, old(VECTOR, 4), struct.pack("<I", addrs["WRIQ"] | 1), "RLOCK:vector41", "vector 41 (TIMER021) -> WRIQ: the locked read", True),
            (STOP_FN, STOP_OLD, sp.assemble([f"b.w #{addrs['WRSP']:#x}"], STOP_FN), "RLOCK:stop", "read-timer stop -> WRSP (hand back first)", False),
            (GET_SITE, old(GET_SITE, 6), sp.assemble([f"bl #{addrs['WRGT']:#x}", f"b #{REPLY_DONE:#x}"], GET_SITE), "RLOCK:get96", "GET 0x96 -> WRGT (lock commands, status)", False)]


# ------------------------------------------------------------------------------------------------ reference models
def fold(d, S, m):
    while d >= S - m:
        d -= S
    while d < -m:
        d += S
    return d


def entry_delay(cc4, cc0, cc1):
    """us from the read compare to the handler: CC4 (captured at entry) - CC0, plus the period that ended (CC1) if the timer wrapped in between.
    None if it makes no sense (a missed CC1 let the timer run on to CC2)."""
    d = cc4 - cc0
    if d < 0:
        d += cc1
    return d if d >= 0 else None


def model_irq(s, cap, tpms, ent, diag=True):
    """s: dict of the RAM fields. cap: CC3 as read. ent: (CC4, CC0, CC1) as read at entry.
    -> ('tick' | 'exit', the CC1 written before the capture or None, the CC1 written after it or None, sentinel written, handed back)."""
    if not s["st"]:
        return "exit", None, None, False, False
    if tpms != s["tpms"]:
        s["nfault"] = (s["nfault"] + 1) & 0xFFFF
        s["st"] = 0
        return "tick", None, None, False, True
    cc4, cc0, cc1o = ent
    w = 1 if cc4 < cc0 else 0
    lat = entry_delay(cc4, cc0, cc1o) if diag else None
    if lat is not None:
        s["maxlat"] = max(s["maxlat"], lat)
        if lat >= 2 * s["T"]:
            s["nlate"] = (s["nlate"] + 1) & 0xFFFF
    s["x"], s["w"] = cc4 & 0xFFFF, w
    R, S, M = s["R"], s["S"], s["M"]

    def apply(target):
        t = max(target, s["x"] + MARGIN)
        eff = t - R
        s["lastd"] = eff & 0xFFFF
        s["blank"] = 0 if eff == 0 else 1 + w
        return t
    pre = None
    if s["blank"]:
        s["sk"] = 1
        last = s["lastd"] - 0x10000 if s["lastd"] & 0x8000 else s["lastd"]
        if s["blank"] == 1 and w:
            pre = apply(R + fold(-last, S, M))                 # ran twice: undo
        elif s["blank"] == 2 and not w:
            pre = apply(R + last)                              # the same period: keep
        else:
            pre = apply(R)                                     # the next period: restore
    else:
        s["sk"] = 0
    back = False
    if cap == SENT:
        s["nhold"] = (s["nhold"] + 1) & 0xFFFF
        s["hold"] = (s["hold"] + 1) & 0xFF
        if s["hold"] >= HOLD_MAX:
            s["nfault"], s["st"], back = (s["nfault"] + 1) & 0xFFFF, 0, True
        return "tick", pre, None, True, back
    s["hold"] = 0
    if s["sk"]:
        return "tick", pre, None, True, False
    d = fold(cap - s["T"], S, M)
    if d == 0:
        s["run"] = 0
        return "tick", pre, None, True, False
    post = apply(R + d)
    s["ncorr"], s["run"] = (s["ncorr"] + 1) & 0xFFFF, (s["run"] + 1) & 0xFF
    if s["run"] >= RUN_MAX:
        s["nfault"], s["st"], back = (s["nfault"] + 1) & 0xFFFF, 0, True
    return "tick", pre, post, True, back


def model_handover(arm, cap, transport, div, tpms, t020_cc3, lead, lead_default=LEAD_DEFAULT):
    """-> None (not yet: arm the route) or (R, S, T, M)."""
    if not arm or cap == SENT or transport != 1 or div != 1 or tpms not in RATES:
        return None
    R = RATES[tpms]
    S = slot_of(R)
    if t020_cc3 != S:
        return None
    T = lead_of(lead, R, lead_default) // 2
    return R, S, T, T - NEG_GUARD


# ------------------------------------------------------------------------------------------------ emulation of the real code
FIELDS = {"st": (ST, 1), "off": (OFF, 1), "lead": (LEAD, 2), "R": (R_, 2), "S": (S_, 2), "T": (T_, 2), "M": (M_, 2), "blank": (BLANK, 1), "hold": (HOLD, 1), "run": (RUN, 1),
          "tpms": (TPMS, 1), "ncorr": (NCORR, 2), "nhold": (NHOLD, 2), "nfault": (NFAULT, 2), "nhand": (NHAND, 2), "lastd": (LASTD, 2), "poll": (POLL, 1), "arm": (ARM, 1),
          "nlate": (NLATE, 2), "maxlat": (MAXLAT, 2), "x": (XS, 2), "w": (WS, 1), "sk": (SK, 1)}
STOPS = {TICK: "tick", ISR_AFTER_TICK: "after", ISR_EXIT: "exit", STOP_BACK: "stopback", TRANSPORT: "transport", SQUAL_POST: "squal"}


class Emu:
    """The image in Unicorn. Peripheral registers are plain memory (the caller sets what a read returns); every peripheral write is logged in order;
    RAM writes outside the module's block (and the stack, the packet) are stray. The stock tick, the transport query and the code the handlers
    branch back into are stubs that are recorded."""

    def __init__(self, img):
        from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_MEM_WRITE, UC_HOOK_CODE
        import unicorn.arm_const as C
        self.C = C
        self.uc = uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        uc.mem_map(IMAGE_BASE, (len(img) + 0x2FFF) & ~0xFFF)
        uc.mem_write(IMAGE_BASE, bytes(img))
        uc.mem_map(0x23000000, 0x40000)
        uc.mem_map(0x50000000, 0x10000000)
        uc.mem_map(0xE0000000, 0x100000)
        self.END = 0x2303F000
        uc.mem_write(self.END, b"\x00\xbf\x00\xbf")
        for a in STOPS:
            uc.mem_write(a, b"\x70\x47")                   # bx lr
        self.periph, self.stray, self.calls, self.faults, self.transport, self.steps = [], [], [], [], 1, 0
        self.cap4 = None                                   # () -> TIMER021's count: what TASKS_CAPTURE[4] puts in CC4 (None: CC4 stays as the caller set it)
        self.allowed = [(STATS + BASE, STATS + END), (0x2302E000, 0x23030000), (0x23020000, 0x23020040)]
        uc.hook_add(UC_HOOK_MEM_WRITE, self._w)
        uc.hook_add(UC_HOOK_CODE, self._c)

    def _w(self, uc, acc, a, size, v, _):
        if a >= 0x50000000:
            self.periph.append((a, v & 0xFFFFFFFF, size))
            if a == T021 + 0x50 and v & 1 and self.cap4:
                uc.mem_write(T021 + 0x550, int(self.cap4()).to_bytes(4, "little"))
        elif not any(lo <= a < hi for lo, hi in self.allowed):
            self.stray.append((a, size, v))

    def _c(self, uc, a, size, _):
        self.steps += 1
        if a in STOPS:
            C = self.C
            self.calls.append((STOPS[a], uc.reg_read(C.UC_ARM_REG_LR), uc.reg_read(C.UC_ARM_REG_SP), uc.reg_read(C.UC_ARM_REG_R4)))
            if a == TRANSPORT:
                uc.reg_write(C.UC_ARM_REG_R0, self.transport)
                for r in (C.UC_ARM_REG_R1, C.UC_ARM_REG_R2, C.UC_ARM_REG_R3, C.UC_ARM_REG_R12):      # a real call may clobber these
                    uc.reg_write(r, 0xDEAD0000)
            elif a in (ISR_AFTER_TICK, ISR_EXIT, STOP_BACK):
                uc.emu_stop()

    def w(self, a, v, n=4):
        self.uc.mem_write(a, int(v & (2 ** (8 * n) - 1)).to_bytes(n, "little"))

    def r(self, a, n=4):
        return int.from_bytes(self.uc.mem_read(a, n), "little")

    def set(self, **kw):
        for k, v in kw.items():
            off, n = FIELDS[k]
            self.w(STATS + off, v, n)

    def get(self):
        return {k: self.r(STATS + off, n) for k, (off, n) in FIELDS.items()}

    def run(self, fn, regs=None, limit=3000):
        from unicorn import UcError
        C = self.C
        self.periph, self.calls, self.steps = [], [], 0
        for r, v in (regs or {}).items():
            self.uc.reg_write(getattr(C, "UC_ARM_REG_" + r.upper()), v)
        self.uc.reg_write(C.UC_ARM_REG_SP, 0x23030000 - 4)                       # (an interrupt may arrive on an unaligned stack: the handler aligns it)
        self.uc.reg_write(C.UC_ARM_REG_LR, self.END | 1)
        try:
            self.uc.emu_start(fn | 1, self.END, count=limit)
        except UcError as x:
            self.faults.append(f"{x} at {self.uc.reg_read(C.UC_ARM_REG_PC):#x} (from {fn:#x})")
        if self.steps >= limit:
            self.faults.append(f"{fn:#x} did not end in {limit} instructions")
        return self.steps


HANDBACK = [(T021 + 0x308, 0xFFFFFFFF, 4), (T021 + 4, 1, 4), (T021 + 0x54C, SENT, 4), (NVIC_ICER1, 1 << (IRQ - 32), 4), (RT + 0x304, 0x10000, 4)]
ARMING = [(T021 + 0xCC, WORD, 4), (T020 + 0x1D8, WORD, 4), (DPPI + 0x504, 1 << CH, 4), (T021 + 0x54C, SENT, 4)]


def setup_writes(R, S, T, prio):
    return [(T021 + 4, 1, 4), (T021 + 0xC, 1, 4), (T021 + 0x510, 5, 4), (T021 + 0x508, 3, 4), (T021 + 0x544, R, 4), (T021 + 0x548, R + S, 4), (T021 + 0x200, 6, 4),
            (T021 + 0x540, R - T, 4), (T021 + 0x308, 0xFFFFFFFF, 4), (T021 + 0x140, 0, 4), (T021 + 0x304, 0x10000, 4), (T021 + 0x54C, SENT, 4),
            (NVIC_IPR + IRQ, prio, 1), (NVIC_ISER1, 1 << (IRQ - 32), 4), (RT + 0x308, 0x10000, 4), (T021, 1, 4)]


def _rand_state(rng, st=1):
    R = rng.choice(list(RATES.values()))
    S = slot_of(R)
    T = lead_of(rng.choice((0, 24, 40, 64, 80, 96, 200)), R) // 2
    return dict(st=st, off=0, lead=0, R=R, S=S, T=T, M=T - NEG_GUARD, blank=rng.choice((0, 0, 0, 1, 2)), x=rng.getrandbits(16), w=rng.getrandbits(1), sk=rng.getrandbits(1), hold=rng.choice((0, 0, 3, HOLD_MAX - 1)), run=rng.choice((0, 0, 5, RUN_MAX - 1)),
                tpms=1000 // R, ncorr=rng.getrandbits(16), nhold=rng.getrandbits(16), nfault=rng.getrandbits(16), nhand=rng.getrandbits(16), lastd=rng.randint(-(T - NEG_GUARD), S + MARGIN) & 0xFFFF,
                poll=rng.getrandbits(8), arm=1, nlate=rng.getrandbits(16), maxlat=rng.choice((0, 0, 3, 40, 200, rng.getrandbits(16))))


def check_irq(img, addrs, F, rng, cases=600, diag=True):
    """WRIQ on the real code against model_irq: random states and captures (on the spot, stretched, early, a slot away, none), a changed rate, not locked."""
    e, n = Emu(img), 0
    for k in range(cases):
        s = _rand_state(rng, st=0 if k % 23 == 0 else 1)
        R, S, T = s["R"], s["S"], s["T"]
        kind = rng.choice(("ok", "ok", "stretch", "early", "slot", "any", "none"))
        cap = {"ok": T, "stretch": T + rng.choice((1, 1, 2, 40, 50, 124)), "early": (T - rng.randint(1, 30)) % S, "slot": T + S + rng.choice((0, 1, -1)),
               "any": rng.randrange(0, R + S), "none": SENT}[kind]
        tpms = s["tpms"] if rng.random() < 0.92 else rng.choice((1, 2, 4, 8))
        # the entry: on time, a little late, late past the wrap (before or after the build), or (rarely) a timer that ran on to CC2
        cc0, cc1o = R - T, R + rng.choice((0, 0, 0, rng.randint(-T + NEG_GUARD, S - 1)))
        cc4 = rng.choice((cc0, cc0 + rng.randint(0, 2 * T), cc0 + rng.randint(0, cc1o - cc0 - 1), rng.randint(0, 2 * T + 30), rng.randint(0, R + S - 1)))
        e.set(**s)
        e.w(T021 + 0x54C, cap)
        e.w(T021 + 0x550, cc4), e.w(T021 + 0x540, cc0), e.w(T021 + 0x544, cc1o)
        e.w(AACB_TPMS, tpms, 1)
        e.faults, e.stray = [], []
        e.run(addrs["WRIQ"])
        m = dict(s, blank=int(s["blank"]))
        end, pre, post, sent, back = model_irq(m, cap & 0xFFFFFFFF, tpms, (cc4, cc0, cc1o), diag)
        want = [(T021 + 0x50, 1, 4), (T021 + 0x140, 0, 4)]
        if end == "tick":
            want += [(T021 + 0x544, pre, 4)] if pre is not None else []
            want += [(T021 + 0x54C, SENT, 4)] if sent else []
            want += [(T021 + 0x544, post, 4)] if post is not None else []
            want += HANDBACK if back else []
        got = {k_: v for k_, v in e.get().items()}
        calls = [c[0] for c in e.calls]
        want_calls = ["tick", "after"] if end == "tick" else ["exit"]
        sp_ok = all(c[2] % 8 == 0 for c in e.calls)                               # the stock code runs on the aligned stack, r4 = 0 at the tick
        r4_ok = all(c[3] == 0 for c in e.calls if c[0] == "tick")
        if e.periph != want or got != m or calls != want_calls or e.stray or e.faults or not sp_ok or not r4_ok:
            F(f"WRIQ case {k} ({kind}, cap {cap}, entry {cc4} CC0 {cc0} CC1 {cc1o}, R {R} S {S} T {T} pend {s['blank']} lastd {s['lastd']} st {s['st']} tpms {tpms}/{s['tpms']}): writes {e.periph} want {want}; "
              f"state diff { {x: (got[x], m[x]) for x in got if got[x] != m[x]} }; calls {calls}; {e.stray[:2]} {e.faults[:1]}")
        n += 1
    return n


def check_handover(img, addrs, F, rng, cases=400, lead_default=LEAD_DEFAULT):
    """WRTK / WRHO: the poll divider, the on-off switch, locked with the stock timer ticking, every hand-over condition, the exact register set-up."""
    e, n = Emu(img), 0
    for k in range(cases):
        s = _rand_state(rng, st=rng.random() < 0.1)
        s.update(off=rng.random() < 0.1, poll=rng.choice((14, 15, 30, 31, 255, rng.getrandbits(8))), arm=rng.random() < 0.9, lead=rng.choice((0, 0, 24, 48, 100, 252, 8)))
        tpms, div, tr = rng.choice((1, 2, 4, 8, 8, 4, 3, 0)), rng.choice((1, 1, 1, 2)), rng.choice((1, 1, 1, 0, 2))
        cap = rng.choice((SENT, 5, 77, 0))
        R = RATES.get(tpms, 250)
        cc3 = rng.choice((slot_of(R), slot_of(R), slot_of(R), slot_of(R) + 1, 500, 0))
        prio = rng.choice((0x60, 0xE0, 0x80))
        e.set(**s)
        e.transport = tr
        for a, v, sz in ((T021 + 0x54C, cap, 4), (AACB_TPMS, tpms, 1), (AE8A_DIV, div, 1), (T020 + 0x54C, cc3, 4), (NVIC_IPR + IRQ_RT, prio, 1), (NVIC_IPR + IRQ, 0, 1)):
            e.w(a, v, sz)
        e.faults, e.stray = [], []
        e.run(addrs["WRTK"])
        m = dict(s, st=int(s["st"]), off=int(s["off"]), arm=int(s["arm"]), blank=int(s["blank"]))
        want = []
        if m["st"]:
            m["st"], want = 0, list(HANDBACK)
        elif not m["off"]:
            m["poll"] = (m["poll"] + 1) & 0xFF
            if m["poll"] & POLL_MASK == 0:
                h = model_handover(m["arm"], cap, tr, div, tpms, cc3, m["lead"], lead_default)
                if h is None:
                    want, m["arm"] = list(ARMING), 1
                else:
                    Rr, S, T, M = h
                    m.update(R=Rr, S=S, T=T, M=M, tpms=tpms, blank=0, hold=0, run=0, st=1, nhand=(m["nhand"] + 1) & 0xFFFF)
                    want = setup_writes(Rr, S, T, prio)
        got, calls = e.get(), [c[0] for c in e.calls if c[0] != "transport"]
        if e.periph != want or got != m or calls != ["tick"] or e.calls[-1][1] != e.END | 1 or e.calls[-1][2] != 0x23030000 - 4 or e.stray or e.faults:
            F(f"WRTK case {k} (st {s['st']} off {s['off']} poll {s['poll']} arm {s['arm']} cap {cap:#x} tr {tr} div {div} tpms {tpms} cc3 {cc3}): writes {e.periph[:6]} want {want[:6]}; "
              f"state diff { {x: (got[x], m[x]) for x in got if got[x] != m[x]} }; calls {e.calls}; {e.stray[:2]} {e.faults[:1]}")
        n += 1
    return n


def check_misc(img, addrs, F, rng, lead_default=LEAD_DEFAULT):
    """The stop hook, the hand-back when not locked, the commands and the status pages, the four hook sites."""
    n, PKT = 0, 0x23020000
    for st in (0, 1):
        e = Emu(img)
        e.set(**_rand_state(rng, st))
        e.run(addrs["WRSP"], {"r4": 0x55})
        if e.periph != (HANDBACK if st else []) or [c[0] for c in e.calls] != ["stopback"] or e.calls[0][3] != 0 or e.get()["st"] or e.stray or e.faults:
            F(f"WRSP (locked {st}): writes {e.periph}, calls {e.calls} {e.faults[:1]}")
        if e.uc.reg_read(e.C.UC_ARM_REG_PRIMASK) & 1:
            F("the hand-back leaves interrupts off")
        n += 1
    for st in (0, 1):
        for code, lead0 in ((0xFA, 0), (0xFA, 64), (0xFC, 0), (0xFB, 0), (0x80 + 12, 0), (0x80, 80), (0xBF, 0), (0xDE, 0), (0xDF, 0), (0x7F, 0), (0xC0, 0), (0xE0, 0), (0xF5, 0)):
            for ln in (2, 1, 3, 11):
                e = Emu(img)
                s = _rand_state(rng, st)
                s.update(lead=lead0, off=rng.random() < 0.5)
                e.set(**s)
                e.w(SQUAL_BYTE, 0x5A, 1)
                e.uc.mem_write(PKT, bytes([0, 0, 0, ln, 1, 0x96, 0, code]) + bytes(56))
                e.run(addrs["WRGT"], {"r4": PKT})
                blk = bytes(e.uc.mem_read(STATS + BASE, 32))
                r3, rep, g = e.uc.reg_read(e.C.UC_ARM_REG_R3), bytes(e.uc.mem_read(PKT + 6, 16)), e.get()
                m = dict(s, st=int(s["st"]), off=int(s["off"]), blank=int(s["blank"]), arm=1)
                want_p, calls = [], []
                if ln != 2 or not (code in (0xFA, 0xFB, 0xFC, 0xDE, 0xDF) or 0x80 <= code <= 0xBF):
                    w3, wrep, calls = 1, bytes([0x5A]), ["squal"]
                elif code == 0xFA:
                    w3, wrep = 3, bytes([1 - m["off"]]) + struct.pack("<H", m["lead"] or lead_default)
                elif code == 0xFC:
                    m["off"], w3, wrep = 0, 1, b"\x01"
                elif code == 0xFB:
                    m["off"], w3, wrep = 1, 1, b"\x00"
                    want_p, m["st"] = (HANDBACK if st else []), 0
                elif code in (0xDE, 0xDF):
                    pre = bytearray(32)
                    for k_, (off, sz) in FIELDS.items():
                        pre[off - BASE:off - BASE + sz] = int(m[k_]).to_bytes(sz, "little")
                    full = bytes(pre[:END - BASE]) + blk[END - BASE:]
                    w3, wrep = 16, full[16 * (code - 0xDE):16 * (code - 0xDE) + 16]
                else:
                    m["lead"], w3, wrep = (code - 0x80) * 4, 1, bytes([code - 0x80])
                    want_p, m["st"] = (HANDBACK if st else []), 0
                if r3 != w3 or rep[:len(wrep)] != wrep or e.periph != want_p or g != m or [c[0] for c in e.calls] != calls or e.stray or e.faults:
                    F(f"WRGT code {code:#x} length {ln} locked {st}: r3 {r3} want {w3}, reply {rep[:len(wrep)].hex()} want {wrep.hex()}, writes {e.periph} want {want_p}, "
                      f"state diff { {x: (g[x], m[x]) for x in g if g[x] != m[x]} } {e.stray[:2]} {e.faults[:1]}")
                n += 1
    o = lambda a, k: bytes(img[a - IMAGE_BASE:a - IMAGE_BASE + k])
    for a, new, what in ((ISR_TICK_SITE, sp.assemble([f"bl #{addrs['WRTK']:#x}"], ISR_TICK_SITE), "the tick call"), (VECTOR, struct.pack("<I", addrs.get("WERQ", addrs["WRIQ"]) | 1), "vector 41"),   # (eager-wake request: WERQ, then WRIQ)
                         (STOP_FN, sp.assemble([f"b.w #{addrs['WRSP']:#x}"], STOP_FN), "the stop function"),
                         ) + (() if "WRGT_CODE" in addrs else           # (through S-CMD the site is S-CMD's: its own check)
                              ((GET_SITE, sp.assemble([f"bl #{addrs['WRGT']:#x}", f"b #{REPLY_DONE:#x}"], GET_SITE), "GET 0x96"),)):
        if o(a, len(new)) != new:
            F(f"hook site {what} at {a:#x} is not in place")
        n += 1
    return n


# ------------------------------------------------------------------------------------------------ closed loop: the real handlers on a timeline
class Loop:
    """1 us steps. TIMER020 is the grid (a frame-build compare every slot, stretched slots, a link that can stop); TIMER021 and the stock read timer are
    register models driven by what the real code writes; the handlers run in Unicorn at their interrupt times (plus a latency)."""

    def __init__(self, img, addrs, rng, tpms=4, lead=0, prio=0x60, latency=(1, 5), late=0.0):
        self.e, self.a, self.rng, self.lat, self.late = Emu(img), addrs, rng, latency, late
        e = self.e
        self.tpms, self.now = tpms, 0
        self.R = RATES[tpms]
        self.S = slot_of(self.R)
        e.w(AACB_TPMS, tpms, 1), e.w(AE8A_DIV, 1, 1), e.w(NVIC_IPR + IRQ_RT, prio, 1), e.w(STATS + LEAD, lead, 2)
        self.link, self.next_build, self.stretch = True, 37, {}                  # the grid: time of the next frame-build compare; {build index: us}
        self.nbuild, self.builds = 0, []
        self.z, self.run21, self.inten21, self.nvic41, self.pend41, self.fired = 0, False, False, False, None, False   # TIMER021
        self.rt_on, self.rt_next, self.rt_per = True, 100, self.R if self.R != 125 else 115                           # the stock timer: its interrupt and next tick
        self.reads, self.compares, self.log = [], [], []
        self.force = {}                                                          # {compare index: interrupt latency, us} (a read held off by something else)
        self.chen = False
        e.cap4 = lambda: (self.now - self.z) if self.run21 else 0
        e.w(T020 + 0x54C, self.S)

    def _apply(self):
        """What the code just wrote to the peripherals."""
        e = self.e
        for a, v, _ in e.periph:
            if a == T021 + 0x000:
                self.run21 = True
            elif a == T021 + 0x004:
                self.run21 = False
            elif a == T021 + 0x00C:
                self.z, self.fired = self.now, False
            elif a == T021 + 0x304:
                self.inten21 = bool(v & 0x10000)
            elif a == T021 + 0x308:
                self.inten21 = self.inten21 and not v & 0x10000
            elif a == NVIC_ISER1:
                self.nvic41 = True
            elif a == NVIC_ICER1:
                self.nvic41, self.pend41 = False, None
            elif a == RT + 0x304 and v & 0x10000:
                if not self.rt_on:
                    self.rt_on, self.rt_next = True, self.now + self.rng.randint(1, self.rt_per)
            elif a == RT + 0x308 and v & 0x10000:
                self.rt_on = False
            elif a == DPPI + 0x504 and v >> CH & 1:
                self.chen = True

    def _routed(self):
        e = self.e
        return self.chen and e.r(T020 + 0x1D8) == WORD and e.r(T021 + 0xCC) == WORD

    def teardown(self):
        """The stock link teardown: the grid stops and the publish words are cleared."""
        self.link = False
        self.e.w(T020 + 0x1D8, 0), self.e.w(T020 + 0x54C, 0)

    def linkup(self):
        self.link, self.next_build = True, self.now + self.rng.randint(1, self.S)
        self.e.w(T020 + 0x54C, self.S)

    def rate(self, tpms):
        """The stock set-period: the tick byte and the stock timer's period; the grid follows with the link."""
        self.tpms, self.R = tpms, RATES[tpms]
        self.S = slot_of(self.R)
        self.rt_per = self.R if self.R != 125 else 115
        self.e.w(AACB_TPMS, tpms, 1)
        self.e.w(T020 + 0x54C, self.S)
        self.next_build = self.now + self.rng.randint(1, self.S)

    def call(self, fn, regs=None):
        self.e.run(self.a[fn], regs)
        if self.e.faults or self.e.stray:
            self.log.append((self.now, fn, self.e.faults[:1], self.e.stray[:2]))
            self.e.faults, self.e.stray = [], []
        for c in self.e.calls:
            if c[0] == "tick":
                self.reads.append((self.now, fn))
        self._apply()

    def step(self, us):
        e = self.e
        for _ in range(us):
            self.now += 1
            t = self.now
            if self.link and t >= self.next_build:                               # a frame build: the DPPI capture, then the next slot (stretched or not)
                self.builds.append(t)
                if self._routed():
                    e.w(T021 + 0x54C, (t - self.z) if self.run21 else 0)
                self.next_build = t + self.S + self.stretch.get(self.nbuild, 0)
                self.nbuild += 1
            if self.run21:
                c = t - self.z
                if c == e.r(T021 + 0x540) and not self.fired:
                    self.fired = True
                    k = len(self.compares)
                    self.compares.append(t)
                    if self.inten21 and self.nvic41:
                        lo, hi = self.lat
                        self.pend41 = t + (self.force[k] if k in self.force else self.rng.randint(15, 45) if self.rng.random() < self.late else self.rng.randint(lo, hi))
                sh = e.r(T021 + 0x200)
                if (sh & 2 and c == e.r(T021 + 0x544)) or (sh & 4 and c == e.r(T021 + 0x548)):
                    self.z, self.fired = t, False
            if self.pend41 is not None and t >= self.pend41:
                self.pend41 = None
                self.call("WRIQ")
            if self.rt_on and t >= self.rt_next:
                self.rt_next = t + self.rt_per
                self.call("WRTK")

    def leads(self, t0, t1):
        """[(compare time, us from it to the next frame build)] for the locked reads in a window."""
        out, k = [], 0
        for c in self.compares:
            if not t0 <= c < t1:
                continue
            while k < len(self.builds) and self.builds[k] < c:
                k += 1
            if k < len(self.builds):
                out.append((c, self.builds[k] - c))
        return out


def check_loop(img, addrs, F, rng, quick=False, lead_default=LEAD_DEFAULT, diag=True):
    made = []
    orig = Loop.__init__

    def init(self, *a, **k):
        orig(self, *a, **k)
        made.append(self)
    Loop.__init__ = init
    try:
        return _check_loop(img, addrs, F, rng, quick, lead_default, diag)
    finally:
        Loop.__init__ = orig
        for lp in made:
            if lp.log:
                F(f"loop: faults or stray writes in the handlers: {lp.log[:2]}")


def _check_loop(img, addrs, F, rng, quick=False, lead_default=LEAD_DEFAULT, diag=True):
    """The closed loop at every rate: after the hand-over every read fires exactly `lead` before a frame build; a stretched slot costs one read its
    stretch and one correction; a link that stops gives holdover, then the stock timer, then a new hand-over; a rate change re-acquires; reads never
    stop and never double."""
    n = 0
    for tpms in ((4, 8) if quick else (4, 8, 2, 1)):
        for lead in ((0,) if quick else (0, 48, 100)):
            R = RATES[tpms]
            S, L = slot_of(R), lead_of(lead, R, lead_default)
            want = 2 * (L // 2)                                                   # (the read sits T before the wrap and the build T after it)
            lp = Loop(img, addrs, rng, tpms, lead)
            warm = 16 * R * 3 + 6 * R
            lp.step(warm)
            st = lp.e.get()
            if not st["st"] or st["nhand"] != 1:
                F(f"loop {tpms} kHz lead {lead}: not locked after {warm} us ({st})")
                continue
            c0 = st["ncorr"]
            # steady: nothing to correct
            t0 = lp.now
            lp.step(40 * R)
            bad = [x for x in lp.leads(t0, lp.now) if x[1] != want]
            if bad or lp.e.get()["ncorr"] != c0:
                F(f"loop {tpms} kHz lead {lead}: steady reads off the lead {want}: {bad[:4]}, corrections {lp.e.get()['ncorr'] - c0}")
            # stretched slots: 1 us ones (the fine servo), then large ones (computed stretches, stock's 40 / 50 / 124)
            sizes = [1, 1, 1, 2, 1, 40, 1, 50, 124, 1, 3]
            t0, k0 = lp.now, lp.nbuild
            for i, b in enumerate(sizes):
                lp.stretch[k0 + 20 + i * (12 * R // S)] = b
            lp.step((len(sizes) + 3) * 12 * R)
            ls = lp.leads(t0, lp.now)
            off = [x for x in ls if x[1] != want]
            g = lp.e.get()
            if g["ncorr"] - c0 != len(sizes) or g["nfault"] or not g["st"]:
                F(f"loop {tpms} kHz lead {lead}: {g['ncorr'] - c0} corrections for {len(sizes)} stretched slots, faults {g['nfault']}, locked {g['st']}")
            # a stretch is seen in the capture after it and applied at the end of that period: the read before it and (at one slot per read) the read
            # of that period are off by the stretch; one that pushes the build past the read costs a holdover period more
            if len(off) > 3 * len(sizes) or ls[-1][1] != want or any(abs(x[1] - want) > 125 for x in off):
                F(f"loop {tpms} kHz lead {lead}: {len(off)} reads off the lead after {len(sizes)} stretches (want at most three each), last {ls[-1]}: {off[:6]}")
            ones = [x for x in off if abs(x[1] - want) == 1]
            if len(ones) > 2 * (7 if S == 125 else 6):                            # each of the six 1 us stretches: two reads 1 us early, no more (a 124 us stretch of a 125 us slot is a -1 us move)
                F(f"loop {tpms} kHz lead {lead}: {len(ones)} reads 1 us off for six 1 us stretches (want two each)")
            # reads: one per period, never doubled, never missing
            rd = [t for t, _ in lp.reads if t >= t0]
            gaps = [b_ - a_ for a_, b_ in zip(rd, rd[1:])]
            if min(gaps) < R - 12 or max(gaps) > R + 130:
                F(f"loop {tpms} kHz lead {lead}: read gaps {min(gaps)}..{max(gaps)} us around the stretches (R = {R})")
            # the link stops: holdover (period kept), then the stock timer; back up: a new hand-over
            t0 = lp.now
            lp.teardown()
            lp.step(HOLD_MAX * R + 3 * R)
            g = lp.e.get()
            rd = [t for t, _ in lp.reads if t >= t0]
            gaps = [b_ - a_ for a_, b_ in zip(rd, rd[1:])]
            # (at the hand-back the stock timer resumes at its own phase: one stock read may come right after the last TIMER021 one, once per link loss)
            if g["st"] or g["nfault"] != 1 or not lp.rt_on or max(gaps) > R + 130 or sorted(gaps)[1:2] and sorted(gaps)[1] < 12:
                F(f"loop {tpms} kHz lead {lead}: link down: locked {g['st']}, faults {g['nfault']}, stock timer on {lp.rt_on}, read gaps {min(gaps)}..{max(gaps)}")
            lp.step(60 * R)
            if lp.e.get()["st"] or [f for t, f in lp.reads if t > lp.now - 20 * R and f != "WRTK"]:
                F(f"loop {tpms} kHz lead {lead}: locked or reading from TIMER021 with the link down")
            lp.linkup()
            lp.step(16 * R * 3 + 8 * R)
            t1 = lp.now
            lp.step(20 * R)
            g = lp.e.get()
            bad = [x for x in lp.leads(t1, lp.now) if x[1] != want]
            if not g["st"] or g["nhand"] != 2 or bad or lp.rt_on:
                F(f"loop {tpms} kHz lead {lead}: after the link came back: locked {g['st']}, hand-overs {g['nhand']}, stock timer on {lp.rt_on}, off the lead {bad[:4]}")
            n += 1
    # a rate change while locked: fault at the next read, the stock timer, a new hand-over at the new rate
    for a_, b_ in ((4, 8), (8, 4), (4, 1), (2, 8)):
        lp = Loop(img, addrs, rng, a_)
        lp.step(16 * RATES[a_] * 3 + 6 * RATES[a_])
        lp.rate(b_)
        R = RATES[b_]
        lp.step(16 * max(R, 115) * 3 + 12 * R)
        t0 = lp.now
        lp.step(20 * R)
        g = lp.e.get()
        want = 2 * (lead_of(0, R, lead_default) // 2)
        bad = [x for x in lp.leads(t0, lp.now) if x[1] != want]
        if not g["st"] or g["R"] != R or g["nhand"] != 2 or g["nfault"] != 1 or bad:
            F(f"rate {a_} -> {b_}: locked {g['st']} R {g['R']} hand-overs {g['nhand']} faults {g['nfault']}, off the lead {bad[:4]}")
        n += 1
    # late interrupts (the radio in front): 5 % of the reads 15..45 us late. The read moves with its interrupt; the timer must not, and nothing may stall
    for tpms in (4, 8):
        R = RATES[tpms]
        lp = Loop(img, addrs, rng, tpms, late=0.05)
        lp.step(16 * R * 3 + 6 * R)
        t0, k0 = lp.now, lp.nbuild
        for i in range(12):
            lp.stretch[k0 + 10 + i * (9 * R // slot_of(R))] = 1
        lp.step(140 * R)
        g = lp.e.get()
        want = 2 * (lead_of(0, R, lead_default) // 2)
        ls = lp.leads(t0, lp.now)
        off = [x for x in ls if x[1] != want]
        rd = [t for t, _ in lp.reads if t >= t0]
        gaps = [b_ - a_ for a_, b_ in zip(rd, rd[1:])]
        if not g["st"] or g["nfault"] or len(off) > 3 * 12 or ls[-1][1] != want or max(gaps) > R + 60 or len(rd) < 138:
            F(f"late interrupts {tpms} kHz: locked {g['st']} faults {g['nfault']}, {len(off)} compares off the lead, last {ls[-1]}, read gaps to {max(gaps)}, reads {len(rd)}")
        n += 1
    # reads held off past their frame build (the 8 kHz holdovers on the device, 2026-11-13; chain_sync_static.md section 10). A read whose handler starts
    # at or after the build (entry delay >= lead) takes the next period's capture: at one build per read the read after it finds none (a holdover, no
    # correction, the period kept); at two builds per read the second build hides it. Either way it is counted as late, and the timer does not move.
    # Late but before the build: neither counted nor a holdover.
    for tpms in (8, 4):
        R = RATES[tpms]
        S, lead = slot_of(R), 2 * (lead_of(0, R, lead_default) // 2)
        lp = Loop(img, addrs, rng, tpms)
        lp.step(16 * R * 3 + 6 * R)
        g0, k0 = lp.e.get(), len(lp.compares)
        past = [lead + rng.randint(0, min(R - lead, S) - 6) for _ in range(10)]  # late beyond the build (before the next compare and, at 4 kHz, the second build)
        short = [rng.randint(20, lead - 2) for _ in range(10)]                   # late, but before the build
        for i, x in enumerate(past + short):
            lp.force[k0 + 5 + 9 * i] = x
        t0 = lp.now
        lp.step((5 + 9 * len(past + short) + 6) * R)
        g = lp.e.get()
        want = 2 * (lead_of(0, R, lead_default) // 2)
        bad = [x for x in lp.leads(t0, lp.now) if x[1] != want]
        dh, dl, dc = (g["nhold"] - g0["nhold"]) & 0xFFFF, (g["nlate"] - g0["nlate"]) & 0xFFFF, (g["ncorr"] - g0["ncorr"]) & 0xFFFF
        lat_ok = (dl == len(past) and max(past) <= g["maxlat"] <= max(past) + 3) if diag else (dl == 0 and g["maxlat"] == g0["maxlat"])
        if dh != (len(past) if R == slot_of(R) else 0) or not lat_ok or dc or g["nfault"] or not g["st"] or bad:
            F(f"held-off reads {tpms} kHz: holdovers {dh}, late {dl} (want {len(past)} late), corrections {dc}, faults {g['nfault']}, locked {g['st']}, "
              f"max entry {g['maxlat']} (forced up to {max(past)}), compares off the lead {bad[:3]}")
        n += 1
    # wired, a divided rate, the switch off: never taken over
    for what in ("wired", "div", "off"):
        lp = Loop(img, addrs, rng, 4)
        if what == "wired":
            lp.e.transport = 0
        elif what == "div":
            lp.e.w(AE8A_DIV, 2, 1)
        else:
            lp.e.w(STATS + OFF, 1, 1)
        lp.step(16 * 250 * 6)
        g = lp.e.get()
        if g["st"] or g["nhand"] or not lp.rt_on or lp.nvic41 or [f for _, f in lp.reads if f != "WRTK"]:
            F(f"{what}: taken over (locked {g['st']}, hand-overs {g['nhand']}, stock timer on {lp.rt_on})")
        n += 1
    # the stop function and the off command while locked: the stock timer has the read again at once, and the two never both read
    for what in ("stop", "off"):
        lp = Loop(img, addrs, rng, 4)
        lp.step(16 * 250 * 3 + 2000)
        if what == "stop":
            lp.call("WRSP")
            lp.rt_on = False                                                     # (the stock stop then switches its own interrupt off)
        else:
            lp.e.uc.mem_write(0x23020000, bytes([0, 0, 0, 2, 1, 0x96, 0, 0xFB]) + bytes(56))
            lp.call("WRGT", {"r4": 0x23020000})
        t0 = lp.now
        lp.step(16 * 250 * 4)
        g = lp.e.get()
        rd = [f for t, f in lp.reads if t > t0]
        if g["st"] or "WRIQ" in rd or (what == "stop" and rd) or (what == "off" and (len(rd) < 60 or not lp.rt_on)):
            F(f"{what} while locked: locked {g['st']}, reads after it {len(rd)} ({set(rd)}), stock timer on {lp.rt_on}")
        n += 1
    return n


def check_ledger(img, F, base_img):
    """Hot path: against the same selection without rlock every row is +0 except the stock read tick, which may grow by the not-locked test."""
    import hotpath_ledger as hl
    import ko1_flash
    import tempfile
    with tempfile.TemporaryDirectory() as t:
        p, b = os.path.join(t, "p.hex"), os.path.join(t, "b.hex")
        ko1_flash.write_hex(p, IMAGE_BASE, img)
        ko1_flash.write_hex(b, IMAGE_BASE, base_img)
        rows, base = hl.mouse_rows(p), hl.mouse_rows(b)
    for k in rows:
        if rows[k].get("missing") or rows[k].get("fault"):
            F(f"ledger row {k!r}: {rows[k].get('missing')} {rows[k].get('fault')}")
        d = rows[k]["total"] - base[k]["total"]
        gate = 14 if k == "read timer interrupt" else 0
        if d > gate or d < 0 or rows[k].get("pre", 0) != base[k].get("pre", 0):
            F(f"ledger {k!r}: {d:+d} against the same build without rlock (gate {gate:+d})")
    return rows, base


def check(img, addrs, F, quick=False, seed=3, lead_default=LEAD_DEFAULT, diag=False):
    """lead_default: the build's rlock.lead (the lead in effect while the live one is 0); diag: the build's rlock.diag."""
    rng = random.Random(seed)
    n = check_irq(img, addrs, F, rng, 300 if quick else 900, diag)
    n += check_handover(img, addrs, F, rng, 200 if quick else 600, lead_default)
    n += check_misc(img, addrs, F, rng, lead_default)
    n += check_loop(img, addrs, F, rng, quick, lead_default, diag)
    return n


def late_repro(stock, lead=LEAD_DEFAULT, seeds=range(16), late=0.25):
    """The known limitation: the closed loop with `late` of the reads 15..45 us late and 1 us stretches, per seed; prints every read gap over R + 60."""
    import modbuild
    img, _, addrs = modbuild.compose(stock, ("rlock",), {"rlock.lead": str(lead)})
    hits = 0
    for seed in seeds:
        for tpms in (4, 8):
            rng = random.Random(seed)
            R = RATES[tpms]
            lp = Loop(img, addrs, rng, tpms, late=late)
            lp.step(16 * R * 3 + 6 * R)
            t0, k0 = lp.now, lp.nbuild
            for i in range(12):
                lp.stretch[k0 + 10 + i * (9 * R // slot_of(R))] = 1
            lp.step(140 * R)
            rd = [t for t, _ in lp.reads if t >= t0]
            for a_, b_ in zip(rd, rd[1:]):
                if b_ - a_ > R + 60:
                    hits += 1
                    print(f"lead {lead} seed {seed} {tpms} kHz: read gap {b_ - a_} us at t = {a_} us (R = {R})")
    print(f"{hits} gaps over R + 60 us")
    return hits


def main(argv=None):
    import modbuild
    a = (argv or sys.argv[1:])
    if len(a) >= 2 and a[0] == "late":
        lo, _, hi = (a[3] if len(a) > 3 else "0:16").partition(":")
        late_repro(sp.load_image(a[1]), int(a[2]) if len(a) > 2 else LEAD_DEFAULT, range(int(lo), int(hi)))
        return 0
    if len(a) != 2 or a[0] != "check":
        sys.exit(__doc__)
    stock = sp.load_image(a[1])
    img, _, addrs = modbuild.compose(stock, ("rlock",))
    fails = []
    n = check(img, addrs, fails.append)
    dimg, _, daddrs = modbuild.compose(stock, ("rlock",), {"rlock.diag": "on"})
    n += check(dimg, daddrs, fails.append, diag=True)
    for f in fails[:20]:
        print("FAIL:", f)
    print(f"{n} cases; code {sum(addrs['_caves'].values())} bytes; RESULT:", "PASS" if not fails else f"FAIL ({len(fails)})")
    bad = bool(fails)
    for mut in BROKEN:
        mi, _, ma = modbuild.compose(stock, ("rlock",), {"rlock.diag": "on"}, ("rlock", mut))
        f = []
        check(mi, ma, f.append, quick=True, diag=True)
        print(f"mutation {mut:10s}: {len(f):4d} failures" + ("" if f else "   <- NOT CAUGHT") + (f"  ({f[0][:110]})" if f else ""))
        bad |= not f
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
