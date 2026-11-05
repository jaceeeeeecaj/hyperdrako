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
P_REF = 84
REF_NONE = 0x1000                                               # r7 when the check has no entry capture
OUTLIER, RECHECK, AGREE = 16, 8, 8                              # a deviation above this needs a second check (RECHECK interrupts later) to be acted on
# D_H1: 16 x u16 bins (8 us, -64..+63, clamped) of the error measured after the stock handler (what the lock acts on); D_H2: the same measured at
# interrupt entry (a capture triggered before the stock handler); D_DMIN / D_DMAX: the handler's running time, us (entry capture to after capture);
# D_STALE: full paths that found the slot-end event still set after the handler; D_NOE: accepted checks without an entry capture


def _hist(reg, base, tmp, lbl):
    """Count signed `reg` (-128..127) in a 16-bin, 8-us histogram at STATS + base (r4 = STATS). Uses tmp and r3."""
    return [f"adds {tmp}, {reg}, #{64 if lbl != 'broken' else 56}", f"asrs {tmp}, {tmp}, #3", f"cmp {tmp}, #0", f"bge {lbl}a", f"movs {tmp}, #0", f"{lbl}a:", f"cmp {tmp}, #15", f"ble {lbl}b",
            f"movs {tmp}, #15", f"{lbl}b:", f"lsls {tmp}, {tmp}, #1"] + ([f"adds {tmp}, #{base}"] if base else []) + [f"ldrh r3, [r4, {tmp}]", "adds r3, #1", f"strh r3, [r4, {tmp}]"]
PLOCK_N, PLOCK_DB, LEAD_DEFAULT = 64, 4, 80
LEAD_MARGIN = 8                                       # the lead must stay under R/2 - 8: within the deadband of a slot end, the read would land on either side of it
START_SITE, START_END = 0x0E06C180, 0x0E06C1AA       # BITMODE .. CC3 = 0 of the start function
SETPER, SETPER_SITE = 0x0E06C240, 0x0E06C242         # set-period(r0 = period us): `cbz r0` stays, the next 4 bytes jump to WPER
GET_SITE, REPLY_DONE, SQUAL_POST, SQUAL_BYTE = 0x0E06F66C, sp.REPLY_DONE, sp.SQUAL_POST, sp.SQUAL_BYTE
LAT_DEC_SITE, LAT_DEC_OLD = sp.LAT_DEC_SITE, sp.LAT_DEC_OLD
UDIV_R2_R1_R0 = ".byte 0xb1, 0xfb, 0xf0, 0xf2"         # udiv r2, r1, r0 (Keystone's Thumb mode has no udiv); the checker disassembles it
BROKEN = ("nocnt", "parity", "nodb", "shorts", "lead0", "noguard", "cc1", "pre", "elog", "hist", "noexp", "noout", "ref")


def _addr(r, a):
    return [f"movw {r}, #{a & 0xFFFF:#x}", f"movt {r}, #{a >> 16:#x}"]


def _inc16(off):
    return [f"ldrh r0, [r4, #{off}]", "adds r0, #1", f"strh r0, [r4, #{off}]"]


def wrad(broken=None):
    """The radio timer interrupt, entered from the stock flash stub 0x0E072574 with r0 = 0 (its `movs r0, #0; blx r3`): the fast path tail-calls the stock RAM handler with r0 and lr untouched."""
    db = 0 if broken == "nodb" else PLOCK_DB
    pre = ["ldrb r1, [ip, #%d]" % P_CNT, "cbz r1, full", "subs r1, #1", "strb r1, [ip, #%d]" % P_CNT]
    if broken == "pre":                                   # a full path at every interrupt: the ledger gate must catch it
        pre = ["b full"]
    L = _addr("ip", STATS) + pre + _addr("r3", RADIO_ISR) + ["bx r3",
         "full:", "push {r3, r4, r5, r6, r7, lr}", "mov r4, ip"] + _addr("r1", CC6) + ["ldr r5, [r1]"]
    L += _addr("r1", RT) + ["mvn r0, #0", "str.w r0, [r1, #0x548]", "movs r0, #1", "str r0, [r1, #0x48]"]          # diagnostic: capture into CC2 at entry
    L += _addr("r3", RADIO_ISR) + ["movs r0, #0", "blx r3"] + _addr("r1", CC6) + ["ldr r0, [r1]", "cmp r0, #0", "beq lns"] + _inc16(D_STALE) + ["lns:",
         "cmp r5, #0", "beq done"]                                                           # not a slot end: try at the next interrupt
    L += _addr("r1", RSTATE) + ["ldrb r0, [r1, #1]", "cmp r0, #0", "beq back", "ldrb r0, [r1, #2]", "cmp r0, #0", "beq back"] \
        + _addr("r1", AE8A_DIV) + ["ldrb r0, [r1]", "cmp r0, #1", "bne back", f"ldrh r2, [r4, #{P_PER}]", "cmp r2, #0", "beq back"] \
        + sp._capture("lc", "lfail")
    if broken != "noguard":
        L += ["cmp r0, r2", "bhs lfail"]                                                     # past the period we set: not our period (start without set-period)
    L += ["ldr r5, [r1, #-4]"]                                                               # r5 = the entry capture (CC2), or the sentinel
    L += ["lsrs r3, r2, #2", "cmp r0, r3", "bls lpos", "subs r6, r2, r0"]
    L += [] if broken == "parity" else ["cmp r6, r3", "bhi lpar"]
    L += ["mov r1, r6" if broken == "elog" else "rsbs r1, r6, #0", "b llog", "lpos:", "mov r6, r0", "mov r1, r0",
          # the error log (status fields: a constant error is a bias between capture and clear, a scatter is a moving grid)
          # (branches, not IT blocks: Unicorn loses the IT state across repeated runs and then skips the instruction after the block)
          # diagnostic: the handler's running time and the error at entry, for the accepted checks
          "llog:", f"mov.w r7, #{REF_NONE:#x}", "cmp r5, r2", "bhs lnoe", "subs r3, r0, r5", "bpl ld1", "add r3, r2", "ld1:",
          f"ldrh r0, [r4, #{D_DMIN}]", "cmp r3, r0", "bhs ld2", f"strh r3, [r4, #{D_DMIN}]", "ld2:",
          f"ldrh r0, [r4, #{D_DMAX}]", "cmp r3, r0", "bls ld3", f"strh r3, [r4, #{D_DMAX}]", "ld3:",
          "lsrs r0, r2, #1", "cmp r5, r0", "blo le1", "subs r5, r5, r2", "le1:", "mov r7, r5", "ssat r5, #8, r5"] + _hist("r5", D_H2, "r0", "broken" if broken == "hist" else "lh2") + ["b lhs",
          "lnoe:", f"ldrh r0, [r4, #{D_NOE}]", "adds r0, #1", f"strh r0, [r4, #{D_NOE}]",
          # the error log, from r1 = the signed error (kept unclamped in r1 for what follows)
          "lhs:", "ssat r5, #8, r1", f"strb r5, [r4, #{P_ELAST}]", f"ldrsb r3, [r4, #{P_EMIN}]", "cmp r5, r3", "bge lmx", f"strb r5, [r4, #{P_EMIN}]",
          "lmx:", f"ldrsb r3, [r4, #{P_EMAX}]", "cmp r5, r3", "ble lh1", f"strb r5, [r4, #{P_EMAX}]", "lh1:"] + _hist("r5", D_H1, "r0", "lh1") + [
          # the decision: the deviation from the expected error, not from 0
          # the measurement (r1): the entry error unless P_REF = 1 or there is no entry capture; the clear's offset below is taken from the same one
          "lchk:"] + ([] if broken == "ref" else [f"ldrb r3, [r4, #{P_REF}]", "cmp r3, #0", "bne lm1", f"cmp.w r7, #{REF_NONE:#x}", "beq lm1", "mov r1, r7", "lm1:"]) + [
          f"ldrsb r3, [r4, #{P_EXP}]" if broken != "noexp" else "movs r3, #0", "subs r0, r1, r3", "ssat r0, #8, r0", "movs r6, r0", "bpl lda",
          "rsbs r6, r6, #0", "lda:",                                                  # r0 = the signed deviation (s8), r6 = its size
          f"cmp r6, #{db}", "blo lin", f"cmp r6, #{OUTLIER}", "bls lact"]
    if broken != "noout":                                 # an outlier: act only on a second one that agrees with the pending one
        L += [f"ldrsb r3, [r4, #{P_OUTN}]", "cmp r3, #0", "beq lskp", "subs r3, r0, r3", "bpl lag", "rsbs r3, r3, #0", "lag:", f"cmp r3, #{AGREE}", "bls lact",
              "lskp:", f"strb r0, [r4, #{P_OUTN}]", f"ldrh r3, [r4, #{P_SKIP}]", "adds r3, #1", f"strh r3, [r4, #{P_SKIP}]",
              f"movs r0, #{RECHECK}", f"strb r0, [r4, #{P_CNT}]", "b done"]
    L += ["lin:", "movs r3, #0", f"strb r3, [r4, #{P_OUTN}]", "b back",
          # act: capture into CC2 and clear, back to back; the capture tells where the clear landed: expected error = -(c2 - c) mod R
          "lact:", "movs r3, #0", f"strb r3, [r4, #{P_OUTN}]"] + _addr("r3", RT) + ["mvn r0, #0", "str.w r0, [r3, #0x548]", "movs r0, #1", "str r0, [r3, #0x48]",
          "str r0, [r3, #0xc]", "movs r6, #8", "lxw:", "ldr.w r0, [r3, #0x548]", "adds r0, #1", "bne lxg", "subs r6, #1", "bne lxw", "b lfail",
          "lxg:", "subs r0, #1", "subs r0, r0, r1", "bpl lk1", "add r0, r2", "b lk2", "lk1:", "cmp r0, r2", "blo lk2", "subs r0, r0, r2", "lk2:",
          "rsbs r0, r0, #0", "ssat r0, #8, r0", f"strb r0, [r4, #{P_EXP}]"] + _inc16(P_ADJ) + [
          "back:", f"movs r0, #{0 if broken == 'nocnt' else PLOCK_N}", f"strb r0, [r4, #{P_CNT}]",
          "done:", "pop {r3, r4, r5, r6, r7, pc}",
          "lpar:"] + _inc16(P_PAR) + ["b done", "lfail:", f"ldrb r0, [r4, #{P_FAIL}]", "adds r0, #1", f"strb r0, [r4, #{P_FAIL}]", "b back"]
    return L


def wper(broken=None):
    """Set-period body (r0 = period us, not 0; r0-r3 and ip free, return with bx lr). Then WAPL: CC0 and the lock period from r0 = period, r2 = ticks per ms, r3 = RT."""
    L = _addr("r3", RT) + ["movs r2, #1", "str r2, [r3, #0xc]", "movw r1, #1000", "cmp r0, #0x7d", "bne lp1", "movs r2, #8", "movs r0, #0x73", "b lp2",
         "lp1:", UDIV_R2_R1_R0, "lp2:"]
    L += ([] if broken == "cc1" else ["str.w r0, [r3, #0x544]"]) + _addr("r1", AACB_TPMS) + ["strb r2, [r1]"]
    return L + wapl_body(broken)


def wapl_body(broken=None):
    L = _addr("ip", STATS) + _addr("r1", AE8A_DIV) + ["ldrb r1, [r1]", "cmp r1, #1", "bne l0", "cmp r2, #4", "bhi l0", "cmp r2, #0", "beq l0",
         f"ldrb r1, [ip, #{P_OFF}]", "cmp r1, #0", "bne l0", f"ldrh r1, [ip, #{P_LEAD}]", "cmp r1, #0", "it eq", f"moveq r1, #{LEAD_DEFAULT}",
         "lsrs r2, r0, #1", f"subs r2, #{LEAD_MARGIN}", "cmp r1, r2", "bhi l0", "mov r2, r0", "b lset",
         "l0:", "movs r1, #0", "movs r2, #0",
         "lset:"]
    L += ["str.w r0, [r3, #0x540]"] if broken == "lead0" else ["subs r1, r0, r1", "str.w r1, [r3, #0x540]"]
    return L + [f"strh r2, [ip, #{P_PER}]", "movs r1, #0", f"strb r1, [ip, #{P_CNT}]", "bx lr"]


def wget(wapl):
    """GET 0x96 (r4 = the request / reply packet): length 2 = the lock commands, anything else the stock reply. Returns the reply length in r3.
    Every branch to a label is wide: Keystone can widen a narrow one late without re-resolving the absolute call targets behind it (stats_patch.assemble)."""
    import re
    return [re.sub(r"^(b(?:eq|ne|lo|hi|hs|ls|lt|gt|ge|le|mi|pl)?)\s+([a-z][a-z0-9]*)$", r"\1.w \2", x) for x in _wget_lines(wapl)]


def _wget_lines(wapl):
    return (["push {r4, r5, r6, lr}", "ldrb r0, [r4, #3]", "cmp r0, #2", "bne stock", "ldrb r0, [r4, #7]"] + _addr("r1", STATS)
            + ["cmp r0, #0xfc", "beq lon", "cmp r0, #0xfb", "beq loff", "cmp r0, #0xfa", "beq lq3", "cmp r0, #0xf5", "beq lq5", "cmp r0, #0xf4", "beq lq4", "cmp r0, #0xf3", "beq lq6", "cmp r0, #0xf2", "beq lq2", "cmp r0, #0xe8", "beq lhr", "cmp r0, #0xf1", "beq lre", "cmp r0, #0xf0", "beq lra", "cmp r0, #0xef", "beq lrq", "subs r3, r0, #0xe0", "cmp r3, #4", "bls lhp",
               "cmp r0, #0x80", "blo stock", "cmp r0, #0xbf", "bhi stock",
               "subs r6, r0, #0x80", "lsls r0, r6, #2", f"strh r0, [r1, #{P_LEAD}]", "b lapl",
               "lon:", "movs r0, #0", f"strb r0, [r1, #{P_OFF}]", "movs r6, #1", "b lapl",
               "loff:", "movs r0, #1", f"strb r0, [r1, #{P_OFF}]", "movs r6, #0",
               "lapl:"] + _addr("r3", RT) + ["ldr.w r0, [r3, #0x544]"] + _addr("r2", AACB_TPMS) + ["ldrb r2, [r2]", "cmp r0, #0", "beq lapd", f"bl #{wapl:#x}",
               "lapd:", "mov r0, r6", "b rep",
               "lq3:", f"ldrb r0, [r1, #{P_OFF}]", "eor r0, r0, #1", f"ldrh r2, [r1, #{P_LEAD}]", "cmp r2, #0", "it eq", f"moveq r2, #{LEAD_DEFAULT}", "b rep3",
               "lq5:", f"ldrb r0, [r1, #{P_FAIL}]", f"ldrh r2, [r1, #{P_ADJ}]", "b rep3",
               "lq6:", f"ldrb r0, [r1, #{P_ELAST}]", f"ldrb r2, [r1, #{P_EMAX}]", "lsls r2, r2, #8", f"ldrb r3, [r1, #{P_EMIN}]", "orrs r2, r3",
               "movs r3, #0x7f", f"strb r3, [r1, #{P_EMIN}]", "movs r3, #0x80", f"strb r3, [r1, #{P_EMAX}]", "b rep3",     # (the extremes start again)
               "lhp:", "add.w r1, r1, r3, lsl #4", "adds r2, r4, #6", "movs r3, #16", "lhc:", "ldrb r0, [r1], #1", "strb r0, [r2], #1", "subs r3, #1", "bne lhc",
               "movs r3, #16", "pop {r4, r5, r6, pc}",
               "lhr:", "movs r0, #0", f"movs r3, #{D_LEN // 4}", "lhz:", "str r0, [r1], #4", "subs r3, #1", "bne lhz", "movw r0, #0xffff",
               f"strh r0, [r1, #{D_DMIN - D_LEN}]", "movs r0, #1", "b rep",
               "lre:", "movs r0, #0", f"strb r0, [r1, #{P_REF}]", "b rep",
               "lra:", "movs r0, #1", f"strb r0, [r1, #{P_REF}]", "b rep",
               "lrq:", f"ldrb r0, [r1, #{P_REF}]", "movs r2, #0x52", "b rep3",                 # 3 bytes, [7] = 'R': a build without the switch answers 1 (the stock reply)
               "lq2:", f"ldrb r0, [r1, #{P_OUTN}]", f"ldrh r2, [r1, #{P_SKIP}]", "b rep3",
               "lq4:", f"ldrb r0, [r1, #{P_EXP}]", f"ldrh r2, [r1, #{P_PAR}]",
               "rep3:", "strb r0, [r4, #6]", "strb r2, [r4, #7]", "lsrs r2, r2, #8", "strb r2, [r4, #8]", "movs r3, #3", "pop {r4, r5, r6, pc}",
               "rep:", "strb r0, [r4, #6]", "movs r3, #1", "pop {r4, r5, r6, pc}",
               "stock:", f"bl #{SQUAL_POST:#x}"] + _addr("r3", SQUAL_BYTE) + ["ldrb r3, [r3]", "strb r3, [r4, #6]", "movs r3, #1", "pop {r4, r5, r6, pc}"])


def wpth():
    """Direct motion path, always on (wireless only): the click build's WPTH without its flag test."""
    return (_addr("r2", sp.LAT_CBPTR) + ["ldr r3, [r2]", "cmp r3, #0", "beq.w pgv", "push {r0, lr}", f"bl #{sp.LAT_TRANSPORT:#x}", "cmp r0, #1", "bne.w ppop"]
            + _addr("r2", sp.LAT_CBPTR) + ["ldr r3, [r2]"] + _addr("r0", sp.LAT_SAMPLE) + ["blx r3", "pop {r0, pc}", "ppop:", "pop {r0, lr}", "pgv:", f"b.w #{sp.LAT_SEM_GIVE:#x}"])


def start_bytes(broken=None):
    """Same 42 bytes as stock at START_SITE: BITMODE, INTENSET (COMPARE0), PRESCALER as stock; SHORTS = COMPARE1_CLEAR; CC0 = CC1 = 1000 (stock's period, no lead until set-period); CC2 = 0.
    The stock CC3 = 0 is left out: CC3 is the capture register, written with a sentinel before every capture."""
    shorts = 1 if broken == "shorts" else 2
    code = sp.assemble(["str.w r1, [r3, #0x508]", "mov.w r1, #0x10000", "str.w r1, [r3, #0x304]", "str.w r2, [r3, #0x510]", f"movs r2, #{shorts}", "str.w r2, [r3, #0x200]",
                        "mov.w r2, #0x3e8", "str.w r2, [r3, #0x540]", "str.w r2, [r3, #0x544]", "movs r2, #0", "str.w r2, [r3, #0x548]", "nop"], START_SITE)
    assert len(code) == START_END - START_SITE, len(code)
    return code


CAVES = ((CAVE, CAVE_END), (sp.CAVE2, sp.CAVE2_END), (sp.TAIL, sp.TAIL_END))   # the copy1 and copy3 bodies (both retired: modes 3 and 5 exit), the tail
REGION = {"WGET": 1, "WPTH": 1, "WCKR": 1, "WCLK": 1, "WEDG": 2, "WDSP": 2, "WLND": 2, "WLFT": 2}
# copy3 for the GET handler, the path and the click core; the TAIL (behind the stock image, proven executable by the click build) only for code whose
# first run is a click (the edge hook and the report filter, as in the click build); everything else in copy1. Start-up code never falls back to the tail.


def place_functions(funcs, spill=False):
    """funcs(addrs) -> [(name, asm lines)]. Two passes (calls between functions). -> ({cave start: code}, {name: address}).
    spill: copy1/copy3 code may also fall back to the tail (mutation builds only: they run in emulation and are never flashed, and a mutation can be larger
    than the code it breaks)."""
    addrs = {}
    for _ in range(2):
        cur, blobs = {lo: lo for lo, _ in CAVES}, {lo: b"" for lo, _ in CAVES}
        for name, lines in funcs(addrs):
            pref = REGION.get(name, 0)
            for lo, hi in ((CAVES[pref], CAVES[1 - pref]) + ((CAVES[2],) if spill else ()) if pref < 2 else (CAVES[2],)):   # the preferred body, else the other one when it is full
                a = (cur[lo] + 3) & ~3
                code = sp.assemble(lines, a)
                if a + len(code) <= hi:
                    break
            blobs[lo] = blobs[lo].ljust(a - lo, b"\x00")
            addrs[name] = a
            blobs[lo] += code
            cur[lo] = a + len(code)
    for lo, hi in CAVES:
        if lo + len(blobs[lo]) > hi:
            raise ValueError(f"cave overflow at {lo:#x}: {len(blobs[lo])} bytes, room {hi - lo}")
    return {lo: b for lo, b in blobs.items() if b}, addrs


def in_used_cave(a, blobs):
    """True for an address inside a cave region that holds code (the sensor-script edits there are dropped: the script is retired)."""
    return any(lo <= a < hi for lo, hi in CAVES[:2] if lo in blobs)


def place(path=False, broken=None):
    """-> ({cave start: code}, {name: address})."""
    return place_functions(lambda addrs: [("WRAD", wrad(broken)), ("WPER", wper(broken)), ("WAPL", wapl_body(broken)), ("WGET", wget(addrs.get("WAPL", CAVE)))]
                           + ([("WPTH", wpth())] if path else []))


def retire_edits():
    s = json.load(open(os.path.join(HERE, "patch_spec_ABLODLOCK.json")))
    return [e for e in s["edits"] if e.get("fn", "").split(":")[-1] in ("retire_modes", "retire_calls")]


def edit_list(stock, path=False, broken=None):
    """[(address, old bytes, new bytes, fn, reason)] on top of the ABLODSDS base."""
    blobs, addrs = place(path, broken)
    o = lambda a, n: bytes(stock[a - IMAGE_BASE:a - IMAGE_BASE + n])
    E = [(lo, o(lo, len(b)), b, "PLOCK:cave", "lock code (retired script body)") for lo, b in blobs.items()]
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
    img = apply(stock, edits)
    retired = ("copy1", "copy3")                       # modes 3 and 5 exit (retire_modes): their scripts never run
    ls, lp = vp.emu_logs(IMAGE_BASE, stock, retired), vp.emu_logs(IMAGE_BASE, img, retired)
    s = {k: v for k, v in base.items() if k != "edits"}
    s.update({"profile": prof, "edits": edits, "edit_count": len(edits), "byte_count": sum(len(e["new_bytes"]) // 2 for e in edits),
              "expected_write_log_differences": sum(x != y for k in ls for x, y in zip(ls[k], lp[k])), "retired_scripts": ["copy1", "copy3"],
              "plock": {"n": PLOCK_N, "deadband_us": PLOCK_DB, "lead_default_us": LEAD_DEFAULT, "path": path, "addrs": {k: f"0x{v:08X}" for k, v in addrs.items()},
                        "commands": "GET group 1 cmd 0x96 length 2: [7]=0xFC on, 0xFB off, 0xFA query ([6]=on [7..8]=lead), 0x80+lead/4 set lead, 0xF5 ([6]=faults [7..8]=corrections), 0xF4 ([7..8]=parity retries), 0xF3 ([6]=last signed error, [7]=min, [8]=max since the last 0xF3, us; resets min/max); live, not saved"},
              "image_sha256": hashlib.sha256(img).hexdigest()})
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
    return apply(stock, edits), addrs


# ------------------------------------------------------------------------------------------------ check: emulation of the real code
class Emu:
    """The patched image in Unicorn with the RAM block at its run address. The stock radio handler is replaced by `bx lr` (the wrapper is what is checked; the ledger runs the real one).
    The read timer is a model: count(now), TASKS_CLEAR, captures that land after `lag` reads; every write outside the allowed RAM is recorded."""

    def __init__(self, img):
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
        self.allowed = [(STATS + P_OFF, STATS + P_END), (STATS, STATS + D_LEN), (STATS + P_EXP, STATS + P_REF + 1), (AACB_TPMS, AACB_TPMS + 1), (0x2302E000, 0x23030000), (0x23020000, 0x23020040)]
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


def model_wrad(cnt, cc6, conn, active, div, per, c, ok, log=(0, 0, 0), diag=None, ce=None, cal=(0, 0, 0), c2=0, ref=0):
    """Reference: (clear, cnt after, d_adj, d_par, d_fail, (last, min, max) error log, diag) for one radio timer interrupt. ok = the capture landed;
    log = the signed error log before the interrupt; diag = {h1, h2 (16 bins), dmin, dmax, stale, noe} before it (updated copy returned);
    ce = the entry capture (CC2 after the handler), None = the sentinel; cal = (expected error, outlier pending, outliers skipped) before it, returned
    as the eighth item; c2 = the capture taken just before a clear; ref = P_REF (0: the decision and the learned offset use the entry capture when there is one)."""
    d = {k: (list(v) if isinstance(v, list) else v) for k, v in (diag or {"h1": [0] * 16, "h2": [0] * 16, "dmin": 0xFFFF, "dmax": 0, "stale": 0, "noe": 0}).items()}
    exp, outn, skip = cal
    if cnt:
        return False, cnt - 1, 0, 0, 0, log, d, cal
    if cc6:
        d["stale"] = (d["stale"] + 1) & 0xFFFF                 # (the emulated handler leaves the event set)
    if not cc6:
        return False, 0, 0, 0, 0, log, d, cal
    if not (conn and active and div == 1 and per):
        return False, PLOCK_N, 0, 0, 0, log, d, cal
    if not ok or c >= per:
        return False, PLOCK_N, 0, 0, 1, log, d, cal
    q = per >> 2
    e = c if c <= q else per - c
    if c > q and e > q:
        return False, 0, 0, 1, 0, log, d, cal
    if ce is not None and ce < per:
        dur = (c - ce) % per
        d["dmin"], d["dmax"] = min(d["dmin"], dur), max(d["dmax"], dur)
        d["h2"][_bin(ce if ce < per // 2 else ce - per)] += 1
    else:
        d["noe"] += 1
    sf = c if c <= q else c - per
    s_ = max(-128, min(127, sf))
    log = (s_, min(log[1], s_), max(log[2], s_))
    d["h1"][_bin(s_)] += 1
    m = sf if ref or ce is None or ce >= per else (ce if ce < per // 2 else ce - per)
    dv = max(-128, min(127, m - exp))
    dev = abs(dv)
    if dev < PLOCK_DB:
        return False, PLOCK_N, 0, 0, 0, log, d, (exp, 0, skip)
    if dev > OUTLIER and not (outn and abs(dv - outn) <= AGREE):
        return False, RECHECK, 0, 0, 0, log, d, (exp, dv, (skip + 1) & 0xFFFF)
    k = (c2 - m) % per
    return True, PLOCK_N, 1, 0, 0, log, d, (max(-128, min(127, -k)), 0, skip)


def check_wrad(img, addrs, F, rng, cases=3000):
    e = Emu(img)
    for i in range(cases):
        per = rng.choice((0, 250, 500, 1000, 250, 250))
        cnt = rng.choice((0, 0, 0, 1, 2, rng.randrange(256)))
        cc6, conn, active = rng.random() < 0.9, rng.random() < 0.9, rng.random() < 0.9
        div = rng.choice((1, 1, 1, 2))
        c = rng.randrange(per + 8) if per else rng.randrange(1000)
        lag = rng.choice((0, 0, 1, 3, 9))                # 9: never lands within the 8 polls
        e.lag, e.pending, e.clears = lag, {}, []
        e.count = lambda c=c: c
        ce = rng.choice((None, (c - rng.randrange(0, 40)) % per if per else 0, rng.randrange(per or 1)))
        c2 = (c + rng.randrange(0, 30)) % per if per else 0
        e.count_entry, e.cc2 = None, [0xFFFFFFFF if ce is None else ce, c2]
        cal = (rng.choice((0, -10, -6, 5, rng.randrange(-60, 60))), rng.choice((0, 0, rng.randrange(-60, 60), 30, -40)), rng.randrange(50))
        e.b(STATS + P_EXP, cal[0] & 0xFF), e.b(STATS + P_OUTN, cal[1] & 0xFF), e.b(STATS + P_SKIP, cal[2], 2)
        ref = rng.choice((0, 0, 1))
        e.b(STATS + P_REF, ref)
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
               (s8(e.b(STATS + P_EXP)), s8(e.b(STATS + P_OUTN)), e.b(STATS + P_SKIP, n=2)))
        want = model_wrad(cnt, cc6, conn, active, div, per, c, lag < 8, log, diag, ce, cal, c2, ref)
        if got != want:
            F(f"WRAD case {i}: cnt {cnt} cc6 {cc6} link {conn}/{active} div {div} per {per} c {c} lag {lag} ref {ref}: got {got}, model {want}")
            if sum(1 for _ in range(1)) and len(e.stray) > 1000:
                break
    if e.stray:
        F(f"WRAD wrote outside its RAM: {[(hex(a), n) for a, n, _ in e.stray[:5]]}")
    if e.faults:
        F(f"WRAD faulted: {e.faults[0]}")
    return cases


def check_period(img, addrs, F, stock):
    """The real set-period function (entry 0x0E06C240) and the start function's register writes, against stock and a model."""
    n = 0
    for per in (1000, 500, 250, 125, 2000):
        for div in (1, 2):
            for off in (0, 1):
                for lead in (0, 4, 48, 80, 124, 125, 200, 252, 600):
                    e = Emu(img)
                    e.b(AE8A_DIV, div), e.b(STATS + P_OFF, off), e.b(STATS + P_LEAD, lead, 2), e.b(STATS + P_CNT, 7)
                    e.run(SETPER, {"r0": per})
                    s = Emu(stock)
                    s.b(AE8A_DIV, div)
                    s.run(SETPER, {"r0": per})
                    P = 115 if per == 125 else per
                    L = lead or LEAD_DEFAULT
                    active = div == 1 and (1000 // per if per != 125 else 8) in (1, 2, 4) and not off and L <= P // 2 - LEAD_MARGIN
                    want = {"cc1": P, "cc0": P - (L if active else 0), "per": P if active else 0, "tpms": s.b(AACB_TPMS), "cnt": 0}
                    got = {"cc1": e.b(RT + 0x544, n=4), "cc0": e.b(RT + 0x540, n=4), "per": e.b(STATS + P_PER, n=2), "tpms": e.b(AACB_TPMS), "cnt": e.b(STATS + P_CNT)}
                    if got != want:
                        F(f"set-period {per} div {div} off {off} lead {lead}: got {got}, want {want}")
                    if s.b(RT + 0x540, n=4) != P or not e.clears:
                        F(f"set-period {per}: stock CC0 {s.b(RT + 0x540, n=4)} / clears {len(e.clears)}")
                    if e.stray or e.faults:
                        F(f"set-period wrote outside its RAM / faulted: {e.stray[:3]} {e.faults[:1]}")
                    n += 1
    # the start function: the same peripheral writes as stock, except SHORTS (1 -> 2), CC1 (0 -> 1000) and no CC3 write
    logs = []
    for im in (stock, img):
        e = Emu(im)
        for k in (0x0E0737EC, 0x0E073814, 0x0E0737D0, 0x0E07C580):
            e.uc.mem_write(k, b"\x70\x47")
        e.run(0x0E06C138, limit=400)
        logs.append([(a - RT, v) for a, v in e.periph if RT <= a < RT + 0x1000])
    want = [(a, {0x200: 2, 0x544: 1000}.get(a, v)) for a, v in logs[0] if a != 0x54C]
    if sorted(logs[1]) != sorted(want) or logs[1][-3:] != logs[0][-3:]:
        F(f"start function writes {logs[1]}, want {want}")
    return n


class Timeline:
    """Closed loop: the read timer (mouse clock) against the radio slot ends (the dongle's clock, `ppm` off), the real WRAD at every radio timer interrupt
    (plus stray interrupts that are not slot ends), the real set-period at the start. Times in us of the mouse clock."""

    def __init__(self, img, addrs, per, lead, ppm, lag, rng, stray=0.1, delay=0.5, pjump=0.0, jump=40, hjit=(0.0, 0.0), ref=0):
        """delay: the clear lands this long after the measurement (hardware, 2026-11-02: about 10 us); pjump: the share of slots whose measurement is off by
        +-jump us for that slot only (hardware: about 5 % while moving); hjit: the stock handler's running time, uniform in this range per interrupt (hardware,
        2026-11-05: 4..15 us): the entry capture is taken before it, the after-handler count and the clear after it; ref: P_REF."""
        self.e, self.addrs, self.rng = Emu(img), addrs, rng
        self.per, self.lead, self.ppm, self.stray, self.delay, self.pjump, self.jump, self.hjit = per, lead, ppm, stray, delay, pjump, jump, hjit
        self.clear_times = []
        e = self.e
        e.b(AE8A_DIV, 1), e.b(STATS + P_LEAD, lead, 2), e.b(STATS + P_REF, ref)
        e.run(SETPER, {"r0": per})
        self.R = e.b(RT + 0x544, n=4)
        if not self.R:
            raise ValueError("set-period left CC1 = 0")
        self.t0 = rng.uniform(0, self.R)              # epoch of the last wrap
        e.lag = lag
        e.b(RSTATE + 1, 1), e.b(RSTATE + 2, 1)
        self.shift, self.h = 0.0, 0.0
        e.count = lambda: int(self.c(self.shift + self.h))
        self.now = 0.0
        self.reads = []
        self.fulls = 0

    def c(self, dt=0.0):
        return (self.now + dt - self.t0) % self.R

    def run(self, seconds):
        e, R = self.e, self.R
        cc0 = e.b(RT + 0x540, n=4)
        S = R / 2 * (1 + self.ppm * 1e-6)
        k = 0
        phase = self.rng.uniform(0, S)
        while self.now < seconds * 1e6:
            t_slot = phase + k * S
            # reads between now and the slot end
            t = self.t0 + cc0
            while t < self.now:
                t += R
            while t <= t_slot:
                if not self.reads or t > self.reads[-1] + 1e-6:
                    self.reads.append(t)
                t += R
            self.now = t_slot
            stray = self.rng.random() < self.stray
            self.shift = self.rng.choice((-1, 1)) * self.rng.uniform(self.jump / 2, self.jump * 1.5) if self.rng.random() < self.pjump else 0.0
            for cc6 in ((0, 1) if stray else (1,)):
                e.clears = []
                e.b(CC6, cc6, 4)
                self.h = self.rng.uniform(*self.hjit)
                e.count_entry, e.cc2 = None, [int(self.c(self.shift)), int(self.c(self.shift + self.h + self.delay))]
                c0 = e.b(STATS + P_CNT)
                e.run(self.addrs["WRAD"], {"r0": 0})
                self.fulls += c0 == 0
                if e.clears:
                    self.t0 = self.now + self.h + self.delay   # the clear lands `delay` after the after-handler measurement
                    self.clear_times.append(self.now)
            k += 1
        self.slots = k
        self.S, self.phase = S, phase
        return self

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
        for lead in (48, 80, 116, 117) if not quick else (80,):
            if lead > per // 2 - LEAD_MARGIN:
                continue
            for ppm in (-80, 0, 60):
                for lag, delay, pjump in ((0, 0.5, 0.0), (2, 0.5, 0.0), (0, 10.0, 0.05)):
                    secs = 0.25 if per == 250 else 0.4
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
                    settle = 0.05e6
                    late = [g for a, g in zip(tl.reads[1:], gaps) if a > settle]
                    if late and (max(late) > R + PLOCK_DB + 2 or min(late) < R - PLOCK_DB - 2):
                        F(f"{tag}: steady read gaps {min(late):.1f}..{max(late):.1f}, R {R}")
                    ld = tl.leads(settle)
                    lo, hi = min(ld), max(ld)
                    want = (lead - delay, lead)                          # (until its first clear the lock has no offset learned and keeps a phase within the deadband)
                    if lo < want[0] - PLOCK_DB - 2 or hi > want[1] + PLOCK_DB + 2:
                        F(f"{tag}: read-to-slot-end {lo:.1f}..{hi:.1f} us, want {want[0]:.1f}..{want[1]:.1f} +- {PLOCK_DB + 2}")
                    rate = tl.fulls / tl.slots
                    if rate > 3.0 / PLOCK_N:
                        F(f"{tag}: full path on {rate:.3f} of the interrupts")
                    cps = sum(1 for t in tl.clear_times if t > settle) / (secs - settle / 1e6)
                    if cps > abs(ppm) / PLOCK_DB * 1.5 + 8:
                        F(f"{tag}: {cps:.0f} corrections a second, the drift needs about {abs(ppm) / PLOCK_DB:.0f}")
                    rows.append((per, lead, ppm, lag, lo, hi, rate))
                    n += 1
    return n, rows


def check_jitter(img, addrs, F, rng, quick=False):
    """The handler's running time varies (hardware, 2026-11-05: 4..15 us, ~373 corrections a second with the after-handler reference). Measured at entry
    (P_REF = 0) the lock must correct at the drift rate and hold the read where its clears put it; the after-handler reference is run for comparison only."""
    res = {}
    for ref in (0, 1):
        rows = []
        for ppm in ((60,) if quick else (-80, 60)):
            secs, settle = 0.4, 0.05e6
            try:
                tl = Timeline(img, addrs, 250, 80, ppm, 0, rng, delay=6.0, hjit=(4.0, 15.0), ref=ref).run(secs)
            except ValueError as x:
                F(f"jitter ref {ref}: {x}")
                return res
            if tl.e.faults or tl.e.stray:
                F(f"jitter ref {ref}: {tl.e.faults[:1]} {tl.e.stray[:2]}")
            cps = sum(1 for t in tl.clear_times if t > settle) / (secs - settle / 1e6)
            ld = tl.leads(settle)
            gaps = [b - a for a, b in zip(tl.reads, tl.reads[1:]) if a > settle]
            rows.append((ppm, cps, min(ld), max(ld), min(gaps), max(gaps)))
            if ref == 0:
                if cps > abs(ppm) / PLOCK_DB * 1.5 + 8:
                    F(f"jitter ref entry, {ppm:+d} ppm: {cps:.0f} corrections a second, the drift needs about {abs(ppm) / PLOCK_DB:.0f}")
                lo_w, hi_w = 80 - 6 - 15, 80 - 4                     # the read sits lead - (handler + delay) of the clear that placed it
                if min(ld) < lo_w - PLOCK_DB - 2 or max(ld) > hi_w + PLOCK_DB + 2:
                    F(f"jitter ref entry, {ppm:+d} ppm: read-to-slot-end {min(ld):.1f}..{max(ld):.1f} us, want {lo_w}..{hi_w} +- {PLOCK_DB + 2}")
        res[ref] = rows
    if len(res) == 2 and sum(r[1] for r in res[0]) >= sum(r[1] for r in res[1]):
        F(f"jitter: the entry reference corrects as often as the after-handler one ({res[0]} vs {res[1]}): the switch has no effect")
    return res


def check_get(img, addrs, F):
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
    for code, (ln, rep), cc0, per in want:
        r3, b = get(code)
        got = (r3, b[:ln], e.b(RT + 0x540, n=4), e.b(STATS + P_PER, n=2))
        if got != (ln, rep, cc0, per):
            F(f"GET 0x96 [{code:#x}]: got {got}, want {(ln, rep, cc0, per)}")
    blk = bytes(range(1, D_LEN + 1))
    e.uc.mem_write(STATS, blk)
    for k in range(5):
        r3, _ = get(0xE0 + k)
        page = bytes(e.uc.mem_read(PKT + 6, 16))
        if r3 != 16 or page != blk[16 * k:16 * k + 16]:
            F(f"GET 0x96 [{0xE0 + k:#x}]: length {r3}, page {page.hex()}")
    r3, b = get(0xE8)
    after = bytes(e.uc.mem_read(STATS, D_LEN))
    if (r3, b[:1]) != (1, b"\x01") or after != bytes(D_DMIN) + b"\xff\xff" + bytes(D_LEN - D_DMIN - 2):
        F(f"GET 0x96 [0xe8]: reply {r3} {b[:1].hex()}, block after {after.hex()}")
    for off, v in ((P_ELAST, 0xFB), (P_EMIN, 0xF0), (P_EMAX, 0x07)):          # last -5, min -16, max +7
        e.b(STATS + off, v)
    r3, b = get(0xF3)
    if (r3, b, e.b(STATS + P_EMIN), e.b(STATS + P_EMAX)) != (3, bytes([0xFB, 0xF0, 0x07]), 0x7F, 0x80):
        F(f"GET 0x96 [0xF3]: reply {r3} {b.hex()}, min/max after {e.b(STATS + P_EMIN):#x}/{e.b(STATS + P_EMAX):#x}")
    for code, ln, rep_, ref in ((0xEF, 3, bytes([0, 0x52, 0]), 0), (0xF0, 1, b"\x01", 1), (0xEF, 3, bytes([1, 0x52, 0]), 1), (0xF1, 1, b"\x00", 0), (0xEF, 3, bytes([0, 0x52, 0]), 0)):
        r3, b = get(code)
        if (r3, b[:ln], e.b(STATS + P_REF)) != (ln, rep_, ref):
            F(f"GET 0x96 [{code:#x}]: reply {r3} {b[:ln].hex()}, P_REF {e.b(STATS + P_REF)}; want {ln} {rep_.hex()}, {ref}")
    if e.stray or e.faults:
        F(f"GET wrote outside its RAM / faulted: {e.stray[:3]} {e.faults[:1]}")
    return len(want)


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
    if d[worst] > 170 or d[worst] < 30:                      # (the full path ~+60, the diagnostic ~+50, the self-calibration ~+35 when it clears)
        F(f"idle slot end: worst {d[worst]:+d} against ABLODSDS: the {hl.IDLE_SLOTS} slots must hold one full path (30..170)")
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
    n4 = check_get(img, addrs, F)
    jit = check_jitter(img, addrs, F, rng, quick)
    a, b = check_ledger(img, F, base_path, path)
    if verbose:
        print(f"WRAD against the model: {n1} cases; set-period / start: {n2} cases; closed loop: {n3} runs; GET 0x96: {n4} commands")
        for per, lead, ppm, lag, lo, hi, rate in rows:
            print(f"  loop {per:4d} us lead {lead:3d} ppm {ppm:+4d} lag {lag}: read -> slot end {lo:6.1f} .. {hi:6.1f} us, full path on {100 * rate:4.1f} % of interrupts")
        for ref, rows in jit.items():
            for ppm, cps, lo, hi, glo, ghi in rows:
                print(f"  handler 4..15 us, ref {'entry' if ref == 0 else 'after'}, 250 us lead 80 ppm {ppm:+4d}: {cps:6.1f} corrections/s, read -> slot end {lo:5.1f} .. {hi:5.1f} us, "
                      f"read gaps {glo:.1f} .. {ghi:.1f}")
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
