#!/usr/bin/env python3
"""stats_patch.py -- on-mouse telemetry counters for the KO-ONE firmware v01.09.02.05 (research build).

Adds 32-bit counters that the firmware increments at the points where the end-to-end analysis
(README_e2e_polling.md) suspects trouble, and a hidden read/reset command for ko1_cfg.

Space used
  * Code: the bodies of sensor scripts copy1 (0x0E084324..) and copy3 (0x0E084978..). They run only
    for perf modes 3 and 1, which no Hyper/CE/polling/action path requests. This patch also retires
    those two modes in the worker's dispatch table, so a stray mode-1/3 request does nothing instead
    of running the cave.
  * RAM: entries 8..23 of radio TX queue 2 (motion). That queue is created with capacity 8 and every
    access indexes it through head/tail < 8, so those 192 bytes are never touched. Counters live at
    0x2300B7A8 (128 bytes). They are in .bss, so they start at 0 after every power-up.

Hooks (each wrapper counts, then runs the original code unchanged)
  ops+0x40 (per report tick)   table word 0x0E086494 -> W40: tick, not-ready, health skip, health trip,
                               last bad status; then the original 0x0E07CC84
  burst start (0x0E07CCF2)     bl -> WRD: read started / start failed (result of 0x0E06BF3C)
  ops+0x44 (SPI done)          table word 0x0E086498 -> W44: transfer ok / bad; then 0x0E07CA04
  sensor_reinit (0x0E07D1FE)   bl -> WRI: re-init count; then 0x0E07CE1C
  motion callback              init literals 0x0E070934/0x0E070990 -> WMC: samples, samples with
                               motion; then 0x0E0705F8
  motion send (0x0E0706B6)     bl -> WTX: radio queue push ok / full (motion merged into next)
  scripts B/C/D/copy2          bl sites 0x0E07D01E/2C/32/60 -> count per script, then the script
  GET group 1 cmd 0x96         0x0E06F66C -> WGET: length 1 = stock SQUAL/peek reply;
                               length 2, [7]=page 0..7 -> 16 counter bytes; [7]=0xFF -> zero all

Usage
  stats_patch.py spec  [--base ABLOD|LOD|AB|none] [-o spec.json]
  stats_patch.py check <stock.hex> <patched.hex>
"""
import argparse, json, os, struct, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
SPEC_DIR = os.path.join(sys._MEIPASS, "out") if hasattr(sys, "_MEIPASS") else HERE

IMAGE_BASE = 0x0E067000
STOCK_SHA = "fd5bc42050cfc26d5e415fe208dd44560ed09ffe512a030f870a546459ae95d6"
STATS = 0x2300B7A8
STATS_LEN = 192                     # 32 counter words + 12 phase words + 4 lock words
PAGE = 16
PH = 128                            # phase block offset: count, sum, max, period, hist[8] (128 us bins)
REPORT_TIMER = 0x5F9A2000           # sensor-read timer (1 us ticks); CC[3] is unused by the firmware
LOCK, LEAD, LOCK_ADJ, LOCK_SKIP = 176, 178, 180, 184   # lock-OFF byte (0 = lock on, the power-up state),
                                                       # lead (us, halfword; 0 = default), adjust/skip counts
TRACKB, IDLE_ADJ = 177, 126          # track mode byte (byte 1 of the lock word, live only, 0 after power-up); idle retimes (byte)
GB, ALEAD = 125, 127                # dynamic-lead build (a DB build without telemetry: the counters region is unused): one-late-build
                                    # flag, current lead in us (0 = not started: taken from the saved lead at the first lookup). The
                                    # on/off switches of tracking and of the dynamic lead are bits 6 and 7 of the saved lead byte
                                    # (set = off, so a fresh image has both on). The radio wrapper reaches the RAM bytes through
                                    # r7 = STATS + RB, so every access is a short one.
F_TRACK_OFF, F_AUTO_OFF, LEAD_MASK = 0x40, 0x80, 0x3F
RB = 124
AUTO_STEP, AUTO_FLOOR, AUTO_PERIOD_BITS, AUTO_CEIL = 4, 32, 11, 116   # us per change; lowest lead; a trial decrease every 2^11 motion retimes; highest lead (below R/2 = 125 at 4 kHz)
LOCK_LAST, LOCK_RESCUE = 188, 190   # count at the last slot end (halfword); rescues (byte: read timer found past CC0)
STATS_END = 0x2300B867              # first byte of radio TX queue 3: the block may never write here or beyond
USABLE = STATS_END - STATS          # 191 bytes
assert LOCK_RESCUE + 1 <= USABLE and LOCK_LAST + 2 <= LOCK_RESCUE
LEAD_DEFAULT = 80                    # measured on the mouse: 64 missed ~19 % of frames at 2 kHz, 80 < 1 %
Q2 = 0x2300B73D                     # radio TX queue 2 (motion): +1 = empty flag
AE8A_DIV, AACB_TPMS = 0x2300AE8A, 0x2300AACB   # report divider (1 at >=1 kHz), report ticks per ms (1/2/4/8)
CAVE, CAVE_END = 0x0E084324, 0x0E08464C          # copy1 body
CAVE2, CAVE2_END = 0x0E084978, 0x0E084CA4        # copy3 body (unused, retired too)

# original targets
TICK_OP, DECODE_OP = 0x0E07CC84, 0x0E07CA04
BURST, REINIT, MOTION_CB, SEND = 0x0E06BF3C, 0x0E07CE1C, 0x0E0705F8, 0x0E084EA0
SCRIPT = {"B": 0x0E083952, "C": 0x0E083C50, "D": 0x0E083F4E, "copy2": 0x0E08464C}
SQUAL_POST, SQUAL_BYTE, REPLY_DONE = 0x0E07CD4C, 0x2300BD21, 0x0E06F070
BD2D, A8F4, BD2C, BD23, BD22, A964 = 0x2300BD2D, 0x2300A8F4, 0x2300BD2C, 0x2300BD23, 0x2300BD22, 0x2300A964

# counter layout (word index -> name); ko1_cfg.STATS_FIELDS mirrors this
FIELDS = ["ticks", "not_ready", "health_skip", "health_trip", "last_bad_status",
          "reads_started", "read_start_fail", "spi_ok", "spi_bad", "reinit",
          "samples", "samples_motion", "tx_queued", "tx_full",
          "script_B", "script_C", "script_D", "script_copy2",
          "slot_ends", "acked", "no_ack", "hops", "link_lost", "link_up",
          "tx_attempts", "idle_slots", "link_quality", "max_miss_run",
          "miss_run", "last_conn", "last_post", "enabled"]
OFF = {n: 4 * i for i, n in enumerate(FIELDS)}
CTRL = OFF["enabled"]               # byte: 0 = counting off (power-up default), 1 = on
RESET_WORDS = FIELDS.index("enabled")   # reset zeroes everything except the switch

# radio (RAM code, run addresses)
RADIO_TIMER_ISR = 0x23003231        # called by flash stub 0x0E072574 via literal 0x0E072590
RADIO_LIT = 0x0E072590
TIMER020_CC6 = 0x53028158           # EVENTS_COMPARE[6]: the ISR will run the slot-end handler 0x23002D10
RSTATE = 0x2300B20E                 # +1 connected, +2 radio active, +0x186 slot state (8 acked, 6/4 no ack)
HOPIDX = 0x2300A95C                 # channel index (A95A+2), advanced after 4 misses in a row
LINKQ = 0x2300B395

DISPATCH_TBB = 0x0E07D012          # tbb table of WORKER_CMD3_perf_dispatch (modes 1..5)
DISPATCH_EXIT_IDX = 0x26           # -> 0x0E07D05E "b 0x0E07CFCA"


def _inc(off, base="r2", tmp="r3"):
    return [f"ldr {tmp}, [{base}, #{off}]", f"adds {tmp}, #1", f"str {tmp}, [{base}, #{off}]"]


def _stats(reg):
    return [f"movw {reg}, #{STATS & 0xFFFF:#x}", f"movt {reg}, #{STATS >> 16:#x}"]


def _addr(reg, a):
    return [f"movw {reg}, #{a & 0xFFFF:#x}", f"movt {reg}, #{a >> 16:#x}"]


def _on(base, tmp, skip):
    """Fall through when counting is on; branch to `skip` when off."""
    return [f"ldrb {tmp}, [{base}, #{CTRL}]", f"cbz {tmp}, {skip}"]


def _capture(p, fail, tries=8):
    """Fresh report-timer count in r0 (time since the last sensor-read tick); r1 = &CC[3] afterwards.
    CC[3] is set to a sentinel, CAPTURE[3] is triggered, and CC[3] is polled until the capture has landed
    (the timer runs in a slower clock domain, so an immediate read can return the old value). Branches to
    `fail` if it never lands. Uses r0, r1, r3."""
    return (_addr("r1", REPORT_TIMER + 0x54C) + ["mvn r0, #0", "str r0, [r1]"]
            + _addr("r3", REPORT_TIMER + 0x04C) + ["movs r0, #1", "str r0, [r3]", f"movs r3, #{tries}",
               f"{p}w:", "ldr r0, [r1]", "adds r0, #1", f"bne {p}ok", "subs r3, #1", f"bne {p}w", f"b {fail}",
               f"{p}ok:", "subs r0, #1"])


_PERSIST = False                     # set by cave_functions: DB builds keep lock settings in the saved image
_TRACK = False                       # set by cave_functions: idle tracking ("track" feature)
_AUTO = False                        # set by cave_functions: dynamic lead ("auto" feature)
IDLE_DEADBAND, IDLE_MIN_REMAIN = 4, 16   # us: no retime under this phase error; no retime when a read is due within this


def _img():
    import debounce_patch as dp
    return dp


def _lock_is_off(reg, nxt):
    """Branch to `nxt` when the lock is off. Uses `reg` only."""
    if not _PERSIST:
        return [f"ldrb {reg}, [r4, #{LOCK}]", f"cmp {reg}, #0", f"bne {nxt}"]
    dp = _img()
    return _addr(reg, dp.IMG_DB + dp.P_FLAGS) + [f"ldrb {reg}, [{reg}]", f"tst {reg}, #{dp.F_LOCK_OFF}", f"bne {nxt}"]




def _lead_r3():
    """r3 = lead in us (default if 0); with the dynamic lead on, the current auto lead (started from the saved lead on first
    use). The dynamic-lead build keeps its two switches in the top bits of the saved lead byte; the raw byte is left in r5
    (the idle block tests the tracking bit in it). Uses r5 and r6 (dead at both call sites; ip holds the idle block's state)."""
    if not _PERSIST:
        return [f"ldrh r3, [r4, #{LEAD}]", "cmp r3, #0", "it eq", f"moveq r3, #{LEAD_DEFAULT}"]
    dp = _img()
    if not _AUTO:
        return _addr("r3", dp.IMG_DB + dp.P_LEAD) + ["ldrb r3, [r3]", "lsls r3, r3, #2", "cmp r3, #0", "it eq",
                                                      f"moveq r3, #{LEAD_DEFAULT}"]
    return (_addr("r3", dp.IMG_DB + dp.P_LEAD) + ["ldrb r6, [r3]", "mov r5, r6", f"and r3, r6, #{LEAD_MASK}", "lsls r3, r3, #2", "cmp r3, #0", "it eq",
            f"moveq r3, #{LEAD_DEFAULT}", f"tst r6, #{F_AUTO_OFF}", "bne lead", f"ldrb r6, [r7, #{ALEAD - RB}]", "cbnz r6, usea",
            f"strb r3, [r7, #{ALEAD - RB}]", "b lead", "usea:", "mov r3, r6", "lead:"])


def _lead_call():
    """The lead lookup at the two call sites: a call to the shared routine `leadf` at the end of the radio wrapper in the
    auto build (r3 = lead, r6 and lr clobbered; the wrapper keeps lr on its stack), inline otherwise."""
    return ["bl leadf"] if _AUTO else _lead_r3()


def _lock_block(nxt):
    """Phase lock, run after the original radio ISR on every slot end. Needs r4 = STATS, r5 = RSTATE,
    r6 = pre-call flags. Falls through / branches to `nxt` when done.

    Does nothing unless the link is up (connected before and after the slot, radio active), so pairing and
    reconnects run exactly as stock. Every write to the read timer's CC0 is made safe by construction (the compare can never be left behind
    the count, which would stop sensor reads until the 32-bit counter wraps):
      * fresh count c (sentinel capture, see _capture); nothing is written if it never lands
      * rescue: c > CC0 (compare already missed, whoever caused it): CC0 = R, restart the tick (TASKS_CLEAR)
      * restore: the count went down since the last slot end, so a tick happened and c < slot length:
        the next period is plain R again (an adjusted period lasts exactly one tick)
      * retime: a motion frame was just built after a completed exchange (state 8 -> 4, motion queued):
        CC0 = c + R - lead, so the next read lands `lead` us before the frame build one report period
        later. CC0 - c = R - lead > R/2 because lead < R/2 is enforced."""
    return (_lock_is_off("r0", nxt) + ["tst r6, #0x100", f"beq {nxt}",
             "tst r6, #0x200", f"beq {nxt}",                                     # connected before the slot,
             "ldrb r0, [r5, #1]", "cmp r0, #0", f"beq {nxt}",                    # still connected after it,
             "ldrb r0, [r5, #2]", "cmp r0, #0", f"beq {nxt}"]                    # radio active: else hands off
            + _addr("r1", AE8A_DIV) + ["ldrb r1, [r1]", "cmp r1, #1", f"bne {nxt}"]
            + _addr("r1", AACB_TPMS) + ["ldrb r1, [r1]", "cmp r1, #0", f"beq {nxt}", "cmp r1, #3", f"beq {nxt}",
               "cmp r1, #4", f"bhi {nxt}", "lsrs r1, r1, #1", "movw r2, #1000", "lsr.w r2, r2, r1"]   # R
            + _capture("lc", "lskip")
            + ["ldr r3, [r1, #-0xc]", "cmp r0, r3", "bhi lrescue",                     # count past CC0: stalled
               f"ldrh r3, [r4, #{LOCK_LAST}]", f"strh r0, [r4, #{LOCK_LAST}]",
               "cmp r0, r3", "bhs lcand", "cmp.w r0, r2, lsr #1", "bhs lcand",
               "str r2, [r1, #-0xc]",                                                # ticked: period R again
               "lcand:", "tst r6, #0x400", f"beq {'lidle' if _TRACK else nxt}", "and r3, r6, #0xff", "cmp r3, #8", f"bne {nxt}",
               "ldrb r3, [r5, #0x186]", "cmp r3, #4", f"bne {nxt}",
               ] + (_auto_update() if _AUTO else []) + _lead_call() + ["cmp.w r3, r2, lsr #1", "bhs lskip",
               "subs r3, r2, r3", "add r0, r3", "str r0, [r1, #-0xc]"]               # CC0 = c + R - lead
            + _inc(LOCK_ADJ, "r4", "r3") + [f"b {nxt}",
               "lrescue:", "str r2, [r1, #-0xc]"] + _addr("r3", REPORT_TIMER + 0x00C)
            + ["movs r0, #1", "str r0, [r3]", "movs r0, #0", f"strh r0, [r4, #{LOCK_LAST}]",   # TASKS_CLEAR
               f"ldrb r3, [r4, #{LOCK_RESCUE}]", "adds r3, #1", f"strb r3, [r4, #{LOCK_RESCUE}]", f"b {nxt}",
               "lskip:"] + _inc(LOCK_SKIP, "r4", "r3") + (_idle_block(nxt) if _TRACK else []))


def _auto_update():
    """Auto lead, at a motion build (state 8 -> 4, motion queued). r0 = c (time since the last read), r2 = R. In steady state
    c is about the lead. A read that missed its frame (the report was not queued yet) puts the frame one slot later, so
    c is about lead + R/2. Two such builds in a row (GB = 1 after the first) raise the lead by AUTO_STEP (up to AUTO_CEIL).
    On every AUTO_PERIOD-th motion retime (the lock's own adjust counter), an on-time build lowers it by AUTO_STEP (down to
    AUTO_FLOOR): a trial that costs two late frames when it was too low and is then corrected. A single late build (a resend,
    a restart after a pause) changes nothing. Uses r3, r5, r6 (dead here)."""
    return [f"ldrb r3, [r7, #{ALEAD - RB}]", "cbz r3, la9", "subs r3, r0, r3", "lsrs r6, r2, #2", "cmp r3, r6", "blt aont",
            f"ldrb r5, [r7, #{GB - RB}]", "cbnz r5, aup", "movs r5, #1", f"strb r5, [r7, #{GB - RB}]", "b la9",
            "aup:", f"ldrb r3, [r7, #{ALEAD - RB}]", f"adds r3, #{AUTO_STEP}",
            f"cmp r3, #{AUTO_CEIL}", "bhi aclr", f"strb r3, [r7, #{ALEAD - RB}]", "b aclr",
            "aont:", f"ldr r3, [r7, #{LOCK_ADJ - RB}]", "adds r3, #1", f"lsls r3, r3, #{32 - AUTO_PERIOD_BITS}", "bne aclr",
            f"ldrb r3, [r7, #{ALEAD - RB}]", f"cmp r3, #{AUTO_FLOOR + AUTO_STEP}", "blo aclr", f"subs r3, #{AUTO_STEP}",
            f"strb r3, [r7, #{ALEAD - RB}]",
            "aclr:", "movs r5, #0", f"strb r5, [r7, #{GB - RB}]", "la9:"]


def _idle_block(nxt):
    """Idle tracking (track mode). Runs at a slot end with no motion queued, state 8 before and after (nothing sent),
    when the motion rule did not apply. r0 = c (time since the last read tick), r1 = &CC[3] (CC0 at r1 - 0xC),
    r2 = R, r4 = STATS, r5 = RSTATE, r6 = flags. A slot end should sit `lead` after a read (reads every R, slot ends
    every R/2): with rem = CC0 - c and t = (rem + lead) mod R/2, the pending read is t too late (t <= R/4: shorten
    the current period by t) or R/2 - t too early (lengthen). Under IDLE_DEADBAND nothing changes, so a locked steady
    state keeps CC0 = R. A period lasts one tick; the next one is R again (the restore rule). Branches to nxt when
    done; falls through after the counter."""
    return ([f"b {nxt}", "lidle:"] + ([] if _AUTO else
                                       [f"ldrb r3, [r4, #{TRACKB}]", "cmp r3, #0", f"beq {nxt}"]) + [
             "and r3, r6, #0xff", "cmp r3, #8", f"bne {nxt}",
             "ldrb r3, [r5, #0x186]", "cmp r3, #8", f"bne {nxt}",
             "ldr ip, [r1, #-0xc]", "subs.w ip, ip, r0", f"cmp.w ip, #{IDLE_MIN_REMAIN}", f"blo {nxt}"]
            + _lead_call() + ([f"tst r5, #{F_TRACK_OFF}", f"bne {nxt}"] if _AUTO else []) + ["lsrs r5, r2, #1", "cmp r3, r5", f"bhs {nxt}",
             "add.w r6, ip, r3",
             "lmod:", "cmp r6, r5", "blo lmodd", "subs r6, r6, r5", "b lmod",
             "lmodd:", "lsrs r3, r5, #1", "cmp r6, r3", "bhi llng",
             f"cmp r6, #{IDLE_DEADBAND}", f"blo {nxt}",
             f"adds r3, r6, #{IDLE_MIN_REMAIN}", "cmp ip, r3", "blo llng", "sub.w r3, ip, r6", "b lidset",
             "llng:", "subs r3, r5, r6", f"cmp r3, #{IDLE_DEADBAND}", f"blo {nxt}", "add r3, ip",
             "lidset:", "add r3, r0", "str r3, [r1, #-0xc]",
             ] + ([f"ldrb r3, [r7, #{IDLE_ADJ - RB}]", "adds r3, #1", f"strb r3, [r7, #{IDLE_ADJ - RB}]"] if _AUTO else
                  [f"ldrb r3, [r4, #{IDLE_ADJ}]", "adds r3, #1", f"strb r3, [r4, #{IDLE_ADJ}]"]))


def _snapshot():
    """Pre-call flags in r6: state | 0x100 slot end pending | 0x200 connected | 0x400 motion queued | hop<<16."""
    return (_addr("r5", RSTATE) + ["ldrb r6, [r5, #0x186]"]
            + _addr("r1", Q2) + ["ldrb r1, [r1, #1]", "cmp r1, #0", "it eq", "orreq r6, r6, #0x400"]
            + _addr("r1", TIMER020_CC6) + ["ldr r1, [r1]", "cmp r1, #0", "it ne", "orrne r6, r6, #0x100"]
            + ["ldrb r1, [r5, #1]", "cmp r1, #0", "it ne", "orrne r6, r6, #0x200"]
            + _addr("r1", HOPIDX) + ["ldrb r1, [r1]", "orr.w r6, r6, r1, lsl #16"])


def _lock_cmds(base):
    if _PERSIST:
        return _lock_cmds_persist()
    return _lock_cmds_ram(base)


def _lock_cmds_persist():
    """Same commands and replies as _lock_cmds_ram, stored in the saved image, then the firmware's save call.
    Uses r5 (image tail) and r6 (reply value); both are pushed by WGET."""
    dp = _img()
    track_cmds = (["cmp r0, #0xf9", "beq ltrk1", "cmp r0, #0xf8", "beq ltrk0"] + ([] if _AUTO else ["cmp r0, #0xf7", "beq ltrkq"])) if _TRACK else []
    auto_cmds = ["cmp r0, #0xf6", "beq lau1", "cmp r0, #0xf5", "beq lau0", "cmp r0, #0xf4", "beq lauq"] if _AUTO else []
    if _AUTO:
        # the saved lead byte: bits 0-5 lead/4, bit 6 tracking off, bit 7 dynamic lead off; setting the lead keeps the bits and
        # restarts the dynamic lead from it
        setlead = [f"subs r6, r0, #0x80", f"ldrb r2, [r5, #{dp.P_LEAD}]", f"and r2, r2, #{F_TRACK_OFF | F_AUTO_OFF}", "orrs r2, r6",
                   f"strb r2, [r5, #{dp.P_LEAD}]", "movs r2, #0", f"strb r2, [r1, #{ALEAD}]", "b lsave"]
        # the status reply carries the switches in its high byte: bit 0 tracking off, bit 1 dynamic lead off, bit 2 always set
        # (this build; older builds send 0 there)
        lead_of_tail = [f"ldrb r2, [r5, #{dp.P_LEAD}]", "lsrs r3, r2, #6", "adds r3, #4", f"and r2, r2, #{LEAD_MASK}", "lsls r2, r2, #2"]
        lq3_tail = ["cmp r2, #0", "it eq", f"moveq r2, #{LEAD_DEFAULT}", "orr r2, r2, r3, lsl #8", "b rep3"]
        flag_cmds = (["ltrk1:", f"movs r2, #{F_TRACK_OFF}", "movs r3, #0", "b lflg",
                      "ltrk0:", f"movs r2, #{F_TRACK_OFF}", "movs r3, #1", "b lflg",
                      ] if _TRACK else []) + [
                     "lau1:", f"movs r2, #{F_AUTO_OFF}", "movs r3, #0", "b lflg",
                     "lau0:", f"movs r2, #{F_AUTO_OFF}", "movs r3, #1", "b lflg",
                     # set (r3 = 1) or clear (r3 = 0) the bit in r2 of the saved lead byte, save, reply 1 = on; a dynamic-lead
                     # command also restarts the auto lead
                     "lflg:", f"ldrb r0, [r5, #{dp.P_LEAD}]", "bics r0, r2", "cmp r3, #0", "it ne", "orrne r0, r2",
                     f"strb r0, [r5, #{dp.P_LEAD}]", "eor r6, r3, #1", f"cmp r2, #{F_AUTO_OFF}", "bne lsave", "movs r2, #0",
                     f"strb r2, [r1, #{ALEAD}]", "b lsave",
                     # reply: the lead in use (0 = off or not started yet)
                     "lauq:", f"ldrb r0, [r1, #{ALEAD}]", "b rep"]
    else:
        setlead = ["subs r6, r0, #0x80", f"strb r6, [r5, #{dp.P_LEAD}]", "b lsave"]
        lead_of_tail = [f"ldrb r2, [r5, #{dp.P_LEAD}]", "lsls r2, r2, #2"]
        lq3_tail = ["cmp r2, #0", "it eq", f"moveq r2, #{LEAD_DEFAULT}", "b rep3"]
        flag_cmds = (["ltrk1:", "movs r0, #1", f"strb r0, [r1, #{TRACKB}]", "b rep",
                      "ltrk0:", "movs r0, #0", f"strb r0, [r1, #{TRACKB}]", "b rep",
                      "ltrkq:", f"ldrb r0, [r1, #{TRACKB}]", "b rep"] if _TRACK else [])
    return (_addr("r5", dp.IMG_DB) + ["cmp r0, #0xfc", "beq lon", "cmp r0, #0xfb", "beq loff", "cmp r0, #0xfa",
             "beq lq3"] + track_cmds + auto_cmds + [
             "cmp r0, #0x80", "blo lnot", "cmp r0, #0xbf", "bhi lnot"] + setlead + [
             "lon:", f"ldrb r0, [r5, #{dp.P_FLAGS}]", f"bic r0, r0, #{dp.F_LOCK_OFF}", "movs r6, #1", "b lsetf",
             "loff:", f"ldrb r0, [r5, #{dp.P_FLAGS}]", f"orr r0, r0, #{dp.F_LOCK_OFF}", "movs r6, #0",
             "lsetf:", f"strb r0, [r5, #{dp.P_FLAGS}]",
             "lsave:"] + dp.save_lines() + ["mov r0, r6", "b rep",
             "lq3:", f"ldrb r0, [r5, #{dp.P_FLAGS}]", "ubfx r0, r0, #1, #1", "eor r0, r0, #1"] + lead_of_tail + lq3_tail + flag_cmds + ["lnot:"])


def _lock_cmds_ram(base):
    """GET 0x96 lock commands (r0 = [7], `base` = STATS register). Branches to `rep` (reply byte r0, length 1)
    or `rep3` (r0 = on, r2 = lead, length 3). Falls through for anything else."""
    return ["cmp r0, #0xfc", "beq lon", "cmp r0, #0xfb", "beq loff", "cmp r0, #0xfa", "beq lq3",
            "cmp r0, #0x80", "blo lnot", "cmp r0, #0xbf", "bhi lnot",
            "subs r0, #0x80", "lsls r0, r0, #2", f"strh r0, [{base}, #{LEAD}]", "lsrs r0, r0, #2", "b rep",
            "lon:", "movs r0, #0", f"strb r0, [{base}, #{LOCK}]", "movs r0, #1", "b rep",
            "loff:", "movs r0, #1", f"strb r0, [{base}, #{LOCK}]", "movs r0, #0", "b rep",
            "lq3:", f"ldrb r0, [{base}, #{LOCK}]", "eor r0, r0, #1", f"ldrh r2, [{base}, #{LEAD}]",
            "cmp r2, #0", "it eq", f"moveq r2, #{LEAD_DEFAULT}", "b rep3",
            "lnot:"]


def cave_functions(features=("stats", "lock"), addrs=None):
    """name -> asm lines. `addrs` (from a first pass) resolves calls between cave functions."""
    global _PERSIST, _TRACK, _AUTO
    _PERSIST = "db" in features and "stats" not in features      # STATSDB: no cave room; its lock stays live
    _TRACK = "track" in features
    _AUTO = "auto" in features
    addrs = addrs or {}

    f = _stats_functions() if "stats" in features else (_lock_only_functions() if "lock" in features else {})
    f["WGET"] = _wget(features, addrs.get("DBGET", CAVE2))
    if _AUTO:                # the shared lead lookup sits in WRAD itself (a label call: Keystone mis-resolves absolute bl after relaxed branches)
        f["WRAD"] = f["WRAD"] + ["leadf:"] + _lead_r3() + ["bx lr"]
    if "db" in features:
        import debounce_patch as dp
        f["DBGET"] = dp.dbget_fine_lines(DB_DEFAULTS) if _PERSIST else dp.dbget_lines(DB_DEFAULTS)
        if _PERSIST:                     # frame-rate presets (STATSDB: no room, keeps the on/off hyper-fps)
            f["WFPS"] = dp.fps_lines(addrs.get("FPTAB", CAVE))
            f["WLIFT"] = dp.wlift_lines()
            f["FPTAB"] = dp.FPS_TABLE        # data: last in its cave
        else:
            f["WHF"] = dp.hf_lines()
    return f


def _wget(features, dbget):
    """GET 0x96 wrapper. r4 = request/reply packet; returns the reply length in r3.
    length 1: stock. length 2: stats pages/reset/switch and lock commands. length 3: debounce settings."""
    st, lk, db = "stats" in features, "lock" in features, "db" in features
    L = ["push {r4, r5, r6, lr}", "ldrb r0, [r4, #3]"]
    if db:
        L += ["cmp r0, #3", "beq.w dbcmd"]
    if st or lk:
        L += ["cmp r0, #2", "bne stock", "ldrb r0, [r4, #7]"] + _stats("r1")
        if st:
            L += ["cmp r0, #0xff", "beq reset", "cmp r0, #0xfe", "beq on", "cmp r0, #0xfd", "beq off"]
        L += _lock_cmds("r1") if lk else []
        if st:
            L += [f"cmp r0, #{STATS_LEN // PAGE - 1}", "bhi stock",
                  "add.w r1, r1, r0, lsl #4", "adds r2, r4, #6", f"movs r3, #{PAGE}",
                  "copy:", "ldrb r5, [r1], #1", "strb r5, [r2], #1", "subs r3, #1", "bne copy",
                  f"movs r3, #{PAGE}", "pop {r4, r5, r6, pc}",
                  "on:", "movs r0, #1", f"strb r0, [r1, #{CTRL}]", "b state",
                  "off:", "movs r0, #0", f"strb r0, [r1, #{CTRL}]", "b state",
                  "reset:", "movs r0, #0", f"movs r3, #{RESET_WORDS}", "zero:",
                  "str r0, [r1], #4", "subs r3, #1", "bne zero"]
            L += ["adds r1, #4"]
            L += [f"movs r3, #{(LOCK - PH) // 4}", "zero2:", "str r0, [r1], #4",
                  "subs r3, #1", "bne zero2", "adds r1, #4", "str r0, [r1], #4", "str r0, [r1]",
                  f"strb r0, [r1, #{LOCK_RESCUE - 184}]"] + _stats("r1") + [
                  "state:", f"ldrb r0, [r1, #{CTRL}]",
                  "rep:", "strb r0, [r4, #6]", "movs r3, #1", "pop {r4, r5, r6, pc}",
                  "rep3:", "strb r0, [r4, #6]", "strb r2, [r4, #7]", "lsrs r2, r2, #8", "strb r2, [r4, #8]",
                  "movs r3, #3", "pop {r4, r5, r6, pc}"]
        else:
            L += ["b stock",
                  "rep3:", "strb r0, [r4, #6]", "strb r2, [r4, #7]", "lsrs r2, r2, #8", "strb r2, [r4, #8]",
                  "movs r3, #3", "pop {r4, r5, r6, pc}",
                  "rep:", "strb r0, [r4, #6]", "movs r3, #1", "pop {r4, r5, r6, pc}"]
    else:
        L += ["b stock"]
    if db:
        import debounce_patch as dp
        L += dp.wget_db_lines(dbget, fps=_PERSIST)
        # wide encodings for every branch to a label, so Keystone never relaxes one (see assemble())
        import re
        L = [re.sub(r"^(b(?:eq|ne|lo|hi|hs|ls|lt|gt|ge|le|mi|pl)?)\s+(stock|dbcmd|dbrep|dbset)$", r"\1.w \2", x)
             for x in L]
    L += ["stock:", f"bl #{SQUAL_POST:#x}"] + _addr("r3", SQUAL_BYTE) + [
          "ldrb r3, [r3]", "strb r3, [r4, #6]", "movs r3, #1", "pop {r4, r5, r6, pc}"]
    return L


def _lock_only_functions():
    f = {}
    regs = "r4, r5, r6, r7" if _AUTO else "r4, r5, r6"
    f["WRAD"] = ([f"push {{{regs}, lr}}"] + _stats("r4") + _lock_is_off("r0", "passthru")
                 + (["add.w r7, r4, #%d" % RB] if _AUTO else [])
                 + _snapshot() + _addr("r3", RADIO_TIMER_ISR) + ["movs r0, #0", "blx r3"]
                 + _lock_block("done") + ["done:", f"pop {{{regs}, pc}}",
                    "passthru:", f"pop.w {{{regs}, lr}}"] + _addr("r3", RADIO_TIMER_ISR) + ["movs r0, #0", "bx r3"])
    return f


def _lock_on_sets_r0():
    """r0 = 1 if the lock is on (r0 otherwise unchanged). Uses r1."""
    if not _PERSIST:
        return [f"ldrb r1, [r4, #{LOCK}]", "cmp r1, #0", "it eq", "moveq r0, #1"]
    dp = _img()
    return _addr("r1", dp.IMG_DB + dp.P_FLAGS) + ["ldrb r1, [r1]", f"tst r1, #{dp.F_LOCK_OFF}", "it eq",
                                                   "moveq r0, #1"]


def _stats_functions():
    """name -> list of asm lines (assembled in this order into the cave)."""
    f = {}
    # W40: replicate 0x0E07CC84's gating (read-only), count, then tail-call it
    f["W40"] = (["push {r4, lr}"] + _stats("r4") + ["ldrb r0, [r4, #%d]" % CTRL, "cmp r0, #0", "beq call"]
                + _inc(OFF["ticks"], "r4", "r0")
                + _addr("r1", BD2D) + ["ldrb r0, [r1]", "cbz r0, notready"]
                + _addr("r1", A8F4) + ["ldr r0, [r1]", "cmp r0, #1", "beq notready"]
                + _addr("r1", BD2C) + ["ldrb r0, [r1]", "cbnz r0, notready"]
                + _addr("r1", BD23) + ["ldrb r0, [r1]", "cmp r0, #1", "beq bad"]
                + _addr("r1", BD22) + ["ldrb r0, [r1]", "and r0, r0, #0xf7", "cmp r0, #0xb7", "beq call",
                                       "bad:"]
                + _inc(OFF["health_skip"], "r4", "r0")
                + _addr("r1", BD22) + ["ldrh r0, [r1]", f"str r0, [r4, #{OFF['last_bad_status']}]"]
                + _addr("r1", A964) + ["ldrh r0, [r1]", "cmp r0, #3", "bne call"]
                + _inc(OFF["health_trip"], "r4", "r0") + ["b call", "notready:"]
                + _inc(OFF["not_ready"], "r4", "r0")
                + ["call:", "pop.w {r4, lr}", f"b.w #{TICK_OP:#x}"])
    f["WRD"] = (["push {r4, lr}", f"bl #{BURST:#x}"] + _stats("r4") + _on("r4", "r1", "out")
                + ["cbz r0, fail"]
                + _inc(OFF["reads_started"], "r4", "r1") + ["pop {r4, pc}", "fail:"]
                + _inc(OFF["read_start_fail"], "r4", "r1") + ["out:", "pop {r4, pc}"])
    f["W44"] = (_stats("r2") + _on("r2", "r3", "go") + ["cbz r1, bad"] + _inc(OFF["spi_ok"])
                + [f"b.w #{DECODE_OP:#x}", "bad:"] + _inc(OFF["spi_bad"]) + ["go:", f"b.w #{DECODE_OP:#x}"])
    f["WRI"] = _stats("r2") + _on("r2", "r3", "go") + _inc(OFF["reinit"]) + ["go:", f"b.w #{REINIT:#x}"]
    f["WMC"] = (_stats("r2") + _on("r2", "r3", "go") + _inc(OFF["samples"]) + ["ldrb r1, [r0]", "cbz r1, go"]
                + _inc(OFF["samples_motion"]) + ["go:", f"b.w #{MOTION_CB:#x}"])
    f["WTX"] = (["push {r4, lr}", f"bl #{SEND:#x}"] + _stats("r4") + _on("r4", "r1", "out")
                + ["cmp r0, #1", "bne full"]
                + _inc(OFF["tx_queued"], "r4", "r1") + ["pop {r4, pc}", "full:"]
                + _inc(OFF["tx_full"], "r4", "r1") + ["out:", "pop {r4, pc}"])
    for s, a in SCRIPT.items():
        f["WS_" + s] = _stats("r2") + _on("r2", "r3", "go") + _inc(OFF["script_" + s]) + ["go:", f"b.w #{a:#x}"]
    # WRAD: radio timer ISR. Snapshot slot state before, run the original, classify after.
    f["WRAD"] = (["push {r4, r5, r6, lr}"] + _stats("r4")
                 + ["ldrb r0, [r4, #%d]" % CTRL] + _lock_on_sets_r0()
                 + ["cmp r0, #0", "beq passthru"]
                 + _snapshot() + _addr("r3", RADIO_TIMER_ISR) + ["movs r0, #0", "blx r3"]
                 + _lock_block("count")
                 + ["count:", "ldrb r0, [r4, #%d]" % CTRL, "cmp r0, #0", "beq done",
                    "tst r6, #0x100", "beq links", "ldrb r0, [r5, #2]", "cmp r0, #0", "beq links"]
                 + _inc(OFF["slot_ends"], "r4", "r0")
                 + ["ldrb r2, [r5, #0x186]",                                     # r2 = post state
                    f"ldrb r1, [r4, #{OFF['last_post']}]", f"strb r2, [r4, #{OFF['last_post']}]",
                    "cmp r2, #4", "bne nottx"]
                 + _inc(OFF["tx_attempts"], "r4", "r3") + ["nottx:",
                    "and r0, r6, #0xff", "cmp r0, #8", "bne notack",
                    "cmp r1, #4", "bne notnew"]                                  # last slot sent -> its ACK came
                 + _inc(OFF["acked"], "r4", "r3") + ["movs r3, #0", f"str r3, [r4, #{OFF['miss_run']}]",
                    "notnew:", "cmp r2, #4", "beq phase"]
                 + _inc(OFF["idle_slots"], "r4", "r3") + ["b links",
                    "notack:", "cmp r0, #6", "beq miss", "cmp r0, #4", "bne links",
                    "miss:", "tst r6, #0x200", "beq links"]
                 + _inc(OFF["no_ack"], "r4", "r1")
                 + _inc(OFF["miss_run"], "r4", "r1") + [f"ldr r2, [r4, #{OFF['max_miss_run']}]", "cmp r1, r2",
                    "it hi", f"strhi r1, [r4, #{OFF['max_miss_run']}]"]
                 # phase: a new frame was just built; how far into the report tick (sensor read) are we?
                 + ["b links", "phase:"] + _capture("pc", "links")
                 + ["ldr r2, [r1, #-0xc]",
                    f"add.w r1, r4, #{PH}",
                    "ldr r3, [r1]", "adds r3, #1", "str r3, [r1]",
                    "ldr r3, [r1, #4]", "add r3, r0", "str r3, [r1, #4]",
                    "ldr r3, [r1, #8]", "cmp r0, r3", "it hi", "strhi r0, [r1, #8]",
                    "str r2, [r1, #12]", "cbz r2, links",
                    "lsrs r0, r0, #7", "cmp r0, #7", "it hi", "movhi r0, #7",          # 128 us buckets
                    "add.w r1, r1, r0, lsl #2", "ldr r3, [r1, #16]", "adds r3, #1", "str r3, [r1, #16]"]
                 + ["links:", "tst r6, #0x100", "beq conn"]                     # channel hop in this slot?
                 + _addr("r1", HOPIDX) + ["ldrb r1, [r1]", "ubfx r2, r6, #16, #8", "cmp r1, r2", "beq conn"]
                 + _inc(OFF["hops"], "r4", "r1")
                 + ["conn:", "ldrb r0, [r5, #1]", f"ldrb r1, [r4, #{OFF['last_conn']}]", "cmp r0, r1", "beq lq",
                    f"strb r0, [r4, #{OFF['last_conn']}]", "cbz r0, lost"]
                 + _inc(OFF["link_up"], "r4", "r1") + ["b lq", "lost:"]
                 + _inc(OFF["link_lost"], "r4", "r1")
                 + ["lq:"] + _addr("r1", LINKQ) + ["ldrb r1, [r1]", f"str r1, [r4, #{OFF['link_quality']}]",
                    "done:", "pop {r4, r5, r6, pc}",
                    "passthru:", "pop.w {r4, r5, r6, lr}"] + _addr("r3", RADIO_TIMER_ISR) + ["movs r0, #0", "bx r3"])
    return f


def assemble(lines, addr):
    """Keystone, plus a check that every absolute bl/b.w target in the source is hit exactly: Keystone can widen a
    narrow branch to a label without re-resolving absolute call targets after it (seen: a bl landing 2 bytes off)."""
    import re
    from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB
    ks = Ks(KS_ARCH_ARM, KS_MODE_THUMB)
    enc, _ = ks.asm("\n".join(lines), addr)
    code = bytes(enc)
    want = sorted(int(m.group(2), 16) for l in lines for m in [re.match(r"\s*(bl|b\.w)\s+#(0x[0-9a-fA-F]+)\s*$", l)] if m)
    if want:
        from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
        cs = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
        got = [int(i.op_str[1:], 16) for i in cs.disasm(code, addr) if i.mnemonic in ("bl", "b.w")
               and i.op_str.startswith("#")]
        missing = [t for t in want if t not in got]
        if missing:
            sys.exit(f"assembler error at 0x{addr:08X}: absolute targets {[hex(t) for t in missing]} not hit")
    return code


CAVE2_FUNCS = ("WRAD", "DBGET", "WHF")   # placed in the copy3 body, the rest in the copy1 body
DB_DEFAULTS = {}                    # debounce build defaults (set by `spec --db-*`), see debounce_patch.DEFAULTS


def build_cave(features=("stats", "lock")):
    """Returns ([(start, code bytes), ...], {name: address})."""
    addrs = {}
    for _pass in (0, 1):                # pass 0 finds the addresses, pass 1 assembles calls between functions
        blobs, addrs = _place(features, addrs)
    if CAVE + len(blobs[CAVE]) > CAVE_END or CAVE2 + len(blobs[CAVE2]) > CAVE2_END:
        sys.exit("cave overflow")
    return [(k, bytes(v)) for k, v in blobs.items() if v], addrs


def _place(features, known):
    blobs = {CAVE: bytearray(), CAVE2: bytearray()}
    addrs = {}
    for name, lines in cave_functions(features, known).items():
        base = CAVE2 if name in CAVE2_FUNCS + (("WLIFT",) if _AUTO else ()) else CAVE      # (the dynamic-lead build moves WLIFT, 16 bytes, to balance the two bodies)
        out = blobs[base]
        a = (base + len(out) + 3) & ~3
        out += b"\x00\xbf" * ((a - base - len(out)) // 2)
        addrs[name] = a
        out += lines if isinstance(lines, (bytes, bytearray)) else assemble(lines, a)
    return blobs, addrs


def site_edits(addrs, features=("stats", "lock")):
    """(region, address, new bytes) for the hook sites."""
    e = []
    def bl(site, tgt): return assemble([f"bl #{tgt:#x}"], site)
    def word(v): return struct.pack("<I", v | 1)
    if "WRAD" in addrs:
        e.append(("radio_isr_lit", RADIO_LIT, word(addrs["WRAD"])))
    if "db" in features:
        import debounce_patch as dp
        e += dp.site_edits(addrs)
    e.append(("get96", 0x0E06F66C, bl(0x0E06F66C, addrs["WGET"]) + assemble([f"b #{REPLY_DONE:#x}"], 0x0E06F670)))
    for site in (0x0E07D05A, 0x0E07D066):                 # the old bl copy1 / bl copy3 (now unreachable)
        e.append(("retire_calls", site, assemble(["b #0x0e07cfca", "nop"], site)))
    e.append(("retire_modes", DISPATCH_TBB, bytes([DISPATCH_EXIT_IDX])))        # mode 1 (copy3)
    e.append(("retire_modes", DISPATCH_TBB + 2, bytes([DISPATCH_EXIT_IDX])))    # mode 3 (copy1)
    if "stats" not in features:
        return e
    e.append(("ops_tick", 0x0E086494, word(addrs["W40"])))
    e.append(("ops_decode", 0x0E086498, word(addrs["W44"])))
    e.append(("burst_call", 0x0E07CCF2, bl(0x0E07CCF2, addrs["WRD"])))
    e.append(("reinit_call", 0x0E07D1FE, bl(0x0E07D1FE, addrs["WRI"])))
    e.append(("motion_cb_lit", 0x0E070934, word(addrs["WMC"])))
    e.append(("motion_cb_lit", 0x0E070990, word(addrs["WMC"])))
    e.append(("motion_send", 0x0E0706B6, bl(0x0E0706B6, addrs["WTX"])))
    for site, s in ((0x0E07D01E, "B"), (0x0E07D02C, "C"), (0x0E07D032, "D"), (0x0E07D060, "copy2")):
        e.append(("script_call", site, bl(site, addrs["WS_" + s])))
    return e


def load_image(path):
    from ko1_flash import load_hex
    base, img = load_hex(path)
    if base != IMAGE_BASE:
        sys.exit(f"{path}: image base 0x{base:08X}")
    return bytes(img)


def _dis(b, a):
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
    cs = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
    return [(i.address, i.size, f"{i.mnemonic} {i.op_str}".strip()) for i in cs.disasm(b, a)]


def _dp():
    import debounce_patch as dp
    return dp


def make_edits(stock, features=("stats", "lock")):
    """Edit dicts in the patch_spec format (old bytes from the stock image)."""
    blobs, addrs = build_cave(features)
    regions = []
    for a, code in blobs:
        t = addrs.get("FPTAB")
        if t is not None and a <= t < a + len(code):          # the frame-rate table is data, not code
            if a + len(code) != t + len(_dp().FPS_TABLE):
                sys.exit("the frame-rate table must end its cave")
            regions += [("cave", a, code[:t - a]), ("fps_table", t, code[t - a:])]
        else:
            regions.append(("cave", a, code))
    regions += [(r, a, b) for r, a, b in site_edits(addrs, features)]
    edits = []
    for region, a, nb in regions:
        ob = stock[a - IMAGE_BASE:a - IMAGE_BASE + len(nb)]
        data = region in ("ops_tick", "ops_decode", "motion_cb_lit", "retire_modes", "radio_isr_lit", "fps_table", "lift_lit")
        if data:
            insns = [(a, len(nb), None)]
        else:
            insns = [(x, s, t) for x, s, t in _dis(nb, a)]
            if sum(s for _, s, _ in insns) != len(nb):
                sys.exit(f"{region}: does not disassemble cleanly")
        before = dict((x, t) for x, s, t in _dis(ob, a)) if not data else {}
        for x, s, t in insns:
            o = x - a
            k = 0
            while k < s:
                if ob[o + k] == nb[o + k]:
                    k += 1; continue
                j = k
                while j < s and ob[o + j] != nb[o + j]:
                    j += 1
                edits.append(dict(fn="STATS:" + region, address="0x%08X" % (x + k), offset=x + k - IMAGE_BASE,
                                  expected_old_bytes=ob[o + k:o + j].hex(), new_bytes=nb[o + k:o + j].hex(),
                                  encoding=("DATA" if data else ("INSN" if k == 0 else "PAD")),
                                  instruction_before=before.get(x, "(data)"),
                                  instruction_after=(_dis(nb[o:o + s], x)[0][2] if t else "(data) " + nb.hex()),
                                  sensor_effect=("none (click debounce)" if region == "debounce_getter" else
                                                 "none (telemetry / read timing)"),
                                  reason="+".join(features) + " patch: " + region))
                k = j
    return edits, addrs


def in_cave(a):
    return CAVE <= a < CAVE_END or CAVE2 <= a < CAVE2_END


def cmd_spec(a):
    stock_path = a.stock
    stock = load_image(stock_path)
    features = tuple(x for x in a.features.split(",") if x)
    if not set(features) <= {"stats", "lock", "db", "track", "auto"} or ("stats" in features and "lock" not in features) \
            or not ({"lock", "db"} & set(features)) or ("track" in features and not {"lock", "db"} <= set(features)
                                                          or "track" in features and "stats" in features) \
            or ("auto" in features and "track" not in features):
        sys.exit("--features: lock, stats,lock, db, lock,db, stats,lock,db, lock,db,track or lock,db,track,auto")
    import debounce_patch as dp
    for n in dp.NAMES:
        v = getattr(a, "db_" + n, None)
        if v is not None:
            DB_DEFAULTS[n] = {"stock": dp.STOCK, "panel": dp.PANEL}.get(v, None) if v in ("stock", "panel") else int(v)
    edits, addrs = make_edits(stock, features)
    base = {"profile": "", "edits": [], "expected_write_log_differences": 0}
    if a.base.lower() != "none":
        base = json.load(open(os.path.join(SPEC_DIR, f"patch_spec_{a.base.upper()}.json")))
    kept = [e for e in base["edits"] if not in_cave(int(e["address"], 16))]
    dropped = len(base["edits"]) - len(kept)
    name = ((a.base.upper() if a.base.lower() != "none" else "") + ("STATS" if "stats" in features else
            "LOCK" if "lock" in features else "") + ("DB" if "db" in features else "") + ("TRACK" if "track" in features else "")
            + ("AUTO" if "auto" in features else ""))
    all_edits = [dict(e, profile=name) for e in kept] + [dict(e, profile=name) for e in edits]
    # base write-log differences that came from copy1/copy3 no longer apply
    spec = {k: v for k, v in base.items() if k not in ("edits",)}
    spec.update({"profile": name, "image_base": "0x%08X" % IMAGE_BASE, "image_size": 150740,
                 "stock_sha256": STOCK_SHA, "edit_count": len(all_edits),
                 "byte_count": sum(len(bytes.fromhex(e["new_bytes"])) for e in all_edits),
                 "retired_scripts": ["copy1", "copy3"]})
    if "lock" in features:
        spec["lock"] = {"default": "on", "lead_default_us": LEAD_DEFAULT, "rates": "1/2/4 kHz",
                        "commands": "GET group 1 cmd 0x96 length 2: [7]=0xFC on, 0xFB off, 0xFA query "
                                    "(reply [6]=on [7..8]=lead), 0x80+lead/4 set lead"}
    if "track" in features:
        spec["lock"]["track"] = {"default": "off (live only, back to off after power-up)",
                                 "commands": "GET group 1 cmd 0x96 length 2: [7]=0xF9 track on, 0xF8 off, 0xF7 query (reply [6])",
                                 "rule": "idle slot ends (state 8 before and after, no motion queued) retime the pending read so a slot end "
                                         "sits `lead` after a read; dead band %d us; needs %d us before the pending read"
                                         % (IDLE_DEADBAND, IDLE_MIN_REMAIN)}
    if "auto" in features:
        spec["lock"]["auto"] = {"default": "on in a fresh image (starts from the saved lead); the setting is saved with the other mouse settings",
                                "commands": "GET group 1 cmd 0x96 length 2: [7]=0xF6 auto on (reply 1), 0xF5 off (reply 0), both saved; 0xF4 query "
                                            "(reply [6] = lead in use in us, 0 = off or not started); the 0xFA status reply byte [8] has the "
                                            "switches (bit 0 tracking off, bit 1 dynamic lead off, bit 2 = this build); setting the saved lead (0x80..0xBF) "
                                            "keeps them and restarts auto from it",
                                "rule": "two motion builds in a row one slot late (c >= lead + R/4) raise the lead by %d us (max %d); "
                                        "every %d-th motion retime, an on-time build lowers it by %d us (min %d)"
                                        % (AUTO_STEP, AUTO_CEIL, 1 << AUTO_PERIOD_BITS, AUTO_STEP, AUTO_FLOOR),
                                "track": "idle tracking: 0xF9 on (reply 1), 0xF8 off (reply 0), saved",
                                "storage": "bits 6 (tracking off) and 7 (dynamic lead off) of the saved lead byte; both on in a fresh image",
                                "ram": "STATS+%d late flag, +%d lead (0 = not started)" % (GB, ALEAD)}
    if "db" in features:
        if "lock" in features:
            spec["lock"]["storage"] = ("saved settings image (persistent)" if "stats" not in features
                                       else "RAM (live only; no cave room in the stats build)")
        d = dict(dp.DEFAULTS, **DB_DEFAULTS)
        spec["debounce"] = {"defaults": {n: ("stock" if v == dp.STOCK else "panel" if v == dp.PANEL else v)
                                         for n, v in d.items()},
                            "storage": "saved settings image tail 0x%08X..0x%08X (flash 0x1A728A..): pre, post, "
                                       "plock, relock, flags (bit0 hyper-fps, bit1 lock off), lock lead/4; persisted "
                                       "by the firmware's own save (0x%08X with 8)" % (dp.IMG_DB, dp.IMG_DB + 5, dp.SAVE),
                            "getters": ["0x%08X" % g for g in dp.GETTERS],
                            "commands": "GET group 1 cmd 0x96 length 3: [7]=0xC0..0xC3 set pre/post/plock/relock to "
                                        "[8] (0 default, 1..254 = ms+1, 255 stock), 0xC8 query; reply 12 bytes: raw[4] "
                                        "effective ms[4] stock ms[4]"}
    if "stats" in features:
        spec["stats"] = {"version": 2, "ram": "0x%08X" % STATS, "length": STATS_LEN, "page": PAGE,
                         "fields": FIELDS, "functions": {k: "0x%08X" % v for k, v in addrs.items()},
                         "read": "GET group 1 cmd 0x96 length 2: [6]=profile [7]=page 0..11 -> 16 bytes",
                         "reset": "GET group 1 cmd 0x96 length 2: [7]=0xFF; 0xFE/0xFD counting on/off"}
    spec["edits"] = all_edits
    # sensor-script write-log differences, counted over the scripts that can still run
    import verify_patch as vp
    img = bytearray(stock)
    for e in all_edits:
        o = int(e["address"], 16) - IMAGE_BASE
        nb = bytes.fromhex(e["new_bytes"]); img[o:o + len(nb)] = nb
    ls = vp.emu_logs(IMAGE_BASE, stock, ("copy1", "copy3"))
    lp = vp.emu_logs(IMAGE_BASE, bytes(img), ("copy1", "copy3"))
    spec["expected_write_log_differences"] = sum(x != y for k in ls for x, y in zip(ls[k], lp[k]))
    out = a.output or os.path.join(HERE, f"patch_spec_{name}.json")
    with open(out, "w") as f:
        json.dump(spec, f, indent=1); f.write("\n")
    print(f"wrote {out}: {len(all_edits)} edits ({dropped} base edits inside the retired scripts dropped), "
          f"{spec['byte_count']} bytes; cave used " + ", ".join(f"{len(c)} at 0x{a:08X}" for a, c in build_cave(features)[0])
          + "; "
          f"expected write-log differences {spec['expected_write_log_differences']}")
    return spec


# ------------------------------------------------------------------ emulation checker
STRAY = []                          # (pc, address, size) of cave writes outside the allowed RAM
IMG_TAIL = 0x2300677A               # debounce_patch.IMG_DB: the 6 free bytes after the settings image CRC


_CHK_AUTO = [False]                 # the build under test is the dynamic-lead build: tracking and the dynamic lead are on at power-up


def set_flags(e, track_off=False, auto_off=False):
    """Dynamic-lead build: the two switch bits (set = off) in the saved lead byte; the lead bits are kept."""
    b = e.uc.mem_read(IMG_TAIL + 5, 1)[0]
    e.uc.mem_write(IMG_TAIL + 5, bytes([(b & LEAD_MASK) | (F_TRACK_OFF if track_off else 0) | (F_AUTO_OFF if auto_off else 0)]))


def base_mode(e, track=False):
    """Put an emulator in the plain lock mode of the build under test: tracking `track`, dynamic lead off."""
    if _CHK_AUTO[0]:
        set_flags(e, not track, True)
    else:
        e.uc.mem_write(STATS + TRACKB, bytes([int(bool(track))]))


_CHK_PERSIST = [False]              # the build under test keeps its lock settings in the saved image (the RAM store is unused)


def set_lock(e, on, lead_us):
    """Put lock on/off and lead into both stores (RAM block for LOCK/STATS builds, saved image for DB builds)."""
    if not _CHK_PERSIST[0]:
        e.uc.mem_write(STATS + LOCK, bytes([0 if on else 1]))
        e.uc.mem_write(STATS + LEAD, struct.pack("<H", lead_us))
    flags = e.uc.mem_read(IMG_TAIL + 4, 1)[0]
    e.uc.mem_write(IMG_TAIL + 4, bytes([(flags & ~2) | (0 if on else 2)]))
    e.uc.mem_write(IMG_TAIL + 5, bytes([lead_us // 4]))


def get_lock(e, persist):
    """(off byte 0/1, lead us as stored, 0 = default)."""
    if persist:
        return (e.uc.mem_read(IMG_TAIL + 4, 1)[0] >> 1) & 1, e.uc.mem_read(IMG_TAIL + 5, 1)[0] * 4
    return e.uc.mem_read(STATS + LOCK, 1)[0], struct.unpack("<H", bytes(e.uc.mem_read(STATS + LEAD, 2)))[0]


class Emu:
    """Run one function in Unicorn with every call outside `allow` stubbed and logged."""

    def __init__(self, img, enabled=True):
        from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_CODE
        self.uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        self.uc.mem_map(IMAGE_BASE, (len(img) + 0xFFFF) & ~0xFFFF)
        self.uc.mem_write(IMAGE_BASE, img)
        self.uc.mem_map(0x23000000, 0x40000)
        self.uc.mem_map(0x53000000, 0x100000)            # radio-domain peripherals (event registers)
        self.uc.mem_map(0x5F900000, 0x100000)            # global peripherals (report timer)
        self.uc.mem_write(STATS + CTRL, bytes([1 if enabled else 0]))
        set_lock(self, False, 0)                              # lock off unless a test turns it on
        self.effect = {}
        self.calls = []
        self.ret = {}
        self.uc.hook_add(UC_HOOK_CODE, self._hook)
        self.stubs = set()
        self.ends = set()
        self.timer(0)
        from unicorn import UC_HOOK_MEM_WRITE
        from unicorn.arm_const import UC_ARM_REG_PC

        def guard(uc, acc, addr, size, val, _):
            pc = uc.reg_read(UC_ARM_REG_PC)
            if not in_cave(pc):
                return
            ok = (STATS <= addr and addr + size <= STATS_END) or 0x23020000 <= addr < 0x23040000 \
                or (IMG_TAIL <= addr and addr + size <= IMG_TAIL + 6) \
                or 0x23009CE4 <= addr < 0x23009CE4 + 64
            if not ok:
                STRAY.append((pc, addr, size))
        self.uc.hook_add(UC_HOOK_MEM_WRITE, guard, begin=0x23000000, end=0x2303FFFF)

    def timer(self, count, delay=0):
        """Report-timer model: TASKS_CAPTURE[3] makes CC[3] = `count` visible after `delay` reads of CC[3]
        (None: the capture never lands); writes to TASKS_CLEAR are counted in self.clears."""
        from unicorn import UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE
        self.t_count, self.t_delay, self.t_pending, self.clears, self.captures = count, delay, None, 0, 0
        if getattr(self, "_t_hooked", False):
            return
        self._t_hooked = True

        def wr(uc, acc, addr, size, val, _):
            if addr == REPORT_TIMER + 0x04C and val:
                self.captures += 1
                self.t_pending = self.t_delay
            elif addr == REPORT_TIMER + 0x00C and val:
                self.clears += 1

        def rd(uc, acc, addr, size, val, _):
            if self.t_pending is None:
                return
            if self.t_pending == 0:
                uc.mem_write(REPORT_TIMER + 0x54C, struct.pack("<I", self.t_count & 0xFFFFFFFF))
                self.t_pending = None
            else:
                self.t_pending -= 1
        self.uc.hook_add(UC_HOOK_MEM_WRITE, wr, begin=REPORT_TIMER, end=REPORT_TIMER + 0x0FF)
        self.uc.hook_add(UC_HOOK_MEM_READ, rd, begin=REPORT_TIMER + 0x54C, end=REPORT_TIMER + 0x54F)

    def stub(self, addr, ret=0):
        self.stubs.add(addr); self.ret[addr] = ret

    def end(self, addr):
        """Reached by a plain branch: record and stop."""
        self.ends.add(addr)

    def _hook(self, uc, address, size, _):
        from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_LR, UC_ARM_REG_PC
        if address in self.ends:
            self.calls.append((address, uc.reg_read(UC_ARM_REG_R0), uc.reg_read(UC_ARM_REG_R1)))
            uc.emu_stop(); return
        if address in self.stubs:
            r0 = uc.reg_read(UC_ARM_REG_R0); r1 = uc.reg_read(UC_ARM_REG_R1)
            self.calls.append((address, r0, r1))
            if address in self.effect:
                self.effect[address](uc)
            uc.reg_write(UC_ARM_REG_R0, self.ret[address])
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

    def run(self, entry, regs=None, ram=None, count=20000):
        from unicorn.arm_const import UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_R0
        import unicorn.arm_const as C
        for a, b in (ram or {}).items():
            self.uc.mem_write(a, b)
        for r, v in (regs or {}).items():
            self.uc.reg_write(getattr(C, "UC_ARM_REG_" + r.upper()), v)
        self.uc.reg_write(UC_ARM_REG_SP, 0x23030000)
        self.uc.reg_write(UC_ARM_REG_LR, 0x23038001)
        self.uc.emu_start(entry | 1, 0x23038000, count=count)
        return self.uc.reg_read(UC_ARM_REG_R0)

    def ram(self, a=0x23000000, n=0x10000):
        return bytes(self.uc.mem_read(a, n))


def lock_sim(pat, F, counting=0, out=print, slots=6000):
    """Closed loop: run the patched radio wrapper at every slot end of a simulated timeline.
    Model: the read timer ticks every CC0 us (compare + clear; a CC0 written at or behind the count is a missed
    compare, i.e. no reads until a TASKS_CLEAR), each tick reads the sensor and, when the mouse moves, queues a
    report 40 us later; at a slot end in state 8 the firmware builds a frame from the oldest queued report
    (state 4) and an ACK in the next slot returns it to 8 (lost ACK: resent from state 4). The radio clock runs
    `ppm` off the read timer. Checks: no stalls, read rate stays 1/R, the wait from read to frame converges to
    the lead, a compare missed by someone else is rescued within one slot. Returns the number of slots run."""
    import random
    wrad = struct.unpack_from("<I", pat, RADIO_LIT - IMAGE_BASE)[0] & ~1
    total = 0
    # (ticks per ms, lead, radio ppm, ACK loss, lock on)
    configs = ((1, 0, 80, 0.01, 1), (2, 0, -80, 0.01, 1), (4, 0, 40, 0.02, 1), (1, 48, -40, 0.0, 1),
               (2, 200, 60, 0.01, 1), (4, 200, 60, 0.0, 1), (1, 0, 80, 0.01, 0), (2, 0, -80, 0.01, 0))
    for aacb, lead, ppm, loss, lock in configs:
        R = 1000 >> (aacb >> 1)
        P = R / 2 * (1 + ppm * 1e-6)
        L = lead or LEAD_DEFAULT
        locking = lock and L < R // 2
        rng = random.Random(aacb * 7919 + lead * 31 + ppm)
        e = Emu(pat, counting)
        set_lock(e, lock, lead)
        base_mode(e)
        e.uc.mem_write(RSTATE + 1, bytes([1, 1]))
        e.uc.mem_write(AE8A_DIV, b"\x01"); e.uc.mem_write(AACB_TPMS, bytes([aacb]))
        e.uc.mem_write(TIMER020_CC6, struct.pack("<I", 1))
        e.uc.mem_write(REPORT_TIMER + 0x540, struct.pack("<I", R))
        st = {"post": 8}
        e.stub(RADIO_TIMER_ISR & ~1)
        e.effect[RADIO_TIMER_ISR & ~1] = lambda uc: uc.mem_write(RSTATE + 0x186, bytes([st["post"]]))
        t_clear, missed = -rng.uniform(0, R), False          # random starting phase
        reads, queue, ages = [], [], []
        state, faults, stalls = 8, 0, 0
        fault_at = {slots // 2} if lock else set()
        for k in range(slots):
            t = (k + 1) * P
            cc0 = struct.unpack("<I", e.ram(REPORT_TIMER + 0x540, 4))[0]
            while not missed and t_clear + cc0 <= t:
                tk = t_clear + cc0
                reads.append(tk)
                if not (slots // 3 <= k < slots // 3 + 300) and rng.random() > 0.2:   # pauses and still reads
                    queue.append((tk + 40, tk))
                t_clear = tk
            c = int(t - t_clear)
            if k in fault_at:                                  # someone else leaves CC0 behind the count
                e.uc.mem_write(REPORT_TIMER + 0x540, struct.pack("<I", max(1, c - 5)))
                cc0, missed, faults = max(1, c - 5), True, faults + 1
            ready = [q for q in queue if q[0] <= t]
            pre = state
            item = None
            if pre == 8 and ready:
                item = ready[0]; queue.remove(item); post = 4
            else:
                post = 4 if pre == 4 else 8
            st["post"] = post
            e.uc.mem_write(RSTATE + 0x186, bytes([pre]))
            e.uc.mem_write(Q2 + 1, bytes([0 if ready else 1]))
            e.timer(c, delay=1)
            e.calls.clear()
            e.run(wrad, regs={"r0": 0})
            new = struct.unpack("<I", e.ram(REPORT_TIMER + 0x540, 4))[0]
            if e.clears:
                t_clear, missed = t, False
            elif new != cc0 and new <= c:
                stalls += 1; missed = True
            if item:
                ages.append(t - item[1])
            state = (8 if rng.random() >= loss else 4) if post == 4 else 8
        total += slots
        tag = f"lock sim {1000 * aacb // 1} Hz lead {L} ppm {ppm} lock {'on' if lock else 'off'}"
        gaps = [b - a for a, b in zip(reads, reads[1:])]
        span = reads[-1] - reads[0]
        rate_err = (len(reads) - 1) * R / span - 1
        steady = ages[len(ages) // 10:]
        mean = sum(steady) / len(steady)
        p99 = sorted(steady)[int(len(steady) * 0.99)]
        resc = e.ram(STATS + LOCK_RESCUE, 1)[0]
        out(f"  {tag}: read->frame mean {mean:5.1f} us p99 {p99:5.0f} us, max read gap {max(gaps):5.0f} us, "
            f"read rate {rate_err * 100:+.2f}%, rescues {resc}")
        if stalls:
            F(f"{tag}: {stalls} CC0 writes behind the count")
        if max(gaps) > 2.5 * R:
            F(f"{tag}: read gap {max(gaps):.0f} us")
        if abs(rate_err) > 0.02:
            F(f"{tag}: read rate off by {rate_err * 100:.2f}%")
        if lock and resc != faults:
            F(f"{tag}: {resc} rescues for {faults} missed compares")
        if locking and not (L - 2 <= mean <= L + 15):
            F(f"{tag}: read->frame mean {mean:.1f} us, want about the lead {L}")
    return total


def track_sim(pat, F, out=print, counting=0):
    """Closed loop for idle tracking: long motion pauses at +-ppm clock offsets, lock-only against track mode. Same
    timeline model as lock_sim (reads on the read timer, a radio slot end every R/2 on a clock `ppm` off, a frame
    built at the first slot end after a report is queued, state 8 -> 4 -> 8). Motion runs 600 slots, stops for a pause
    of `pause` slots, then resumes. Asserted: no stalled compare, no read gap above 2.5 R, and in track mode the first
    frames after the pause have read->frame within [lead - 4, lead + 25] us even though the clocks drifted apart
    during the pause (lock-only is printed for comparison and is expected to be off by about the drift)."""
    import random
    wrad = struct.unpack_from("<I", pat, RADIO_LIT - IMAGE_BASE)[0] & ~1
    total = 0
    # (ticks per ms, lead, ppm, pause in slots)
    configs = ((1, 0, 80, 4000), (2, 0, -80, 6000), (4, 0, 60, 8000), (1, 48, -60, 4000), (4, 200, 80, 8000))      # the last one: lead >= R/2, the lock stays off
    for aacb, lead, ppm, pause in configs:
        R = 1000 >> (aacb >> 1)
        L = lead or LEAD_DEFAULT
        res = {}
        for track in (0, 1):
            P = R / 2 * (1 + ppm * 1e-6)
            rng = random.Random(aacb * 104729 + lead * 7 + ppm)
            e = Emu(pat, counting)
            set_lock(e, True, lead)
            base_mode(e, track)
            e.uc.mem_write(RSTATE + 1, bytes([1, 1]))
            e.uc.mem_write(AE8A_DIV, b"\x01"); e.uc.mem_write(AACB_TPMS, bytes([aacb]))
            e.uc.mem_write(TIMER020_CC6, struct.pack("<I", 1))
            e.uc.mem_write(REPORT_TIMER + 0x540, struct.pack("<I", R))
            st = {"post": 8}
            e.stub(RADIO_TIMER_ISR & ~1)
            e.effect[RADIO_TIMER_ISR & ~1] = lambda uc: uc.mem_write(RSTATE + 0x186, bytes([st["post"]]))
            t_clear = -rng.uniform(0, R)
            reads, queue, ages, stalls, state = [], [], [], 0, 8
            n_slots = 700 + pause + 120
            first_after = []
            for k in range(n_slots):
                t = (k + 1) * P
                cc0 = struct.unpack("<I", e.ram(REPORT_TIMER + 0x540, 4))[0]
                while t_clear + cc0 <= t:
                    tk = t_clear + cc0
                    reads.append(tk)
                    if k < 600 or k >= 700 + pause:           # motion before and after the pause
                        queue.append((tk + 40, tk))
                    t_clear = tk
                c = int(t - t_clear)
                ready = [q for q in queue if q[0] <= t]
                pre = state
                item = None
                if pre == 8 and ready:
                    item = ready[0]; queue.remove(item); post = 4
                else:
                    post = 4 if pre == 4 else 8
                st["post"] = post
                e.uc.mem_write(RSTATE + 0x186, bytes([pre]))
                e.uc.mem_write(Q2 + 1, bytes([0 if ready else 1]))
                e.timer(c, delay=1)
                e.calls.clear()
                e.run(wrad, regs={"r0": 0})
                new = struct.unpack("<I", e.ram(REPORT_TIMER + 0x540, 4))[0]
                if e.clears:
                    t_clear = t
                elif new != cc0 and new <= c:
                    stalls += 1
                if item:
                    ages.append((k, t - item[1]))
                    if k >= 700 + pause and len(first_after) < 3:
                        first_after.append(t - item[1])
                state = 8                                      # the ACK arrives in the next slot (no loss modelled here)
            total += n_slots
            gaps = [b - a for a, b in zip(reads, reads[1:])]
            res[track] = first_after
            idle_n = e.ram(STATS + IDLE_ADJ, 1)[0]
            tag = f"track sim {1000 * aacb} Hz lead {L} ppm {ppm:+d} pause {pause} slots mode {'track' if track else 'lock '}"
            out(f"  {tag}: first frames after the pause read->frame {[round(x) for x in first_after]} us, "
                f"max read gap {max(gaps):.0f}, idle retimes {idle_n}")
            if stalls:
                F(f"{tag}: {stalls} CC0 writes behind the count")
            if max(gaps) > 2.5 * R:
                F(f"{tag}: read gap {max(gaps):.0f} us")
            if track and L < R // 2 and not all(L - 4 <= x <= L + 25 for x in first_after[:2]):   # lead >= R/2: lock disabled
                F(f"{tag}: first frames after the pause {first_after}, want about the lead {L}")
            if not track and idle_n:
                F(f"{tag}: idle retimes with track mode off")
    return total


def _auto_state(e, alead, gb, adj, off=0):
    e.uc.mem_write(STATS + ALEAD, bytes([alead]))
    e.uc.mem_write(STATS + GB, bytes([gb]))
    e.uc.mem_write(STATS + LOCK_ADJ, struct.pack("<I", adj))
    set_flags(e, False, bool(off))                 # tracking on; the dynamic lead on or off (bit 7 of the saved lead byte)


def auto_cases(pat, F):
    """Auto lead: every decision of the radio wrapper against a reference model, with auto on (the power-up state: lead
    byte 0 = start from the saved lead) and off. A motion build (state 8 -> 4, motion queued) and an idle slot end with
    tracking on, over the lead (not started, a floor, mid, near the ceiling, at the ceiling, above it), the late flag, the
    retime count (so the trial decrease is hit and missed) and phases that are on time, just under and over the late
    threshold, a whole slot late and mid-period. Compared: CC0, the auto bytes, the adjust and idle counters."""
    wrad = struct.unpack_from("<I", pat, RADIO_LIT - IMAGE_BASE)[0] & ~1
    n = 0
    period = 1 << AUTO_PERIOD_BITS
    for aacb in (1, 2, 4):
        R = 1000 >> (aacb >> 1)
        for user in (0, 100):
            for off, alead in ((0, 0), (0, AUTO_FLOOR), (0, AUTO_FLOOR + AUTO_STEP - 1), (0, 80), (0, AUTO_CEIL - AUTO_STEP),
                               (0, AUTO_CEIL), (0, 120), (1, 0)):
                lead = user or LEAD_DEFAULT
                cs = sorted({c for c in (alead, alead + 20, alead + R // 4 - 1, alead + R // 4, alead + R // 4 + 1,
                                         alead + R // 2, alead + R // 2 + 30, R // 3, R - 1, 5, max(1, alead - 10)) if 0 < c < R})
                for gb in (0, 1):
                    for adj0 in (0, period - 1, 5, 2 * period - 1):
                        for kind in ("build", "idle"):
                            for c in cs:
                                e = Emu(pat, 0)
                                e.timer(c, 1)
                                set_lock(e, True, user)
                                _auto_state(e, alead, gb, adj0, off)
                                e.uc.mem_write(STATS + LOCK_LAST, struct.pack("<H", 0))
                                e.uc.mem_write(TIMER020_CC6, struct.pack("<I", 1))
                                e.uc.mem_write(RSTATE + 1, bytes([1, 1]))
                                e.uc.mem_write(RSTATE + 0x186, b"\x08")
                                e.uc.mem_write(Q2 + 1, bytes([0 if kind == "build" else 1]))
                                e.uc.mem_write(AE8A_DIV, b"\x01"); e.uc.mem_write(AACB_TPMS, bytes([aacb]))
                                e.uc.mem_write(REPORT_TIMER + 0x540, struct.pack("<I", R))
                                post = 4 if kind == "build" else 8
                                e.stub(RADIO_TIMER_ISR & ~1)
                                e.effect[RADIO_TIMER_ISR & ~1] = lambda uc, post=post: uc.mem_write(RSTATE + 0x186, bytes([post]))
                                e.run(wrad, regs={"r0": 0})
                                n += 1
                                cc0 = struct.unpack("<I", e.ram(REPORT_TIMER + 0x540, 4))[0]
                                adj = struct.unpack("<I", e.ram(STATS + LOCK_ADJ, 4))[0]
                                got = (cc0, e.ram(STATS + ALEAD, 1)[0], e.ram(STATS + GB, 1)[0], adj, e.ram(STATS + IDLE_ADJ, 1)[0],
                                       e.ram(IMG_TAIL + 5, 1)[0] >> 6)
                                # reference
                                w_cc0, w_a, w_gb, w_adj, w_idle = R, alead, gb, adj0, 0
                                if kind == "build" and alead:
                                    if c - alead >= R // 4:                             # one slot late
                                        if gb == 0:
                                            w_gb = 1
                                        else:
                                            w_gb = 0
                                            if alead + AUTO_STEP <= AUTO_CEIL:
                                                w_a = alead + AUTO_STEP
                                    else:                                               # on time
                                        w_gb = 0
                                        if (adj0 + 1) % period == 0 and alead >= AUTO_FLOOR + AUTO_STEP:
                                            w_a = alead - AUTO_STEP
                                if not off and not w_a and (kind == "build" or R - c >= IDLE_MIN_REMAIN):
                                    w_a = lead                                          # started from the saved lead (at the first lookup)
                                L = lead if off else w_a
                                if kind == "build":
                                    if L < R // 2:
                                        w_cc0, w_adj = c + R - L, adj0 + 1
                                else:
                                    rem = R - c
                                    half = R // 2
                                    if rem >= IDLE_MIN_REMAIN and L < half:
                                        t = (rem + L) % half
                                        new = None
                                        if t <= half // 2:
                                            if t >= IDLE_DEADBAND:
                                                new = rem - t if rem - t >= IDLE_MIN_REMAIN else rem + half - t
                                        elif half - t >= IDLE_DEADBAND:
                                            new = rem + half - t
                                        if new is not None:
                                            w_cc0, w_idle = c + new, 1
                                want = (w_cc0, w_a, w_gb, w_adj, w_idle, off << 1)
                                if got != want:
                                    F(f"auto {kind} aacb={aacb} user={user} off={off} lead={alead} gb={gb} adj={adj0} c={c}: "
                                      f"got cc0/lead/gb/adj/idle/off {got} want {want}")
                                if cc0 != R and cc0 <= c:
                                    F(f"auto {kind} c={c}: CC0 {cc0} at or behind the count")
    return n


def auto_sim(pat, F, out=print):
    """Closed loop for the auto lead. Same timeline model as lock_sim, but a report becomes available to the radio
    `delay` us after the read (the read-to-queue path), a lost ACK now and then, and the radio clock `ppm` off. A frame
    is late when the read missed its slot end. Asserted: no stalled compare, no read gap above 2.5 R, the lead stays inside
    [AUTO_FLOOR, AUTO_CEIL], and
      * path slower than the starting lead: the lead climbs until the late frames stop (final lead within one step
        of the path delay or higher, and under 1 % late frames in the last third),
      * path faster than the starting lead: the lead steps down at the trial builds, never below the floor,
        and the late share stays small."""
    import random
    wrad = struct.unpack_from("<I", pat, RADIO_LIT - IMAGE_BASE)[0] & ~1
    total = 0
    # (ticks per ms, starting lead (0 = default), path delay us, ppm, slots)
    configs = ((1, 0, 100, 80, 9000), (2, 0, 90, -80, 9000), (4, 0, 100, 60, 9000), (1, 48, 70, -40, 9000),
               (2, 0, 40, 60, 24000), (4, 0, 60, -60, 24000), (1, 0, 160, 40, 9000))
    for aacb, start, D, ppm, slots in configs:
        R = 1000 >> (aacb >> 1)
        P = R / 2 * (1 + ppm * 1e-6)
        L0 = start or LEAD_DEFAULT
        rng = random.Random(aacb * 1291 + D * 7 + ppm)
        e = Emu(pat, 0)
        set_lock(e, True, start)
        set_flags(e, False, False)                                 # both on, as after power-up (lead taken from the saved lead)
        e.uc.mem_write(RSTATE + 1, bytes([1, 1]))
        e.uc.mem_write(AE8A_DIV, b"\x01"); e.uc.mem_write(AACB_TPMS, bytes([aacb]))
        e.uc.mem_write(TIMER020_CC6, struct.pack("<I", 1))
        e.uc.mem_write(REPORT_TIMER + 0x540, struct.pack("<I", R))
        st = {"post": 8}
        e.stub(RADIO_TIMER_ISR & ~1)
        e.effect[RADIO_TIMER_ISR & ~1] = lambda uc: uc.mem_write(RSTATE + 0x186, bytes([st["post"]]))
        t_clear = -rng.uniform(0, R)
        reads, queue, ages, state, stalls = [], [], [], 8, 0
        leads = []
        for k in range(slots):
            t = (k + 1) * P
            cc0 = struct.unpack("<I", e.ram(REPORT_TIMER + 0x540, 4))[0]
            while t_clear + cc0 <= t:
                tk = t_clear + cc0
                reads.append(tk)
                queue.append((tk + D, tk))
                t_clear = tk
            c = int(t - t_clear)
            ready = [q for q in queue if q[0] <= t]
            pre = state
            item = None
            if pre == 8 and ready:
                item = ready[0]; queue.remove(item); post = 4
            else:
                post = 4 if pre == 4 else 8
            st["post"] = post
            e.uc.mem_write(RSTATE + 0x186, bytes([pre]))
            e.uc.mem_write(Q2 + 1, bytes([0 if ready else 1]))
            e.timer(c, delay=1)
            e.calls.clear()
            e.run(wrad, regs={"r0": 0})
            new = struct.unpack("<I", e.ram(REPORT_TIMER + 0x540, 4))[0]
            if e.clears:
                t_clear = t
            elif new != cc0 and new <= c:
                stalls += 1
            if item:
                ages.append(t - item[1])
                leads.append(e.ram(STATS + ALEAD, 1)[0])
            state = (8 if rng.random() >= 0.01 else 4) if post == 4 else 8
        total += slots
        gaps = [b - a for a, b in zip(reads, reads[1:])]
        final = e.ram(STATS + ALEAD, 1)[0]
        third = len(ages) * 2 // 3
        late = sum(1 for x in ages[third:] if x > D + R / 4) / max(1, len(ages) - third)
        tag = f"auto sim {1000 * aacb} Hz start {L0} path {D} ppm {ppm:+d}"
        out(f"  {tag}: final lead {final} us (min {min(leads)} max {max(leads)}), late frames in the last third {100 * late:.1f} %, "
            f"mean age {sum(ages[third:]) / max(1, len(ages) - third):.0f} us, max read gap {max(gaps):.0f}")
        if stalls:
            F(f"{tag}: {stalls} CC0 writes behind the count")
        if max(gaps) > 2.5 * R:
            F(f"{tag}: read gap {max(gaps):.0f} us")
        if not (AUTO_FLOOR <= min(leads) and max(leads) <= AUTO_CEIL):
            F(f"{tag}: lead left [{AUTO_FLOOR}, {AUTO_CEIL}]: {min(leads)}..{max(leads)}")
        if D > L0 and D <= AUTO_CEIL - AUTO_STEP:
            if final < D - AUTO_STEP or late > 0.01:
                F(f"{tag}: lead {final} did not reach the path delay (late {100 * late:.1f} %)")
        if D < L0 - 2 * AUTO_STEP and slots > 20000 and final > L0 - AUTO_STEP:
            F(f"{tag}: lead {final} did not step down from {L0}")
        if late > 0.05 and D < AUTO_CEIL:
            F(f"{tag}: {100 * late:.1f} % late frames")
    return total


def cmd_check(a):
    stock, pat = load_image(a.stock), load_image(a.patched)
    fails = []
    F = fails.append
    rd = lambda img, x: struct.unpack_from("<I", img, x - IMAGE_BASE)[0]
    S0 = STATS - 0x23000000
    ZERO = {n: 0 for n in FIELDS}

    def counters(e):
        b = e.ram(STATS, STATS_LEN)
        return {n: struct.unpack_from("<I", b, OFF[n])[0] for n in FIELDS if n != "enabled"}

    def strip(r):
        return r[:S0] + r[S0 + STATS_LEN:]

    def quiet(c):                       # counting off: nothing may move
        return all(v == 0 for v in c.values())

    stats = rd(pat, 0x0E086494) != rd(stock, 0x0E086494)
    lock = rd(pat, RADIO_LIT) != rd(stock, RADIO_LIT)
    import debounce_patch as dp
    db = dp.present(stock, pat)
    persist = db and not stats                  # where the lock keeps on/off and lead (see cave_functions)
    _CHK_PERSIST[0] = persist
    feats = tuple(x for x, y in (("stats", stats), ("lock", lock), ("db", db)) if y)
    track = auto = False
    if lock and db and not stats:
        for extra in (("track", "auto"), ("track",)):
            want_cave = build_cave(feats + extra)[0]
            if all(pat[a0 - IMAGE_BASE:a0 - IMAGE_BASE + len(c0)] == c0 for a0, c0 in want_cave):
                track, auto = True, "auto" in extra
                break
        build_cave(feats)                       # leave the module state as it was
    _CHK_AUTO[0] = auto

    def stats_checks():
        # 1. per-tick op: every combination of the gating state, both images, counting on and off
        tick_s, tick_p = rd(stock, 0x0E086494) & ~1, rd(pat, 0x0E086494) & ~1
        ext = [BURST, 0x0E08334E, 0x0E07CC54, 0x0E07C7D8, 0x0E07C7CC]
        noargs = {0x0E06CC88, 0x0E06BC70, 0x0E07CC54}       # take no arguments: leftover r0/r1 not compared
        mask = lambda cl: [(x, None, None) if x in noargs else (x, r0, r1) for x, r0, r1 in cl]
        n = 0
        for en in (1, 0):
            for bd2d in (0, 1):
                for busy in (0, 1):
                    for bd2c in (0, 1):
                        for bd23 in (0, 1):
                            for bd22 in (0xB7, 0xBF, 0x37, 0x00):
                                for a964 in (0, 2, 3):
                                    for burst_ok in (0, 1):
                                        ram = {BD2D: bytes([bd2d]), A8F4: struct.pack("<I", busy),
                                               BD2C: bytes([bd2c]), BD23: bytes([bd23]), BD22: bytes([bd22]),
                                               A964: struct.pack("<H", a964),
                                               0x2300A860: struct.pack("<I", 0x0E06CC89),
                                               0x2300A864: struct.pack("<I", 0x0E06BC71), 0x2300BD1F: b"\x01"}
                                        res = []
                                        for img, entry in ((stock, tick_s), (pat, tick_p)):
                                            e = Emu(img, en)
                                            for x in ext:
                                                e.stub(x, burst_ok if x == BURST else 0)
                                            e.stub(0x0E06CC88); e.stub(0x0E06BC70)
                                            e.run(entry, ram=ram)
                                            res.append(e)
                                        s_, p_ = res
                                        n += 1
                                        if mask(s_.calls) != mask(p_.calls):
                                            F(f"tick op calls differ {ram}: {s_.calls} vs {p_.calls}")
                                        if strip(s_.ram()) != strip(p_.ram()):
                                            F(f"tick op RAM differs outside the stats block: {ram}")
                                        c = counters(p_)
                                        if not en:
                                            if not quiet(c):
                                                F(f"tick op counted while off: {c}")
                                            continue
                                        ready = bd2d and busy != 1 and not bd2c
                                        good = ready and bd23 != 1 and (bd22 & 0xF7) == 0xB7
                                        exp = dict(ticks=1, not_ready=int(not ready),
                                                   health_skip=int(ready and not good),
                                                   health_trip=int(ready and not good and a964 == 3),
                                                   reads_started=int(good and burst_ok),
                                                   read_start_fail=int(good and not burst_ok))
                                        for k, v in exp.items():
                                            if c[k] != v:
                                                F(f"tick counter {k}={c[k]} want {v} for {ram} burst_ok={burst_ok}")
                                        if ready and not good and c["last_bad_status"] != (bd22 | bd23 << 8):
                                            F(f"last_bad_status {c['last_bad_status']:#x}")
        # 2. decode op
        for en in (1, 0):
            for ok in (0, 1):
                res = []
                for img in (stock, pat):
                    e = Emu(img, en)
                    for x in (0x0E08334E, 0x0E07B370):
                        e.stub(x)
                    sample = 0x23020000
                    e.run(rd(img, 0x0E086498) & ~1, regs={"r0": sample, "r1": ok},
                          ram={sample: bytes([0xA0, 0xB7, 5, 0, 7, 0]), 0x2300BD2D: b"\x01",
                               0x2300A868: struct.pack("<I", 0x0E0705F9)})
                    res.append(e)
                if res[0].calls != res[1].calls or strip(res[0].ram()) != strip(res[1].ram()):
                    F(f"decode op differs (ok={ok}, on={en})")
                c = counters(res[1])
                want = ((1, 0) if ok else (0, 1)) if en else (0, 0)
                if (c["spi_ok"], c["spi_bad"]) != want:
                    F(f"spi counters {c['spi_ok']},{c['spi_bad']} for ok={ok} on={en}")
        # 3. send, re-init, script and motion-callback wrappers: run the hook site's callee
        for en in (1, 0):
            for ret in (1, 0, 6):
                e = Emu(pat, en); e.stub(SEND, ret)
                r0 = e.run(_bl_target(pat, 0x0E0706B6), regs={"r0": 9, "r1": 0x23020000})
                c = counters(e)
                want = ((1, 0) if ret == 1 else (0, 1)) if en else (0, 0)
                if r0 != ret or e.calls != [(SEND, 9, 0x23020000)] or (c["tx_queued"], c["tx_full"]) != want:
                    F(f"send wrapper ret={ret} on={en}: r0={r0} calls={e.calls} {c}")
            e = Emu(pat, en); e.stub(REINIT); e.run(_bl_target(pat, 0x0E07D1FE))
            if len(e.calls) != 1 or e.calls[0][0] != REINIT or counters(e)["reinit"] != en:
                F(f"reinit wrapper on={en}: {e.calls} {counters(e)}")
            for site, s_ in ((0x0E07D01E, "B"), (0x0E07D02C, "C"), (0x0E07D032, "D"), (0x0E07D060, "copy2")):
                e = Emu(pat, en); e.stub(SCRIPT[s_]); e.run(_bl_target(pat, site))
                if len(e.calls) != 1 or e.calls[0][0] != SCRIPT[s_] or counters(e)["script_" + s_] != en:
                    F(f"script wrapper {s_} on={en}: {e.calls}")
            for flag in (0, 1):
                lit = rd(pat, 0x0E070934) & ~1
                if lit != rd(pat, 0x0E070990) & ~1:
                    F("motion callback literals differ")
                e = Emu(pat, en); e.stub(MOTION_CB)
                e.uc.mem_write(0x23020000, bytes([flag, 0, 1, 0, 1, 0]))
                e.run(lit, regs={"r0": 0x23020000})
                c = counters(e)
                if len(e.calls) != 1 or e.calls[0][:2] != (MOTION_CB, 0x23020000) or c["samples"] != en \
                        or c["samples_motion"] != (flag and en):
                    F(f"motion wrapper flag={flag} on={en}: {e.calls} {c}")
        # 4. radio timer ISR wrapper
        wrad = rd(pat, RADIO_LIT) & ~1
        if rd(stock, RADIO_LIT) != RADIO_TIMER_ISR:
            F("stock radio ISR literal is not 0x23003231")
        nr = 0
        for en in (1, 0):
            for pending in (0, 1):
                for active in (0, 1):
                    for pre in (8, 6, 4, 2):
                        for post in (4, 6, 8):
                            for conn_pre, conn_post in ((1, 1), (0, 1), (1, 0), (0, 0)):
                                for hop, last_post in ((0, 4), (1, 4), (0, 8), (1, 8)):
                                    e = Emu(pat, en)
                                    e.uc.mem_write(STATS + OFF["last_post"], bytes([last_post]))
                                    e.uc.mem_write(TIMER020_CC6, struct.pack("<I", pending))
                                    e.uc.mem_write(RSTATE + 1, bytes([conn_pre, active]))
                                    e.uc.mem_write(RSTATE + 0x186, bytes([pre]))
                                    e.uc.mem_write(HOPIDX, b"\x02")
                                    e.uc.mem_write(LINKQ, b"\x5f")
                                    e.uc.mem_write(STATS + OFF["miss_run"], struct.pack("<I", 2))
                                    e.uc.mem_write(STATS + OFF["max_miss_run"], struct.pack("<I", 2))
                                    e.timer(300, delay=2)                                          # captured phase -> bin 2
                                    e.uc.mem_write(REPORT_TIMER + 0x540, struct.pack("<I", 1000))  # report period

                                    def eff(uc, post=post, conn_post=conn_post, hop=hop):
                                        uc.mem_write(RSTATE + 0x186, bytes([post]))
                                        uc.mem_write(RSTATE + 1, bytes([conn_post]))
                                        if hop:
                                            uc.mem_write(HOPIDX, b"\x03")
                                    e.stub(RADIO_TIMER_ISR & ~1); e.effect[RADIO_TIMER_ISR & ~1] = eff
                                    e.run(wrad, regs={"r0": 0})
                                    nr += 1
                                    if len(e.calls) != 1 or e.calls[0][:2] != (RADIO_TIMER_ISR & ~1, 0):
                                        F(f"radio wrapper must call the ISR once with r0=0: {e.calls}")
                                    c = counters(e)
                                    if not en:
                                        c2 = dict(c); c2["miss_run"] -= 2; c2["max_miss_run"] -= 2
                                        c2["last_post"] -= last_post
                                        if not quiet(c2) or e.ram(STATS + PH, 48) != bytes(48):
                                            F(f"radio wrapper counted while off: {c}")
                                        continue
                                    slot = bool(pending and active)
                                    miss = slot and pre in (6, 4) and bool(conn_pre)
                                    acked = slot and pre == 8 and last_post == 4
                                    exp = dict(slot_ends=int(slot), acked=int(acked),
                                               tx_attempts=int(slot and post == 4),
                                               idle_slots=int(slot and pre == 8 and post != 4),
                                               no_ack=int(miss), hops=int(bool(pending) and bool(hop)),
                                               link_up=int(conn_post == 1), link_lost=0, link_quality=0x5f,
                                               last_post=(post if slot else last_post),
                                               miss_run=(0 if acked else 3 if miss else 2),
                                               max_miss_run=(3 if miss else 2))
                                    ph = struct.unpack("<12I", e.ram(STATS + PH, 48))
                                    newf = slot and pre == 8 and post == 4
                                    want_ph = (1, 300, 300, 1000, 0, 0, 1, 0, 0, 0, 0, 0) if newf else (0,) * 12
                                    if ph != want_ph or e.captures != int(newf):
                                        F(f"phase stats {ph} for pre={pre} post={post} slot={slot}")
                                    for k, v in exp.items():
                                        if c[k] != v:
                                            F(f"radio {k}={c[k]} want {v}: on={en} pending={pending} active={active} "
                                              f"pre={pre} post={post} conn={conn_pre}->{conn_post} hop={hop}")
        # link_lost: last_conn 1 -> 0
        e = Emu(pat); e.uc.mem_write(STATS + OFF["last_conn"], b"\x01"); e.uc.mem_write(RSTATE + 1, b"\x00")
        e.stub(RADIO_TIMER_ISR & ~1); e.run(wrad, regs={"r0": 0})
        if counters(e)["link_lost"] != 1 or counters(e)["link_up"] != 0:
            F(f"link_lost not counted: {counters(e)}")
        return n, nr

    n = nr = 0
    if stats:
        n, nr = stats_checks()
    nl = nsim = 0
    if lock:
        # 4b. phase lock: every CC0 decision against a reference model, with captures that land late or never
        wrad = rd(pat, RADIO_LIT) & ~1
        nl = 0
        rates = ((1, 1), (2, 1), (4, 1), (8, 1), (1, 2), (3, 1))
        events = ((8, 4, 1, 1, 0), (8, 4, 0, 1, 0), (6, 4, 1, 1, 0), (8, 8, 1, 1, 0), (8, 4, 1, 0, 0))
        if track:                  # (pre, post, queue non-empty, slot end pending, track mode)
            events += tuple((8, 8, 0, 1, 1) for _ in range(1)) + ((8, 8, 0, 1, 0), (8, 4, 0, 1, 1), (4, 8, 0, 1, 1),
                                                                  (6, 8, 0, 1, 1), (8, 8, 1, 1, 1), (8, 8, 0, 0, 1),
                                                                  (8, 4, 1, 1, 1))
        # link not up: no capture, no write, no count (pairing / reconnect must run as stock)
        for conn_pre, conn_post, active in ((0, 0, 1), (0, 1, 1), (1, 0, 1), (1, 1, 0), (0, 0, 0)):
            for aacb in (1, 2, 4):
                e = Emu(pat, 0)
                e.timer(100, None)                                   # a capture that never lands would cost most
                set_lock(e, True, 0)
                e.uc.mem_write(TIMER020_CC6, struct.pack("<I", 1))
                e.uc.mem_write(RSTATE + 1, bytes([conn_pre, active]))
                e.uc.mem_write(RSTATE + 0x186, b"\x08")
                e.uc.mem_write(Q2 + 1, b"\x00")
                e.uc.mem_write(AE8A_DIV, b"\x01"); e.uc.mem_write(AACB_TPMS, bytes([aacb]))
                e.uc.mem_write(REPORT_TIMER + 0x540, struct.pack("<I", 50))     # even with CC0 behind the count

                def eff(uc, conn_post=conn_post):
                    uc.mem_write(RSTATE + 0x186, b"\x04"); uc.mem_write(RSTATE + 1, bytes([conn_post]))
                e.stub(RADIO_TIMER_ISR & ~1); e.effect[RADIO_TIMER_ISR & ~1] = eff
                e.run(wrad, regs={"r0": 0})
                nl += 1
                if e.captures or e.clears or e.ram(REPORT_TIMER + 0x540, 4) != struct.pack("<I", 50) \
                        or e.ram(STATS + LOCK_ADJ, 12) != bytes(12):
                    F(f"lock acted with the link down (conn {conn_pre}->{conn_post}, active {active}): "
                      f"captures {e.captures} clears {e.clears}")
        for counting in (0, 1):
            for lock in (0, 1):
                for aacb, div in rates:
                    R = {1: 1000, 2: 500, 4: 250}.get(aacb) if div == 1 else None
                    Rm = R or 1000
                    # (count, CC0 before, count at the previous slot end): mid-period, just ticked, ticked out of an
                    # adjusted period, inside an adjusted period, compare missed, count = CC0, restore boundary
                    states = ((Rm // 3, Rm, Rm // 10), (Rm // 10, Rm, Rm - 20), (Rm // 10, Rm + Rm // 2, Rm + 100),
                              (Rm + 100, Rm + Rm // 2, Rm // 2), (Rm + 30, Rm, Rm // 2), (Rm, Rm, Rm // 2),
                              (Rm // 2, Rm, Rm - 1))
                    if track:           # phase errors at the dead band and at the shorten/lengthen switch (R=1000, lead 80)
                        states += tuple((c_, Rm, Rm // 10) for c_ in (576, 577, 583, 584, 330, 331, 332, 333, 340, 950, 990))
                    for pre, post, qnonempty, pending, trk in events:
                        for c, cc0_0, last0 in states:
                            for lead in (0, 64, 252 if auto else 400):
                                for delay in ((0, 3, None) if (aacb, div) == (1, 1) else (1,)):
                                    e = Emu(pat, counting)
                                    e.timer(c, delay)
                                    set_lock(e, lock, lead)
                                    e.uc.mem_write(STATS + LOCK_LAST, struct.pack("<H", last0))
                                    base_mode(e, trk)
                                    e.uc.mem_write(TIMER020_CC6, struct.pack("<I", pending))
                                    e.uc.mem_write(RSTATE + 1, bytes([1, 1]))
                                    e.uc.mem_write(RSTATE + 0x186, bytes([pre]))
                                    e.uc.mem_write(Q2 + 1, bytes([0 if qnonempty else 1]))
                                    e.uc.mem_write(AE8A_DIV, bytes([div])); e.uc.mem_write(AACB_TPMS, bytes([aacb]))
                                    e.uc.mem_write(REPORT_TIMER + 0x540, struct.pack("<I", cc0_0))

                                    def eff(uc, post=post):
                                        uc.mem_write(RSTATE + 0x186, bytes([post]))
                                    e.stub(RADIO_TIMER_ISR & ~1); e.effect[RADIO_TIMER_ISR & ~1] = eff
                                    e.run(wrad, regs={"r0": 0})
                                    nl += 1
                                    if len(e.calls) != 1 or e.calls[0][:2] != (RADIO_TIMER_ISR & ~1, 0):
                                        F(f"lock: ISR must run once with r0=0: {e.calls}")
                                    cc0 = struct.unpack("<I", e.ram(REPORT_TIMER + 0x540, 4))[0]
                                    adj, skip = struct.unpack("<II", e.ram(STATS + LOCK_ADJ, 8))
                                    last, resc = struct.unpack("<HB", e.ram(STATS + LOCK_LAST, 3))
                                    idle = e.ram(STATS + IDLE_ADJ, 1)[0]
                                    got = (cc0, e.clears, adj, skip, resc, last, idle)
                                    # reference
                                    w_cc0, w_clr, w_adj, w_skip, w_resc, w_last, w_idle = cc0_0, 0, 0, 0, 0, last0, 0
                                    if lock and pending and R is not None:
                                        if delay is None:
                                            w_skip = 1
                                        elif c > cc0_0:
                                            w_cc0, w_clr, w_resc, w_last = R, 1, 1, 0
                                        else:
                                            w_last = c
                                            if c < last0 and c < R // 2:
                                                w_cc0 = R
                                            if qnonempty and pre == 8 and post == 4:
                                                L = lead or LEAD_DEFAULT
                                                if L >= R // 2:
                                                    w_skip = 1
                                                else:
                                                    w_cc0, w_adj = c + R - L, 1
                                            elif track and trk and not qnonempty and pre == 8 and post == 8:
                                                rem = w_cc0 - c                    # idle tracking (see _idle_block)
                                                L = lead or LEAD_DEFAULT
                                                half = R // 2
                                                if rem >= IDLE_MIN_REMAIN and L < half:
                                                    t = (rem + L) % half
                                                    new = None
                                                    if t <= half // 2:
                                                        if t >= IDLE_DEADBAND:
                                                            new = rem - t if rem - t >= IDLE_MIN_REMAIN else rem + half - t
                                                    elif half - t >= IDLE_DEADBAND:
                                                        new = rem + half - t
                                                    if new is not None:
                                                        w_cc0, w_idle = c + new, 1
                                    want = (w_cc0, w_clr, w_adj, w_skip, w_resc, w_last, w_idle)
                                    tag = (f"lock aacb={aacb} div={div} pre={pre} post={post} q={qnonempty} pend={pending} "
                                           f"c={c} cc0={cc0_0} last={last0} lead={lead} delay={delay} lock={lock}")
                                    if got != want:
                                        F(f"{tag}: got cc0/clear/adj/skip/rescue/last/idle {got} want {want} trk={trk}")
                                    if cc0 != cc0_0 and not e.clears and cc0 <= c:
                                        F(f"{tag}: CC0 {cc0} written at or behind the count {c} (reads would stop)")
                                    if delay is not None and lock and pending and R and not e.captures:      # (counting adds a phase capture)
                                        F(f"{tag}: {e.captures} captures")
                                    if not counting and any(counters(e).values()):
                                        F(f"lock with counting off moved counters: {counters(e)}")
        # 4c. closed loop: the real wrapper at every slot end against a timeline model of the read timer and the radio
        nsim = lock_sim(pat, F, counting=int(stats))
        if track:
            nsim += track_sim(pat, F, counting=int(stats))
        if auto:
            nl += auto_cases(pat, F)
            nsim += auto_sim(pat, F)
    # 5. GET 0x96: stock reply for length 1; pages, on/off and reset for length 2
    PKT = 0x23009CE4

    def get(img, length, page=0, blob=None, en=1, lock_state=None, lead_byte=None):
        e = Emu(img, en); e.stub(SQUAL_POST); e.end(REPLY_DONE); e.stub(dp.SAVE)
        e.uc.mem_write(SQUAL_BYTE, b"\x5a")
        if blob is not None:
            e.uc.mem_write(STATS, blob)
        if lock_state is not None:
            set_lock(e, *lock_state)
        if lead_byte is not None:
            e.uc.mem_write(IMG_TAIL + 5, bytes([lead_byte]))
        e.uc.mem_write(PKT, bytes([0, 0, 2, length, 1, 0x96, 1, page]))
        tail0 = e.ram(IMG_TAIL, 6)
        e.run(0x0E06F66C, regs={"r4": PKT})
        from unicorn.arm_const import UC_ARM_REG_R3
        e.tail0 = tail0
        return e, e.ram(PKT, 32), e.uc.reg_read(UC_ARM_REG_R3)

    def saves(e):
        return [c for c in e.calls if c[0] == dp.SAVE]
    for img in (stock, pat):
        e, rep, r3 = get(img, 1)
        if rep[6] != 0x5A or [c[0] for c in e.calls] != [SQUAL_POST, REPLY_DONE] or r3 != 1:
            F(f"GET 0x96 length 1 ({'stock' if img is stock else 'patched'}): {rep.hex()} {e.calls}")
    if stats:
        blob = bytes(range(1, STATS_LEN + 1))
        for page in range(STATS_LEN // PAGE):
            e, rep, r3 = get(pat, 2, page, blob)
            if rep[6:6 + PAGE] != blob[page * PAGE:(page + 1) * PAGE] or [c[0] for c in e.calls] != [REPLY_DONE] \
                    or r3 != PAGE:
                F(f"GET 0x96 page {page}: {rep.hex()} calls={e.calls}")
        e, rep, r3 = get(pat, 2, 0xFF, blob)
        after = e.ram(STATS, STATS_LEN)
        kept = 4 * RESET_WORDS
        if after[:kept] != bytes(kept) or after[kept:PH] != blob[kept:PH] \
                or after[PH:LOCK] != bytes(LOCK - PH) or after[LOCK:LOCK_ADJ] != blob[LOCK:LOCK_ADJ] \
                or after[LOCK_ADJ:LOCK_LAST] != bytes(LOCK_LAST - LOCK_ADJ) \
                or after[LOCK_LAST:LOCK_RESCUE] != blob[LOCK_LAST:LOCK_RESCUE] or after[LOCK_RESCUE] != 0 \
                or after[USABLE:STATS_LEN] != blob[USABLE:STATS_LEN] or e.ram(STATS + STATS_LEN, 64) != bytes(64) \
                or r3 != 1 or saves(e) or e.ram(IMG_TAIL, 6) != e.tail0:
            F("reset must zero the counters, keep the on/off switch, and touch nothing else")
        for page, want in ((0xFE, 1), (0xFD, 0)):
            e, rep, r3 = get(pat, 2, page, bytes(STATS_LEN), en=1 - want)
            if e.ram(STATS + CTRL, 1)[0] != want or rep[6] != want or r3 != 1 \
                    or e.ram(STATS, CTRL) != bytes(CTRL) or saves(e):
                F(f"switch command {page:#x}: ctrl={e.ram(STATS + CTRL, 1)[0]} reply={rep[6]}")
    if lock:
        for page, off0, lead0, want_off, want_lead, want_rep, want_len in (
                (0xFC, 1, 0, 0, 0, 1, 1), (0xFC, 1, 100, 0, 100, 1, 1), (0xFB, 0, 64, 1, 64, 0, 1),
                (0x80 + 20, 0, 64, 0, 80, 20, 1), (0x80, 1, 64, 1, 0, 0, 1), (0xBF, 0, 0, 0, 252, 0x3F, 1),
                (0xFA, 0, 0, 0, 0, 1, 3), (0xFA, 1, 100, 1, 100, 0, 3)):
            e, rep, r3 = get(pat, 2, page, bytes(STATS_LEN), lock_state=(not off0, lead0))
            stats_before = bytearray(STATS_LEN)               # set_lock fills both stores before the request
            if not persist:
                stats_before[LOCK] = off0; struct.pack_into("<H", stats_before, LEAD, lead0)
            off_now, lead_now = get_lock(e, persist)
            other = e.ram(STATS, STATS_LEN) if persist else e.ram(STATS, LOCK)
            ok = off_now == want_off and lead_now == want_lead and rep[6] == want_rep and r3 == want_len \
                and other == (bytes(stats_before) if persist else bytes(LOCK))
            if persist:                             # stored in the saved image: one save per set, none per query
                ok = ok and len(saves(e)) == (0 if page == 0xFA else 1) and all(c[1] == 8 for c in saves(e)) \
                    and e.ram(IMG_TAIL, 4) == e.tail0[:4]
            else:
                ok = ok and not saves(e)
            if page == 0xFA:
                ok = ok and (rep[7] == (lead0 or LEAD_DEFAULT) and rep[8] == 4 if auto else
                             struct.unpack_from("<H", rep, 7)[0] == (lead0 or LEAD_DEFAULT))
            if not ok:
                F(f"lock command {page:#x}: off={off_now} lead={lead_now} rep={rep[6:9].hex()} len={r3} "
                  f"saves={saves(e)}")
    if auto:
        # (command, saved lead byte, ALEAD before, saved lead byte after, ALEAD after, reply, saved)
        T, A, L20 = F_TRACK_OFF, F_AUTO_OFF, 20
        for page, tail0, a0, tail1, a1, want_rep, nsaves in (
                (0xF9, T | L20, 52, L20, 52, 1, 1), (0xF9, L20, 52, L20, 52, 1, 1), (0xF8, A | L20, 52, A | T | L20, 52, 0, 1),
                (0xF6, A | T | L20, 52, T | L20, 0, 1, 1), (0xF6, L20, 0, L20, 0, 1, 1),
                (0xF5, T | L20, 52, A | T | L20, 0, 0, 1), (0xF5, A | L20, 0, A | L20, 0, 0, 1),
                (0xF4, A | T | L20, 0, A | T | L20, 0, 0, 0), (0xF4, T | L20, 52, T | L20, 52, 52, 0),
                (0xF4, T | L20, 0, T | L20, 0, 0, 0),
                (0x80 + 30, A | T | L20, 52, A | T | 30, 0, 30, 1), (0x80 + 63, 0, 52, 63, 0, 63, 1)):
            blob = bytearray(STATS_LEN)
            blob[ALEAD], blob[GB] = a0, 1
            e, rep_, r3 = get(pat, 2, page, bytes(blob), lock_state=(True, 0), lead_byte=tail0)
            after = bytearray(e.ram(STATS, STATS_LEN))
            exp = bytearray(blob); exp[ALEAD] = a1
            tail_now = e.ram(IMG_TAIL + 5, 1)[0]
            ok = bytes(after) == bytes(exp) and rep_[6] == want_rep and r3 == 1 and tail_now == tail1 \
                and len(saves(e)) == nsaves and all(c[1] == 8 for c in saves(e)) and e.ram(IMG_TAIL, 5) == e.tail0[:5]
            if not ok:
                F(f"auto/track command {page:#x} (lead byte {tail0:#04x}, auto lead {a0}): lead byte {tail_now:#04x} want {tail1:#04x}, "
                  f"auto lead {after[ALEAD]} want {a1}, reply {rep_[6]} want {want_rep}, len {r3}, saves {len(saves(e))} want {nsaves}, "
                  f"RAM changed {[i for i in range(STATS_LEN) if after[i] != exp[i]]}")
        # the lock status reports the lead (switch bits removed) in byte 7 and the switches in byte 8: bit 0 tracking off, bit 1 dynamic lead off
        for tail0 in (0, T | 20, A | 20, A | T | 63, A | T):
            e, rep_, r3 = get(pat, 2, 0xFA, bytes(STATS_LEN), lock_state=(True, 0), lead_byte=tail0)
            if r3 != 3 or rep_[7] != ((tail0 & LEAD_MASK) * 4 or LEAD_DEFAULT) or rep_[8] != (tail0 >> 6) | 4 or rep_[6] != 1 \
                    or e.ram(IMG_TAIL + 5, 1)[0] != tail0 or saves(e):
                F(f"lock status with lead byte {tail0:#04x}: {rep_[6:9].hex()}")
    # 5b. debounce settings: GET 0x96 request length 3
    nd = 0
    if db:
        nd = dp.db_checks(stock, pat, F)
        fps = dp.fps_present(stock, pat)
        if fps == stats:
            F(f"frame-rate presets {'present' if fps else 'missing'} in a {'stats' if stats else 'non-stats'} DB build")
        RL = dp.FPS_REPLY_LEN if fps else dp.REPLY_LEN

        def get3(img, act, val, raw=(0, 0, 0, 0), blob=None, flags=0):
            e = Emu(img, 1); e.stub(SQUAL_POST); e.end(REPLY_DONE); e.stub(dp.SAVE)
            e.uc.mem_write(SQUAL_BYTE, b"\x5a")
            if blob is not None:
                e.uc.mem_write(STATS, blob)
            e.uc.mem_write(dp.IMG_DB, bytes(raw) + bytes([flags, 0x17]))
            e.uc.mem_write(dp.AA96, bytes([0, 6, 0, 9, 11, 0, 0]))
            e.uc.mem_write(dp.PROFILES + 4, b"\x00"); e.uc.mem_write(dp.PROFILES + 7, b"\x06")
            e.uc.mem_write(PKT, bytes([0, 0, 2, 3, 1, 0x96, 1, act, val]))
            e.run(0x0E06F66C, regs={"r4": PKT})
            from unicorn.arm_const import UC_ARM_REG_R3
            return e, e.ram(PKT, 32), e.uc.reg_read(UC_ARM_REG_R3)
        blob = bytes(range(1, STATS_LEN + 1))
        for k in range(4):
            for v in (0, 1, 6, 101, 102, 110, 254, 255):
                raw0 = (9, 9, 9, 9)
                e, rep, r3 = get3(pat, dp.ACT_SET + k, v, raw0, blob, flags=0x03)
                want_raw = list(raw0); want_raw[k] = v
                effu = dp.effective(want_raw, (0, 6, 0, 9, 11, 0, 0), 6, 0, DB_DEFAULTS, fine=fps)
                eff = [x // 1000 for x in effu] if fps else effu
                nd += 1
                if fps and list(struct.unpack_from("<4H", rep, 20)) != [x // 100 for x in effu]:
                    F(f"debounce set {dp.NAMES[k]}={v}: values in effect {list(struct.unpack_from('<4H', rep, 20))} "
                      f"want {[x // 100 for x in effu]} (100 us)")
                if e.ram(STATS, STATS_LEN) != blob or e.ram(dp.IMG_DB, 6) != bytes(want_raw) + bytes([3, 0x17]) \
                        or r3 != RL or list(rep[6:10]) != want_raw or list(rep[10:14]) != eff \
                        or list(rep[14:18]) != [6, 0, 9, 11] or rep[18] != 1 \
                        or [c[0] for c in e.calls] != [dp.SAVE, REPLY_DONE] or e.calls[0][1:] != (8, 0):
                    F(f"debounce set {dp.NAMES[k]}={v}: reply {rep[6:19].hex()} len {r3} calls {e.calls}")
        e, rep, r3 = get3(pat, dp.ACT_QUERY, 0x55, (1, 2, 3, 4), blob, flags=0x02)
        if e.ram(STATS, STATS_LEN) != blob or e.ram(dp.IMG_DB, 6) != bytes([1, 2, 3, 4, 2, 0x17]) \
                or r3 != RL or list(rep[6:10]) != [1, 2, 3, 4] or rep[18] != 0 \
                or [c[0] for c in e.calls] != [REPLY_DONE]:
            F(f"debounce query changed RAM, saved, or replied {rep[6:19].hex()}")
        hf_cases = ([(v, v, (v - 1) << 2 | 1 if v else 0) for v in (1, 0, 2, 5, len(dp.FPS_PRESETS), 64)] if fps else
                    [(v, want, want) for v, want in ((1, 1), (0, 0), (0xFF, 1), (2, 0))])
        for flags0 in (0, 2, 0xFE):
            for v, want, fl in hf_cases:
                e, rep, r3 = get3(pat, dp.ACT_HF, v, (0, 0, 0, 0), blob, flags=flags0)
                nd += 1
                keep = flags0 & (dp.F_LOCK_OFF if fps else ~dp.F_HF & 0xFF)
                if e.ram(STATS, STATS_LEN) != blob or e.ram(dp.IMG_DB, 6) != bytes([0, 0, 0, 0, keep | fl, 0x17]) \
                        or r3 != RL or rep[18] != want or (fps and rep[19] != len(dp.FPS_PRESETS)) \
                        or [c[0] for c in e.calls] != [dp.SAVE, REPLY_DONE]:
                    F(f"hyper-fps set {v} (flags {flags0}): tail {e.ram(dp.IMG_DB, 6).hex()} reply {rep[18]} "
                      f"len {r3} calls {e.calls}")
        for act in (0x00, 0x7F, 0xBF, 0xC5, 0xC7, 0xC9, 0xFF):
            e, rep, r3 = get3(pat, act, 7, (0, 0, 0, 0), blob)
            nd += 1
            if rep[6] != 0x5A or r3 != 1 or [c[0] for c in e.calls] != [SQUAL_POST, REPLY_DONE] \
                    or e.ram(STATS, STATS_LEN) != blob or e.ram(dp.IMG_DB, 6) != bytes([0, 0, 0, 0, 0, 0x17]):
                F(f"length-3 request with action {act:#x} must get the stock reply")
    else:
        e, rep, r3 = get(pat, 3)
        if rep[6] != 0x5A or r3 != 1:
            F("length-3 request on an image without the debounce patch must get the stock reply")
    # 6. dispatch: modes 1/3 retired, 2/4/5 unchanged
    tb = pat[DISPATCH_TBB - IMAGE_BASE:DISPATCH_TBB - IMAGE_BASE + 5]
    if list(tb) != [DISPATCH_EXIT_IDX, 0x27, DISPATCH_EXIT_IDX, 0x03, 0x10]:
        F(f"dispatch table {tb.hex()}")
    # 7. outside the caves, only the hook words point into the cave; no bl/b reaches the caves
    allowed = ({0x0E086494, 0x0E086498, 0x0E070934, 0x0E070990} if stats else set()) | ({RADIO_LIT} if lock else set()) \
        | ({dp.LIFT_LIT} if db and not stats else set())
    for k in range(0, len(pat) - 3, 2):
        w = struct.unpack_from("<I", pat, k)[0] & ~1
        if in_cave(w) and not in_cave(IMAGE_BASE + k) and IMAGE_BASE + k not in allowed:
            F(f"pointer into the cave at 0x{IMAGE_BASE + k:08X}: {w:#x}")
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
    cs = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
    hook_sites = ({0x0E07CCF2, 0x0E07D1FE, 0x0E0706B6, 0x0E07D01E, 0x0E07D02C, 0x0E07D032, 0x0E07D060, 0x0E06F66C}
                  if stats else {0x0E06F66C}) | ({g + 2 for g in dp.GETTERS}
                     | {x for v in (dp.FPS_SITES if not stats else dp.HF_SITES).values() for x in v} if db else set())
    import rx_link_patch as rxl                  # the receiver-screen feed adds two call sites into the copy3 tail
    if rxl.present(stock, pat):
        hook_sites |= rxl.SITES
    for x in range(IMAGE_BASE, IMAGE_BASE + len(pat) - 4, 2):
        if in_cave(x):
            continue
        hw = struct.unpack_from("<H", pat, x - IMAGE_BASE)[0]
        if (hw >> 11) != 0x1E:
            continue
        for i in cs.disasm(pat[x - IMAGE_BASE:x - IMAGE_BASE + 4], x, count=1):
            if i.mnemonic in ("bl", "b.w", "b") and i.op_str.startswith("#"):
                t = int(i.op_str[1:], 16)
                if in_cave(t) and x not in hook_sites:
                    F(f"branch into the cave from 0x{x:08X}")
    for k in range(0, len(stock) - 3, 2):
        w = struct.unpack_from("<I", stock, k)[0]
        if 0x2300B7A7 <= w < 0x2300B867:
            F(f"stock references the stats RAM block at 0x{IMAGE_BASE + k:08X}")
    kind = "+".join(x for x, y in (("telemetry", stats), ("lock", lock), ("debounce", db)) if y)
    print(f"{kind} build: tick op: {n} cases (counting on/off x gating states x2 images); decode op; send/reinit/script/"
          f"motion wrappers; radio ISR wrapper {nr} cases; phase lock {nl} cases; closed-loop {nsim} slots; "
          f"debounce {nd} cases; GET 0x96 stock + {STATS_LEN // PAGE if stats else 0} pages + reset + on/off; "
          f"dispatch table; reference scan")
    for pc, addr, size in sorted(set(STRAY))[:10]:
        F(f"cave code at 0x{pc:08X} wrote {size} byte(s) at 0x{addr:08X}, outside the stats block (ends 0x{STATS_END:08X})")
    print(f"stray-write guard: every cave write checked against 0x{STATS:08X}..0x{STATS_END - 1:08X}, stack, reply packet")
    for f_ in fails[:20]:
        print("  FAIL", f_)
    print("RESULT:", "PASS" if not fails else f"FAIL ({len(fails)})")
    return 1 if fails else 0


def _bl_target(img, site):
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
    cs = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
    i = next(cs.disasm(img[site - IMAGE_BASE:site - IMAGE_BASE + 4], site))
    assert i.mnemonic == "bl", (hex(site), i.mnemonic)
    return int(i.op_str.lstrip("#"), 16)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("spec"); sp.add_argument("stock"); sp.add_argument("--base", default="ABLOD")
    sp.add_argument("--features", default="stats,lock",
                    help="stats,lock (ABLODSTATS), lock (ABLODLOCK), db (ABLODDB), lock,db, stats,lock,db")
    for n in ("pre", "post", "plock", "relock"):
        sp.add_argument("--db-" + n, help="debounce default for " + n + ": ms, 'stock' or 'panel'")
    sp.add_argument("-o", "--output")
    c = sub.add_parser("check"); c.add_argument("stock"); c.add_argument("patched")
    a = ap.parse_args(argv)
    if a.cmd == "spec":
        cmd_spec(a); return 0
    return cmd_check(a)


if __name__ == "__main__":
    sys.exit(main())
