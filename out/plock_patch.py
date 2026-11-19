#!/usr/bin/env python3
"""plock_patch.py -- the lean phase lock (profile ABLODSDSPLOCK, and ABLODSDSPLOCKPATH with the direct motion path baked in). plan/15: the hot path must not grow.

    plock_patch.py spec  STOCK_MOUSE.hex                  # out/patch_spec_ABLODSDSPLOCK.json, out/patch_spec_ABLODSDSPLOCKPATH.json
    plock_patch.py build STOCK_MOUSE.hex [--path]         # patched_ABLODSDSPLOCK[PATH].hex
    plock_patch.py check STOCK_MOUSE.hex PATCHED.hex [--mutations]

Why a new lock (work/hotpath_ledger.py, 4 kHz, link up, against stock): the lock of the main build adds 124 instructions to EVERY slot end, idle ones included (8000 a second at 4 kHz), 34 of them
before the stock slot handler runs, all from MRAM, plus a capture of the slow-domain read timer polled at every slot. It rewrites CC0 (the read period) and needs a restore rule one tick later and
a rescue rule for a CC0 left behind the count. Idle tracking is a second copy of the same correction.

What this one does (V = read in the stock code, H = inferred):
  * The read timer's period moves from CC0 to CC1. Stock clears the timer on COMPARE0 (SHORTS = 1) and reads on the COMPARE0 interrupt (V: start 0x0E06C138, ISR 0x0E06C0A8 tests EVENTS_COMPARE[0]).
    Here the timer clears on COMPARE1 (SHORTS = 2, CC1 = the period) and CC0 = period - lead: the read still fires on COMPARE0, `lead` before the wrap. With the lock off CC0 = CC1: exactly stock.
    The count can never run past the period, so there is no stall to rescue and no period to restore.
  * The phase is corrected by TASKS_CLEAR alone: the wrap moves to now. Done at a slot end, after the stock handler, at most once per PLOCK_N radio-timer interrupts, and only when
    (a) the slot end is real (EVENTS_COMPARE[6] before the handler), the link is up and the radio active, the report divider is 1 and the lock is active at this rate;
    (b) the count c is within R/4 of the wrap (the slot end of the frame's parity; the other one, R/2 away, retries at the next interrupt);
    (c) the error |e| (e = c, or c - R) is at least PLOCK_DB us. A clear moves the next read by e: in the steady state a few us.
    Idle and moving slots are corrected alike, so idle tracking is not a separate feature. Every other interrupt costs 9 instructions before the stock handler and nothing after it.
  * The lead and the on/off switch are live (GET 0x96 length 2: 0xFC on, 0xFB off, 0xFA query, 0x80 + lead/4: the commands `ko1 cfg` already sends), not saved: default on, 80 us at power-up.
    0xF5 / 0xF4 read the counters (corrections + capture faults, parity retries).
  * The period is set by the stock set-period function (0x0E06C240), whose body jumps to WPER: CC1 = period, CC0 = period - lead, the ticks-per-ms byte as stock. 8 kHz (115 us) and rates
    with a report divider keep CC0 = CC1 (stock) and no correction.
  * PATH (ABLODSDSPLOCKPATH): the decode op's `b.w k_sem_give` goes to WPTH, which calls the registered motion callback itself when the transport is wireless (the click build's `path direct`,
    measured with the LAT build: read-to-callback 65 us mean with a long tail -> 46 us, 30..60), with no flag test. Wired keeps the thread (stock).
Code: in the copy1 sensor-script body, retired exactly as in every lock build (modes 3 and 5 exit, retire_modes / retire_calls of ABLODLOCK). RAM: STATS + 176..191, as the lock builds.
Base: ABLODSDS (fix A, fix B, LOD, the shorter set-down window), minus its edits inside the cave.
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
import stats_patch as sp  # noqa: E402

IMAGE_BASE = sp.IMAGE_BASE
PROFILE, PROFILE_PATH = "ABLODSDSPLOCK", "ABLODSDSPLOCKPATH"
CAVE, CAVE_END = sp.CAVE, sp.CAVE_END                 # the copy1 body
RT = sp.REPORT_TIMER                                  # read timer 0x5F9A2000: TASKS_CLEAR +0x00C, SHORTS +0x200, CC[n] +0x540 + 4n
RADIO_ISR, RADIO_LIT = sp.RADIO_TIMER_ISR, sp.RADIO_LIT
CC6 = sp.TIMER020_CC6
RSTATE, AE8A_DIV, AACB_TPMS = sp.RSTATE, sp.AE8A_DIV, sp.AACB_TPMS
STATS = sp.STATS
P_OFF, P_LEAD, P_CNT, P_PER, P_ADJ, P_PAR, P_FAIL = 176, 178, 180, 182, 184, 186, 188     # byte, u16 us (0 = default), byte, u16 (0 = inactive), u16, u16, byte
P_ELAST, P_EMIN, P_EMAX = 181, 189, 190             # s8 us: the signed phase error of the last accepted check (count c, or c - R), and the extremes since the last 0xF3 query
P_END = 191
# diagnostic block (STATS + 0..79, unused by every other plock field): why the error spreads (out/analysis/lean_lock.md section 5)
D_H1, D_H2, D_DMIN, D_DMAX, D_STALE, D_NOE, D_LEN = 0, 32, 64, 66, 68, 70, 80
# self-calibration (STATS + 80..83, outside the diagnostic block so a diagnostic reset keeps it): P_EXP = the error a check should see when the phase is where
# the last clear put it (minus the measured capture-to-clear distance, us, s8); P_OUTN = the deviation of a pending outlier (s8, 0 = none): a second
# outlier is acted on only if it agrees with it within AGREE us (a real shift persists, random jumps rarely agree); P_SKIP = outliers skipped (u16)
P_EXP, P_OUTN, P_SKIP = 80, 81, 82
# P_REF (STATS + 84, live, 0 at power-up): where the lock measures the phase. 0 = at interrupt entry (the CC2 capture before the stock handler), 1 = after
# the handler (the builds before 2026-11-05). The handler runs 4..15 us (plockstat on the mouse, 2026-11-05), so a measurement after it moves with the
# handler's work, not with the slot grid; the entry capture does not. The learned offset follows the same reference (clear capture minus measurement).
# No entry capture in a check (the sentinel): the after-handler count, as before.
P_REF, P_PC = 84, 85
REF_ENTRY, REF_MEASURE = 0, 1
# Frequency lock (2026-11-05, measure-mode trace on the mouse: the phase falls ~2.1 us per ms, ~2100 ppm, against the 4 us deadband: a phase-only lock
# corrects at every check). The read timer counts 16 MHz ticks (PRESCALER 0, stock 4 = 1 MHz), so periods and leads are 16x. P_F (s16, 1/256 tick per
# period, clamped +-16384) is the period trim: every accepted check that is not an outlier adds its deviation (us) << KI_SHIFT to it (entry mode only).
# It is applied with an 8-bit accumulator P_ACC (sigma-delta) at the parity-retry interrupts, whose count sits mid-period: CC1 = base + int(F + acc),
# CC0 = CC1 - lead, only when the count is at least TRIM_MARGIN ticks (10 us) from CC0 and before CC1: a trim moves them by at most 64 + 4 + 1 ticks
# (4.3 us), and the count is about 1 us old when the registers are written.
# P_PERUS (u16) = the period in us as set-period got it, for the GET path. The phase clear stays for what the trim leaves.
# P_DV (s8): the last non-outlier deviation (entry mode), the loop's proportional term: each trim adds it << KP_SHIFT on top of the trim (0 after a clear).
P_F, P_ACC, P_DV, P_PERUS = 86, 88, 89, 90
TICK = 16                                                       # ticks per us
# The read timer's 16 MHz comes from FLL16M, which the stock image never requests: it stays in open loop (its driver's option 0, 20000 ppm; option 1 is
# bypass from HFXO, 30 ppm). GET 0x96 0xEB asks the driver for 30 ppm (nrf_clock_control_request on the fll16m device, a spin-wait onoff client at CLI,
# the spec at XSPEC), 0xEA gives it back (cancel_or_release), 0xEC reads [6] = P_XTL (1 held, 0 not, negative = the request's error), [7] = the client's
# flags (0 = completed), [8] = its result. Live, not saved; only these commands run it (the code is in the tail).
FLL_DEV, API_REQUEST, API_CANCEL_OR_RELEASE = 0x0E085108, 0x1C, 0x24
# Automatic: the `xtal` module (out/modbuild.py; 2026-11-05, `plockclk xtal` on the mouse: trim -10.8 -> 0.0 ticks, the measure trace flat). The start-up
# sequence's call of the radio's HFXO request (0x0E06CBD8, the one call at XON_SITE) goes to WXON, which makes it and then requests fll16m at 30 ppm; the
# power-down path's call of the HFXO release (0x0E06CC24, the one call at XOFF_SITE) goes to WXOF, which gives fll16m back first. plock keeps the commands.
HFXO_ON, HFXO_OFF, XON_SITE, XOFF_SITE = 0x0E06CBD8, 0x0E06CC24, 0x0E06CDFA, 0x0E06B8FC
P_XTL, CLI, XSPEC, XACC = 92, 112, 128, 30
KI_SHIFT, KP_SHIFT, F_MAX, TRIM_MARGIN = 3, 6, 16384, 160       # gains tuned in the closed loop (2026-11-05): 0..2 corrections/s at +-2100 ppm and 3..4 interrupts a slot, stable at 1..2 kHz and with few interrupts
REF_NONE = 0x1000                                               # r7 when the check has no entry capture
# 2026-11-05 (second run): entry and after both corrected ~400/s with the same ~-9 us gap between the learned offset and the checks, so the measurement point
# is not the cause. P_REF is now the lock's mode: 0 entry (the measurement is always the entry capture when there is one; the offset from the clear capture),
# 1 measure (check and log, never clear: is the grid steady?), 2 learn (the first check after a clear sets the expected error instead of the clear capture).
# The after-handler histogram, the handler time, the stale-event counter and (with the frequency lock) the post-clear histogram are gone: they answered
# their questions and their code is the room the trim needs. D_H1 and P_PC are unused.
OUTLIER, RECHECK, AGREE = 16, 8, 8                              # a deviation above this needs a second check (RECHECK interrupts later) to be acted on
# D_H1: 16 x u16 bins (8 us, -64..+63, clamped) of the error measured after the stock handler (what the lock acts on); D_H2: the same measured at
# interrupt entry (a capture triggered before the stock handler); D_DMIN / D_DMAX: the handler's running time, us (entry capture to after capture);
# D_STALE: full paths that found the slot-end event still set after the handler; D_NOE: accepted checks without an entry capture


def _hist(reg, base, tmp, lbl):
    """Count signed `reg` (-128..127) in a 16-bin, 8-us histogram at STATS + base (r4 = STATS). Uses tmp and r3."""
    return [f"adds {tmp}, {reg}, #{64 if lbl != 'broken' else 56}", f"asrs {tmp}, {tmp}, #3", f"cmp {tmp}, #0", f"bge {lbl}a", f"movs {tmp}, #0", f"{lbl}a:", f"cmp {tmp}, #15", f"ble {lbl}b",
            f"movs {tmp}, #15", f"{lbl}b:", f"lsls {tmp}, {tmp}, #1"] + ([f"adds {tmp}, #{base}"] if base else []) + [f"ldrh r3, [r4, {tmp}]", "adds r3, #1", f"strh r3, [r4, {tmp}]"]
PLOCK_N, PLOCK_DB, LEAD_DEFAULT = 64, 8, 80                       # deadband 8 (2026-11-05, crystal read clock: 2..3 us of entry jitter at 4 made ~40 clears/s)
LEAD_MARGIN = 8                                       # the lead must stay under R/2 - 8: within the deadband of a slot end, the read would land on either side of it
START_SITE, START_END = 0x0E06C180, 0x0E06C1AA       # BITMODE .. CC3 = 0 of the start function
SETPER, SETPER_SITE = 0x0E06C240, 0x0E06C242         # set-period(r0 = period us): `cbz r0` stays, the next 4 bytes jump to WPER
GET_SITE, REPLY_DONE, SQUAL_POST, SQUAL_BYTE = 0x0E06F66C, sp.REPLY_DONE, sp.SQUAL_POST, sp.SQUAL_BYTE
LAT_DEC_SITE, LAT_DEC_OLD = sp.LAT_DEC_SITE, sp.LAT_DEC_OLD
UDIV_R2_R1_R0 = ".byte 0xb1, 0xfb, 0xf0, 0xf2"         # udiv r2, r1, r0 (Keystone's Thumb mode has no udiv); the checker disassembles it
BROKEN = ("nocnt", "parity", "nodb", "shorts", "lead0", "noguard", "cc1", "pre", "elog", "hist", "noexp", "noout", "ref", "nof", "notrim", "margin", "presc", "xacc")


def _addr(r, a):
    return [f"movw {r}, #{a & 0xFFFF:#x}", f"movt {r}, #{a >> 16:#x}"]


def _inc16(off):
    return [f"ldrh r0, [r4, #{off}]", "adds r0, #1", f"strh r0, [r4, #{off}]"]


def wrad(broken=None):
    """The radio timer interrupt, entered from the stock flash stub 0x0E072574 with r0 = 0 (its `movs r0, #0; blx r3`): the fast path tail-calls the stock RAM handler with r0 and lr untouched.
    Counts are 16 MHz ticks; the decision, the log and the histograms work in us (count >> 4)."""
    db = 0 if broken == "nodb" else PLOCK_DB
    pre = ["ldrb r1, [ip, #%d]" % P_CNT, "cbz r1, full", "subs r1, #1", "strb r1, [ip, #%d]" % P_CNT]
    if broken == "pre":                                   # a full path at every interrupt: the ledger gate must catch it
        pre = ["b full"]
    L = _addr("ip", STATS) + pre + _addr("r3", RADIO_ISR) + ["bx r3",
         "full:", "push {r3, r4, r5, r6, r7, lr}", "mov r4, ip"] + _addr("r1", CC6) + ["ldr r5, [r1]"]
    L += _addr("r1", RT) + ["mvn r0, #0", "str.w r0, [r1, #0x548]", "movs r0, #1", "str r0, [r1, #0x48]"]          # capture into CC2 at entry
    L += _addr("r3", RADIO_ISR) + ["movs r0, #0", "blx r3", "cmp r5, #0", "beq done"]                              # not a slot end: try at the next interrupt
    L += _addr("r1", RSTATE) + ["ldrb r0, [r1, #1]", "cmp r0, #0", "beq back", "ldrb r0, [r1, #2]", "cmp r0, #0", "beq back"] \
        + _addr("r1", AE8A_DIV) + ["ldrb r0, [r1]", "cmp r0, #1", "bne back", f"ldrh r2, [r4, #{P_PER}]", "cmp r2, #0", "beq back"] \
        + sp._capture("lc", "lfail") + ["ldr r2, [r1, #-8]"]                                     # r2 = R, the period now in CC1 (trimmed), ticks
    if broken != "noguard":
        L += ["cmp r0, r2", "bhs lfail"]                                                     # past the period: not our period (start without set-period)
    L += ["ldr r5, [r1, #-4]"]                                                               # r5 = the entry capture (CC2), or the sentinel
    # the trim (entry mode), at every full path whose count is TRIM_MARGIN or more from CC0 (either side: a CC0 moved across the count would skip or repeat a
    # read) and before CC1 (one moved below the count would stall the timer): CC1 = base + int(F + acc + (DV << KP)), CC0 = CC1 - lead. r2 keeps the old CC1.
    mg = 0 if broken == "margin" else TRIM_MARGIN
    if broken != "notrim":
        L += [f"ldrb r3, [r4, #{P_REF}]", "cbnz r3, lnt", "ldr r3, [r1, #-12]", "subs r6, r3, r0", f"cmp.w r6, #{mg}", "bge ltm", f"cmn.w r6, #{mg}", "bgt lnt",
              "ltm:", "subs r6, r2, r0", f"cmp.w r6, #{mg}", "blt lnt",
              "subs r6, r2, r3", f"ldrsh r3, [r4, #{P_F}]", f"ldrb r7, [r4, #{P_ACC}]", "add r3, r7"] \
            + ([f"ldrsb r7, [r4, #{P_DV}]", f"add.w r3, r3, r7, lsl #{KP_SHIFT}"] if KP_SHIFT is not None else []) \
            + [f"strb r3, [r4, #{P_ACC}]", "asrs r3, r3, #8", f"ldrh r7, [r4, #{P_PER}]", "add r3, r7", "str r3, [r1, #-8]", "subs r3, r3, r6", "str r3, [r1, #-12]", "lnt:"]
    L += ["lsrs r3, r2, #2", "cmp r0, r3", "bls lpos", "subs r6, r2, r0"]
    L += [] if broken == "parity" else ["cmp r6, r3", "bhi lpar"]
    L += ["mov r1, r6" if broken == "elog" else "rsbs r1, r6, #0", "b llog", "lpos:", "mov r1, r0",
          # (branches, not IT blocks: Unicorn loses the IT state across repeated runs and then skips the instruction after the block)
          # the entry error (r7, ticks, unclamped) and its histogram (us); no entry capture: r7 = REF_NONE
          "llog:", f"mov.w r7, #{REF_NONE:#x}", "cmp r5, r2", "bhs lnoe",
          "lsrs r0, r2, #1", "cmp r5, r0", "blo le1", "subs r5, r5, r2", "le1:", "mov r7, r5", "asrs r5, r5, #4", "ssat r5, #8, r5"] \
        + _hist("r5", D_H2, "r0", "broken" if broken == "hist" else "lh2") + ["b lhs",
          "lnoe:", f"ldrh r0, [r4, #{D_NOE}]", "adds r0, #1", f"strh r0, [r4, #{D_NOE}]",
          # the measurement (r1, ticks): the entry error, or the after-handler count without an entry capture
          "lhs:", f"cmp.w r7, #{REF_NONE:#x}", "beq lm1", "mov r1, r7", "lm1:",
          "asrs r5, r1, #4", "ssat r5, #8, r5", f"strb r5, [r4, #{P_ELAST}]", f"ldrsb r3, [r4, #{P_EMIN}]", "cmp r5, r3", "bge lmx", f"strb r5, [r4, #{P_EMIN}]",
          "lmx:", f"ldrsb r3, [r4, #{P_EMAX}]", "cmp r5, r3", "ble lchk", f"strb r5, [r4, #{P_EMAX}]",
          # the decision: the deviation (us) from the expected error
          "lchk:", f"ldrsb r3, [r4, #{P_EXP}]" if broken != "noexp" else "movs r3, #0", "asrs r0, r1, #4", "subs r0, r0, r3", "ssat r0, #8, r0",
          "movs r6, r0", "bpl lda", "rsbs r6, r6, #0", "lda:",                         # r0 = the signed deviation (s8), r6 = its size
          # the frequency integral (entry mode): every accepted check, its deviation clamped to -16..+15 us; the proportional term: non-outliers only
          f"ldrb r3, [r4, #{P_REF}]", "cbnz r3, lnf"] + ([] if broken == "nof" else [
          "ssat r5, #5, r0", f"ldrsh r3, [r4, #{P_F}]", f"add.w r3, r3, r5, lsl #{KI_SHIFT}", "ssat r3, #15, r3", f"strh r3, [r4, #{P_F}]"]) + [
          f"cmp r6, #{OUTLIER}", "bhi lnf", f"strb r0, [r4, #{P_DV}]",
          "lnf:", f"cmp r6, #{db}", "blo lin", f"cmp r6, #{OUTLIER}", "bls lact"]
    if broken != "noout":                                 # an outlier: act only on a second one that agrees with the pending one
        L += [f"ldrsb r3, [r4, #{P_OUTN}]", "cmp r3, #0", "beq lskp", "subs r3, r0, r3", "bpl lag", "rsbs r3, r3, #0", "lag:", f"cmp r3, #{AGREE}", "bls lact",
              "lskp:", f"strb r0, [r4, #{P_OUTN}]", f"ldrh r3, [r4, #{P_SKIP}]", "adds r3, #1", f"strh r3, [r4, #{P_SKIP}]",
              f"movs r0, #{RECHECK}", f"strb r0, [r4, #{P_CNT}]", "b done"]
    L += ["lin:", "movs r3, #0", f"strb r3, [r4, #{P_OUTN}]", "b back",
          # act: capture into CC2 and clear, back to back; expected error = -((c2 - measurement) mod R) us; measure mode never clears
          "lact:", "movs r3, #0", f"strb r3, [r4, #{P_OUTN}]"] + ([] if broken == "ref" else [f"ldrb r3, [r4, #{P_REF}]", f"cmp r3, #{REF_MEASURE}", "beq back"]) + _addr("r3", RT) + [
          "mvn r0, #0", "str.w r0, [r3, #0x548]", "movs r0, #1", "str r0, [r3, #0x48]",
          "str r0, [r3, #0xc]", "movs r6, #8", "lxw:", "ldr.w r0, [r3, #0x548]", "adds r0, #1", "bne lxg", "subs r6, #1", "bne lxw", "b lfail",
          "lxg:", "subs r0, #1", "subs r0, r0, r1", "bpl lk1", "add r0, r2", "b lk2", "lk1:", "cmp r0, r2", "blo lk2", "subs r0, r0, r2", "lk2:",
          "lsrs r0, r0, #4", "rsbs r0, r0, #0", "ssat r0, #8, r0", f"strb r0, [r4, #{P_EXP}]", "movs r0, #0", f"strb r0, [r4, #{P_DV}]"] + _inc16(P_ADJ) + [
          "back:", f"movs r0, #{0 if broken == 'nocnt' else PLOCK_N}", f"strb r0, [r4, #{P_CNT}]",
          "done:", "pop {r3, r4, r5, r6, r7, pc}",
          "lpar:"] + _inc16(P_PAR) + ["b done", "lfail:", f"ldrb r0, [r4, #{P_FAIL}]", "adds r0, #1", f"strb r0, [r4, #{P_FAIL}]", "b back"]
    return L


def wper(broken=None, wapl=None):
    """Set-period body (r0 = period us, not 0; r0-r3 and ip free, return with bx lr): clear, the ticks-per-ms byte as stock, P_PERUS, the trim reset.
    Then a tail call to WAPL: CC1, CC0 and the lock period from r0 = period us, r2 = reports per ms, r3 = RT."""
    L = _addr("r3", RT) + ["movs r2, #1", "str r2, [r3, #0xc]", "movw r1, #1000", "cmp r0, #0x7d", "bne.w lw1", "movs r2, #8", "movs r0, #0x73", "b.w lw2",
         "lw1:", UDIV_R2_R1_R0, "lw2:"]
    L += _addr("r1", AACB_TPMS) + ["strb r2, [r1]"] + _addr("ip", STATS) + [f"strh r0, [ip, #{P_PERUS}]", "movs r1, #0", f"strh r1, [ip, #{P_F}]"]
    return L + _addr("r1", (wapl or CAVE) | 1) + ["bx r1"]           # (not b.w: Keystone misplaces an absolute b.w after the .byte udiv)


def wapl_body(broken=None, lead=LEAD_DEFAULT):
    """r0 = period us, r2 = reports per ms, r3 = RT. CC1 = the period, CC0 = CC1 - lead (lock active) or CC1, in ticks; a clear (a CC1 below the count
    would stall the timer until its 32-bit wrap: the trim may have left CC1 above the new one)."""
    sh = 0 if broken == "presc" else 4
    L = _addr("ip", STATS) + _addr("r1", AE8A_DIV) + ["ldrb r1, [r1]", "cmp r1, #1", "bne l0", "cmp r2, #4", "bhi l0", "cmp r2, #0", "beq l0",
         f"ldrb r1, [ip, #{P_OFF}]", "cmp r1, #0", "bne l0", f"ldrh r1, [ip, #{P_LEAD}]", "cmp r1, #0", "it eq", f"moveq r1, #{lead}",
         "lsrs r2, r0, #1", f"subs r2, #{LEAD_MARGIN}", "cmp r1, r2", "bhi l0", f"lsls r2, r0, #{sh}", "b lset",
         "l0:", "movs r1, #0", "movs r2, #0",
         "lset:"]
    L += [] if broken == "cc1" else [f"lsls r0, r0, #{sh}", "str.w r0, [r3, #0x544]"]
    L += ["str.w r0, [r3, #0x540]"] if broken == "lead0" else [f"sub.w r1, r0, r1, lsl #{sh}", "str.w r1, [r3, #0x540]"]
    return L + ["movs r1, #1", "str r1, [r3, #0xc]", f"strh r2, [ip, #{P_PER}]", "movs r1, #0", f"strb r1, [ip, #{P_CNT}]", "bx lr"]


def wget(wapl, wxtl_at=None, lead=LEAD_DEFAULT, nxt=None):
    """GET 0x96 (r4 = the request / reply packet): length 2 = the lock commands, anything else the stock reply. Returns the reply length in r3.
    Every branch to a label is wide: Keystone can widen a narrow one late without re-resolving the absolute call targets behind it (stats_patch.assemble)."""
    import re
    return [re.sub(r"^(b(?:eq|ne|lo|hi|hs|ls|lt|gt|ge|le|mi|pl)?)\s+([a-z][a-z0-9]*)$", r"\1.w \2", x) for x in _wget_lines(wapl, wxtl_at or TAIL_DEFAULT, lead, nxt)]


TAIL_DEFAULT = sp.TAIL + 0x100                                   # (first placement pass: a placeholder for WXTL)


def _wget_lines(wapl, wxtl_at=TAIL_DEFAULT, lead=LEAD_DEFAULT, nxt=None):
    return (["push {r4, r5, r6, lr}", "ldrb r0, [r4, #3]", "cmp r0, #2", "bne stock", "ldrb r0, [r4, #7]"] + _addr("r1", STATS)
            + ["cmp r0, #0xfc", "beq lon", "cmp r0, #0xfb", "beq loff", "cmp r0, #0xfa", "beq lq3", "cmp r0, #0xf5", "beq lq5", "cmp r0, #0xf4", "beq lq4", "cmp r0, #0xf3", "beq lq6", "cmp r0, #0xf2", "beq lq2", "cmp r0, #0xe8", "beq lhr", "cmp r0, #0xf1", "beq lre", "cmp r0, #0xf0", "beq lra", "cmp r0, #0xed", "beq lrf", "cmp r0, #0xef", "beq lrq", "subs r3, r0, #0xe0", "cmp r3, #4", "bls lhp", "subs r3, r0, #0xea", "cmp r3, #2", "bls lxt",
               "cmp r0, #0x80", "blo stock", "cmp r0, #0xbf", "bhi stock",
               "subs r6, r0, #0x80", "lsls r0, r6, #2", f"strh r0, [r1, #{P_LEAD}]", "b lapl",
               "lon:", "movs r0, #0", f"strb r0, [r1, #{P_OFF}]", "movs r6, #1", "b lapl",
               "loff:", "movs r0, #1", f"strb r0, [r1, #{P_OFF}]", "movs r6, #0",
               "lapl:"] + _addr("r3", RT) + [f"ldrh r0, [r1, #{P_PERUS}]"] + _addr("r2", AACB_TPMS) + ["ldrb r2, [r2]", "cmp r0, #0", "beq lapd", f"bl #{wapl:#x}",
               "lapd:", "mov r0, r6", "b rep",
               "lq3:", f"ldrb r0, [r1, #{P_OFF}]", "eor r0, r0, #1", f"ldrh r2, [r1, #{P_LEAD}]", "cmp r2, #0", "it eq", f"moveq r2, #{lead}", "b rep3",
               "lq5:", f"ldrb r0, [r1, #{P_FAIL}]", f"ldrh r2, [r1, #{P_ADJ}]", "b rep3",
               "lq6:", f"ldrb r0, [r1, #{P_ELAST}]", f"ldrb r2, [r1, #{P_EMAX}]", "lsls r2, r2, #8", f"ldrb r3, [r1, #{P_EMIN}]", "orrs r2, r3",
               "movs r3, #0x7f", f"strb r3, [r1, #{P_EMIN}]", "movs r3, #0x80", f"strb r3, [r1, #{P_EMAX}]", "b rep3",     # (the extremes start again)
               "lhp:", "add.w r1, r1, r3, lsl #4", "adds r2, r4, #6", "movs r3, #16", "lhc:", "ldrb r0, [r1], #1", "strb r0, [r2], #1", "subs r3, #1", "bne lhc",
               "movs r3, #16", "pop {r4, r5, r6, pc}",
               "lhr:", "movs r0, #0", f"movs r3, #{D_LEN // 4}", "lhz:", "str r0, [r1], #4", "subs r3, #1", "bne lhz", "movs r0, #1", "b rep",
               "lxt:", "mov r0, r3", f"bl #{wxtl_at:#x}", "movs r3, #3", "pop {r4, r5, r6, pc}",
               "lre:", f"movs r0, #{REF_ENTRY}", "b lrs", "lra:", f"movs r0, #{REF_MEASURE}",
               "lrs:", f"strb r0, [r1, #{P_REF}]", "b rep",
               "lrf:", f"ldrb r0, [r1, #{P_ACC}]", f"ldrh r2, [r1, #{P_F}]", "b rep3",           # [6] = the accumulator, [7..8] = the trim (s16, 1/256 tick per period)
               "lrq:", f"ldrb r0, [r1, #{P_REF}]", "movs r2, #0x54", "b rep3",                 # 3 bytes, [7] = 'T' (frequency lock, modes entry/measure; 'S', 'R' earlier builds)
               "lq2:", f"ldrb r0, [r1, #{P_OUTN}]", f"ldrh r2, [r1, #{P_SKIP}]", "b rep3",
               "lq4:", f"ldrb r0, [r1, #{P_EXP}]", f"ldrh r2, [r1, #{P_PAR}]",
               "rep3:", "strb r0, [r4, #6]", "strb r2, [r4, #7]", "lsrs r2, r2, #8", "strb r2, [r4, #8]", "movs r3, #3", "pop {r4, r5, r6, pc}",
               "rep:", "strb r0, [r4, #6]", "movs r3, #1", "pop {r4, r5, r6, pc}",
               "stock:"] + (["pop {r4, r5, r6, lr}", f"b.w #{nxt:#x}"] if nxt else      # (S-CMD: not ours -> the dispatcher's NOTMINE)
                            [f"bl #{SQUAL_POST:#x}"] + _addr("r3", SQUAL_BYTE) + ["ldrb r3, [r3]", "strb r3, [r4, #6]", "movs r3, #1", "pop {r4, r5, r6, pc}"]))


def wxco(broken=None):
    """r0 = 0 give the clock back, 1 request 30 ppm, else nothing. Keeps r4-r7. P_XTL: 1 held, 0 not, negative = the request's error."""
    acc = 0 if broken == "xacc" else XACC
    return (["push {r4, r5, r6, lr}"] + _addr("r5", STATS) + _addr("r4", FLL_DEV) + [f"add.w r2, r5, #{CLI}", f"add.w r1, r5, #{XSPEC}",
            "cmp r0, #1", "beq lxr", "bhi lxq",
            # give back: only a held request; cancel_or_release covers one still pending
            f"ldrb r3, [r5, #{P_XTL}]", "cmp r3, #1", "bne lxq", "ldr r3, [r4, #8]", f"ldr r3, [r3, #{API_CANCEL_OR_RELEASE}]", "mov r0, r4", "blx r3",
            "movs r3, #0", f"strb r3, [r5, #{P_XTL}]", "b lxq",
            # request: a fresh spin-wait client (flags = SYS_NOTIFY_METHOD_SPINWAIT) and the spec {frequency 0 = any, accuracy 30 ppm, precision 0}
            "lxr:", f"ldrb r3, [r5, #{P_XTL}]", "cmp r3, #1", "beq lxq", "movs r3, #0", "str r3, [r2]", "str r3, [r2, #4]", "str r3, [r2, #12]", "str r3, [r1]",
            "movs r3, #1", "str r3, [r2, #8]", f"movs r3, #{acc}", "str r3, [r1, #4]",
            "ldr r3, [r4, #8]", f"ldr r3, [r3, #{API_REQUEST}]", "mov r0, r4", "blx r3", "cmp r0, #0", "blt lxe", "movs r0, #1", "lxe:", f"strb r0, [r5, #{P_XTL}]",
            "lxq:", "pop {r4, r5, r6, pc}"])


def wxtl(wxco_at):
    """GET 0x96 0xEA..0xEC: r0 = 0 / 1 / 2, r1 = STATS, r4 = the packet (kept). Writes the 3 reply bytes at [r4 + 6]."""
    return (["push {r4, lr}", f"bl #{wxco_at:#x}"] + _addr("r1", STATS) + [f"ldrb r0, [r1, #{P_XTL}]", "strb r0, [r4, #6]", f"ldr r0, [r1, #{CLI + 8}]",
            "strb r0, [r4, #7]", f"ldr r0, [r1, #{CLI + 12}]", "strb r0, [r4, #8]", "pop {r4, pc}"])


def wxon(wxco_at, broken=None):
    """The start-up sequence's HFXO request, then fll16m at 30 ppm. Returns the HFXO request's value."""
    return ["push {r4, lr}", f"bl #{HFXO_ON:#x}", "mov r4, r0", f"movs r0, #{2 if broken == 'xauto' else 1}", f"bl #{wxco_at:#x}", "mov r0, r4", "pop {r4, pc}"]


def wxof(wxco_at):
    """The power-down path: fll16m back first, then the HFXO release (tail call: its return value is the caller's)."""
    return ["push {r4, lr}", "movs r0, #0", f"bl #{wxco_at:#x}", "pop {r4, lr}", f"b.w #{HFXO_OFF:#x}"]


def wpth():
    """Direct motion path, always on (wireless only): the click build's WPTH without its flag test."""
    return (_addr("r2", sp.LAT_CBPTR) + ["ldr r3, [r2]", "cmp r3, #0", "beq.w pgv", "push {r0, lr}", f"bl #{sp.LAT_TRANSPORT:#x}", "cmp r0, #1", "bne.w ppop"]
            + _addr("r2", sp.LAT_CBPTR) + ["ldr r3, [r2]"] + _addr("r0", sp.LAT_SAMPLE) + ["blx r3", "pop {r0, pc}", "ppop:", "pop {r0, lr}", "pgv:", f"b.w #{sp.LAT_SEM_GIVE:#x}"])


def start_bytes(broken=None):
    """Same 42 bytes as stock at START_SITE: BITMODE and INTENSET (COMPARE0) as stock; SHORTS = COMPARE1_CLEAR; PRESCALER 0 (16 MHz ticks; stock 4 = 1 MHz);
    CC0 = CC1 = 16000 (stock's 1000 us, no lead until set-period); CC2 = 0. The stock CC3 = 0 is left out: CC3 is the capture register, written with a
    sentinel before every capture."""
    shorts = 1 if broken == "shorts" else 2
    code = sp.assemble(["str.w r1, [r3, #0x508]", "mov.w r1, #0x10000", "str.w r1, [r3, #0x304]", f"movs r2, #{4 if broken == 'presc' else 0}", "str.w r2, [r3, #0x510]",
                        f"movs r2, #{shorts}", "str.w r2, [r3, #0x200]", f"mov.w r2, #{1000 * (1 if broken == 'presc' else TICK)}", "str.w r2, [r3, #0x540]", "str.w r2, [r3, #0x544]",
                        "movs r2, #0", "str.w r2, [r3, #0x548]"], START_SITE)
    assert len(code) == START_END - START_SITE, len(code)
    return code


CAVES = ((CAVE, CAVE_END), (sp.CAVE2, sp.CAVE2_END), (sp.TAIL, sp.TAIL_END), (sp.EXT, sp.EXT_END))   # the copy1 and copy3 bodies (both retired: modes 3 and 5 exit), the tail, the extension
# The extension (index 3) takes what does not fit the others: every function falls back to it last, so a selection is no longer limited by the 2.4 KiB of caves.
REGION = {"WGET": 1, "WPTH": 1, "WCKR": 1, "WCLK": 1, "WEDG": 2, "WDSP": 2, "WLND": 2, "WLFT": 2, "WXTL": 2, "WXCO": 2, "WXON": 2, "WXOF": 2, "WEWV": 2, "WEWA": 2, "WEWI": 2, "WERT": 3, "WPRB": 2, "WPIQ": 2, "WMEV": 3, "WEBY": 2, "WEBI": 2, "WCIQ": 3, "WCIA": 3, "WCTQ": 3, "WRSY": 3, "WRSC": 3, "WCLG": 3, "WCLR": 3, "WFLT": 3, "WCRR": 3, "WHRT": 3, "WHNG": 3, "WTSK": 3, "WPIN": 3}
# copy3 for the GET handler, the path and the click core; the TAIL (behind the stock image, proven executable by the click build) only for code whose
# first run is a click (the edge hook and the report filter, as in the click build); everything else in copy1. Start-up code never falls back to the tail.
# Placed there on purpose although they can run at start-up: xtal (WXTL/WXCO/WXON/WXOF, the start-up HFXO request) and eager-wake (WEWV, every GPIOTE
# interrupt; WEWA): the irq-level stub and xtal already run tail code at start-up on the user's mouse, and the stock caves are full with plock + click-core.


def place_functions(funcs, spill=False):
    """funcs(addrs) -> [(name, asm lines)]. Passes until no address moves (at least two: calls between functions). -> ({cave start: code}, {name: address}).
    Each function goes to its preferred region, else the other script body, else the extension (sp.EXT). spill is kept for the callers' signature:
    since the extension exists, mutation builds (larger than the code they break) need nothing extra."""
    caves = CAVES
    addrs = {}
    for it in range(6):                                    # until no address moves (calls between functions; C sections linked against the others)
        before = dict(addrs)
        cur, blobs = {lo: lo for lo, _ in caves}, {lo: b"" for lo, _ in caves}
        for name, lines in funcs(addrs):
            pref = REGION.get(name, 0)
            order = (caves[pref], caves[1 - pref], caves[3]) if pref < 2 else (caves[pref], caves[3]) if pref == 2 else (caves[3],)   # preferred, the other body, the extension
            for lo, hi in order:
                a = (cur[lo] + 3) & ~3
                code = lines(a) if callable(lines) else sp.assemble(lines, a)     # (a callable: C code linked at a, out/cbuild.py)
                if a + len(code) <= hi:
                    break
            blobs[lo] = blobs[lo].ljust(a - lo, b"\x00")
            addrs[name] = a
            blobs[lo] += code
            cur[lo] = a + len(code)
        if it >= 1 and addrs == before:
            break
    else:
        raise ValueError("place_functions: the addresses do not settle")
    for lo, hi in caves:
        if lo + len(blobs[lo]) > hi:
            raise ValueError(f"cave overflow at {lo:#x}: {len(blobs[lo])} bytes, room {hi - lo}")
    return {lo: b for lo, b in blobs.items() if b}, addrs


def in_used_cave(a, blobs):
    """True for an address inside a cave region that holds code (the sensor-script edits there are dropped: the script is retired)."""
    return any(lo <= a < hi for lo, hi in CAVES[:2] if lo in blobs)


def place(path=False, broken=None):
    """-> ({cave start: code}, {name: address})."""
    return place_functions(lambda addrs: [("WRAD", wrad(broken)), ("WPER", wper(broken, addrs.get("WAPL"))), ("WAPL", wapl_body(broken)), ("WGET", wget(addrs.get("WAPL", CAVE), addrs.get("WXTL"))), ("WXCO", wxco(broken)),
                                           ("WXTL", wxtl(addrs.get("WXCO", TAIL_DEFAULT)))]
                           + ([("WPTH", wpth())] if path else []))


def retire_edits():
    s = json.load(open(os.path.join(HERE, "patch_spec_ABLODLOCK.json")))
    return [e for e in s["edits"] if e.get("fn", "").split(":")[-1] in ("retire_modes", "retire_calls")]


def edit_list(stock, path=False, broken=None):
    """[(address, old bytes, new bytes, fn, reason)] on top of the ABLODSDS base."""
    blobs, addrs = place(path, broken)
    o = lambda a, n: bytes(stock[a - IMAGE_BASE:a - IMAGE_BASE + n])
    E = [(lo, o(lo, len(b)), b, "PLOCK:cave", "lock code (retired script body)") for lo, b in blobs.items() if lo < sp.STOCK_END]   # (the tail: appended())
    E += [(RADIO_LIT, o(RADIO_LIT, 4), struct.pack("<I", addrs["WRAD"] | 1), "PLOCK:radio_isr_lit", "radio timer interrupt -> WRAD"),
         (START_SITE, o(START_SITE, START_END - START_SITE), start_bytes(broken), "PLOCK:timer_start", "read timer: period on CC1 (SHORTS = COMPARE1_CLEAR), CC0 = CC1 = 1000"),
         (SETPER_SITE, o(SETPER_SITE, 4), sp.assemble([f"b.w #{addrs['WPER']:#x}"], SETPER_SITE), "PLOCK:set_period", "set-period body -> WPER"),
         (GET_SITE, o(GET_SITE, 6), sp.assemble([f"bl #{addrs['WGET']:#x}", f"b #{REPLY_DONE:#x}"], GET_SITE), "PLOCK:get96", "GET 0x96 -> WGET (lock commands)")]
    if path:
        if o(LAT_DEC_SITE, 4) != LAT_DEC_OLD:
            sys.exit("decode op site is not stock")
        E.append((LAT_DEC_SITE, LAT_DEC_OLD, sp.assemble([f"b.w #{addrs['WPTH']:#x}"], LAT_DEC_SITE), "PLOCK:path", "decode op: direct motion path (wireless)"))
    for e in retire_edits():
        a = int(e["address"], 16)
        E.append((a, bytes.fromhex(e["expected_old_bytes"]), bytes.fromhex(e["new_bytes"]), "PLOCK:" + e["fn"].split(":")[-1], e["reason"]))
    for a, old, new, fn, _ in E:
        if o(a, len(old)) != old:
            sys.exit(f"{fn} at {a:#x}: stock holds {o(a, len(old)).hex()}, expected {old.hex()}")
    return E, addrs


def appended(path=False, broken=None):
    """Code behind the stock image end (the tail): [(address, bytes)], as the click build's spec carries it."""
    return [(lo, b) for lo, b in place(path, broken)[0].items() if lo >= sp.STOCK_END]


def spec(stock, path=False):
    import verify_patch as vp
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
    cs = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
    prof = PROFILE_PATH if path else PROFILE
    base = json.load(open(os.path.join(HERE, "patch_spec_ABLODSDS.json")))
    blobs = place(path)[0]
    edits = [dict(e, profile=prof) for e in base["edits"] if not in_used_cave(int(e["address"], 16), blobs)]
    E, addrs = edit_list(stock, path)
    for a, old, new, fn, why in E:
        data = fn == "PLOCK:radio_isr_lit" or "retire_modes" in fn
        edits += split_edit(cs, prof, fn, why, a, old, new, data)
    edits.sort(key=lambda e: int(e["address"], 16))
    app = appended(path)
    img = apply(stock, edits + [{"address": f"0x{a:08X}", "new_bytes": b.hex()} for a, b in app])
    retired = ("copy1", "copy3")                       # modes 3 and 5 exit (retire_modes): their scripts never run
    ls, lp = vp.emu_logs(IMAGE_BASE, stock, retired), vp.emu_logs(IMAGE_BASE, img, retired)
    s = {k: v for k, v in base.items() if k != "edits"}
    s.update({"profile": prof, "edits": edits, "edit_count": len(edits), "byte_count": sum(len(e["new_bytes"]) // 2 for e in edits),
              "expected_write_log_differences": sum(x != y for k in ls for x, y in zip(ls[k], lp[k])), "retired_scripts": ["copy1", "copy3"],
              "plock": {"n": PLOCK_N, "deadband_us": PLOCK_DB, "lead_default_us": LEAD_DEFAULT, "path": path, "addrs": {k: f"0x{v:08X}" for k, v in addrs.items()},
                        "commands": "GET group 1 cmd 0x96 length 2: [7]=0xFC on, 0xFB off, 0xFA query ([6]=on [7..8]=lead), 0x80+lead/4 set lead, 0xF5 ([6]=faults [7..8]=corrections), 0xF4 ([7..8]=parity retries), 0xF3 ([6]=last signed error, [7]=min, [8]=max since the last 0xF3, us; resets min/max); live, not saved"},
              "image_sha256": hashlib.sha256(img).hexdigest()})
    s["appended"] = [{"address": f"0x{a:08X}", "bytes": b.hex(), "length": len(b)} for a, b in app]
    return s


def split_edit(cs, prof, fn, why, a, old, new, data):
    """One spec edit per changed run, the way verify_patch reads them: only bytes that differ; a run that starts an instruction is INSN (decoded at its address), any other run PAD;
    data (and bytes capstone cannot decode) are DATA."""
    pieces = []                                       # (start offset, length, is the start of an instruction)
    if data:
        pieces = [(0, len(new), False)]
    else:
        o = 0
        while o < len(new):
            ins = next(iter(cs.disasm(new[o:o + 4], a + o, count=1)), None)
            n = ins.size if ins else 2
            pieces.append((o, n, ins is not None))
            o += n
    out = []
    for o, n, insn in pieces:
        k = o
        while k < o + n:
            if old[k] == new[k]:
                k += 1
                continue
            j = k
            while j < o + n and old[j] != new[j]:
                j += 1
            at = a + k
            enc = "DATA" if data or not insn and k == o else ("INSN" if k == o else "PAD")
            dec = lambda b_, x: next((f"{i.mnemonic} {i.op_str}".strip() for i in cs.disasm(b_, x, count=1)), "(data)")
            out.append({"profile": prof, "fn": fn, "address": f"0x{at:08X}", "offset": at - IMAGE_BASE, "expected_old_bytes": old[k:j].hex(), "new_bytes": new[k:j].hex(), "encoding": enc,
                        "instruction_before": dec(old[o:o + n], a + o) if enc == "INSN" else "(data)", "instruction_after": dec(new[o:o + n], a + o) if enc == "INSN" else "(data)",
                        "sensor_effect": "none (read timing)", "reason": why})
            k = j
    return out


def apply(stock, edits):
    img = bytearray(stock)
    for e in edits:
        a, nb = int(e["address"], 16) - IMAGE_BASE, bytes.fromhex(e["new_bytes"])
        if a + len(nb) > len(img):
            img += b"\xff" * (a + len(nb) - len(img))
        img[a:a + len(nb)] = nb
    return bytes(img)


def build(stock, path=False, broken=None):
    """The image: ABLODSDS edits outside the cave, then this patch's edits (the same as spec(), without the write-log count)."""
    base = json.load(open(os.path.join(HERE, "patch_spec_ABLODSDS.json")))
    edits = [e for e in base["edits"] if not in_used_cave(int(e["address"], 16), place(path, broken)[0])]
    E, addrs = edit_list(stock, path, broken)
    edits += [{"address": f"0x{a:08X}", "new_bytes": new.hex()} for a, _, new, _, _ in E]
    edits += [{"address": f"0x{a:08X}", "new_bytes": b.hex()} for a, b in appended(path, broken)]
    return apply(stock, edits), addrs


# ------------------------------------------------------------------------------------------------ check: emulation of the real code
_N_EMU = 0


class Emu:
    """The patched image in Unicorn with the RAM block at its run address. The stock radio handler is replaced by `bx lr` (the wrapper is what is checked; the ledger runs the real one).
    The read timer is a model: count(now), TASKS_CLEAR, captures that land after `lag` reads; every write outside the allowed RAM is recorded."""

    def __init__(self, img):
        global _N_EMU
        _N_EMU += 1
        if _N_EMU % 25 == 0:                           # (emulators sit in reference cycles; Python cannot see their native memory)
            import gc
            gc.collect()
        from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_MEM_WRITE, UC_HOOK_MEM_READ, UC_HOOK_CODE
        self.uc = uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        uc.mem_map(IMAGE_BASE, (len(img) + 0x2FFF) & ~0xFFF)
        uc.mem_write(IMAGE_BASE, img)
        uc.mem_map(0x23000000, 0x40000)
        uc.mem_map(0x50000000, 0x10000000)
        uc.mem_map(0xE0000000, 0x100000)                   # NVIC (the start function enables its interrupt)
        uc.mem_write(0x23000C58, img[0x0E086AB4 - IMAGE_BASE:0x0E086AB4 - IMAGE_BASE + 0x2BCC])
        uc.mem_write(RADIO_ISR & ~1, b"\x70\x47")
        uc.mem_write(0x2303F000, b"\x00\xbf\x00\xbf")
        self.count, self.lag, self.pending, self.clears, self.stray, self.periph = (lambda: 0), 0, {}, [], [], []
        self.allowed = [(STATS + P_OFF, STATS + P_END), (STATS, STATS + D_LEN), (STATS + P_EXP, STATS + P_XTL + 1), (STATS + CLI, STATS + XSPEC + 8), (AACB_TPMS, AACB_TPMS + 1), (0x2302E000, 0x23030000), (0x23020000, 0x23020040)]
        self.faults = []
        self.count_entry = None
        self.cc2 = []
        uc.hook_add(UC_HOOK_MEM_WRITE, self._w)
        uc.hook_add(UC_HOOK_MEM_READ, self._r, begin=RT + 0x540, end=RT + 0x557)

    def _w(self, uc, acc, a, size, v, _):
        if a >= 0x50000000:
            self.periph.append((a, v))
            if a == RT + 0x00C and v:
                self.clears.append(1)
            if RT + 0x40 <= a < RT + 0x58 and v:
                ch = (a - RT - 0x40) // 4
                if ch == 2 and (self.cc2 or self.count_entry is not None):   # CC2 captures land at once: the entry capture, then the one just before a clear
                    v = self.cc2.pop(0) if self.cc2 else self.count_entry()
                    self.uc.mem_write(RT + 0x548, struct.pack("<I", v & 0xFFFFFFFF))
                else:
                    self.pending[ch] = self.lag
        elif not any(lo <= a < hi for lo, hi in self.allowed):
            self.stray.append((a, size, v))

    def _r(self, uc, acc, a, size, v, _):
        ch = (a - RT - 0x540) // 4
        if ch in self.pending:
            if self.pending[ch] == 0:
                del self.pending[ch]
                uc.mem_write(a, struct.pack("<I", self.count() & 0xFFFFFFFF))
            else:
                self.pending[ch] -= 1

    def b(self, a, v=None, n=1):
        if v is None:
            return int.from_bytes(self.uc.mem_read(a, n), "little")
        self.uc.mem_write(a, int(v).to_bytes(n, "little"))

    def run(self, fn, regs=None, limit=4000, trace=False):
        import unicorn.arm_const as C
        from unicorn import UC_HOOK_CODE
        for r, v in (regs or {}).items():
            self.uc.reg_write(getattr(C, "UC_ARM_REG_" + r.upper()), v)
        self.uc.reg_write(C.UC_ARM_REG_SP, 0x23030000)
        self.uc.reg_write(C.UC_ARM_REG_LR, 0x2303F001)
        from unicorn import UcError
        n = [0]
        h = self.uc.hook_add(UC_HOOK_CODE, lambda uc, a, s, _: n.__setitem__(0, n[0] + 1))
        try:
            self.uc.emu_start(fn | 1, 0x2303F000, count=limit)
        except UcError as x:
            self.faults.append(f"{x} at {self.uc.reg_read(C.UC_ARM_REG_PC):#x} (from {fn:#x})")
        finally:
            self.uc.hook_del(h)
        return n[0]


def _bin(v):
    return max(0, min(15, (max(-128, min(127, v)) + 64) >> 3))


def _bin2(v):
    return max(0, min(15, (v + 16) >> 1))


def model_wrad(cnt, cc6, conn, active, div, per, R, cc0, c, ok, log=(0, 0, 0), diag=None, ce=None, cal=(0, 0, 0, 0, 0, 0, 0), c2=0, ref=0):
    """Reference for one radio timer interrupt: (clear, cnt after, d_adj, d_par, d_fail, (last, min, max) error log, diag, cal, (CC0, CC1)).
    per = P_PER (base period, ticks; 0 = inactive), R = CC1 and cc0 = CC0 before it, c = the after-handler count (ticks); ok = the capture landed;
    log = the signed error log before it (us); diag = {h1 (post-clear deviation, 2 us bins), h2 (entry error, 8 us bins), dmin, dmax, stale, noe} before it
    (updated copy returned; dmin / dmax / stale are not written); ce = the entry capture (ticks), None = the sentinel; cal = (expected error, outlier
    pending, outliers skipped, post-clear flag, trim P_F, accumulator P_ACC) before it, returned; c2 = the capture taken just before a clear; ref = P_REF."""
    d = {k: (list(v) if isinstance(v, list) else v) for k, v in (diag or {"h1": [0] * 16, "h2": [0] * 16, "dmin": 0xFFFF, "dmax": 0, "stale": 0, "noe": 0}).items()}
    exp, outn, skip, pc, f, acc, pdv = cal
    regs = (cc0, R)
    s8 = lambda v: max(-128, min(127, v))
    if cnt:
        return False, cnt - 1, 0, 0, 0, log, d, cal, regs
    if not cc6:
        return False, 0, 0, 0, 0, log, d, cal, regs
    if not (conn and active and div == 1 and per):
        return False, PLOCK_N, 0, 0, 0, log, d, cal, regs
    if not ok or c >= R:
        return False, PLOCK_N, 0, 0, 1, log, d, cal, regs
    if ref == REF_ENTRY and abs(cc0 - c) >= TRIM_MARGIN and R - c >= TRIM_MARGIN:           # the trim
        t = f + acc + (pdv << KP_SHIFT if KP_SHIFT is not None else 0)
        acc, n1 = t & 0xFF, (per + (t >> 8)) & 0xFFFFFFFF
        regs = ((n1 - (R - cc0)) & 0xFFFFFFFF, n1)
    q = R >> 2
    if c > q and R - c > q:                                    # the other slot end: a retry
        return False, 0, 0, 1, 0, log, d, (exp, outn, skip, pc, f, acc, pdv), regs
    sf = c if c <= q else c - R
    if ce is not None and ce < R:
        m = ce if ce < R // 2 else ce - R
        d["h2"][_bin(s8(m >> 4))] += 1
    else:
        m = sf
        d["noe"] += 1
    s_ = s8(m >> 4)
    log = (s_, min(log[1], s_), max(log[2], s_))
    dv = s8((m >> 4) - exp)
    dev = abs(dv)
    if ref == REF_ENTRY:
        f = max(-F_MAX, min(F_MAX - 1, f + (max(-16, min(15, dv)) << KI_SHIFT)))
        if dev <= OUTLIER:
            pdv = dv
    if dev < PLOCK_DB:
        return False, PLOCK_N, 0, 0, 0, log, d, (exp, 0, skip, pc, f, acc, pdv), regs
    if dev > OUTLIER and not (outn and abs(dv - outn) <= AGREE):
        return False, RECHECK, 0, 0, 0, log, d, (exp, dv, (skip + 1) & 0xFFFF, pc, f, acc, pdv), regs
    if ref == REF_MEASURE:
        return False, PLOCK_N, 0, 0, 0, log, d, (exp, 0, skip, pc, f, acc, pdv), regs
    k = (c2 - m) % R
    return True, PLOCK_N, 1, 0, 0, log, d, (s8(-(k >> 4)), 0, skip, pc, f, acc, 0), regs


def check_wrad(img, addrs, F, rng, cases=3000):
    e = Emu(img)
    s16 = lambda v: v - 65536 if v > 32767 else v
    for i in range(cases):
        pus = rng.choice((0, 250, 500, 1000, 250, 250))
        per = pus * TICK
        R = per + rng.choice((0, 0, rng.randrange(-64, 64))) if per else rng.choice((16000, 4000))
        lead = rng.choice((48, 80, 116)) * TICK
        cc0 = R - lead
        cnt = rng.choice((0, 0, 0, 1, 2, rng.randrange(256)))
        cc6, conn, active = rng.random() < 0.9, rng.random() < 0.9, rng.random() < 0.9
        div = rng.choice((1, 1, 1, 2))
        c = rng.choice((rng.randrange(R + 8 * TICK), rng.randrange(R // 4), R - 1 - rng.randrange(R // 4), cc0 - rng.randrange(0, 2 * TRIM_MARGIN)))
        lag = rng.choice((0, 0, 1, 3, 9))                # 9: never lands within the 8 polls
        e.lag, e.pending, e.clears = lag, {}, []
        e.count = lambda c=c: c
        ce = rng.choice((None, (c - rng.randrange(0, 40 * TICK)) % R, rng.randrange(R)))
        c2 = (c + rng.randrange(0, 30 * TICK)) % R
        e.count_entry, e.cc2 = None, [0xFFFFFFFF if ce is None else ce, c2]
        cal = (rng.choice((0, -10, -6, 5, rng.randrange(-60, 60))), rng.choice((0, 0, rng.randrange(-60, 60), 30, -40)), rng.randrange(50), rng.choice((0, 1)),
               rng.choice((0, -2176, 300, rng.randrange(-F_MAX, F_MAX), F_MAX - 3, -F_MAX + 2)), rng.randrange(256), rng.choice((0, 0, -5, 3, 16, -16)))
        e.b(STATS + P_EXP, cal[0] & 0xFF), e.b(STATS + P_OUTN, cal[1] & 0xFF), e.b(STATS + P_SKIP, cal[2], 2), e.b(STATS + P_PC, cal[3])
        e.b(STATS + P_F, cal[4] & 0xFFFF, 2), e.b(STATS + P_ACC, cal[5]), e.b(STATS + P_DV, cal[6] & 0xFF)
        ref = rng.choice((REF_ENTRY, REF_ENTRY, REF_MEASURE))
        e.b(STATS + P_REF, ref)
        e.b(RT + 0x540, cc0, 4), e.b(RT + 0x544, R, 4)
        diag = {"h1": [rng.randrange(5) for _ in range(16)], "h2": [rng.randrange(5) for _ in range(16)], "dmin": rng.choice((0xFFFF, 30, 3)),
                "dmax": rng.choice((0, 20, 90)), "stale": rng.randrange(9), "noe": rng.randrange(9)}
        e.uc.mem_write(STATS + D_H1, struct.pack("<16H", *diag["h1"]) + struct.pack("<16H", *diag["h2"])
                       + struct.pack("<4H", diag["dmin"], diag["dmax"], diag["stale"], diag["noe"]))
        e.b(STATS + P_CNT, cnt), e.b(STATS + P_PER, per, 2), e.b(STATS + P_ADJ, 0, 2), e.b(STATS + P_PAR, 0, 2), e.b(STATS + P_FAIL, 0)
        log = (rng.randrange(-128, 128), rng.randrange(-128, 128), rng.randrange(-128, 128))
        for off, v in zip((P_ELAST, P_EMIN, P_EMAX), log):
            e.b(STATS + off, v & 0xFF)
        e.b(CC6, int(cc6), 4), e.b(RSTATE + 1, int(conn)), e.b(RSTATE + 2, int(active)), e.b(AE8A_DIV, div)
        e.run(addrs["WRAD"], {"r0": 0})
        s8 = lambda v: v - 256 if v > 127 else v
        raw = bytes(e.uc.mem_read(STATS + D_H1, 72))
        h = struct.unpack("<36H", raw)
        got = (bool(e.clears), e.b(STATS + P_CNT), e.b(STATS + P_ADJ, n=2), e.b(STATS + P_PAR, n=2), e.b(STATS + P_FAIL),
               tuple(s8(e.b(STATS + o)) for o in (P_ELAST, P_EMIN, P_EMAX)),
               {"h1": list(h[:16]), "h2": list(h[16:32]), "dmin": h[32], "dmax": h[33], "stale": h[34], "noe": h[35]},
               (s8(e.b(STATS + P_EXP)), s8(e.b(STATS + P_OUTN)), e.b(STATS + P_SKIP, n=2), e.b(STATS + P_PC), s16(e.b(STATS + P_F, n=2)), e.b(STATS + P_ACC), s8(e.b(STATS + P_DV))),
               (e.b(RT + 0x540, n=4), e.b(RT + 0x544, n=4)))
        want = model_wrad(cnt, cc6, conn, active, div, per, R, cc0, c, lag < 8, log, diag, ce, cal, c2, ref)
        if got != want:
            F(f"WRAD case {i}: cnt {cnt} cc6 {cc6} link {conn}/{active} div {div} per {per} R {R} c {c} lag {lag} ref {ref}: got {got}, model {want}")
            if len(e.stray) > 1000:
                break
    if e.stray:
        F(f"WRAD wrote outside its RAM: {[(hex(a), n) for a, n, _ in e.stray[:5]]}")
    if e.faults:
        F(f"WRAD faulted: {e.faults[0]}")
    return cases


def check_period(img, addrs, F, stock, lead_default=LEAD_DEFAULT):
    """The real set-period function (entry 0x0E06C240) and the start function's register writes, against stock and a model."""
    n = 0
    for per in (1000, 500, 250, 125, 2000):
        for div in (1, 2):
            for off in (0, 1):
                for lead in (0, 4, 48, 80, 124, 125, 200, 252, 600):
                    e = Emu(img)
                    e.b(AE8A_DIV, div), e.b(STATS + P_OFF, off), e.b(STATS + P_LEAD, lead, 2), e.b(STATS + P_CNT, 7), e.b(STATS + P_F, 0x1234, 2)
                    e.run(SETPER, {"r0": per})
                    s = Emu(stock)
                    s.b(AE8A_DIV, div)
                    s.run(SETPER, {"r0": per})
                    P = 115 if per == 125 else per
                    L = lead or lead_default
                    active = div == 1 and (1000 // per if per != 125 else 8) in (1, 2, 4) and not off and L <= P // 2 - LEAD_MARGIN
                    want = {"cc1": P * TICK, "cc0": (P - (L if active else 0)) * TICK, "per": P * TICK if active else 0, "tpms": s.b(AACB_TPMS), "cnt": 0, "perus": P, "f": 0}
                    got = {"cc1": e.b(RT + 0x544, n=4), "cc0": e.b(RT + 0x540, n=4), "per": e.b(STATS + P_PER, n=2), "tpms": e.b(AACB_TPMS), "cnt": e.b(STATS + P_CNT),
                           "perus": e.b(STATS + P_PERUS, n=2), "f": e.b(STATS + P_F, n=2)}
                    if got != want:
                        F(f"set-period {per} div {div} off {off} lead {lead}: got {got}, want {want}")
                    if s.b(RT + 0x540, n=4) != P or not e.clears:
                        F(f"set-period {per}: stock CC0 {s.b(RT + 0x540, n=4)} / clears {len(e.clears)}")
                    if e.stray or e.faults:
                        F(f"set-period wrote outside its RAM / faulted: {e.stray[:3]} {e.faults[:1]}")
                    n += 1
    # the start function: the same peripheral writes as stock, except SHORTS (1 -> 2), PRESCALER (4 -> 0), CC0 (1000 -> 16000), CC1 (0 -> 16000) and no CC3 write
    logs = []
    for im in (stock, img):
        e = Emu(im)
        for k in (0x0E0737EC, 0x0E073814, 0x0E0737D0, 0x0E07C580):
            e.uc.mem_write(k, b"\x70\x47")
        e.run(0x0E06C138, limit=400)
        logs.append([(a - RT, v) for a, v in e.periph if RT <= a < RT + 0x1000])
    want = [(a, {0x200: 2, 0x510: 0, 0x540: 1000 * TICK, 0x544: 1000 * TICK}.get(a, v)) for a, v in logs[0] if a != 0x54C]
    if sorted(logs[1]) != sorted(want) or logs[1][-3:] != logs[0][-3:]:
        F(f"start function writes {logs[1]}, want {want}")
    return n


class Timeline:
    """Closed loop: the read timer (mouse clock, 16 MHz ticks, its period and read point taken from CC1 / CC0 at every wrap, so the trim acts) against the
    radio slot ends (`ppm` off the read clock), the real WRAD at every radio timer interrupt (plus stray interrupts that are not slot ends), the real
    set-period at the start. Times in us of the read clock."""

    def __init__(self, img, addrs, per, lead, ppm, lag, rng, stray=0.1, delay=0.5, pjump=0.0, jump=40, hjit=(0.0, 0.0), ref=0, cgap=0.0, ips=0):
        """ips: non-slot-end radio timer interrupts per slot (hardware: 2..3, so 3..4 in all; 0 = `stray` alone); delay: the clear capture lands this long after the after-handler measurement; pjump: the share of slots whose measurement is off by +-jump us for
        that slot only, as an interrupt entered that much earlier or later (both captures and the clear move with it; hardware: about 5 % while moving); hjit: the stock handler's running time, uniform in this range per interrupt (hardware, 2026-11-05:
        4..15 us): the entry capture is taken before it, the after-handler count and the clear after it; ref: P_REF; cgap: the clear takes effect this long
        after the capture fired with it. ppm: the slot grid's offset from the read clock (hardware, 2026-11-05: the grid ~2100 ppm fast)."""
        self.e, self.addrs, self.rng = Emu(img), addrs, rng
        self.per, self.lead, self.ppm, self.stray, self.delay, self.pjump, self.jump, self.hjit, self.cgap, self.ips = per, lead, ppm, stray, delay, pjump, jump, hjit, cgap, ips
        self.clear_times = []
        e = self.e
        e.b(AE8A_DIV, 1), e.b(STATS + P_LEAD, lead, 2), e.b(STATS + P_REF, ref)
        e.run(SETPER, {"r0": per})
        self.R = e.b(RT + 0x544, n=4) / TICK                 # the nominal period, us
        if not self.R:
            raise ValueError("set-period left CC1 = 0")
        self.t0 = rng.uniform(0, self.R)              # the last wrap
        e.lag = lag
        e.b(RSTATE + 1, 1), e.b(RSTATE + 2, 1)
        self.shift, self.h, self.last_t, self.write_t, self.fired = 0.0, 0.0, 0.0, -1.0, None
        e.count = lambda: self.c(self.h)
        self.now = 0.0
        self.reads = []
        self.fulls = 0

    def regs(self):
        return self.e.b(RT + 0x540, n=4) / TICK, self.e.b(RT + 0x544, n=4) / TICK

    def advance(self, t):
        """Run the timer up to time t: wraps and reads. A read fires once a period, when the count reaches CC0 with CC0 in place (a CC0 written below the
        count after it went by does not fire; registers change only inside WRAD, at write_t)."""
        while True:
            cc0, cc1 = self.regs()
            rt = self.t0 + cc0
            if cc0 < cc1 and rt <= t and rt >= self.write_t and self.fired != self.t0:
                self.reads.append(rt)
                self.fired = self.t0
            if self.t0 + cc1 > t:
                return
            self.t0 += cc1

    def c(self, dt=0.0):
        t = self.now + self.shift + dt
        self.advance(t)
        x = t - self.t0
        if x < 0:                                            # (a measurement shifted before the last wrap)
            x += self.regs()[1]
        return int(x * TICK)

    def run(self, seconds):
        e = self.e
        S = self.R / 2 * (1 + self.ppm * 1e-6)
        k = 0
        phase = self.rng.uniform(0, S)
        while self.now < seconds * 1e6:
            self.now = phase + k * S
            self.shift = 0.0
            self.advance(self.now)
            stray = self.rng.random() < self.stray
            self.shift = self.rng.choice((-1, 1)) * self.rng.uniform(self.jump / 2, self.jump * 1.5) if self.rng.random() < self.pjump else 0.0
            self.shift = max(self.shift, self.last_t - self.now)          # (time does not run back past the last clear)
            extra = self.rng.choice((self.ips, self.ips + 1)) if self.ips else int(stray)
            for cc6 in (0,) * extra + (1,):
                e.clears = []
                e.b(CC6, cc6, 4)
                self.h = self.rng.uniform(*self.hjit)
                ce, c2 = self.c(), self.c(self.h + self.delay)
                e.count_entry, e.cc2 = None, [ce, c2]
                c0 = e.b(STATS + P_CNT)
                before = self.regs()
                e.run(self.addrs["WRAD"], {"r0": 0})
                if self.regs() != before:
                    self.write_t = self.now + self.shift + self.h          # (the trim is written right after the after-handler capture)
                self.fulls += c0 == 0
                if e.clears:
                    t = self.now + self.shift + self.h + self.delay + self.cgap        # the clear capture `delay` after the measurement, the clear cgap after it
                    self.advance(t)
                    self.t0 = self.last_t = t
                    self.clear_times.append(self.now)
            k += 1
        self.slots = k
        self.S, self.phase = S, phase
        return self

    def trim(self):
        v = self.e.b(STATS + P_F, n=2)
        return (v - 65536 if v > 32767 else v) / 256

    def leads(self, after):
        """For each read after `after` us: time to the next slot end."""
        out = []
        for t in self.reads:
            if t < after:
                continue
            j = int((t - self.phase) // self.S) + 1
            out.append(self.phase + j * self.S - t)
        return out


def check_loop(img, addrs, F, rng, quick=False):
    """The closed loop at 1/2/4 kHz, leads, clock offsets, capture lags, a clear that lands 0.5 or 10 us after the measurement, and 5 % one-slot jumps
    of +-40 us: after settling, the read must sit `lead - delay` before a slot end within the deadband, read gaps within R +- (deadband + 2), and the
    lock must correct about as often as the clock drift needs (not at every check, which is what the hardware showed before the calibration)."""
    n = 0
    rows = []
    for per in (250, 500, 1000):
        for lead in (48, 80, 117) if not quick else (80,):
            if lead > per // 2 - LEAD_MARGIN:
                continue
            for ppm in (-80, 0, 60):
                for lag, delay, pjump in ((0, 0.5, 0.0), (2, 0.5, 0.0), (0, 10.0, 0.05)):
                    secs = 0.6 if per == 250 else 0.9                   # (the frequency lock settles within ~0.3 s)
                    try:
                        tl = Timeline(img, addrs, per, lead, ppm, lag, rng, delay=delay, pjump=pjump).run(secs)
                    except ValueError as x:
                        F(f"loop {per}/{lead}: {x}")
                        return n, rows
                    tag = f"loop {per}/{lead}/{ppm:+d}/lag {lag}/delay {delay}/jumps {pjump}"
                    if tl.e.faults or tl.e.stray:
                        F(f"{tag}: {tl.e.faults[:1]} {tl.e.stray[:2]}")
                    R = tl.R
                    gaps = [b - a for a, b in zip(tl.reads, tl.reads[1:])]
                    if not gaps or max(gaps) > 2 * R + 1 or min(gaps) < R / 2:
                        F(f"{tag}: read gaps {min(gaps) if gaps else None}..{max(gaps) if gaps else None}, R {R}")
                    settle = 0.3e6
                    late = [g for a, g in zip(tl.reads[1:], gaps) if a > settle]
                    # (with jumps a jump is a late or early interrupt: two that agree pass the outlier rule and the clear lands with the jump, displacing
                    # the phase until the next checks put it back; the gates are then the jump size. Without jumps they stay at the deadband.)
                    tol = PLOCK_DB + 2 + (60 if pjump else 0)
                    if late and (max(late) > R + tol or min(late) < R - tol):
                        F(f"{tag}: steady read gaps {min(late):.1f}..{max(late):.1f}, R {R}")
                    ld = tl.leads(settle)
                    if not ld:
                        F(f"{tag}: no reads after settling")
                        continue
                    lo, hi = min(ld), max(ld)
                    want = (lead - delay, lead)                          # (until its first clear the lock has no offset learned and keeps a phase within the deadband)
                    if lo < want[0] - tol or hi > want[1] + tol:
                        F(f"{tag}: read-to-slot-end {lo:.1f}..{hi:.1f} us, want {want[0]:.1f}..{want[1]:.1f} +- {tol}")
                    rate = tl.fulls / tl.slots
                    if rate > 3.0 / PLOCK_N:
                        F(f"{tag}: full path on {rate:.3f} of the interrupts")
                    cps = sum(1 for t in tl.clear_times if t > settle) / (secs - settle / 1e6)
                    if cps > abs(ppm) / PLOCK_DB * 1.5 + 15:                   # (the check rate here is a sixth of the mouse's: 1 interrupt a slot, not 3..4)
                        F(f"{tag}: {cps:.0f} corrections a second, the drift needs about {abs(ppm) / PLOCK_DB:.0f}")
                    rows.append((per, lead, ppm, lag, lo, hi, rate))
                    n += 1
    return n, rows


def check_modes(img, addrs, F, rng, quick=False):
    """The hardware of 2026-11-05 in the closed loop: handler 4..15 us, the clear capture 6 us after the measurement, the clear 2 us after that capture, and
    the slot grid 2100 ppm off the read clock (both signs; with and without 5 % one-slot jumps). entry (the frequency lock) must learn the trim (about
    ppm x period, within 2 ticks) and then correct at most a few times a second; measure must never clear or trim."""
    res = {}
    cases = ((2100, 0.0),) if quick else ((2100, 0.0), (-2100, 0.0), (2100, 0.05), (300, 0.05))
    for ref, name in ((REF_ENTRY, "entry"), (REF_MEASURE, "measure")):
        for ppm, pjump in cases:
            secs, settle = 0.8, 0.4e6
            try:
                tl = Timeline(img, addrs, 250, 80, ppm, 0, rng, delay=6.0, hjit=(4.0, 15.0), ref=ref, cgap=2.0, pjump=pjump, ips=2).run(secs)
            except ValueError as x:
                F(f"modes {name}: {x}")
                return res
            if tl.e.faults or tl.e.stray:
                F(f"modes {name}: {tl.e.faults[:1]} {tl.e.stray[:2]}")
            cps = sum(1 for t in tl.clear_times if t > settle) / (secs - settle / 1e6)
            want = ppm * 1e-6 * 250 * TICK                           # (Timeline: ppm > 0 = slot ends further apart = a longer read period)
            ld = tl.leads(settle) or [float("nan")]
            if ld[0] != ld[0]:
                F(f"modes {name} {ppm:+d} ppm: no reads after settling")
            res[(name, ppm, pjump)] = (cps, tl.trim(), want, min(ld), max(ld))
            if ref == REF_ENTRY:
                if abs(tl.trim() - want) > 2:
                    F(f"modes entry {ppm:+d} ppm jumps {pjump}: trim {tl.trim():.2f} ticks, want {want:.2f} +- 2")
                if cps > (15 if pjump else 3):
                    F(f"modes entry {ppm:+d} ppm jumps {pjump}: {cps:.0f} corrections/s after settling (want <= {15 if pjump else 3})")
            elif tl.clear_times or tl.trim():
                F(f"modes measure {ppm:+d} ppm: {len(tl.clear_times)} clears, trim {tl.trim()}")
    return res


def check_get(img, addrs, F, lead_default=LEAD_DEFAULT):
    """GET 0x96: the lock commands change CC0 and the lock period live; the reply format is what ko1 cfg reads."""
    e = Emu(img)
    PKT = 0x23020000
    e.b(AE8A_DIV, 1)
    e.run(SETPER, {"r0": 250})

    def get(code):
        e.uc.mem_write(PKT, bytes([0, 0, 0, 2, 0, 0, 0, code, 0, 0]))
        e.uc.mem_write(SQUAL_POST, b"\x70\x47")
        e.run(addrs["WGET"], {"r4": PKT})
        import unicorn.arm_const as C
        return e.uc.reg_read(C.UC_ARM_REG_R3), bytes(e.uc.mem_read(PKT + 6, 3))
    want = [(0xFA, (3, bytes([1, 80, 0])), 170, 250), (0x80 + 12, (1, bytes([12])), 202, 250), (0xFA, (3, bytes([1, 48, 0])), 202, 250),
            (0xFB, (1, bytes([0])), 250, 0), (0xFA, (3, bytes([0, 48, 0])), 250, 0), (0xFC, (1, bytes([1])), 202, 250), (0x80 + 40, (1, bytes([40])), 250, 0),
            (0x80, (1, bytes([0])), 170, 250)]
    want = [(code, r, cc0 * TICK, per * TICK) for code, r, cc0, per in want]
    L = lead_default                                              # (a build with a chosen power-up lead: the default answers and applies it)
    want = [(c, (ln, bytes([rp[0], L, 0]) if c == 0xFA and rp[1] == 80 else rp), cc0 - (L - 80) * TICK if cc0 == 170 * TICK else cc0, per) for c, (ln, rp), cc0, per in want]
    for code, (ln, rep), cc0, per in want:
        e.b(RT + 0x544, 4000 - 9, 4)                              # a trimmed CC1: the commands that apply a setting put the base back
        r3, b = get(code)
        cc1 = 4000 - 9 if code == 0xFA else 4000
        got = (r3, b[:ln], e.b(RT + 0x540, n=4), e.b(STATS + P_PER, n=2), e.b(RT + 0x544, n=4))
        if got != (ln, rep, cc0, per, cc1):
            F(f"GET 0x96 [{code:#x}]: got {got}, want {(ln, rep, cc0, per, cc1)}")
    blk = bytes(range(1, D_LEN + 1))
    e.uc.mem_write(STATS, blk)
    for k in range(5):
        r3, _ = get(0xE0 + k)
        page = bytes(e.uc.mem_read(PKT + 6, 16))
        if r3 != 16 or page != blk[16 * k:16 * k + 16]:
            F(f"GET 0x96 [{0xE0 + k:#x}]: length {r3}, page {page.hex()}")
    r3, b = get(0xE8)
    after = bytes(e.uc.mem_read(STATS, D_LEN))
    if (r3, b[:1]) != (1, b"\x01") or after != bytes(D_LEN):
        F(f"GET 0x96 [0xe8]: reply {r3} {b[:1].hex()}, block after {after.hex()}")
    for off, v in ((P_ELAST, 0xFB), (P_EMIN, 0xF0), (P_EMAX, 0x07)):          # last -5, min -16, max +7
        e.b(STATS + off, v)
    r3, b = get(0xF3)
    if (r3, b, e.b(STATS + P_EMIN), e.b(STATS + P_EMAX)) != (3, bytes([0xFB, 0xF0, 0x07]), 0x7F, 0x80):
        F(f"GET 0x96 [0xF3]: reply {r3} {b.hex()}, min/max after {e.b(STATS + P_EMIN):#x}/{e.b(STATS + P_EMAX):#x}")
    e.b(STATS + P_F, (-2176) & 0xFFFF, 2), e.b(STATS + P_ACC, 0x5A)
    r3, b = get(0xED)
    if (r3, b) != (3, bytes([0x5A]) + struct.pack("<h", -2176)):
        F(f"GET 0x96 [0xed]: reply {r3} {b.hex()}")
    for code, ln, rep_, ref in ((0xEF, 3, bytes([0, 0x54, 0]), 0), (0xF0, 1, b"\x01", 1), (0xEF, 3, bytes([1, 0x54, 0]), 1),
                                (0xF1, 1, b"\x00", 0), (0xEF, 3, bytes([0, 0x54, 0]), 0)):
        r3, b = get(code)
        if (r3, b[:ln], e.b(STATS + P_REF)) != (ln, rep_, ref):
            F(f"GET 0x96 [{code:#x}]: reply {r3} {b[:ln].hex()}, P_REF {e.b(STATS + P_REF)}; want {ln} {rep_.hex()}, {ref}")
    if e.stray or e.faults:
        F(f"GET wrote outside its RAM / faulted: {e.stray[:3]} {e.faults[:1]}")
    return len(want)


def check_xtal(img, addrs, F):
    """GET 0x96 0xEA..0xEC against stubbed driver entries: the fll16m device, a 30 ppm spec, a fresh spin-wait client, no second request while one is held,
    cancel_or_release with the same spec and client, the error path, and the reply bytes."""
    import unicorn.arm_const as C
    from unicorn import UC_HOOK_CODE
    e = Emu(img)
    PKT, STUB = 0x23020000, 0x2303F100
    api = struct.unpack_from("<I", img, FLL_DEV + 8 - IMAGE_BASE)[0]
    if struct.unpack_from("<I", img, FLL_DEV - IMAGE_BASE)[0] != IMAGE_BASE + img.index(b"fll16m\x00"):
        F("FLL_DEV is not the fll16m device structure")
    calls, ret = [], [0]
    e.uc.mem_write(STUB, b"\x70\x47\x00\xbf\x70\x47\x00\xbf")
    e.uc.mem_write(api + API_REQUEST, struct.pack("<I", STUB | 1)), e.uc.mem_write(api + API_CANCEL_OR_RELEASE, struct.pack("<I", (STUB + 4) | 1))

    def hook(uc, a, size, _):
        if a in (STUB, STUB + 4):
            r = [uc.reg_read(getattr(C, f"UC_ARM_REG_R{k}")) for k in range(3)]
            calls.append(("request" if a == STUB else "release", r[0], bytes(uc.mem_read(r[1], 8)), r[2], bytes(uc.mem_read(r[2], 16))))
            uc.reg_write(C.UC_ARM_REG_R0, ret[0] & 0xFFFFFFFF)
    e.uc.hook_add(UC_HOOK_CODE, hook, begin=STUB, end=STUB + 6)

    def get(code):
        e.uc.mem_write(PKT, bytes([0, 0, 0, 2, 0, 0, 0, code, 0, 0]))
        e.uc.mem_write(SQUAL_POST, b"\x70\x47")
        e.run(addrs["WGET"], {"r4": PKT})
        return e.uc.reg_read(C.UC_ARM_REG_R3), bytes(e.uc.mem_read(PKT + 6, 3))
    spec = struct.pack("<IHH", 0, XACC, 0)
    cli0 = struct.pack("<IIII", 0, 0, 1, 0)
    e.uc.mem_write(STATS + CLI, b"\xee" * 16)
    steps = [(0xEC, [], (3, bytes([0, 0xEE, 0xEE]))), (0xEA, [], (3, bytes([0, 0xEE, 0xEE]))),
             (0xEB, [("request", FLL_DEV, spec, STATS + CLI, cli0)], (3, bytes([1, 1, 0]))),
             (0xEB, [], (3, bytes([1, 1, 0]))),
             (0xEA, [("release", FLL_DEV, spec, STATS + CLI, cli0)], (3, bytes([0, 1, 0])))]
    for code, want_calls, want in steps:
        calls.clear()
        got = get(code)
        if got != want or calls != want_calls:
            F(f"GET 0x96 [{code:#x}]: reply {got}, calls {calls}; want {want}, {want_calls}")
    ret[0] = -22
    calls.clear()
    got = get(0xEB)
    if got != (3, bytes([0xEA, 1, 0])) or len(calls) != 1:
        F(f"GET 0x96 [0xeb] refused by the driver: reply {got}, calls {calls}")
    calls.clear()
    if get(0xEA) != (3, bytes([0xEA, 1, 0])) or calls:
        F("GET 0x96 [0xea] after a refused request must not call the driver")
    if e.stray or e.faults:
        F(f"WXTL wrote outside its RAM / faulted: {e.stray[:3]} {e.faults[:1]}")
    return len(steps) + 2


def check_xtal_hooks(img, addrs, F):
    """The xtal module: the start-up site calls WXON (the HFXO request, then fll16m at 30 ppm), the power-down site WXOF (fll16m back, then the HFXO release),
    against stubs: each HFXO call once, its return value kept, the driver request / release, P_XTL."""
    import unicorn.arm_const as C
    from unicorn import UC_HOOK_CODE
    e = Emu(img)
    STUB = 0x2303F100
    api = struct.unpack_from("<I", img, FLL_DEV + 8 - IMAGE_BASE)[0]
    calls, ret = [], [0]
    e.uc.mem_write(STUB, b"\x70\x47\x00\xbf\x70\x47\x00\xbf")
    e.uc.mem_write(api + API_REQUEST, struct.pack("<I", STUB | 1)), e.uc.mem_write(api + API_CANCEL_OR_RELEASE, struct.pack("<I", (STUB + 4) | 1))

    def hook(uc, a, size, _):
        r = [uc.reg_read(getattr(C, f"UC_ARM_REG_R{k}")) for k in range(3)]
        calls.append(("request" if a == STUB else "release", r[0], bytes(uc.mem_read(r[1], 8)), r[2], bytes(uc.mem_read(r[2], 16))))
        uc.reg_write(C.UC_ARM_REG_R0, ret[0] & 0xFFFFFFFF)
    e.uc.hook_add(UC_HOOK_CODE, hook, begin=STUB, end=STUB + 6)
    # the hooks: the start-up site calls WXON (the HFXO request, then fll16m), the power-down site WXOF (fll16m back, then the HFXO release)
    for site, fn, want in ((XON_SITE, "WXON", HFXO_ON), (XOFF_SITE, "WXOF", HFXO_OFF)):
        ins = next(iter(__import__("capstone").Cs(__import__("capstone").CS_ARCH_ARM, __import__("capstone").CS_MODE_THUMB).disasm(img[site - IMAGE_BASE:site - IMAGE_BASE + 4], site)), None)
        if ins is None or ins.mnemonic != "bl" or int(ins.op_str[1:], 16) != addrs[fn]:
            F(f"{fn}: the site {site:#x} does not call it ({ins and ins.op_str})")
    ret[0] = 0
    e.b(STATS + P_XTL, 0)
    seen = []
    e.uc.mem_write(HFXO_ON, b"\x07\x20\x70\x47"), e.uc.mem_write(HFXO_OFF, b"\x05\x20\x70\x47")          # stubs: movs r0, #7 / #5; bx lr
    e.uc.hook_add(UC_HOOK_CODE, lambda uc, a, size, _: seen.append(a), begin=HFXO_ON, end=HFXO_ON + 1)
    e.uc.hook_add(UC_HOOK_CODE, lambda uc, a, size, _: seen.append(a), begin=HFXO_OFF, end=HFXO_OFF + 1)
    calls.clear()
    e.run(addrs["WXON"])
    r0 = e.uc.reg_read(C.UC_ARM_REG_R0)
    want_req = ("request", FLL_DEV, struct.pack("<IHH", 0, XACC, 0), STATS + CLI, struct.pack("<IIII", 0, 0, 1, 0))
    if seen != [HFXO_ON] or calls != [want_req] or e.b(STATS + P_XTL) != 1 or r0 != 7:
        F(f"WXON: HFXO calls {[hex(a) for a in seen]}, driver calls {calls}, P_XTL {e.b(STATS + P_XTL)}, r0 {r0}")
    seen.clear(), calls.clear()
    e.run(addrs["WXOF"])
    r0 = e.uc.reg_read(C.UC_ARM_REG_R0)
    if seen != [HFXO_OFF] or [c[0] for c in calls] != ["release"] or e.b(STATS + P_XTL) != 0 or r0 != 5:
        F(f"WXOF: HFXO calls {[hex(a) for a in seen]}, driver calls {calls}, P_XTL {e.b(STATS + P_XTL)}, r0 {r0}")
    if e.stray or e.faults:
        F(f"xtal wrote outside its RAM / faulted: {e.stray[:3]} {e.faults[:1]}")
    return 2


def check_ledger(path_img, F, base_path=None, path=False):
    """work/hotpath_ledger.py against ABLODSDS: what each context costs. Gate: every interrupt that is not a full path costs at most 9 instructions before the stock handler and nothing after."""
    import hotpath_ledger as hl
    import tempfile
    import ko1_flash
    with tempfile.TemporaryDirectory() as t:
        p = os.path.join(t, "p.hex")
        ko1_flash.write_hex(p, IMAGE_BASE, path_img)
        a = hl.mouse_rows(p)
        b = hl.mouse_rows(base_path or os.path.join(ROOT, "patched_ABLODSDS.hex"))
    for k, c in a.items():
        if c.get("missing") or c.get("fault") or c.get("hit_limit"):
            F(f"ledger row {k!r}: {c.get('missing')} {c.get('fault')}")
    mean, worst = f"slot end: idle, mean of {hl.IDLE_SLOTS}", f"slot end: idle, worst of {hl.IDLE_SLOTS}"
    d = {k: a[k]["total"] - b[k]["total"] for k in a}
    if a[mean]["pre"] > 10 or d[mean] > 14:
        F(f"idle slot end: mean pre {a[mean]['pre']}, {d[mean]:+d} against ABLODSDS (gate: pre <= 10, +14)")
    if d[worst] > 200 or d[worst] < 30:                      # (the full path ~+60, the diagnostic ~+50, the self-calibration ~+35 when it clears, the trim ~+25)
        F(f"idle slot end: worst {d[worst]:+d} against ABLODSDS: the {hl.IDLE_SLOTS} slots must hold one full path (30..200)")
    for k in ("read timer interrupt", "button edge: left press", "SPI end interrupt" if not path else "read timer interrupt", "motion sample: sum and send", "idle sample"):
        if d[k] > 0:
            F(f"ledger {k!r}: {d[k]:+d} against ABLODSDS")
    for k in ("slot end: no ACK, resend", "slot end: build the frame"):         # one interrupt each: the fast path, or the full path when the counter ran out on it
        if d[k] > d[worst] + 8:                                  # (+ the clear and its counter)
            F(f"ledger {k!r}: {d[k]:+d} against ABLODSDS, more than the full path")
    if path and d["sample to queue (thread hop)"] > 16:
        F(f"direct path: sample to queue {d['sample to queue (thread hop)']:+d} against ABLODSDS (gate +16)")
    return a, b


def check(stock, img, F, quick=False, verbose=True, base_path=None, addrs=None):
    """addrs: the function addresses of `img` (a mutation passes its own); without it the image must be the generator's build of its profile."""
    rng = random.Random(1)
    path = bytes(img[LAT_DEC_SITE - IMAGE_BASE:LAT_DEC_SITE - IMAGE_BASE + 4]) != LAT_DEC_OLD
    if addrs is None:
        ref, addrs = build(stock, path)
        if bytes(img) != ref:
            F(f"image differs from the generator's build of {PROFILE_PATH if path else PROFILE}")
            return
    if struct.unpack_from("<I", img, RADIO_LIT - IMAGE_BASE)[0] != addrs["WRAD"] | 1:
        F("radio timer literal does not point at WRAD")
    n1 = check_wrad(img, addrs, F, rng, 800 if quick else 3000)
    n2 = check_period(img, addrs, F, stock)
    n3, rows = check_loop(img, addrs, F, rng, quick)
    n4 = check_get(img, addrs, F) + check_xtal(img, addrs, F)
    modes = check_modes(img, addrs, F, rng, quick)
    a, b = check_ledger(img, F, base_path, path)
    if verbose:
        print(f"WRAD against the model: {n1} cases; set-period / start: {n2} cases; closed loop: {n3} runs; GET 0x96: {n4} commands")
        for per, lead, ppm, lag, lo, hi, rate in rows:
            print(f"  loop {per:4d} us lead {lead:3d} ppm {ppm:+4d} lag {lag}: read -> slot end {lo:6.1f} .. {hi:6.1f} us, full path on {100 * rate:4.1f} % of interrupts")
        for (name, ppm, pj), (cps, trim, want, lo, hi) in modes.items():
            print(f"  handler 4..15 us, grid {ppm:+5d} ppm, jumps {pj}, mode {name:7s}: {cps:6.1f} corrections/s after settling, trim {trim:+6.2f} ticks "
                  f"(want {want:+6.2f}), read -> slot end {lo:5.1f} .. {hi:5.1f} us")
        print("ledger against ABLODSDS (4 kHz, link up):")
        for k in a:
            print(f"  {k:34s} {a[k]['total']:5d} ({a[k]['total'] - b[k]['total']:+d}), MRAM {a[k]['mram'] - b[k]['mram']:+d}, periph {a[k]['periph'] - b[k]['periph']:+d}, pre {a[k].get('pre', 0)}")


def main(argv=None):
    import ko1_flash
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("spec", "build", "check"))
    ap.add_argument("stock")
    ap.add_argument("patched", nargs="?")
    ap.add_argument("--path", action="store_true", help="build: the direct motion path too (ABLODSDSPLOCKPATH)")
    ap.add_argument("--mutations", action="store_true")
    ap.add_argument("--quick", action="store_true")
    a = ap.parse_args(argv)
    stock = sp.load_image(a.stock)
    if a.cmd == "spec":
        for path in (False, True):
            s = spec(stock, path)
            out = os.path.join(HERE, f"patch_spec_{s['profile']}.json")
            with open(out, "w") as f:
                json.dump(s, f, indent=1)
                f.write("\n")
            print("wrote", out, s["image_sha256"][:16])
        return 0
    if a.cmd == "build":                              # through apply_patch, so the hex keeps the stock record layout (verify_patch G3)
        import apply_patch
        import tempfile
        prof = PROFILE_PATH if a.path else PROFILE
        img, _ = build(stock, a.path)
        out = f"patched_{prof}.hex"
        with tempfile.TemporaryDirectory() as t:
            sj = os.path.join(t, "s.json")
            json.dump(spec(stock, a.path), open(sj, "w"))
            saved = sys.argv
            try:
                sys.argv = ["apply_patch", a.stock, sj, out]
                apply_patch.main()
            except SystemExit as x:
                if x.code:
                    return 1
            finally:
                sys.argv = saved
        if ko1_flash.load_hex(out)[1] != img:
            sys.exit("apply_patch result differs from the generator's image")
        print("wrote", out)
        return 0
    img = ko1_flash.load_hex(a.patched)[1]
    fails = []
    check(stock, bytes(img), fails.append, a.quick)
    for f in fails[:25]:
        print("FAIL:", f)
    print("RESULT:", "PASS" if not fails else f"FAIL ({len(fails)})")
    if a.mutations and not fails:
        bad = 0
        path = bytes(img[LAT_DEC_SITE - IMAGE_BASE:LAT_DEC_SITE - IMAGE_BASE + 4]) != LAT_DEC_OLD
        for mut in BROKEN:
            mi, ma = build(stock, path, mut)
            f, crash = [], None
            try:
                check(stock, mi, f.append, quick=True, verbose=False, addrs=ma)
            except Exception as x:  # noqa: BLE001  (a crash is not a detection)
                crash = repr(x)
            print(f"mutation {mut:8s}: {len(f):4d} failures" + (f"   <- CRASHED: {crash}" if crash else "" if f else "   <- NOT CAUGHT") + (f"  ({f[0][:90]})" if f else ""))
            bad += bool(crash) or not f
        return 1 if bad else 0
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
