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
# click build (ABLODLOCKDBTRACKCLICK): a DB build without telemetry (the counters region of the stats block is unused). Its settings
# do not share the stock settings image: they have their own 16-byte block in MRAM, in the unused part of the page that holds the
# stock image (the driver writes MRAM in place, 16-byte aligned, without erasing, and nothing in the firmware erases it):
#   0 'H'  1 'D'  2 version 2  3 lead in us (0 = default 80)  4 flags  5..13 zero (room for more)  14..15 = (sum of bytes 0..13) + 0x5A5A, little endian
# flags: bit 0 idle tracking OFF (a fresh or invalid block: tracking on), bits 1-2 left click mode, bits 3-4 right click mode
# (0 stock, 1 fast, 2 safe; 3 counts as stock). A boot hook copies a valid block into RAM (STATS + HD_LEAD / HD_FLAGS); everything else
# reads only those two RAM bytes, so a setting costs no more at run time than any other RAM variable. Zero RAM = the defaults.
HD_OFF, HD_MRAM = 0x1A7800, 0x0E1A7800
HD_VERSION = 2
HD_LEAD, HD_FLAGS = 125, 127                   # (bytes 125 and 127 of the counters region: the checker only reads byte 124 of that word)
HD_F_TRACK_OFF = 0x01
CM_SHIFT = (1, 3)                             # left, right
HD_WRITE, HD_LOAD_FN, HD_LOAD_CALL = 0x0E070F88, 0x0E071220, 0x0E06CDFE     # driver write(offset, buf, len); the settings load and its one call
CK_EDGE, CK_BUSY = 5, 6                      # RAM: 1 while the edge hook runs the core (filter 0); try-lock of the core (tick poll vs edge interrupt)
EDGE_SITE = 0x0E086C6C                       # the stock button edge handler (RAM code 0x23000E10): its first 8 bytes jump to WEDG
EDGE_OLD = bytes.fromhex("2de9f843" "0546" "4448")     # push.w {r3-r8, sb, lr}; mov r5, r0; ldr r0, [pc, #0x110] (= 0x230084A8)
EDGE_OBJ = 0x230084A8
EDGE_RESUME = EDGE_SITE + 8 - 0x0E086AB4 + 0x23000C58          # RAM address of the instruction behind the 8 displaced bytes
CK_INJ, CK_S, CK_C = 0, 1, 3                  # RAM: 1 while our own click report runs; logical state (left, right); filter count (left, right)
CK_PINS = ((0x5F938000, 8, 5), (0x5F938400, 10, 9))     # per button: (port base, NC pin, NO pin): left P0.08/P0.05, right P2.10/P2.09
# absolute positions (click build, default on in a fresh block, see HD_DEFAULT_FLAGS): the mouse keeps running 16-bit totals of dx and dy and, when the setting is on, sends the totals
# instead of the per-frame sums, in every motion frame the builder makes (button and wheel frames too), and marks the frame (header bit 3). The receiver (out/rx_abs_patch.py) turns totals into deltas.
ABS_TX, ABS_TY = 8, 10                       # RAM (STATS+): total x, total y (u16, wrap)
HD_F_ABS = 0x40                              # HD_FLAGS bit 6: send totals
# reduced set-down smoothing (click build, default on in a fresh block): the 2 kHz and up sensor scripts B and C write 0x90 to sensor page 0x0C reg 0x4D (the 1 kHz
# script copy2 writes 0x02: the shorter set-down window). With HD_FLAGS bit 7 set the helper WSDS hands those two writes 0x02 instead. The sites are
# `movs r1, #0x90; movs r0, #0x4d` (4 bytes) in front of the register-write call; they become `bl WSDS`. (Script D, the third 0x90 writer, is CE mode: retired here.)
HD_F_SDS = 0x80                              # HD_FLAGS bit 7: reduced set-down smoothing
HD_F_PATH = 0x20                             # HD_FLAGS bit 5: the motion callback runs in the read-timer interrupt ("direct") instead of in its thread (default 1 in a fresh block).
                                             # (The status reply marks this build with `flags | 0x20`; it used to be `flags + 0x20`, which bit 5 would carry into bit 6.)
# Defaults of a fresh or damaged settings block, and of the 0xEF "all defaults" command (click builds): reduced set-down smoothing, the direct motion path
# and absolute positions on. A valid saved block keeps its own flags, so a mouse that already has settings is not changed by flashing.
HD_DEFAULT_FLAGS = HD_F_SDS | HD_F_PATH | HD_F_ABS       # 0xE0
SDS_SITES = {"B": 0x0E083ADC, "C": 0x0E083DDA}
SDS_OLD = bytes.fromhex("9021" "4d20")
SDS_REG, SDS_STOCK, SDS_REDUCED = 0x4D, 0x90, 0x02       # sensor page 0x0C
# sync-correction counters (click build): the stock ACK handler (RAM code, flash copy at 0x0E087CB4) accepts a dongle frame `0xAA, byte` as a slot-grid
# correction (analysis/sync_map.md, result 2) and sets Timer020 CC3 = nominal period + byte. SYN_SITE is the instruction after the duplicate filter and the
# 0xAA test: 12 bytes (eor r3, r3, #1; strb r3, [r5]; ldrh r2, [r2]; ldrb.w r3, [r4, #0x149]) become `movw ip / movt ip / blx ip / nop`, and the function WSYN
# counts the correction and runs those four instructions. Counters (u16, wrapping) in the unused counters region: total, byte 0x28, byte 0x32, byte >= 100,
# other bytes, last byte. Read with GET 0x96 of request length 4 ([7] = 0..5 the counter, 6 = reset; reply [6..7] = value, [8] = index).
SYN_SITE = 0x0E087FF6
SYN_OLD = bytes.fromhex("83f00103" "2b70" "1288" "94f84931")
SY_TOTAL, SY_C28, SY_C32, SY_BIG, SY_OTHER, SY_LAST = 16, 18, 20, 22, 24, 26
SYN_BIG = 100                                 # 0xC8 - d for d in 75..94 gives 106..125
# per-channel ack / miss counters (diagnostic profile ABLODLOCKDBTRACKCLICKCHAN[RX]; plan/04): WCHS runs inside the slot-end wrapper WRAD, after the stock handler, and classes each
# slot with the rule the statistics build used on hardware (state before the slot-end handler 8 and the previous slot's state afterwards 4 = acked; state 6 or 4 before = missed; anything
# else idle), counting it against the hop index HOPIDX (0..4: the position in the 5-entry hop table that the dongle's connect packet puts at HOP_TABLE; the stock code advances it after
# a run of misses). u16 ack[5] at CH_ACK, miss[5] at CH_MISS; the hop table (5 bytes) and the low byte of RADIO FREQUENCY (+0x708, written by the set-channel function 0x23001CA8)
# at CH_LIST, the previous slot's end state at CH_LASTPOST. Read with GET 0x96 of request length 4 ([7] = 0..12 the u16 at CH_ACK + 2 x [7], 13 = reset; reply [6..7] = value, [8] = [7]).
# (The first design hooked the stock ACK decision at 0x0E087E90 and looked the channel up in the 4-byte list at 0x23004768: wrong on both counts, see plan/04.)
CH_ACK, CH_MISS, CH_LIST, CH_LASTPOST = 16, 26, 36, 42
HOP_TABLE, RADIO_FREQ = 0x2300B3A0, 0x5302C708
# sensor trace (diagnostic profile ABLODLOCKDBTRACKCLICKSENS[RX]; plan/12): WSNS runs on every decoded sensor frame (WPTH calls it first) and counts, from the sample the decode op left at
# LAT_SAMPLE (MOT bit, Lift_Stat bit, 16-bit dx, dy) and the sensor's self-check bytes (BD22 observation, BD23 status-ok): frames, frames with motion, lifted frames, motion while lifted
# (frames and the counts that leaked through), lift-offs and landings, spike sizes, MOT/delta disagreement, failed self-checks, the delay from landing to the first motion and the
# lift durations (both as 7-bin histograms in frames), and a ring of the last 8 events. Layout in the counters part of the STATS block (bytes 16..119):
SN_FRAMES, SN_MOT, SN_LIFT, SN_LEAK, SN_LEAKSUM = 16, 20, 24, 28, 32                  # u32
SN_LIFTOFF, SN_LAND, SN_SP32, SN_SP128, SN_SP512, SN_BAD = 36, 38, 40, 42, 44, 48          # u16 (bytes 46 and 50..51 are spare; the bad-status byte goes into the event ring)
SN_FIRST, SN_LDUR = 52, 66                                                             # 7 x u16 each: bins of < 8, 32, 128, 512, 2048, 8192 frames, and more
SN_LIFTRUN, SN_LANDWAIT, SN_PREVL, SN_HEAD, SN_RING, SN_END = 80, 82, 84, 85, 88, 120  # lifted frames so far; frames since landing + 1 (0 = not waiting); previous Lift_Stat; ring head; 8 x u32 events
SN_BINS = (8, 32, 128, 512, 2048, 8192)
SN_EV_LIFTOFF, SN_EV_LAND, SN_EV_SPIKE, SN_EV_BAD = 1, 2, 3, 4                         # event kinds; entry = frame (u16) | kind << 16 | info << 24
SENS_BD22, SENS_BD23 = 0x2300BD22, 0x2300BD23
# Speed Click on by default (click builds): the factory settings image (flash 0x0E085890, 656 bytes: used on a factory reset and when the saved image is invalid) holds the two
# Speed Click flags of each profile at profile * 0xD6 + 0x12 / 0x13 (the handler at 0x0E07007A stores them at 0x230064F0 + (profile - 1) * 0xD6 + 0x12 / 0x13); stock has all six 0.
# Without them clicks did not work for the user. A saved image is not touched: `set speed-click on` once.
FACTORY_IMAGE = 0x0E085890
SPEED_DEFAULT_OFFS = tuple(0xD6 * p + o for p in range(3) for o in (0x12, 0x13))
# read-to-queue latency log and the direct-call switch (diagnostic profile ABLODLOCKDBTRACKCLICKLAT[RX]; analysis/mouse_flow.md, "Read tick to motion callback").
# Four timestamps of the read timer (REPORT_TIMER, 1 us ticks, cleared by COMPARE0 every period; a software capture into CC2 reads the count): t0 at the read-timer
# interrupt's call of the sensor driver (0x0E06C0C2), tD when the decode op is about to give the semaphore (0x0E07CA50), t1 when the motion callback starts and t2
# when it returns (inside the thread loop 0x0E07C9EE, or inside the direct call). Histograms (10 us bins, 12 bins, the last is >= 110 us, u16 counters, wrapping) of
# A = tD - t0 (SPI read + decode, in the interrupt), B = t1 - tD (semaphore to callback: the thread hop), C = t2 - t1 (the callback's own work), T = t2 - t0.
# STATS+LAT_PATH = 1 (RAM only, 0 after power-up) makes the decode op call the motion callback itself instead of giving the semaphore (wireless only: transport 1).
LAT_ISR_SITE, LAT_ISR_OLD = 0x0E06C0C2, bytes.fromhex("04f077fc")           # bl 0x0E0709B4 (the read timer interrupt calls the sensor driver)
LAT_DEC_SITE, LAT_DEC_OLD = 0x0E07CA50, bytes.fromhex("fef78ebc")           # b.w 0x0E07B370 (k_sem_give; r0 = the semaphore 0x23005C34)
LAT_THR_SITE, LAT_THR_OLD = 0x0E07C9EE, bytes.fromhex("2046" "2b68" "9847")  # mov r0, r4; ldr r3, [r5]; blx r3 (the thread calls the motion callback)
LAT_SEM_GIVE, LAT_DRIVER_TICK, LAT_TRANSPORT = 0x0E07B370, 0x0E0709B4, 0x0E06E448
LAT_SAMPLE, LAT_CBPTR = 0x2300A966, 0x2300A868                                # the decoded sample, and the pointer to the registered motion callback
LAT_CAP, LAT_CC2, LAT_CC0 = 0x48, 0x548, 0x540
LAT_T0, LAT_TD, LAT_T1, LAT_T2, LAT_PATH = 128, 130, 132, 134, 136            # STATS bytes: timestamps (u16) and the path switch
LAT_HIST, LAT_BINS, LAT_W = 28, 12, 10                                        # histograms A, B, C, T at STATS + 28 + 24 x n
LAT_OFF = {"A": LAT_HIST, "B": LAT_HIST + 24, "C": LAT_HIST + 48, "T": LAT_HIST + 72}
ABS_ACC_SITE, ABS_SEND_SITE, ABS_HDR_SITE, ABS_RTX_SITE = 0x0E070604, 0x0E0706B6, 0x0E088B04, 0x0E088C0E
ABS_ACC_OLD = bytes.fromhex("714a" "4388" "1188" "0b44" "1380" "704a" "8388" "1188" "0b44" "1380")   # the two `A94E += dx`, `A94C += dy` accumulations (20 bytes)
ABS_SEND_OLD = bytes.fromhex("14f0f3fb")                                                                # bl 0x0E084EA0 (report 9: the motion send)
ABS_RTX_OLD = bytes.fromhex("94f8c620" "9449" "0132" "01f18000" "00f083fc")                            # resend: r2 = len, r1 = &B2D4, r2 += 1, r0 = r1 + 0x80, bl memcpy
RAM_B2D4 = 0x2300B2D4                        # the staged TX frame: [0] length, [1] radio header, [2] frame header, [3] flags, [4..5] dx, [6..7] dy
MEMCPY_FLASH = 0x0E089524                    # the RAM-code memcpy (flash view); it runs at MEMCPY_RAM
ABS_HDR_OLD = bytes.fromhex("1870" "bdf90460" "0f4b" "a070" "a680" "e580" "1a70")                       # frame builder: [B1FA] = 2, header = 2, dx, dy, [B1F9] = 1
ACC_X, ACC_Y = 0x2300A94E, 0x2300A94C        # the stock sums (cleared when the motion is queued)
RAM_B1F9 = 0x2300B1F9
MEMCPY_RAM = MEMCPY_FLASH - 0x0E086AB4 + 0x23000C58
CK_FILTER_US = 300                            # fast mode: a contact level must hold this long (rounded up to whole report ticks)
DISPATCH, DISPATCH_FLASH = 0x230016AC, 0x0E087508   # click report function (RAM code run address, flash image address)
RAMCODE_RUN, RAMCODE_SRC, RAMCODE_LEN = 0x23000C58, 0x0E086AB4, 0x2BCC    # the RAM-code block and its flash source
# button-pin logger (diagnostic build ABLODLOCKDBPINLOG): control bytes and a ring in the unused counters region of the stats block
PL_ARMED, PL_HEAD, PL_PTR, PL_LAST, PL_TS, PL_RING, PL_ENTRIES = 0, 1, 2, 4, 8, 12, 19      # entry = state (u32) + slot-end count (u32)
# radio-slot logger (diagnostic build ABLODLOCKDBRADIOLOG): how the slot grid moves against the mouse's own read timer, per slot-end class.
# Layout in the unused counters region of the stats block (all bytes below RL_END):
#   0 armed  1 event ring head  2 read pointer  3 flags (bit 0 have previous phase, bit 1 have previous step)  4..7 slot-end count
#   8..9 previous phase  10..11 previous step  12 previous post-state  14..15 phase taken before the ISR  16..17 read period  18 that sample is valid
#   20..31 three signed 32-bit sums of e1 (idle, ack, miss; us)  32..133 three histograms of the step change e2, 17 bins (-8..+8, clipped) of u16,
#   one per class  136..167 ring of 8 events: u32 = slot count (low 16 bits) | (e2 & 0xFF) << 16 | class << 24
RL_ARMED, RL_HEAD, RL_PTR, RL_FLAGS, RL_SLOT, RL_PHI, RL_D, RL_LASTPOST, RL_PHN, RL_RN, RL_VALID, RL_SUM, RL_H0, RL_RING, RL_END = \
    0, 1, 2, 3, 4, 8, 10, 12, 14, 16, 18, 20, 32, 136, 168
RL_EVT = 3                                   # |e2| above this (us) is logged as an event
PL_PORTS = (0x5F938000, 0x5F938200, 0x5F938400)                                              # P0, P1, P2 (port n at + 0x200 n); IN at +0x0C
PL_MASKS = (0x122, 0x28C, 0xE28)                                                              # P0.1/5/8, P1.2/3/7/9, P2.3/5/9/10/11
PL_SHIFTS = (0, 9, 19)                                                                        # state = m0 | m1 << 9 | m2 << 19
PL_PINS = (0x05, 0x01, 0x08, 0x49, 0x4B, 0x4A, 0x43, 0x45, 0x29, 0x27, 0x23, 0x22)         # port * 32 + pin of the 12 button-record inputs
PL_CFG = PL_RING                                                                              # the PIN_CNF dump (12 words) lands at STATS + 12
PL_REPORTED = 0x2300A91E                                                                      # halfword: bit n = button index n is reported as pressed (set by the click report path 0x0E087508, cleared on release); bits 2 and 3 (left, right) are logged as state bits 2 and 3
# pin scan (diagnostic build ABLODLOCKDBPINSCAN, the "pinscan" feature: the pin logger's hook and placement with other code): per-pin change
# counters over every pin of the ports the image already reads (P0, P1, P2, P6), to find the sensor's MOTION pin (out/analysis/eager_wake.md).
# Layout in the unused counters region of the stats block: 0 armed, 1 mode, 2 read pointer (= PL_PTR, the logger's read commands), 4..7 tick
# count, 8..23 last IN per port, 24..39 pins whose input buffer the scan connected (per port), 40..103 one saturating byte counter per pin (16 per port)
PS_ARMED, PS_MODE, PS_TS, PS_LAST, PS_TOUCH, PS_CNT = 0, 1, 4, 8, 24, 40
PS_PORTS = (0, 1, 2, 6)                                                                       # port numbers (base 0x5F938000 + 0x200 n; IN +0x0C, PIN_CNF[p] +0x80 + 4p)
PS_NPINS = (12, 12, 12, 14)                                                                   # pins per port on the nRF54H20 (H, datasheet): PIN_CNF is only read or written below these
PS_GPIO = 0x5F938000
PS_END = PS_CNT + 16 * len(PS_PORTS)                                                          # 104
PS_RESET = 0x00000002                                                                         # PIN_CNF reset value: input, buffer disconnected, no pull, GPIO control: the only pins the scan touches
PS_SET = {1: 0x00000000, 2: 0x0000000C}                                                       # mode 1: buffer connected; mode 2: connected + pull-up (restored to PS_RESET on stop)
assert PS_END <= 164 and 2 == PL_PTR
LOCK_LAST, LOCK_RESCUE = 188, 190   # count at the last slot end (halfword); rescues (byte: read timer found past CC0)
STATS_END = 0x2300B867              # first byte of radio TX queue 3: the block may never write here or beyond
USABLE = STATS_END - STATS          # 191 bytes
assert LOCK_RESCUE + 1 <= USABLE and LOCK_LAST + 2 <= LOCK_RESCUE
LEAD_DEFAULT = 80                    # measured on the mouse: 64 missed ~19 % of frames at 2 kHz, 80 < 1 %
Q2 = 0x2300B73D                     # radio TX queue 2 (motion): +1 = empty flag
AE8A_DIV, AACB_TPMS = 0x2300AE8A, 0x2300AACB   # report divider (1 at >=1 kHz), report ticks per ms (1/2/4/8)
CAVE, CAVE_END = 0x0E084324, 0x0E08464C          # copy1 body
CAVE2, CAVE2_END = 0x0E084978, 0x0E084CA4        # copy3 body (unused, retired too)
CAVE3, CAVE3_END = 0x0E083F4E, 0x0E084324        # sensor script D (CE mode); a cave only in the click build, which retires CE mode
STOCK_END = 0x0E08BCD4                           # the stock mouse image ends here; the rest of its 4 KiB page reads as erased flash (probe, 2026-10-23: 4908 bytes of 0xFF)
TAIL, TAIL_END = 0x0E08BCE0, 0x0E08C000          # code APPENDED behind the stock image (click build): inside the page the image already ends in
EXT, EXT_END = 0x0E08C000, 0x0E09F000            # behind that page: written by the bootloader and executable (M, 2026-11-14, spaceprobe: markers at 0x0E08C000,
                                                 # 0x0E08D000, 0x0E090000, 0x0E09F000 all ran; dump: erased to 0x0E100000). The flasher's 2x-size check allows to ~0x0E0B0A00
TAIL_FUNCS = ("WDSP", "WEDG", "WSYN", "WSYC", "WCHS", "WSNS", "WLT0", "WLD", "WLTH", "WLTC", "WLTB", "WFLG", "WPTH")                    # functions placed there: only code that first runs on a click (never at start-up, in case the mouse's tail is not executable)
TAILADDR = {}                                    # name -> address of the functions placed in the tail (filled by _place, for calls between them)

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
_CLICK = False                       # set by cave_functions: persistent switches and two-contact click modes ("click" feature)
_PINLOG = False                      # set by cave_functions: button-pin logger ("pinlog" feature, a diagnostic build); also set for "pinscan" (same hook and placement)
_PINSCAN = False                     # set by cave_functions: pin scan ("pinscan" feature, a diagnostic build)
_PSC_ADDR = 0                        # address of WPSC (the scan commands in the tail), from the first placement pass
PS_BROKEN = None                     # tests only: build a deliberately wrong pin scan ("nores", "anypin", "nosat") that the checker must reject
_RADIOLOG = False                    # set by cave_functions: radio-slot logger ("radiolog" feature, a diagnostic build)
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
    """r3 = lead in us (default if 0). The click build reads its own RAM copy of the lead (in us, see HD_LEAD); r4 = STATS."""
    if not _PERSIST:
        return [f"ldrh r3, [r4, #{LEAD}]", "cmp r3, #0", "it eq", f"moveq r3, #{LEAD_DEFAULT}"]
    dp = _img()
    if _CLICK:
        return [f"ldrb r3, [r4, #{HD_LEAD}]", "cmp r3, #0", "it eq", f"moveq r3, #{LEAD_DEFAULT}"]
    return _addr("r3", dp.IMG_DB + dp.P_LEAD) + ["ldrb r3, [r3]", "lsls r3, r3, #2", "cmp r3, #0", "it eq", f"moveq r3, #{LEAD_DEFAULT}"]


def _lead_call():
    return _lead_r3()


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
               ] + _lead_call() + ["cmp.w r3, r2, lsr #1", "bhs lskip",
               "subs r3, r2, r3", "add r0, r3", "str r0, [r1, #-0xc]"]               # CC0 = c + R - lead
            + _inc(LOCK_ADJ, "r4", "r3") + [f"b {nxt}",
               "lrescue:", "str r2, [r1, #-0xc]"] + _addr("r3", REPORT_TIMER + 0x00C)
            + ["movs r0, #1", "str r0, [r3]", "movs r0, #0", f"strh r0, [r4, #{LOCK_LAST}]",   # TASKS_CLEAR
               f"ldrb r3, [r4, #{LOCK_RESCUE}]", "adds r3, #1", f"strb r3, [r4, #{LOCK_RESCUE}]", f"b {nxt}",
               "lskip:"] + _inc(LOCK_SKIP, "r4", "r3") + (_idle_block(nxt) if _TRACK else []))


def _idle_block(nxt):
    """Idle tracking (track mode). Runs at a slot end with no motion queued, state 8 before and after (nothing sent),
    when the motion rule did not apply. r0 = c (time since the last read tick), r1 = &CC[3] (CC0 at r1 - 0xC),
    r2 = R, r4 = STATS, r5 = RSTATE, r6 = flags. A slot end should sit `lead` after a read (reads every R, slot ends
    every R/2): with rem = CC0 - c and t = (rem + lead) mod R/2, the pending read is t too late (t <= R/4: shorten
    the current period by t) or R/2 - t too early (lengthen). Under IDLE_DEADBAND nothing changes, so a locked steady
    state keeps CC0 = R. A period lasts one tick; the next one is R again (the restore rule). Branches to nxt when
    done; falls through after the counter."""
    return ([f"b {nxt}", "lidle:"] + ([f"ldrb r3, [r4, #{HD_FLAGS}]", f"tst r3, #{HD_F_TRACK_OFF}", f"bne {nxt}"] if _CLICK else
                                       [f"ldrb r3, [r4, #{TRACKB}]", "cmp r3, #0", f"beq {nxt}"]) + [
             "and r3, r6, #0xff", "cmp r3, #8", f"bne {nxt}",
             "ldrb r3, [r5, #0x186]", "cmp r3, #8", f"bne {nxt}",
             "ldr ip, [r1, #-0xc]", "subs.w ip, ip, r0", f"cmp.w ip, #{IDLE_MIN_REMAIN}", f"blo {nxt}"]
            + _lead_call() + ["lsrs r5, r2, #1", "cmp r3, r5", f"bhs {nxt}",
             "add.w r6, ip, r3",
             "lmod:", "cmp r6, r5", "blo lmodd", "subs r6, r6, r5", "b lmod",
             "lmodd:", "lsrs r3, r5, #1", "cmp r6, r3", "bhi llng",
             f"cmp r6, #{IDLE_DEADBAND}", f"blo {nxt}",
             f"adds r3, r6, #{IDLE_MIN_REMAIN}", "cmp ip, r3", "blo llng", "sub.w r3, ip, r6", "b lidset",
             "llng:", "subs r3, r5, r6", f"cmp r3, #{IDLE_DEADBAND}", f"blo {nxt}", "add r3, ip",
             "lidset:", "add r3, r0", "str r3, [r1, #-0xc]",
             f"ldrb r3, [r4, #{IDLE_ADJ}]", "adds r3, #1", f"strb r3, [r4, #{IDLE_ADJ}]"])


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


def _hd_save():
    """`lhd`: write the build's settings block (HD_*) from the two RAM bytes (r1 = STATS) and reply r6. The block is built on the stack
    (16 bytes) and written through the firmware's own storage driver call HD_WRITE(offset, buf, len); the checksum is the sum of
    bytes 0..13 plus 0x5A5A."""
    return ["lhd:", "sub sp, #16", "movs r0, #0", "str r0, [sp]", "str r0, [sp, #4]", "str r0, [sp, #8]", "str r0, [sp, #12]",
            "movs r0, #0x48", "strb r0, [sp]", "movs r0, #0x44", "strb r0, [sp, #1]", f"movs r0, #{HD_VERSION}", "strb r0, [sp, #2]",
            f"ldrb r0, [r1, #{HD_LEAD}]", "strb r0, [sp, #3]", f"ldrb r0, [r1, #{HD_FLAGS}]", "strb r0, [sp, #4]",
            "movs r2, #0", "movs r3, #0", "lhds:", "ldrb r0, [sp, r2]", "add r3, r0", "adds r2, #1", "cmp r2, #14", "bne lhds",
            "movw r0, #0x5a5a", "add r3, r0", "strh r3, [sp, #14]"] \
        + _addr("r0", HD_OFF) + ["mov r1, sp", "movs r2, #16"] + _addr("ip", HD_WRITE | 1) + ["blx ip", "add sp, #16", "mov r0, r6", "b rep"]


def _lock_cmds_persist():
    """Same commands and replies as _lock_cmds_ram, stored in the saved image, then the firmware's save call.
    Uses r5 (image tail) and r6 (reply value); both are pushed by WGET.

    Click build: lead and switches live in the build's own MRAM block (HD_*), not in the stock settings image. Commands (GET 0x96,
    length 2, [7]): 0xF9 / 0xF8 idle tracking on / off (reply 1 / 0); click mode stock / fast / safe (reply the mode) of the left button
    0xE0..0xE2, of the right button 0xE4..0xE6, of both 0xF0..0xF2; 0xEC / 0xED absolute positions on / off (flags bit 6); 0xEB / 0xEA reduced set-down smoothing on / off (flags bit 7); 0x00..0x7F set the lead to that many us, 0x80..0xBF to 4 us x (code - 0x80) (as in every build); 0xEF all
    defaults; 0xFA status (reply length 3: on, lead us, switches = flags + 0x20: bit 0 tracking off, bits 1-2 left mode, bits 3-4 right
    mode, bit 5 always set = this build). Every change is written to the MRAM block at once."""
    dp = _img()
    if not _CLICK:
        track_cmds = ["cmp r0, #0xf9", "beq ltrk1", "cmp r0, #0xf8", "beq ltrk0", "cmp r0, #0xf7", "beq ltrkq"] if _TRACK else []
        setlead = ["subs r6, r0, #0x80", f"strb r6, [r5, #{dp.P_LEAD}]", "b lsave"]
        lead_of_tail = [f"ldrb r2, [r5, #{dp.P_LEAD}]", "lsls r2, r2, #2"]
        lq3_tail = ["cmp r2, #0", "it eq", f"moveq r2, #{LEAD_DEFAULT}", "b rep3"]
        flag_cmds = (["ltrk1:", "movs r0, #1", f"strb r0, [r1, #{TRACKB}]", "b rep",
                      "ltrk0:", "movs r0, #0", f"strb r0, [r1, #{TRACKB}]", "b rep",
                      "ltrkq:", f"ldrb r0, [r1, #{TRACKB}]", "b rep"] if _TRACK else []) + (_pinlog_cmds() if _PINLOG and not _PINSCAN else []) \
            + (_radiolog_cmds() if _RADIOLOG else [])
        top = 0xbf
        if _PINSCAN:                              # 0xD1..0xD7: the scan's commands, in the tail (WPSC: code first run by a user command)
            track_cmds += ["subs r3, r0, #0xd1", "cmp r3, #6", "it ls", f"bls.w #{_PSC_ADDR:#x}"]
        elif _PINLOG:
            track_cmds += ["cmp r0, #0xd0", "beq lpl0", "cmp r0, #0xd1", "beq lpl1", "cmp r0, #0xd2", "beq lpl2", "cmp r0, #0xd5", "beq lpl5",
                           "cmp r0, #0xd6", "beq lpl6"]
        if _RADIOLOG:
            track_cmds += ["cmp r0, #0xd0", "beq lrl0", "cmp r0, #0xd1", "beq lrl1", "cmp r0, #0xd5", "beq lrl5", "cmp r0, #0xd6", "beq lrl6"]
    else:
        modes = [(0xE0, "l", 0x06, 0x02), (0xE4, "r", 0x18, 0x08), (0xF0, "b", 0x1E, 0x0A)]      # left, right, both: command base, name, field mask, mode multiplier
        track_cmds = ["cmp r0, #0xf9", "beq ltrk1", "cmp r0, #0xf8", "beq ltrk0", "cmp r0, #0xef", "beq lhdz",
                      "subs r3, r0, #0xe7", "cmp r3, #6", "it ls", f"bls.w #{_FLG_ADDR:#x}"] + [          # 0xE7..0xED: the flag-bit commands (WFLG, tail)
            x for base, nm, _, _ in modes for m in range(3) for x in (f"cmp r0, #{base + m:#x}", f"beq lck{nm}{m}")]
        top = 0xbf
        # the lead (us) and the switches are the click build's own RAM bytes, saved by `lhd` to their own MRAM block. 0x00..0x7F set the
        # lead to that many us; 0x80..0xBF set it to 4 us steps up to 252 (the codes every build has had), reply code - 0x80.
        setlead = ["subs r6, r0, #0x80", "lsls r2, r6, #2", f"strb r2, [r1, #{HD_LEAD}]", "b lhd",
                   "lfine:", f"strb r0, [r1, #{HD_LEAD}]", "mov r6, r0", "b lhd"]
        lead_of_tail = [f"ldrb r2, [r1, #{HD_LEAD}]", f"ldrb r3, [r1, #{HD_FLAGS}]", "orr r3, r3, #0x20"]
        lq3_tail = ["cmp r2, #0", "it eq", f"moveq r2, #{LEAD_DEFAULT}", "orr r2, r2, r3, lsl #8", "b rep3"]
        flag_cmds = ["ltrk1:", f"movs r2, #{HD_F_TRACK_OFF}", "movs r3, #0", "b lflg",
                     "ltrk0:", f"movs r2, #{HD_F_TRACK_OFF}", "movs r3, #1", "b lflg",
                     # set (r3 = 1) or clear (r3 = 0) the bit in r2 of the flags byte, save, reply 1 = on (the bit means off)
                     "lflg:", f"ldrb r0, [r1, #{HD_FLAGS}]", "bics r0, r2", "cmp r3, #0", "it ne", "orrne r0, r2",
                     f"strb r0, [r1, #{HD_FLAGS}]", "eor r6, r3, #1", "b lhd"]
        # click mode m of one button (field mask r2, value r3) or of both: save, reply the mode m (r6)
        for base, nm, mask, mult in modes:
            for m in range(3):
                flag_cmds += [f"lck{nm}{m}:", f"movs r3, #{m * mult}", f"movs r2, #{mask}", f"movs r6, #{m}", "b lckm"]
        flag_cmds += ["lckm:", f"ldrb r0, [r1, #{HD_FLAGS}]", "bics r0, r2", "orrs r0, r3", f"strb r0, [r1, #{HD_FLAGS}]", "b lhd",
                      # 0xEF: back to the defaults (lead 80, tracking on, stock clicks, reduced set-down smoothing, direct path, absolute positions), saved; reply 1
                      "lhdz:", "movs r0, #0", f"strb r0, [r1, #{HD_LEAD}]", f"movs r0, #{HD_DEFAULT_FLAGS:#x}", f"strb r0, [r1, #{HD_FLAGS}]", "movs r6, #1", "b lhd"]
        flag_cmds += _hd_save()
    return (_addr("r5", dp.IMG_DB) + ["cmp r0, #0xfc", "beq lon", "cmp r0, #0xfb", "beq loff", "cmp r0, #0xfa",
             "beq lq3"] + track_cmds + [
             "cmp r0, #0x80", "blo lfine" if _CLICK else "blo lnot", f"cmp r0, #{top:#x}", "bhi lnot"] + setlead + [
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
    global _PERSIST, _TRACK, _CLICK, _PINLOG, _PINSCAN, _RADIOLOG, _SYNC, _LAT, _CHAN, _SENS
    _PERSIST = "db" in features and "stats" not in features      # STATSDB: no cave room; its lock stays live
    _TRACK = "track" in features
    _CLICK = "click" in features
    _dp().CE_RETIRED = _CLICK
    _PINSCAN = "pinscan" in features
    _PINLOG = "pinlog" in features or _PINSCAN
    _RADIOLOG = "radiolog" in features
    _LAT = "lat" in features                  # diagnostic: read-to-queue latency log and the direct-call switch (profile ABLODLOCKDBTRACKCLICKLAT)
    _CHAN = "chan" in features              # diagnostic: per-channel send / unacked counters (profile ABLODLOCKDBTRACKCLICKCHAN)
    _SENS = "sens" in features              # diagnostic: sensor trace (profile ABLODLOCKDBTRACKCLICKSENS)
    _SYNC = "sync" in features                # diagnostic: counts the dongle's 0xAA grid corrections (profile ABLODLOCKDBTRACKCLICKSYNC), not in the main click build
    addrs = addrs or {}

    f = _stats_functions() if "stats" in features else (_lock_only_functions(addrs) if "lock" in features else {})
    global _FLG_ADDR, _PSC_ADDR
    _FLG_ADDR = addrs.get("WFLG", TAIL)
    _PSC_ADDR = addrs.get("WPSC", TAIL)
    f["WGET"] = _wget(features, addrs.get("DBGET", CAVE2), addrs.get("WLTC" if "lat" in features else "WSYC", TAIL))
    if _PINLOG:
        f["WPL"] = _pinscan_sample() if _PINSCAN else _pinlog_sample()
    if _PINSCAN:
        f["WPSC"] = _pinscan_cmds()
    if _CLICK:
        f["WCKR"] = _click_core()
        f["WCLK"] = _click_poll()
        f["WEDG"] = _click_edge()
        f["WDSP"] = _click_hook()
        f["WHD"] = _hd_load()
        f["WTOT"] = _abs_total()
        f["WSND"] = _abs_send()
        f["WHDR"] = _abs_hdr()
        f["WRTX"] = _abs_retx()
        f["WSDS"] = _sds_val()
        f["WFLG"] = _flag_cmds                    # (callable: needs _LHD_ADDR)
        if not _LAT:
            f["WPTH"] = _path_dec()
        if _SYNC:
            f["WSYN"] = _sync_count()
            f["WSYC"] = _sync_reply()
        if _CHAN:
            f["WCHS"] = _chan_slot()
            f["WSYC"] = _chan_reply()
        if _SENS:
            f["WSNS"] = _sens_count()
            f["WSYC"] = _sens_reply()
        if _LAT:
            f["WLTB"] = _lat_bin()
            f["WLT0"] = _lat_t0(addrs)
            f["WLD"] = _lat_dec(addrs)
            f["WLTH"] = _lat_thread(addrs)
            f["WLTC"] = _lat_reply()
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


def _wget(features, dbget, syc=None):
    """GET 0x96 wrapper. r4 = request/reply packet; returns the reply length in r3.
    length 1: stock. length 2: stats pages/reset/switch and lock commands. length 3: debounce settings."""
    st, lk, db = "stats" in features, "lock" in features, "db" in features
    L = ["push {r4, r5, r6, lr}", "ldrb r0, [r4, #3]"]
    if db:
        L += ["cmp r0, #3", "beq.w dbcmd"]
    if _CLICK and (_SYNC or _CHAN or _SENS):      # request length 4: the sync-correction, channel or sensor counters (WSYC, tail)
        L += ["cmp r0, #4", "it eq", f"beq.w #{(syc or TAIL):#x}"]       # (IT block: keystone reads `#address` of a conditional branch outside one as an offset)
    if _CLICK and _LAT:                           # request length 5: the latency log (WLTC, tail)
        L += ["cmp r0, #5", "it eq", f"beq.w #{(syc or TAIL):#x}"]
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
        wide = "stock|dbcmd|dbrep|dbset" + ("|rep|rep3" if _PINSCAN else "|lpl0|lpl1|lpl2|lpl5|lpl6|rep|rep3" if _PINLOG else "") \
            + ("|lrl0|lrl1|lrl5|lrl6|rep|rep3" if _RADIOLOG else "") \
            + ("|[A-Za-z0-9_]+" if _CLICK else "")
        L = [re.sub(r"^(b(?:eq|ne|lo|hi|hs|ls|lt|gt|ge|le|mi|pl)?)\s+(" + wide + r")$", r"\1.w \2", x)
             for x in L]
    L += ["stock:", f"bl #{SQUAL_POST:#x}"] + _addr("r3", SQUAL_BYTE) + [
          "ldrb r3, [r3]", "strb r3, [r4, #6]", "movs r3, #1", "pop {r4, r5, r6, pc}"]
    if _PINLOG and not _PINSCAN:                  # (data last: the assembler's call-target check disassembles the code in order)
        L += ["lptab:", ".byte " + ", ".join(str(x) for x in PL_PINS)]
    return L


def _lock_only_functions(addrs=None):
    f = {}
    regs = "r4, r5, r6"
    if _RADIOLOG:                    # the logger runs at every slot end; this diagnostic build has no phase lock (a clean phase, and no room)
        f["WRAD"] = ([f"push {{{regs}, lr}}"] + _stats("r4") + _snapshot() + ["movs r0, #0", f"strb r0, [r4, #{RL_VALID}]",
                      f"ldrb r0, [r4, #{RL_ARMED}]", "cmp r0, #0", "beq rlpre", "tst r6, #0x100", "beq rlpre"] + _capture("rp", "rlpre")
                     + [f"strh r0, [r4, #{RL_PHN}]", "ldr r2, [r1, #-0xc]", f"strh r2, [r4, #{RL_RN}]", "movs r0, #1", f"strb r0, [r4, #{RL_VALID}]",
                        "rlpre:"] + _addr("r3", RADIO_TIMER_ISR) + ["movs r0, #0", "blx r3"]
                     + _radiolog_block() + ["rldone:", f"pop {{{regs}, pc}}"])
        return f
    f["WRAD"] = ([f"push {{{regs}, lr}}"] + _stats("r4") + _lock_is_off("r0", "passthru")
                 + _snapshot() + _addr("r3", RADIO_TIMER_ISR) + ["movs r0, #0", "blx r3"]
                 + (_addr("ip", (addrs or {}).get("WCHS", TAIL) | 1) + ["blx ip"] if _CHAN else [])   # (CHAN diagnostic: count the slot against its hop index)
                 + _lock_block("done") + ["done:", f"pop {{{regs}, pc}}",
                    "passthru:", f"pop.w {{{regs}, lr}}"] + _addr("r3", RADIO_TIMER_ISR) + ["movs r0, #0", "bx r3"]
                 )
    return f


def _radiolog_block():
    """Radio-slot logger, run after the original radio ISR at every slot end. Needs r4 = STATS, r5 = RSTATE,
    r6 = pre-call flags. While armed, at each slot end with the radio active it uses the report-timer count phi (time since the
    last sensor-read tick) that WRAD took BEFORE the original radio ISR ran (so the ISR's own run time does not enter it), the step d = (phi - previous phi) mod R (R = the read period CC0) and the step change e2 = d - previous d
    reduced to (-R/2, R/2]. A slot grid that runs free against the read timer keeps d constant (e2 within the clock drift); a
    correction toward the dongle shows as a step in e2. Each slot end is classed idle / ack / miss as the statistics build does
    (ack: state 8 before and 4 after the previous slot; miss: state 6 or 4 before); e2 goes into that class's histogram
    and an event ring when |e2| > RL_EVT. e1 = d - R/2 (the grid should advance half a read period per slot) is summed per class:
    sum / count is the net drift of the grid against the read timer in us per slot."""
    return ([f"ldrb r0, [r4, #{RL_ARMED}]", "cmp r0, #0", "beq rldone",
             "tst r6, #0x100", "beq rldone",
             "ldrb r0, [r5, #2]", "cmp r0, #0", "beq rldone",
             f"ldrb r0, [r4, #{RL_VALID}]", "cmp r0, #0", "beq rldone",
             f"ldrh r0, [r4, #{RL_PHN}]", f"ldrh r2, [r4, #{RL_RN}]",
             "and r3, r6, #0xff", f"ldrb r1, [r4, #{RL_LASTPOST}]",
             "cmp r3, #8", "bne rlnot8",
             "cmp r1, #4", "ite eq", "moveq r3, #1", "movne r3, #0", "b rlcls",
             "rlnot8:", "cmp r3, #6", "beq rlmiss", "cmp r3, #4", "bne rlidle",
             "rlmiss:", "movs r3, #2", "b rlcls",
             "rlidle:", "movs r3, #0",
             "rlcls:", "ldrb r1, [r5, #0x186]", f"strb r1, [r4, #{RL_LASTPOST}]",
             f"ldr r1, [r4, #{RL_SLOT}]", "adds r1, #1", f"str r1, [r4, #{RL_SLOT}]",
             f"ldrb ip, [r4, #{RL_FLAGS}]",
             "tst ip, #1", "bne rlhp",
             f"strh r0, [r4, #{RL_PHI}]", "orr ip, ip, #1", f"strb ip, [r4, #{RL_FLAGS}]", "b rldone",
             "rlhp:", f"ldrh r1, [r4, #{RL_PHI}]", f"strh r0, [r4, #{RL_PHI}]",
             "subs r1, r0, r1", "it lt", "addlt r1, r1, r2",
             "lsrs r0, r2, #1", "subs r0, r1, r0", "push {r2}", "add.w ip, r4, r3, lsl #2", f"ldr r2, [ip, #{RL_SUM}]", "add r2, r0",
             f"str r2, [ip, #{RL_SUM}]", "pop {r2}", f"ldrb ip, [r4, #{RL_FLAGS}]",
             "tst ip, #2", "bne rlhd",
             f"strh r1, [r4, #{RL_D}]", "orr ip, ip, #2", f"strb ip, [r4, #{RL_FLAGS}]", "b rldone",
             "rlhd:", f"ldrh r0, [r4, #{RL_D}]", f"strh r1, [r4, #{RL_D}]",
             "subs r0, r1, r0",
             "lsrs r1, r2, #1", "cmp r0, r1", "it gt", "subgt r0, r0, r2",
             "rsb r1, r1, #0", "cmp r0, r1", "it lt", "addlt r0, r0, r2",
             "mov r1, r0",
             "cmp r0, #8", "it gt", "movgt r0, #8", "cmn r0, #8", "it lt", "mvnlt r0, #7", "adds r0, #8",
             "add.w r2, r3, r3, lsl #4", "lsls r2, r2, #1", "add r2, r4", f"add.w r2, r2, #{RL_H0}", "add.w r2, r2, r0, lsl #1",
             "ldrh r0, [r2]", "adds r0, #1", "strh r0, [r2]",
             f"cmp r1, #{RL_EVT}", "bgt rlev", f"cmn r1, #{RL_EVT}", "bge rldone",
             "rlev:", f"ldrb r0, [r4, #{RL_HEAD}]",
             f"ldrh ip, [r4, #{RL_SLOT}]", "and r1, r1, #0xff", "orr ip, ip, r1, lsl #16", "orr ip, ip, r3, lsl #24",
             "add.w r2, r4, r0, lsl #2", f"str ip, [r2, #{RL_RING}]",
             "adds r0, #1", "and r0, r0, #7", f"strb r0, [r4, #{RL_HEAD}]"])


def _radiolog_cmds():
    """GET 0x96 commands of the radio-slot logger (r0 = [7], r1 = STATS; reply through rep / rep3; r2, r3, r6 free):
    0xD0 clear the block and arm, 0xD1 disarm, 0xD6 read pointer = 0, 0xD5 read the 3 bytes at STATS + pointer (reply length 3) and
    advance the pointer."""
    return (["lrl0:", "movs r0, #0", "movs r3, #0", "lrl0c:", "str r0, [r1, r3]", "adds r3, #4", f"cmp r3, #{RL_END}", "bne lrl0c",
             "movs r0, #1", f"strb r0, [r1, #{RL_ARMED}]", "b rep",
             "lrl1:", "movs r0, #0", f"strb r0, [r1, #{RL_ARMED}]", "b rep",
             "lrl6:", "movs r0, #0", f"strb r0, [r1, #{RL_PTR}]", "b rep",
             "lrl5:", f"ldrb r3, [r1, #{RL_PTR}]", "add r6, r1, r3", "ldrb r0, [r6]", "ldrb r2, [r6, #1]", "ldrb r6, [r6, #2]",
             "orr r2, r2, r6, lsl #8", "adds r3, #3", f"strb r3, [r1, #{RL_PTR}]", "b rep3"])


def _pinlog_sample():
    """Button-pin logger: the cave function WPL, put in front of the sensor-burst call of the report tick (0x0E07CCF2, which also
    runs on the USB cable, unlike the radio slot ends). The burst's arguments, the return address and every register it keeps are
    left as they were. While armed it reads IN of P0, P1 and P2, keeps the 12 button-record pins packed into one 31-bit state and,
    when the state differs from the last one, stores (state, tick count) in the ring. The count goes up at every tick, so a time is
    count * report period (1000, 500, 250 or 125 us at 1, 2, 4 or 8 kHz)."""
    L = ["push {r0, r1, r2, r3, r4, lr}"] + _stats("r4") + ["bl plog", "pop {r0, r1, r2, r3}", "pop {r4, lr}", f"b.w #{BURST:#x}",
         "plog:", f"ldrb r0, [r4, #{PL_ARMED}]", "cbz r0, pret"]
    for i, (base, mask, sh) in enumerate(zip(PL_PORTS, PL_MASKS, PL_SHIFTS)):
        if i == 0:
            L += _addr("r1", base)
            L += ["ldr r0, [r1, #0xc]", f"movw r2, #{mask:#x}", "ands r0, r2"]
        else:
            L += [f"ldr r2, [r1, #{0x200 * i + 0xc:#x}]", f"movw r3, #{mask:#x}", "ands r2, r3", f"lsls r2, r2, #{sh}", "orrs r0, r2"]
    L += _addr("r2", PL_REPORTED) + ["ldrh r2, [r2]", "and r2, r2, #12", "orrs r0, r2"]
    L += [f"ldr r1, [r4, #{PL_TS}]", "adds r1, #1", f"str r1, [r4, #{PL_TS}]", f"ldr r2, [r4, #{PL_LAST}]", "cmp r0, r2", "beq pret",
          f"str r0, [r4, #{PL_LAST}]", f"ldrb r2, [r4, #{PL_HEAD}]", "add.w r3, r4, r2, lsl #3",
          f"str r0, [r3, #{PL_RING}]", f"str r1, [r3, #{PL_RING + 4}]", "adds r2, #1", f"cmp r2, #{PL_ENTRIES}", "it hs", "movhs r2, #0",
          f"strb r2, [r4, #{PL_HEAD}]", "pret:", "bx lr"]
    return L


def _pinlog_cmds():
    """GET 0x96 commands of the logger (r0 = [7], r1 = STATS; reply through rep / rep3; r2, r3, r6 free):
    0xD0 start (clears the ring, so an entry with a zero count is unused; logs the first state), 0xD1 stop, 0xD2 stop and dump the 12 PIN_CNF words to STATS + 12,
    0xD6 read pointer = 0, 0xD5 read the 3 bytes at STATS + pointer (reply length 3) and advance the pointer."""
    return (["lpl0:", "movs r0, #0", f"movs r3, #{PL_RING}", "lpl0c:", "str r0, [r1, r3]", "adds r3, #4",
            f"cmp r3, #{PL_RING + 8 * PL_ENTRIES}", "bne lpl0c",
            "movs r0, #1", f"strb r0, [r1, #{PL_ARMED}]", "movs r0, #0", f"strb r0, [r1, #{PL_HEAD}]", f"str r0, [r1, #{PL_TS}]",
            "mvns r2, r0", f"str r2, [r1, #{PL_LAST}]", "movs r0, #1", "b rep",
            "lpl1:", "movs r0, #0", f"strb r0, [r1, #{PL_ARMED}]", "b rep",
            "lpl6:", "movs r0, #0", f"strb r0, [r1, #{PL_PTR}]", "b rep",
            "lpl5:", f"ldrb r3, [r1, #{PL_PTR}]", "add r6, r1, r3", "ldrb r0, [r6]", "ldrb r2, [r6, #1]", "ldrb r6, [r6, #2]",
            "orr r2, r2, r6, lsl #8", "adds r3, #3", f"strb r3, [r1, #{PL_PTR}]", "b rep3",
            "lpl2:", "adr.w r6, lptab", "movs r3, #0", "movs r0, #0", f"strb r0, [r1, #{PL_ARMED}]",
            "lpl2l:", "ldrb r0, [r6, r3]", "lsrs r2, r0, #5", "lsls r2, r2, #9", f"movw ip, #{PL_PORTS[0] & 0xFFFF:#x}",
            f"movt ip, #{PL_PORTS[0] >> 16:#x}", "add r2, ip", "and r0, r0, #31", "add.w r2, r2, r0, lsl #2", "ldr.w r0, [r2, #0x80]",
            "add.w r2, r1, r3, lsl #2", f"str r0, [r2, #{PL_CFG}]", "adds r3, #1", f"cmp r3, #{len(PL_PINS)}", "bne lpl2l",
            "movs r0, #1", "b rep"])


def _pinscan_sample():
    """Pin scan: the cave function WPL of the PINSCAN build, at the logger's place (in front of the report tick's sensor-burst call,
    0x0E07CCF2). While armed it reads IN of P0, P1, P2 and P6 and adds one to the byte counter (saturating at 255) of every pin 0..15 whose
    level differs from the last tick's. Same contract as the logger's: the burst gets the caller's r0..r3 and return address, r4..r7 are kept."""
    assert PS_PORTS == (0, 1, 2, 6)
    L = ["push {r0, r1, r2, r3, r4, lr}"] + _stats("r4") + ["bl pscan", "pop {r0, r1, r2, r3}", "pop {r4, lr}", f"b.w #{BURST:#x}",
         "pscan:", f"ldrb r0, [r4, #{PS_ARMED}]", "cmp r0, #0", "beq psret",
         "push {r5, r6, r7, lr}", f"ldr r1, [r4, #{PS_TS}]", "adds r1, #1", f"str r1, [r4, #{PS_TS}]"] + _addr("r5", PS_GPIO)
    for k, port in enumerate(PS_PORTS):
        L += [f"ldr.w r0, [r5, #{0x200 * port + 0xC:#x}]", f"movs r1, #{k}", "bl psport"]
    L += ["pop {r5, r6, r7, lr}", "psret:", "bx lr",
          # psport: r0 = IN of port index r1; counts each pin 0..15 that changed since the last tick; clobbers r2, r3, r6, r7
          "psport:", "add.w r2, r4, r1, lsl #2", f"ldr r7, [r2, #{PS_LAST}]", f"str r0, [r2, #{PS_LAST}]", "eors r7, r0", "uxth r7, r7",
          "add.w r2, r4, r1, lsl #4", f"adds r2, #{PS_CNT}",
          "psbit:", "cbz r7, psdone", "rbit r3, r7", "clz r3, r3", "ldrb r6, [r2, r3]"] + ([] if PS_BROKEN == "nosat" else ["cmp r6, #0xff", "beq psnext"]) + ["adds r6, #1",
          "strb r6, [r2, r3]",
          "psnext:", "subs r3, r7, #1", "ands r7, r3", "b psbit",
          "psdone:", "bx lr"]
    return L


def _pinscan_cmds():
    """Tail function WPSC: the GET 0x96 commands of the pin scan, entered from WGET for 0xD1..0xD7 with WGET's frame (push {r4, r5, r6, lr},
    r4 = packet, r0 = [7], r1 = STATS); replies and returns like WGET. r2, r3, r5, r6, ip, lr free; r7, r8 pushed here.
    0xD7 start, read only; 0xD3 start and connect the input buffer of every untouched pin (PIN_CNF exactly PS_RESET); 0xD4 the same with the
    pull-up on. A start first restores what an earlier start touched, clears the counters and the tick count, takes the current levels as the
    last sample, then arms; reply = the number of pins it touched. 0xD1 stop: disarm, then put every touched pin back to PS_RESET; reply 1.
    0xD5 / 0xD6 are the logger's read commands (3 bytes at STATS + pointer)."""
    assert PS_PORTS == (0, 1, 2, 6) and PS_NPINS == (12, 12, 12, 14)

    def gpio(k, out, lbl):           # out = base of the port at index k (3 -> P6); uses ip
        return [f"mov {out}, {k}", f"cmp {k}, #3", f"bne {lbl}", f"movs {out}, #6", f"{lbl}:", f"lsls {out}, {out}, #9",
                f"movw ip, #{PS_GPIO & 0xFFFF:#x}", f"movt ip, #{PS_GPIO >> 16:#x}", f"add {out}, ip"]

    def npins(k, lbl):               # r8 = pins on the port at index k
        return ["mov.w r8, #12", f"cmp {k}, #3", f"bne {lbl}", "mov.w r8, #14", f"{lbl}:"]
    return (["cmp r0, #0xd7", "beq lps0", "cmp r0, #0xd3", "beq lps3", "cmp r0, #0xd4", "beq lps4", "cmp r0, #0xd5", "beq lpl5",
             "cmp r0, #0xd6", "beq lpl6", "b lps1",                                      # 0xD1, 0xD2: stop
             "lps0:", "movs r6, #0", "b lpsst",
             "lps3:", "movs r6, #1", "b lpsst",
             "lps4:", "movs r6, #2",
             "lpsst:", "movs r0, #0", f"strb r0, [r1, #{PS_ARMED}]", "bl lpsrs", "push {r7, r8}",
             f"strb r6, [r1, #{PS_MODE}]", "movs r0, #0", f"str r0, [r1, #{PS_TS}]", f"movs r3, #{PS_CNT}",
             "lpsz:", "str r0, [r1, r3]", "adds r3, #4", f"cmp r3, #{PS_END}", "bne lpsz",
             "movs r2, #0",
             "lpsk:"] + gpio("r2", "r5", "lpsk1") + npins("r2", "lpsk2") + ["movs r3, #0",
             "lpsp:", "cmp r6, #0", "beq lpsn", "add.w lr, r5, r3, lsl #2", "ldr.w r7, [lr, #0x80]"]
             + (["tst r7, #2", "beq lpsn"] if PS_BROKEN == "anypin" else [f"cmp r7, #{PS_RESET}", "bne lpsn"]) + [
             f"movs r7, #{PS_SET[1]}", "cmp r6, #2", "bne lpsw", f"movs r7, #{PS_SET[2]}", "lpsw:", "str.w r7, [lr, #0x80]",
             "add.w lr, r1, r2, lsl #2", f"ldr.w r7, [lr, #{PS_TOUCH}]", "mov.w ip, #1", "lsl.w ip, ip, r3", "orr.w r7, r7, ip",
             f"str.w r7, [lr, #{PS_TOUCH}]", "adds r0, #1",
             "lpsn:", "adds r3, #1", "cmp r3, r8", "bne lpsp",
             "ldr r7, [r5, #0xc]", "add.w lr, r1, r2, lsl #2", f"str.w r7, [lr, #{PS_LAST}]",
             "adds r2, #1", f"cmp r2, #{len(PS_PORTS)}", "bne lpsk",
             "movs r3, #1", f"strb r3, [r1, #{PS_ARMED}]", "pop {r7, r8}", "b rep",
             "lps1:", "movs r0, #0", f"strb r0, [r1, #{PS_ARMED}]", "nop.w" if PS_BROKEN == "nores" else "bl lpsrs", "movs r0, #1", "b rep",
             "lpl6:", "movs r0, #0", f"strb r0, [r1, #{PL_PTR}]", "b rep",
             "lpl5:", f"ldrb r3, [r1, #{PL_PTR}]", "add r6, r1, r3", "ldrb r0, [r6]", "ldrb r2, [r6, #1]", "ldrb r6, [r6, #2]",
             "orr r2, r2, r6, lsl #8", "adds r3, #3", f"strb r3, [r1, #{PL_PTR}]", "b rep3",
             # lpsrs: every pin in the touched masks (limited to the port's pins) back to PS_RESET, masks cleared; keeps r0, r1, r6
             "lpsrs:", "push {r7, r8, lr}", "movs r2, #0",
             "lpsrk:"] + gpio("r2", "r5", "lpsr1") + npins("r2", "lpsr2") + [
             "mov.w ip, #1", "lsl.w ip, ip, r8", "sub.w r8, ip, #1",
             "add.w lr, r1, r2, lsl #2", f"ldr.w r7, [lr, #{PS_TOUCH}]", "and.w r7, r7, r8", "movs r3, #0", f"str.w r3, [lr, #{PS_TOUCH}]",
             "lpsrp:", "cbz r7, lpsrn", "lsrs r7, r7, #1", "blo lpsrq", "add.w lr, r5, r3, lsl #2", f"mov.w ip, #{PS_RESET}",
             "str.w ip, [lr, #0x80]",
             "lpsrq:", "adds r3, #1", "b lpsrp",
             "lpsrn:", "adds r2, #1", f"cmp r2, #{len(PS_PORTS)}", "bne lpsrk", "pop {r7, r8, pc}",
             "rep3:", "strb r0, [r4, #6]", "strb r2, [r4, #7]", "lsrs r2, r2, #8", "strb r2, [r4, #8]", "movs r3, #3", "pop {r4, r5, r6, pc}",
             "rep:", "strb r0, [r4, #6]", "movs r3, #1", "pop {r4, r5, r6, pc}"])


def _click_core():
    """Cave function WCKR: the two-contact click modes, shared by the tick poll (WCLK) and the button-edge hook (WEDG). It reads the NC and NO pin of
    the left and right switch and keeps a logical state per button (0 released, 1 pressed); when the state changes it reports the click through
    the firmware's own report function 0x230016AC with the arguments the debounce engine would use (action byte and binding pointer of the
    active profile), with CK_INJ set so the hook lets it through. Each button has its own mode (HD_FLAGS, bits 1-2 left, 3-4 right):
      0 stock: nothing, except releasing a click that fast or safe left pressed when the mode was switched back
      1 fast : the state follows the NC contact (open = pressed) once a level has held for F ticks (CK_FILTER_US, rounded up)
      2 safe : a latch: NC open and NO closed = pressed, NC closed and NO open = released, anything else keeps the state
    Called from the edge hook (CK_EDGE set), fast mode uses the safe rule: an edge only reports when both contacts agree, so the fast-mode filter
    still decides everything the contacts alone cannot (a short lift of the top contact, a bounce).
    A try-lock (CK_BUSY) keeps the tick poll and the edge interrupt from running it at once: whoever finds it taken returns (the next tick or edge catches up).
    Preserves r0-r8 and lr; clobbers ip and the flags. Registers inside: r4 HD_FLAGS, r5 P0 inputs, r6 P2 inputs, r7 STATS, r8 filter ticks."""
    dp = _img()
    L = ["push {r0, r1, r2, r3, r4, r5, r6, r7, r8, lr}"] + _stats("r7") + [
         f"add.w r0, r7, #{CK_BUSY}", "ldrexb r1, [r0]", "cmp r1, #0", "bne ckbusy", "movs r1, #1", "strexb r2, r1, [r0]", "cmp r2, #0", "bne ckbusy",
         f"ldrb r4, [r7, #{HD_FLAGS}]", "tst r4, #0x1e",
         "bne ckgo", f"ldrb r0, [r7, #{CK_S}]", f"ldrb r1, [r7, #{CK_S + 1}]", "orrs r0, r1", "beq ckdone",
         "ckgo:"] + _addr("r5", CK_PINS[0][0] + 0xC) + ["ldr r5, [r5]"] + _addr("r6", CK_PINS[1][0] + 0xC) + ["ldr r6, [r6]"] + _addr("r0", AACB_TPMS) + [
         "ldrb r0, [r0]", "add.w r0, r0, r0, lsl #1", "adds r0, #9", "movs r1, #10", dp.udiv("r8", "r0", "r1"),
         f"ubfx r0, r5, #{CK_PINS[0][1]}, #1", f"ubfx r1, r5, #{CK_PINS[0][2]}, #1", "movs r2, #0", "bl ckb",
         f"ubfx r0, r6, #{CK_PINS[1][1]}, #1", f"ubfx r1, r6, #{CK_PINS[1][2]}, #1", "movs r2, #1", "bl ckb",
         "ckdone:", "movs r0, #0", f"strb r0, [r7, #{CK_BUSY}]",
         "ckbusy:", "pop {r0, r1, r2, r3, r4, r5, r6, r7, r8, lr}", "bx lr",
         # ckb: r0 = NC level, r1 = NO level, r2 = button 0 (left) / 1 (right); keeps r4..r8; clobbers r0-r3, ip, lr (ip = mode, lr = state)
         "ckb:", "push {r2, lr}", "add.w r3, r7, r2", "lsl.w ip, r2, #1", "add.w ip, ip, #1", "lsr.w ip, r4, ip", "and.w ip, ip, #3",
         f"ldrb lr, [r7, #{CK_EDGE}]", "cmp ip, #1", "it eq", "cmpeq lr, #1", "it eq", "moveq ip, #2",           # from the edge hook, fast mode acts like safe
         f"ldrb lr, [r3, #{CK_S}]", "cmp ip, #2", "beq cksafe", "cmp ip, #1", "beq ckfast",
         "movs r0, #0", "b ckchg",
         "cksafe:", "eors r1, r0", "it eq", "moveq r0, lr", "b ckchg",
         "ckfast:", "cmp r0, lr", "bne ckf1", "movs r0, #0", f"strb r0, [r3, #{CK_C}]", "mov r0, lr", "b ckchg",
         "ckf1:", f"ldrb r1, [r3, #{CK_C}]", "adds r1, #1", "cmp r1, r8", "blo ckf2", "movs r1, #0", f"strb r1, [r3, #{CK_C}]", "b ckchg",
         "ckf2:", f"strb r1, [r3, #{CK_C}]", "mov r0, lr",
         "ckchg:", "cmp r0, lr", "beq ckret", f"strb r0, [r3, #{CK_S}]", "mov.w ip, #1", f"strb ip, [r7, #{CK_INJ}]",
         "mov r1, r0"] + _addr("r3", 0x2300AE77) + ["ldrb r3, [r3]", "rsb r0, r3, r3, lsl #3", "adds r2, #2", "add.w r0, r0, r2, lsl #4"] + _addr("ip", 0x2300AA21) + [
         "add r0, ip", "adds r3, r0, #4", "ldrb r0, [r0, #2]"] + _addr("ip", DISPATCH | 1) + ["blx ip", "mov.w ip, #0", f"strb ip, [r7, #{CK_INJ}]",
         "ckret:", "pop {r2, pc}"]
    return L


def _click_poll():
    """Cave function WCLK, put in front of the sensor-burst call of the report tick (0x0E07CCF2): runs the click core, then the burst with the arguments
    and the return address it was called with (the core keeps r0-r3; lr is saved on an 8-byte aligned stack)."""
    return (["push {r3, lr}"] + _addr("ip", TAILADDR.get("WCKR", CAVE3) | 1) + ["blx ip", "pop {r3, lr}"] + _addr("ip", BURST | 1) + ["bx ip"])


def _click_edge():
    """Cave function WEDG: the first 8 bytes of the stock button edge handler 0x23000E10(btn, level) jump here. It runs the click core with the safe
    rule (CK_EDGE), so a click is reported from the interrupt of the pin the stock engine arms, not up to a read tick later; then it executes the
    8 displaced bytes (push.w {r3-r8, sb, lr}; mov r5, r0; ldr r0, =0x230084A8) and continues in the stock handler. The stock engine keeps running
    unchanged (its report for buttons 2 and 3 is dropped by WDSP in fast and safe mode). Arguments r0, r1 and lr are kept."""
    return (["push {r3, lr}"] + _stats("ip") + ["movs r3, #1", f"strb r3, [ip, #{CK_EDGE}]"] + _addr("ip", TAILADDR.get("WCKR", CAVE3) | 1) + ["blx ip"]
            + _stats("ip") + ["movs r3, #0", f"strb r3, [ip, #{CK_EDGE}]", "pop {r3, lr}",
                              "push.w {r3, r4, r5, r6, r7, r8, sb, lr}", "mov r5, r0"] + _addr("r0", EDGE_OBJ) + _addr("ip", EDGE_RESUME | 1) + ["bx ip"])


def _abs_total():
    """Cave function WTOT, called (bl) in place of the two `sum += sample` accumulations of the motion callback 0x0E0705F8 (20 bytes at ABS_ACC_SITE).
    r0 = the sample (kept), r1..r3 and ip are free there. Does the stock accumulation of dx and dy, and adds the same to the running totals."""
    return (_addr("r2", ACC_X) + ["ldrh r3, [r0, #2]", "ldrh r1, [r2]", "add r1, r3", "strh r1, [r2]"]
            + _stats("ip") + [f"ldrh r1, [ip, #{ABS_TX}]", "add r1, r3", f"strh r1, [ip, #{ABS_TX}]"]
            + _addr("r2", ACC_Y) + ["ldrh r3, [r0, #4]", "ldrh r1, [r2]", "add r1, r3", "strh r1, [r2]",
                                    f"ldrh r1, [ip, #{ABS_TY}]", "add r1, r3", f"strh r1, [ip, #{ABS_TY}]", "bx lr"])


def _abs_send():
    """Cave function WSND, called (bl) in place of the `bl 0x0E084EA0` of report 9 (the motion send): r1 = the message buffer, the payload dx at
    r1 + 4 and dy at r1 + 6. With the setting on, the payload becomes the running totals AS OF THIS SAMPLE (so every motion frame carries its own
    sample's totals and the receiver's deltas are spread over the frames exactly like the stock deltas); then the stock send function runs (tail call)."""
    return (_stats("r2") + [f"ldrb r3, [r2, #{HD_FLAGS}]", f"tst r3, #{HD_F_ABS}", "beq asnd",
                            f"ldrh r3, [r2, #{ABS_TX}]", "strh r3, [r1, #4]", f"ldrh r3, [r2, #{ABS_TY}]", "strh r3, [r1, #6]",
                            "asnd:"] + _addr("ip", SEND | 1) + ["bx ip"])


def _abs_hdr():
    """Cave function WHDR, called (movw/movt/blx ip: it is RAM code) in place of the 16 bytes of the frame builder 0x0E088A20 that write the
    motion frame's header, dx, dy and the pending flags. Same effects as the stock bytes, except when the totals setting is on: the header is r0 | 8
    (r0 is 2 there), and a frame whose queue entry holds 0, 0 -- built for a button or wheel event, no motion queued -- carries the LIVE running totals.
    (Left as 0, 0 a receiver would read "the totals are now 0" and the position would teleport: found on the hardware with double clicks.) A motion frame
    keeps its entry, which WSND filled with the totals of its own sample. Entered with r0 = 2, r2 = 1, r3 = &B1FA, r4 = the frame buffer, r5 = dy,
    [sp + 4] = dx."""
    return (["push {r1, r7}", "strb r0, [r3]", "ldrsh.w r6, [sp, #12]"] + _addr("r3", RAM_B1F9) + _stats("r1")
            + [f"ldrb ip, [r1, #{HD_FLAGS}]", f"tst ip, #{HD_F_ABS}", "mov ip, r0", "beq ahs",
               "orr ip, ip, #8", "orrs r7, r5, r6", "bne ahs",
               f"ldrh r6, [r1, #{ABS_TX}]", f"ldrh r5, [r1, #{ABS_TY}]",
               "ahs:", "strb ip, [r4, #2]", "strh r6, [r4, #4]", "strh r5, [r4, #6]", "strb r2, [r3]", "pop {r1, r7}", "bx lr"])


def _abs_retx():
    """Cave function WRTX, called (movw/movt/blx ip: RAM code) in place of the 16 bytes of the slot-end handler 0x0E088B6C that, for a frame that
    got no ACK, copy the staged frame B2D4 to the radio buffer B354 again. With the setting on and a motion frame in the stage (length 7, header 0x0A),
    dx and dy are refreshed from the running totals first, so a resend carries the newest position instead of the one it was built with (the motion
    queued behind it then needs no slot of its own). Same copy as stock otherwise. Entered with r4 = RSTATE; r0..r3 and ip are free."""
    return (["push {lr}", "ldrb.w r2, [r4, #0xc6]"] + _addr("r1", RAM_B2D4) + _stats("r0")
            + [f"ldrb r3, [r0, #{HD_FLAGS}]", f"tst r3, #{HD_F_ABS}", "beq arx",
               "cmp r2, #7", "bne arx", "ldrb r3, [r1, #2]", "and r3, r3, #15", "cmp r3, #10", "bne arx",
               f"ldrh r3, [r0, #{ABS_TX}]", "strh r3, [r1, #4]", f"ldrh r3, [r0, #{ABS_TY}]", "strh r3, [r1, #6]",
               "arx:", "adds r2, #1", "add.w r0, r1, #0x80"] + _addr("ip", MEMCPY_RAM | 1) + ["blx ip", "pop {pc}"])


def _click_hook():
    """Cave function WDSP: the first 8 bytes of the click report function 0x230016AC (RAM code) are replaced by a jump here. In fast
    and safe mode (per button; mode 3 is not a mode: stock) a report for button 2 (left) or 3 (right) that does not come from our own
    code (CK_INJ clear) is dropped: the stock state machine keeps running, only its report disappears. Everything else runs the
    displaced instructions and returns into the function at 0x230016B4. Uses ip (free at this point of the AAPCS)."""
    dp = _img()
    return _addr("ip", STATS + HD_FLAGS) + ["ldrb ip, [ip]", "cmp r2, #2", "beq wl", "cmp r2, #3", "bne wstock", f"ubfx ip, ip, #{CM_SHIFT[1]}, #2", "b wm",
         "wl:", f"ubfx ip, ip, #{CM_SHIFT[0]}, #2", "wm:", "subs.w ip, ip, #1", "cmp ip, #1", "bhi wstock"] \
        + _addr("ip", STATS + CK_INJ) + ["ldrb ip, [ip]", "cmp ip, #0", "bne wstock", "bx lr",
         "wstock:", "push.w {r4, r5, r6, r7, r8, lr}", "cmp r1, #1", "mov r4, r3"] + _addr("ip", (DISPATCH + 8) | 1) + ["bx ip"]


def _sync_count():
    """Cave function WSYN (tail), called (movw / movt / blx ip: it is RAM code) in place of 12 bytes of the stock ACK handler at SYN_SITE, reached only for a
    dongle correction frame `0xAA, byte` that passed the duplicate filter. Counts it, then does what the 12 bytes did (r3 = r3 ^ 1; [r5] = r3; r2 = [r2];
    r3 = byte). r0 and r1 are live in the handler (r0 = 0 is stored to timer registers later) and are saved; ip and the flags are free."""
    return (["push {r0, r1}", "ldrb.w r0, [r4, #0x149]"] + _stats("ip")
            + [f"strh r0, [ip, #{SY_LAST}]", f"ldrh r1, [ip, #{SY_TOTAL}]", "adds r1, #1", f"strh r1, [ip, #{SY_TOTAL}]",
               f"movs r1, #{SY_C28}", "cmp r0, #0x28", "beq sin",
               f"movs r1, #{SY_C32}", "cmp r0, #0x32", "beq sin",
               f"movs r1, #{SY_BIG}", f"cmp r0, #{SYN_BIG}", "bhs sin",
               f"movs r1, #{SY_OTHER}",
               "sin:", "ldrh r0, [ip, r1]", "adds r0, #1", "strh r0, [ip, r1]", "pop {r0, r1}",
               "eor r3, r3, #1", "strb r3, [r5]", "ldrh r2, [r2]", "ldrb.w r3, [r4, #0x149]", "bx lr"])


def _sync_reply():
    """Cave function WSYC (tail): the GET 0x96 wrapper WGET branches here for request length 4 with its frame still on the stack (push {r4, r5, r6, lr}, r4 =
    the packet). [7] = counter 0..5 (SY_TOTAL + 2 x index): reply [6..7] = value, [8] = index, length 3; [7] = 6 zeroes the counters (reply value 0);
    anything else replies 0."""
    return (["ldrb r0, [r4, #7]"] + _stats("r1")
            + ["cmp r0, #6", "beq syr", "cmp r0, #5", "bhi syo", "add.w r1, r1, r0, lsl #1", f"ldrh r2, [r1, #{SY_TOTAL}]", "b syd",
               "syr:", "movs r2, #0", f"str r2, [r1, #{SY_TOTAL}]", f"str r2, [r1, #{SY_TOTAL + 4}]", f"str r2, [r1, #{SY_TOTAL + 8}]", "b syd",
               "syo:", "movs r2, #0",
               "syd:", "strb r2, [r4, #6]", "lsrs r2, r2, #8", "strb r2, [r4, #7]", "strb r0, [r4, #8]", "movs r3, #3", "pop {r4, r5, r6, pc}"])


def _chan_slot():
    """Cave function WCHS (tail), called with `bl` by the slot-end wrapper WRAD right after the stock slot-end handler ran (r4 = STATS, r5 = RSTATE, r6 = the flags WRAD took before the
    handler: state | 0x100 slot end pending | hop index << 16; r4-r6 are kept). When a slot end was pending and the radio is active it classes the slot with the rule of the statistics build
    (acked: state 8 before and the previous slot's end state 4; missed: state 6 or 4 before; else idle), counts acked and missed slots against the hop index (0..4), and keeps the hop
    table (5 bytes) and the low byte of RADIO FREQUENCY beside the counters. The previous end state is remembered whenever the slot counted at all."""
    return (["push {lr}", "tst r6, #0x100", "beq cdone", "ldrb r0, [r5, #2]", "cmp r0, #0", "beq cdone",
             "and r3, r6, #0xff", f"ldrb r1, [r4, #{CH_LASTPOST}]", "ldrb r2, [r5, #0x186]", f"strb r2, [r4, #{CH_LASTPOST}]",
             "cmp r3, #8", "bne cnot8", "cmp r1, #4", "bne cdone", "movs r0, #0", "b ccount",
             "cnot8:", "cmp r3, #6", "beq cmiss", "cmp r3, #4", "bne cdone",
             "cmiss:", "movs r0, #5",
             "ccount:", "ubfx r1, r6, #16, #8", "cmp r1, #5", "bhs cdone", "add r1, r0", "add.w ip, r4, r1, lsl #1",
             f"ldrh r0, [ip, #{CH_ACK}]", "adds r0, #1", f"strh r0, [ip, #{CH_ACK}]"]
            + _addr("r0", HOP_TABLE) + ["ldr r1, [r0]", f"str r1, [r4, #{CH_LIST}]", "ldrb r1, [r0, #4]", f"strb r1, [r4, #{CH_LIST + 4}]"]
            + _addr("r0", RADIO_FREQ) + ["ldr r1, [r0]", f"strb r1, [r4, #{CH_LIST + 5}]", "cdone:", "pop {pc}"])


def _sens_count():
    """Cave function WSNS (tail), called by WPTH first thing for every decoded frame (WPTH has pushed r0 and lr; r1-r3 and ip are free there). Keeps r4-r6; clobbers r0-r3, ip."""
    inc16 = lambda off: [f"ldrh r0, [r4, #{off}]", "adds r0, #1", f"strh r0, [r4, #{off}]"]
    inc32 = lambda off: [f"ldr r0, [r4, #{off}]", "adds r0, #1", f"str r0, [r4, #{off}]"]
    return (["push {r4, r5, r6, lr}"] + _stats("r4") + _addr("r5", LAT_SAMPLE) + [
        "ldrb r6, [r5]", "ldrb r0, [r5, #1]", "ldrsh r2, [r5, #2]", "ldrsh r3, [r5, #4]", "mov r5, r0",
        "cmp r2, #0", "it lt", "rsblt r2, r2, #0", "cmp r3, #0", "it lt", "rsblt r3, r3, #0"]
        + inc32(SN_FRAMES) + ["cbz r6, snm"] + inc32(SN_MOT) + ["snm:", "cbz r5, snl"] + inc32(SN_LIFT) + ["snl:",
        "cmp r2, r3", "ite hs", "movhs r1, r2", "movlo r1, r3", "adds r2, r2, r3",                       # r1 = the larger |delta|, r2 = |dx| + |dy|
        "cmp r1, #32", "blo snsp"] + inc16(SN_SP32) + ["cmp r1, #128", "blo snev"] + inc16(SN_SP128) + ["cmp r1, #512", "blo snev"] + inc16(SN_SP512) + [
        "snev:", "lsrs r1, r1, #2", "cmp r1, #255", "it hi", "movhi r1, #255", f"movs r0, #{SN_EV_SPIKE}", "bl snring",
        "snsp:",
        "cbz r5, snnl", "cbz r2, snnl"] + inc32(SN_LEAK) + [f"ldr r0, [r4, #{SN_LEAKSUM}]", "adds r0, r0, r2", f"str r0, [r4, #{SN_LEAKSUM}]", "snnl:",
        f"ldrb r0, [r4, #{SN_PREVL}]", f"strb r5, [r4, #{SN_PREVL}]", "cmp r0, r5", "beq sntr",
        "cbnz r5, snoff"] + inc16(SN_LAND) + [                                                           # landed (Lift_Stat 1 -> 0): log the lift duration, start waiting for motion
        f"ldrh r0, [r4, #{SN_LIFTRUN}]", f"movs r1, #{SN_LDUR}", "bl snbin", "movs r0, #0", f"strh r0, [r4, #{SN_LIFTRUN}]", "movs r0, #1", f"strh r0, [r4, #{SN_LANDWAIT}]",
        f"movs r0, #{SN_EV_LAND}", "movs r1, #0", "bl snring", "b sntr",
        "snoff:"] + inc16(SN_LIFTOFF) + ["movs r0, #0", f"strh r0, [r4, #{SN_LIFTRUN}]", f"strh r0, [r4, #{SN_LANDWAIT}]",       # lifted: stop waiting
        f"movs r0, #{SN_EV_LIFTOFF}", "movs r1, #0", "bl snring",
        "sntr:", "cbz r5, snnr", f"ldrh r0, [r4, #{SN_LIFTRUN}]", "adds r0, #1", f"strh r0, [r4, #{SN_LIFTRUN}]",
        "snnr:", f"ldrh r0, [r4, #{SN_LANDWAIT}]", "cbz r0, snw",             # waiting for the first motion after a landing (stored as frames + 1; 0 = not waiting)
        "cbz r2, snwc", "subs r0, #1", f"movs r1, #{SN_FIRST}", "bl snbin", "movs r0, #0", f"strh r0, [r4, #{SN_LANDWAIT}]", "b snw",
        "snwc:", "adds r0, #1", f"strh r0, [r4, #{SN_LANDWAIT}]",
        "snw:"] + _addr("r1", SENS_BD22) + ["ldrb r0, [r1]", f"ldrb r1, [r1, #{SENS_BD23 - SENS_BD22}]", "cmp r1, #1", "beq snbad", "and r3, r0, #0xf7", "cmp r3, #0xb7", "beq sndone",
        "snbad:"] + inc16(SN_BAD) + _addr("r1", SENS_BD22) + ["ldrb r1, [r1]", f"movs r0, #{SN_EV_BAD}", "bl snring",
        "sndone:", "pop {r4, r5, r6, pc}",
        # snbin: bin of r0 (frames) into the 7 x u16 histogram at STATS + r1; keeps r2, r4-r6; clobbers r0, r1, r3, ip
        "snbin:", "movs r3, #0", "cmp r0, #8", "blo snb", "movs r3, #1", "cmp r0, #32", "blo snb", "movs r3, #2", "cmp r0, #128", "blo snb", "movs r3, #3", "cmp r0, #512", "blo snb",
        "movs r3, #4", "cmp r0, #2048", "blo snb", "movs r3, #5", "cmp r0, #8192", "blo snb", "movs r3, #6",
        "snb:", "add r1, r4", "add.w r1, r1, r3, lsl #1", "ldrh r0, [r1]", "adds r0, #1", "strh r0, [r1]", "bx lr",
        # snring: event kind r0, info r1 into the ring; keeps r2, r4-r6; clobbers r0, r3, ip
        "snring:", f"ldrb r3, [r4, #{SN_HEAD}]", f"ldr ip, [r4, #{SN_FRAMES}]", "uxth ip, ip", "orr ip, ip, r0, lsl #16", "orr ip, ip, r1, lsl #24", "add.w r0, r4, r3, lsl #2",
        f"str ip, [r0, #{SN_RING}]", "adds r3, #1", "and r3, r3, #7", f"strb r3, [r4, #{SN_HEAD}]", "bx lr"])


def _sens_reply():
    """Cave function WSYC for the SENS build (GET 0x96 request length 4, WGET branches here with its frame on the stack, r4 = the packet): [7] = 0..51 replies the u16 at SN_FRAMES + 2 x [7]
    (the counters part of the block, bytes 16..119); [7] = 0xFE zeroes bytes 16..119 (reply 0); anything else replies 0. Reply [6..7] = value, [8] = [7], length 3."""
    return (["ldrb r0, [r4, #7]"] + _stats("r1")
            + ["cmp r0, #0xfe", "beq chr", "cmp r0, #51", "bhi cho", "add.w r1, r1, r0, lsl #1", f"ldrh r2, [r1, #{SN_FRAMES}]", "b chd2",
               "chr:", "movs r2, #0", f"add r1, #{SN_FRAMES}", f"movs r3, #{(SN_END - SN_FRAMES) // 4}", "chz:", "str r2, [r1], #4", "subs r3, #1", "bne chz", "b chd2",
               "cho:", "movs r2, #0",
               "chd2:", "strb r2, [r4, #6]", "lsrs r2, r2, #8", "strb r2, [r4, #7]", "strb r0, [r4, #8]", "movs r3, #3", "pop {r4, r5, r6, pc}"])


def _chan_reply():
    """Cave function WSYC for the CHAN build: the GET 0x96 wrapper WGET branches here for request length 4 with its frame still on the stack (push {r4, r5, r6, lr}, r4 =
    the packet). [7] = 0..12: reply [6..7] = the u16 at CH_ACK + 2 x [7] (ack[5], miss[5], hop table bytes 0-1, 2-3, 4 + RADIO FREQUENCY low byte), [8] = [7], length 3;
    [7] = 13 zeroes the counters, the table copy and the end-state byte (reply value 0); anything else replies 0."""
    return (["ldrb r0, [r4, #7]"] + _stats("r1")
            + ["cmp r0, #13", "beq chr", "cmp r0, #12", "bhi cho", "add.w r1, r1, r0, lsl #1", f"ldrh r2, [r1, #{CH_ACK}]", "b chd2",
               "chr:", "movs r2, #0"] + [f"str r2, [r1, #{CH_ACK + 4 * k}]" for k in range(7)] + ["b chd2",
               "cho:", "movs r2, #0",
               "chd2:", "strb r2, [r4, #6]", "lsrs r2, r2, #8", "strb r2, [r4, #7]", "strb r0, [r4, #8]", "movs r3, #3", "pop {r4, r5, r6, pc}"])


def _lat_now(dst):
    """dst = the read timer's count now (software capture into CC2); leaves ip = the timer base."""
    return [f"movw ip, #{REPORT_TIMER & 0xFFFF:#x}", f"movt ip, #{REPORT_TIMER >> 16:#x}", "movs r0, #1", f"str r0, [ip, #{LAT_CAP:#x}]",
            f"ldr {dst}, [ip, #{LAT_CC2:#x}]"]


def _lat_sub(end, start, tag):
    """r0 = end - start, plus the period (CC0) when the count wrapped between the two (ip = the timer base; clobbers r3 and the flags)."""
    return [f"subs r0, {end}, {start}", f"bge.w {tag}", f"ldr r3, [ip, #{LAT_CC0:#x}]", "adds r0, r0, r3", f"{tag}:"]


def _lat_bin():
    """Cave function WLTB: r0 = a time in us (below about 1000), r1 = a histogram's offset in STATS: count it in its 10 us bin (the last bin is >= 110 us; x / 10 is
    (x * 205) >> 11, exact below 1029). Clobbers r0-r3, keeps ip."""
    return ["movs r2, #205", "muls r0, r2, r0", "lsrs r0, r0, #11", f"cmp r0, #{LAT_BINS - 1}", "it hi", f"movhi r0, #{LAT_BINS - 1}"] + _stats("r3") \
        + ["add r3, r3, r1", "add.w r3, r3, r0, lsl #1", "ldrh r2, [r3]", "adds r2, #1", "strh r2, [r3]", "bx lr"]


def _lat_t0(addrs):
    """Cave function WLT0, called (bl) in place of the read timer interrupt's `bl 0x0E0709B4`: stores t0, then tail-calls the driver. Clobbers r0, r1, ip."""
    return _lat_now("r0") + _stats("r1") + [f"strh r0, [r1, #{LAT_T0}]", f"b.w #{LAT_DRIVER_TICK:#x}"]


def _lat_dec(addrs):
    """Cave function WLD, the target of the decode op's `b.w k_sem_give` (r0 = the semaphore, lr = the decode op's caller). Stores tD and bins A. Then: path 1 (direct),
    callback registered and transport 1 (wireless): calls the motion callback itself (t1, t2, bins C and T) and returns, without giving the semaphore; otherwise
    restores r0 and lr and gives it (stock)."""
    wlb = addrs.get("WLTB", TAIL)
    return (["push {r0, r4, lr}"] + _lat_now("r4") + _stats("r1")
            + [f"strh r4, [r1, #{LAT_TD}]", f"ldrh r2, [r1, #{LAT_T0}]"] + _lat_sub("r4", "r2", "dA")
            + [f"movs r1, #{LAT_OFF['A']}", f"bl #{wlb:#x}"] + _stats("r1")
            + [f"ldrb r2, [r1, #{LAT_PATH}]", "cmp r2, #1", "bne.w dthr"] + _addr("r2", LAT_CBPTR)
            + ["ldr r3, [r2]", "cmp r3, #0", "beq.w dthr", f"bl #{LAT_TRANSPORT:#x}", "cmp r0, #1", "bne.w dthr"]
            + _lat_now("r0") + _stats("r1") + [f"strh r0, [r1, #{LAT_T1}]"] + _addr("r2", LAT_CBPTR)
            + ["ldr r3, [r2]"] + _addr("r0", LAT_SAMPLE) + ["blx r3"]
            + _lat_now("r4") + _stats("r1") + [f"ldrh r2, [r1, #{LAT_T1}]"] + _lat_sub("r4", "r2", "dC")
            + [f"movs r1, #{LAT_OFF['C']}", f"bl #{wlb:#x}"] + _stats("r1") + [f"ldrh r2, [r1, #{LAT_T0}]"] + _lat_sub("r4", "r2", "dT")
            + [f"movs r1, #{LAT_OFF['T']}", f"bl #{wlb:#x}", "pop {r0, r4, pc}",
               "dthr:", "pop {r0, r4, lr}", f"b.w #{LAT_SEM_GIVE:#x}"])


def _lat_thread(addrs):
    """Cave function WLTH, called (bl) in the thread loop in place of `mov r0, r4; ldr r3, [r5]; blx r3`: t1, bins B, then the same call of the motion callback,
    then t2, bins C and T. r4 (the sample) and r5 (the callback pointer's address) are kept; the nop behind the bl fills the old blx."""
    wlb = addrs.get("WLTB", TAIL)
    return (["push {r4, r5, lr}"] + _lat_now("r0") + _stats("r1")
            + [f"strh r0, [r1, #{LAT_T1}]", f"ldrh r2, [r1, #{LAT_TD}]"] + _lat_sub("r0", "r2", "tB")
            + [f"movs r1, #{LAT_OFF['B']}", f"bl #{wlb:#x}", "mov r0, r4", "ldr r3, [r5]", "blx r3"]
            + _lat_now("r0") + _stats("r1") + [f"strh r0, [r1, #{LAT_T2}]", f"ldrh r2, [r1, #{LAT_T1}]"] + _lat_sub("r0", "r2", "tC")
            + [f"movs r1, #{LAT_OFF['C']}", f"bl #{wlb:#x}"] + _stats("r1") + [f"ldrh r0, [r1, #{LAT_T2}]", f"ldrh r2, [r1, #{LAT_T0}]"]
            + _lat_sub("r0", "r2", "tT") + [f"movs r1, #{LAT_OFF['T']}", f"bl #{wlb:#x}", "pop {r4, r5, pc}"])


def _lat_reply():
    """Cave function WLTC (tail): WGET branches here for request length 5 with its frame on the stack (push {r4, r5, r6, lr}, r4 = the packet). [7] = k:
    0..47 = a histogram bin (A, B, C, T x 12), 48 = zero the histograms, 49 = read the path switch, 50 / 51 = set it to thread / direct, anything else = 0.
    Reply [6..7] = the value, [8] = k, length 3."""
    return (["ldrb r0, [r4, #7]"] + _stats("r1")
            + ["cmp r0, #48", "blo.w lrd", "beq.w lrs", "cmp r0, #49", "beq.w lgp", "cmp r0, #50", "beq.w lst", "cmp r0, #51", "beq.w lsd", "movs r2, #0", "b.w ldn",
               "lrd:", "add.w r1, r1, r0, lsl #1", f"ldrh r2, [r1, #{LAT_HIST}]", "b.w ldn",
               "lrs:", f"add.w r1, r1, #{LAT_HIST}", "movs r2, #0", f"movs r3, #{4 * LAT_BINS * 2 // 4}", "lcl:", "str r2, [r1], #4", "subs r3, #1", "bne.w lcl", "b.w ldn",
               "lgp:", f"ldrb r2, [r1, #{LAT_PATH}]", "b.w ldn",
               "lst:", "movs r2, #0", f"strb r2, [r1, #{LAT_PATH}]", "b.w ldn",
               "lsd:", "movs r2, #1", f"strb r2, [r1, #{LAT_PATH}]",
               "ldn:", "strb r2, [r4, #6]", "lsrs r2, r2, #8", "strb r2, [r4, #7]", "strb r0, [r4, #8]", "movs r3, #3", "pop {r4, r5, r6, pc}"])


def _flag_cmds():
    """Cave function WFLG (tail): GET 0x96 request length 2 with a code 0xE7..0xED; WGET branches here with its frame on the stack (push {r4, r5, r6, lr}, r4 = the packet,
    r1 = STATS). Saved flag bits of HD_FLAGS, each pair of codes = off / on:
      0xE7 ask the path (reply 1 = direct), no save   0xE8 / 0xE9 path thread / direct (bit 5)   0xEA / 0xEB set-down smoothing stock / reduced (bit 7)
      0xEC / 0xED absolute positions ON / OFF (bit 6; the old polarity)
    Same effect and reply as the code that lived in WGET before (the command tests are the same): update the bit, set r6 = the reply, and continue in WGET's `lhd`
    (save the block, reply r6)."""
    return (["subs r3, r0, #0xe7", "cmp r3, #0", "beq.w fq",
             "movs r2, #0x20", "cmp r3, #2", "bls.w fm", "movs r2, #0x80", "cmp r3, #4", "bls.w fm", "movs r2, #0x40",
             "fm:", "subs r5, r3, #1", "and r5, r5, #1", "cmp r3, #5", "it hs", "eorhs r5, r5, #1",
             f"ldrb r0, [r1, #{HD_FLAGS}]", "bics r0, r0, r2", "cmp r5, #0", "it ne", "orrne r0, r0, r2", f"strb r0, [r1, #{HD_FLAGS}]", "mov r6, r5",
             f"b.w #{_LHD_ADDR or CAVE:#x}",
             "fq:", f"ldrb r0, [r1, #{HD_FLAGS}]", "ubfx r0, r0, #5, #1", "strb r0, [r4, #6]", "movs r3, #1", "pop {r4, r5, r6, pc}"])


def _path_dec():
    """Cave function WPTH (tail), the target of the decode op's `b.w k_sem_give` (r0 = the semaphore, lr = the decode op's caller). With HD_F_PATH set, a registered
    motion callback and the transport state 1 (wireless: `0x0E06E448`), it calls the callback itself with the decoded sample (the same call the thread makes) and returns,
    without giving the semaphore; in every other case it gives the semaphore with r0 and lr as they were (stock). Measured with the LAT build: the read-to-callback time
    falls from a mean of 65 us with a long tail to 46 us within 30..60 us (analysis/mouse_flow.md)."""
    return ((["push {r0, lr}"] + _addr("ip", (TAILADDR.get("WSNS", TAIL)) | 1) + ["blx ip", "pop {r0, lr}"] if _SENS else []) + _stats("r1") + [f"ldrb r2, [r1, #{HD_FLAGS}]", f"tst r2, #{HD_F_PATH}", "beq.w pgv"] + _addr("r2", LAT_CBPTR)
            + ["ldr r3, [r2]", "cmp r3, #0", "beq.w pgv", "push {r0, lr}", f"bl #{LAT_TRANSPORT:#x}", "cmp r0, #1", "bne.w ppop"] + _addr("r2", LAT_CBPTR)
            + ["ldr r3, [r2]"] + _addr("r0", LAT_SAMPLE) + ["blx r3", "pop {r0, pc}", "ppop:", "pop {r0, lr}", "pgv:", f"b.w #{LAT_SEM_GIVE:#x}"])


def _sds_val():
    """Cave function WSDS, called (bl) in place of `movs r1, #0x90; movs r0, #0x4d` in the sensor scripts B and C: returns r0 = register 0x4D
    and r1 = 0x90 (stock) or 0x02 (HD_FLAGS bit 7). Clobbers ip and the flags only; the scripts reload r0 and r1 for every write."""
    return _addr("ip", STATS + HD_FLAGS) + ["ldrb ip, [ip]", f"movs r0, #{SDS_REG:#x}", f"movs r1, #{SDS_STOCK:#x}",
                                            f"tst ip, #{HD_F_SDS}", "it ne", f"movne r1, #{SDS_REDUCED:#x}", "bx lr"]


def _hd_load():
    """Cave function WHD: the boot hook. The firmware's settings load (HD_LOAD_FN) has one caller (HD_LOAD_CALL); that call now comes
    here, runs the original, then copies the click build's MRAM block into RAM if it is valid (magic 'HD', version 2, checksum): the lead
    and flags bytes. A missing or damaged block leaves the lead zero (= 80 us) and the flags at HD_DEFAULT_FLAGS. Callee-saved registers are kept."""
    return ["push {r4, r5, r6, lr}"] + _addr("ip", HD_LOAD_FN | 1) + ["blx ip"] + _addr("r4", HD_MRAM) + _stats("r5") + [
            f"movs r0, #{HD_DEFAULT_FLAGS:#x}", f"strb r0, [r5, #{HD_FLAGS}]",
            "ldrh r0, [r4]", "movw r1, #0x4448", "cmp r0, r1", "bne hdn", "ldrb r0, [r4, #2]", f"cmp r0, #{HD_VERSION}", "bne hdn",
            "movs r2, #0", "movs r3, #0", "hdl:", "ldrb r0, [r4, r2]", "add r3, r0", "adds r2, #1", "cmp r2, #14", "bne hdl",
            "movw r0, #0x5a5a", "add r3, r0", "uxth r3, r3", "ldrh r0, [r4, #14]", "cmp r0, r3", "bne hdn",
            "ldrb r0, [r4, #3]", f"strb r0, [r5, #{HD_LEAD}]", "ldrb r0, [r4, #4]", f"strb r0, [r5, #{HD_FLAGS}]",
            "hdn:", "pop {r4, r5, r6, pc}"]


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
    if CAVE + len(blobs[CAVE]) > CAVE_END or CAVE2 + len(blobs[CAVE2]) > CAVE2_END \
            or (CAVE3 in blobs and CAVE3 + len(blobs[CAVE3]) > CAVE3_END) or (TAIL in blobs and TAIL + len(blobs[TAIL]) > TAIL_END):
        sys.exit("cave overflow")
    return [(k, bytes(v)) for k, v in blobs.items() if v], addrs


def _cave_of(name):
    if _CLICK:                       # copy1: the GET wrapper; copy3: the radio wrapper and the debounce getters; the rest in CE's script D
        return TAIL if name in TAIL_FUNCS else CAVE if name in ("WGET", "WLIFT") else CAVE2 if name in ("WRAD", "DBGET", "WSND") else CAVE3
    if _PINSCAN and name == "WPSC":
        return TAIL
    return CAVE2 if name in CAVE2_FUNCS + (("WFPS", "WLIFT") if _PINLOG else ()) else CAVE


def _place(features, known):
    blobs = {CAVE: bytearray(), CAVE2: bytearray()}
    if "click" in features:
        blobs[CAVE3] = bytearray()
        blobs[TAIL] = bytearray()
    if "pinscan" in features:
        blobs[TAIL] = bytearray()
    addrs = {}
    global _LHD_ADDR
    for name, lines in cave_functions(features, known).items():
        if callable(lines):                       # (assembled late: WFLG needs the address of `lhd`, which exists once WGET is placed)
            lines = lines()
        base = _cave_of(name)
        out = blobs[base]
        a = (base + len(out) + 3) & ~3
        out += b"\x00\xbf" * ((a - base - len(out)) // 2)
        addrs[name] = a
        out += lines if isinstance(lines, (bytes, bytearray)) else assemble(lines, a)
        if name == "WGET" and _CLICK:
            k = bytes(out).find(LHD_HEAD, a - base)
            assert k >= 0 and bytes(out).find(LHD_HEAD, k + 1) < 0, "lhd was not found (or not unique) in WGET"
            _LHD_ADDR = base + k
    TAILADDR.update({k: v for k, v in addrs.items() if k in TAIL_FUNCS or k == "WCKR"})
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
    if "click" in features:           # CE mode (script D, table entry 4): retired, its flash becomes cave
        e.append(("retire_modes", DISPATCH_TBB + 4, bytes([DISPATCH_EXIT_IDX])))
        e.append(("retire_calls", 0x0E07D032, assemble(["b #0x0e07cfca", "nop"], 0x0E07D032)))
    if "pinlog" in features or "pinscan" in features:
        e.append(("burst_call", 0x0E07CCF2, bl(0x0E07CCF2, addrs["WPL"])))
    if "click" in features:
        e.append(("burst_call", 0x0E07CCF2, bl(0x0E07CCF2, addrs["WCLK"])))
        # RAM code: `ldr.w pc, [pc]` + the hook address replace the first 8 bytes of the click report function (push.w, cmp, mov)
        e.append(("click_hook", DISPATCH_FLASH, bytes.fromhex("dff800f0") + struct.pack("<I", addrs["WDSP"] | 1)))
        e.append(("hd_load", HD_LOAD_CALL, bl(HD_LOAD_CALL, addrs["WHD"])))
        e.append(("click_edge", EDGE_SITE, bytes.fromhex("dff800f0") + struct.pack("<I", addrs["WEDG"] | 1)))
        for site in SDS_SITES.values():
            e.append(("sds_site", site, bl(site, addrs["WSDS"])))
        if "lat" not in features:
            e.append(("path_dec", LAT_DEC_SITE, assemble([f"b.w #{addrs['WPTH']:#x}"], LAT_DEC_SITE)))
        if "lat" in features:
            e.append(("lat_isr", LAT_ISR_SITE, bl(LAT_ISR_SITE, addrs["WLT0"])))
            e.append(("lat_dec", LAT_DEC_SITE, assemble([f"b.w #{addrs['WLD']:#x}"], LAT_DEC_SITE)))
            e.append(("lat_thr", LAT_THR_SITE, bl(LAT_THR_SITE, addrs["WLTH"]) + assemble(["nop"], LAT_THR_SITE + 4)))
        for off_ in SPEED_DEFAULT_OFFS:
            e.append(("speed_click_default", FACTORY_IMAGE + off_, b"\x01"))
        if "sync" in features:
            t = addrs["WSYN"] | 1
            e.append(("sync_hook", SYN_SITE, assemble([f"movw ip, #{t & 0xFFFF:#x}", f"movt ip, #{t >> 16:#x}", "blx ip", "nop"], SYN_SITE)))
        e.append(("abs_acc", ABS_ACC_SITE, bl(ABS_ACC_SITE, addrs["WTOT"]) + assemble(["nop"] * 8, ABS_ACC_SITE + 4)))
        t = addrs["WHDR"] | 1
        e.append(("abs_send", ABS_SEND_SITE, bl(ABS_SEND_SITE, addrs["WSND"])))
        t2 = addrs["WRTX"] | 1
        e.append(("abs_rtx", ABS_RTX_SITE, assemble([f"movw ip, #{t2 & 0xFFFF:#x}", f"movt ip, #{t2 >> 16:#x}", "blx ip", "nop", "nop", "nop"], ABS_RTX_SITE)))
        e.append(("abs_hdr", ABS_HDR_SITE, assemble([f"movw ip, #{t & 0xFFFF:#x}", f"movt ip, #{t >> 16:#x}", "blx ip", "nop", "nop", "nop"], ABS_HDR_SITE)))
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


_APPENDED = []
_SYNC = False
_CHAN = False
_SENS = False
_LAT = False
_FLG_ADDR = 0                                  # address of WFLG (the 0xE7..0xED flag commands live in the tail), set by cave_functions
_LHD_ADDR = 0                                  # address of `lhd` (the settings-block save) inside WGET, found by _place from its first bytes; WFLG branches to it
LHD_HEAD = bytes.fromhex("84b0" "0020" "0090" "0190" "0290" "0390")      # sub sp, #16; movs r0, #0; str r0, [sp]; str r0, [sp, #4]; [sp, #8]; [sp, #12]


def make_edits(stock, features=("stats", "lock")):
    """Edit dicts in the patch_spec format (old bytes from the stock image)."""
    blobs, addrs = build_cave(features)
    regions = []
    global _APPENDED
    _APPENDED = [(a, code) for a, code in blobs if a >= STOCK_END]          # code behind the stock image end: appended, not an in-place edit
    blobs = [(a, code) for a, code in blobs if a < STOCK_END]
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
        data = region in ("ops_tick", "ops_decode", "motion_cb_lit", "retire_modes", "radio_isr_lit", "fps_table", "lift_lit", "click_hook", "click_edge", "speed_click_default")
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
    return CAVE <= a < CAVE_END or CAVE2 <= a < CAVE2_END or (_CLICK and (CAVE3 <= a < CAVE3_END or TAIL <= a < TAIL_END)) \
        or (_PINSCAN and TAIL <= a < TAIL_END)


def cmd_spec(a):
    stock_path = a.stock
    stock = load_image(stock_path)
    features = tuple(x for x in a.features.split(",") if x)
    if not set(features) <= {"stats", "lock", "db", "track", "click", "pinlog", "pinscan", "radiolog", "sync", "lat", "chan", "sens"} or ("sync" in features and "click" not in features) \
            or ("chan" in features and ("click" not in features or {"sync", "lat", "sens"} & set(features))) \
            or ("sens" in features and ("click" not in features or {"sync", "lat", "chan"} & set(features))) \
            or ("lat" in features and ("click" not in features or "sync" in features)) or ("stats" in features and "lock" not in features) \
            or not ({"lock", "db"} & set(features)) or ("track" in features and not {"lock", "db"} <= set(features)
                                                          or "track" in features and "stats" in features) \
            or ("click" in features and "track" not in features) \
            or ("pinlog" in features and (not {"lock", "db"} <= set(features) or {"stats", "track", "click", "radiolog", "pinscan"} & set(features))) \
            or ("pinscan" in features and (not {"lock", "db"} <= set(features) or {"stats", "track", "click", "radiolog", "pinlog"} & set(features))) \
            or ("radiolog" in features and (not {"lock", "db"} <= set(features) or {"stats", "track", "click", "pinlog", "pinscan"} & set(features))):
        sys.exit("--features: lock, stats,lock, db, lock,db, stats,lock,db, lock,db,track, lock,db,track,click, lock,db,pinlog, lock,db,pinscan or lock,db,radiolog")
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
            + ("CLICK" if "click" in features else "") + ("SYNC" if "sync" in features else "") + ("LAT" if "lat" in features else "") + ("CHAN" if "chan" in features else "") + ("SENS" if "sens" in features else "") + ("PINLOG" if "pinlog" in features else "") + ("PINSCAN" if "pinscan" in features else "") + ("RADIOLOG" if "radiolog" in features else ""))
    all_edits = [dict(e, profile=name) for e in kept] + [dict(e, profile=name) for e in edits]
    # base write-log differences that came from copy1/copy3 no longer apply
    spec = {k: v for k, v in base.items() if k not in ("edits",)}
    spec.update({"profile": name, "image_base": "0x%08X" % IMAGE_BASE, "image_size": 150740,
                 "stock_sha256": STOCK_SHA, "edit_count": len(all_edits),
                 "byte_count": sum(len(bytes.fromhex(e["new_bytes"])) for e in all_edits),
                 "retired_scripts": ["copy1", "copy3"] + (["D"] if "click" in features else [])})
    if _APPENDED:
        spec["appended"] = [{"address": "0x%08X" % a, "bytes": code.hex(), "length": len(code)} for a, code in _APPENDED]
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
    if "click" in features:
        spec["lock"]["click"] = {"storage": "its own 16-byte MRAM block at 0x%08X (offset 0x%X): 'H' 'D' version 2, lead in us, flags, zeros, checksum; "
                                            "copied to STATS+%d (lead in us) and STATS+%d (flags) by a boot hook (the one call of the settings load, 0x%08X); "
                                            "flags: bit 0 idle tracking off, bits 1-2 left click mode, bits 3-4 right click mode" % (HD_MRAM, HD_OFF, HD_LEAD, HD_FLAGS, HD_LOAD_CALL),
                                 "commands": "GET group 1 cmd 0x96 length 2: [7]=0xF9 tracking on, 0xF8 off (reply 1/0); click mode stock/fast/safe (reply the mode) "
                                             "0xE0..0xE2 left, 0xE4..0xE6 right, 0xF0..0xF2 both; 0x00..0x7F set the lead to that many us, 0x80..0xBF to 4 us x (code-0x80); 0xEF all defaults; "
                                             "0xFA status: [6] lock on, [7] lead us, [8] = flags + 0x20",
                                 "left/right": "left NC P0.08, NO P0.05; right NC P2.10, NO P2.09 (measured with the pin logger)",
                                 "fast": "press when NC has been open for %d us (whole report ticks), release when NC has been closed for %d us" % (CK_FILTER_US, CK_FILTER_US),
                                 "safe": "press when NC is open and NO is closed, release when NC is closed and NO is open (a latch: no timer, no debounce)",
                                 "hook": "the report function %#x is entered through a hook that drops the stock left/right reports in fast and safe mode; "
                                         "the click code reports through the same function" % DISPATCH}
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
    retired = ("copy1", "copy3") + (("D",) if "click" in features else ())
    ls = vp.emu_logs(IMAGE_BASE, stock, retired)
    lp = vp.emu_logs(IMAGE_BASE, bytes(img), retired)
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


_CHK_CLICK = [False]                # the build under test is the click build (persistent tracking switch, click modes)


def set_flags(e, track_off=False, mode=0, mode_r=None):
    """Click build: the flags byte in RAM (HD_FLAGS: bit 0 tracking off, bits 1-2 left click mode, bits 3-4 right); `mode` is the left
    button's mode and, unless `mode_r` is given, the right one's."""
    mode_r = mode if mode_r is None else mode_r
    e.uc.mem_write(STATS + HD_FLAGS, bytes([(HD_F_TRACK_OFF if track_off else 0) | (mode << CM_SHIFT[0]) | (mode_r << CM_SHIFT[1])]))


def hd_block(lead, flags, magic=(0x48, 0x44), version=2, tamper=0):
    """The click build's 16-byte MRAM block as the firmware writes it (checksum = sum of bytes 0..13 + 0x5A5A)."""
    b = bytearray(16)
    b[0], b[1], b[2], b[3], b[4] = magic[0], magic[1], version, lead, flags
    struct.pack_into("<H", b, 14, (sum(b[:14]) + 0x5A5A + tamper) & 0xFFFF)
    return bytes(b)


def base_mode(e, track=False):
    """Put an emulator in the plain lock mode of the build under test: tracking `track`, stock clicks."""
    if _CHK_CLICK[0]:
        set_flags(e, not track, 0)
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
    if _CHK_CLICK[0]:
        e.uc.mem_write(STATS + HD_LEAD, bytes([lead_us]))             # the click build keeps the lead in its own block (RAM copy, us)
    else:
        e.uc.mem_write(IMG_TAIL + 5, bytes([lead_us // 4]))


def get_lock(e, persist):
    """(off byte 0/1, lead us as stored, 0 = default)."""
    if persist:
        return (e.uc.mem_read(IMG_TAIL + 4, 1)[0] >> 1) & 1, e.uc.mem_read(STATS + HD_LEAD, 1)[0] if _CHK_CLICK[0] else e.uc.mem_read(IMG_TAIL + 5, 1)[0] * 4
    return e.uc.mem_read(STATS + LOCK, 1)[0], struct.unpack("<H", bytes(e.uc.mem_read(STATS + LEAD, 2)))[0]


class Emu:
    """Run one function in Unicorn with every call outside `allow` stubbed and logged."""

    def __init__(self, img, enabled=True):
        from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_CODE
        self.uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        self.uc.mem_map(IMAGE_BASE, (len(img) + 0xFFFF) & ~0xFFFF)
        self.uc.mem_write(IMAGE_BASE, img)
        self.uc.mem_map(0x23000000, 0x40000)
        self.uc.mem_map(HD_MRAM & ~0xFFF, 0x1000)         # the MRAM page of the click build's settings block (the loader reads it in place)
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
                or 0x23009CE4 <= addr < 0x23009CE4 + 64 \
                or (_CLICK and (addr, size) in ((ACC_X, 2), (ACC_Y, 2), (RAM_B1F9 + 1, 1), (RAM_B1F9, 1), (RAM_B2D4 + 4, 2), (RAM_B2D4 + 6, 2)))    # (the four stock writes the absolute-position hooks took over, and the staged frame's dx / dy the resend refreshes)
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
    big = 200
    configs = ((1, 0, 80, 0.01, 1), (2, 0, -80, 0.01, 1), (4, 0, 40, 0.02, 1), (1, 48, -40, 0.0, 1),
               (2, big, 60, 0.01, 1), (4, big, 60, 0.0, 1), (1, 0, 80, 0.01, 0), (2, 0, -80, 0.01, 0))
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


def hd_load_run(pat, block, extra=None):
    """Run the boot hook on an emulator whose MRAM block holds `block`; returns (lead/4, flags) as in RAM afterwards, or an error string."""
    from unicorn.arm_const import UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6
    whd = _bl_target(pat, HD_LOAD_CALL)
    e = Emu(pat, 0)
    e.uc.mem_write(HD_MRAM, block)
    e.stub(HD_LOAD_FN & ~1)
    e.run(whd, regs={"r4": 0x1111, "r5": 0x2222, "r6": 0x3333})
    kept = (e.uc.reg_read(UC_ARM_REG_R4), e.uc.reg_read(UC_ARM_REG_R5), e.uc.reg_read(UC_ARM_REG_R6)) == (0x1111, 0x2222, 0x3333)
    once = [c[0] for c in e.calls] == [HD_LOAD_FN & ~1]
    other = bytearray(e.ram(STATS, STATS_LEN)); lead, flags = other[HD_LEAD], other[HD_FLAGS]; other[HD_LEAD] = other[HD_FLAGS] = 0
    if not (kept and once and bytes(other) == bytes(STATS_LEN)):
        return f"kept {kept} once {once} other RAM touched {bytes(other) != bytes(STATS_LEN)}"
    return lead, flags


def hd_load_cases(pat, F):
    """The boot hook: the original settings load runs once, a valid block (magic, version, checksum) sets the two RAM bytes, anything else
    (erased, zeros, wrong magic or version, a bad checksum, one flipped bit anywhere) gives lead 0 and the default flags (HD_DEFAULT_FLAGS)."""
    import random
    rng = random.Random(3)
    n = 0
    for lead4, flags in ((0, 0), (84, 0x01), (63, 0x1F), (5, 0x0A), (255, 0xFF)):
        got = hd_load_run(pat, hd_block(lead4, flags)); n += 1
        if got != (lead4, flags):
            F(f"boot hook: block ({lead4}, {flags:#x}) loaded as {got}")
    good = hd_block(33, 0x0B)
    bad = [bytes([0xFF]) * 16, bytes(16), hd_block(33, 0x0B, magic=(0x48, 0x45)), hd_block(33, 0x0B, magic=(0x49, 0x44)),
           hd_block(33, 0x0B, version=1), hd_block(33, 0x0B, version=3), hd_block(33, 0x0B, version=0), hd_block(33, 0x0B, tamper=1), hd_block(33, 0x0B, tamper=0x100)]
    for byte in range(16):
        for bit in (0, 3, 7):
            b = bytearray(good); b[byte] ^= 1 << bit
            bad.append(bytes(b))
    for blk in bad:
        got = hd_load_run(pat, blk); n += 1
        if got != (0, HD_DEFAULT_FLAGS):
            F(f"boot hook: damaged block {blk.hex()} loaded as {got}")

    for _ in range(100):
        blk = bytes(rng.getrandbits(8) for _ in range(16)); n += 1
        got = hd_load_run(pat, blk)
        if got != (0, HD_DEFAULT_FLAGS):
            F(f"boot hook: random block {blk.hex()} loaded as {got}")
    return n


def click_cases(pat, F, ckb=None, modes=None, solo=False):
    """Two-contact click modes: the cave function WCLK (called where the report tick starts the sensor burst) against a reference
    model, tick by tick on random contact levels (all four modes, every report rate): the click reports it makes (button index,
    pressed, and the action byte and binding pointer of the active profile), the logical state and the filter counters, that the burst
    is still reached with its own arguments, and that the injection flag is set during a report and clear after. solo: only one button moves at a time (in
    blocks of 40 ticks), the other is at rest (NC closed, NO open): the click-core module with anti-slam's pair veto, which acts only when both move."""
    import random
    from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3
    rng = random.Random(11)
    ckb = STATS if ckb is None else ckb                  # (the click-core module keeps its state elsewhere and has its modes fixed at build time)
    wclk = _bl_target(pat, 0x0E07CCF2)
    n = 0
    for mode_l, mode_r in (modes or ((0, 0), (1, 1), (2, 2), (1, 2), (2, 1), (0, 1), (1, 0), (0, 2), (2, 0), (3, 2), (2, 3), (3, 3))):
        for tpms in (1, 2, 4, 8):
            e = Emu(pat, 0)
            set_flags(e, False, mode_l, mode_r)
            prof = rng.randrange(4)
            table = bytes(rng.getrandbits(8) for _ in range(0x80))
            e.uc.mem_write(0x2300AA21, table)
            e.uc.mem_write(0x2300AE77, bytes([prof]))
            e.uc.mem_write(AACB_TPMS, bytes([tpms]))
            e.stub(BURST)
            e.stub(DISPATCH & ~1)
            seen = []
            e.effect[DISPATCH & ~1] = lambda uc: seen.append(
                tuple(uc.reg_read(r) for r in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3)) + (e.ram(ckb + CK_INJ, 1)[0],))
            model = {"s": [rng.randrange(2), rng.randrange(2)], "c": [rng.randrange(3), rng.randrange(3)]}
            if modes:                                    # (modes fixed at build time: a stock button is never pressed by the core)
                model["s"] = [0 if m_ == 0 else v for m_, v in zip((mode_l, mode_r), model["s"])]
            e.uc.mem_write(ckb + CK_S, bytes(model["s"])); e.uc.mem_write(ckb + CK_C, bytes(model["c"]))
            F_ticks = (3 * tpms + 9) // 10
            pins = [1, 0, 1, 0]                                   # left NC, left NO, right NC, right NO
            for tick in range(300):
                for k in range(4):
                    if rng.random() < (0.35 if tick % 40 < 8 else 0.06):      # busy phases and quiet ones
                        pins[k] ^= 1
                if solo:
                    still = 1 - (tick // 40) % 2
                    pins[2 * still], pins[2 * still + 1] = 0, 1
                p0 = rng.getrandbits(32) & ~((1 << CK_PINS[0][1]) | (1 << CK_PINS[0][2])) | pins[0] << CK_PINS[0][1] | pins[1] << CK_PINS[0][2]
                p2 = rng.getrandbits(32) & ~((1 << CK_PINS[1][1]) | (1 << CK_PINS[1][2])) | pins[2] << CK_PINS[1][1] | pins[3] << CK_PINS[1][2]
                e.uc.mem_write(CK_PINS[0][0] + 0xC, struct.pack("<I", p0)); e.uc.mem_write(CK_PINS[1][0] + 0xC, struct.pack("<I", p2))
                seen.clear(); e.calls.clear()
                regs = {"r0": rng.getrandbits(32), "r1": rng.getrandbits(32), "r2": rng.getrandbits(32), "r3": rng.getrandbits(32),
                        "r4": rng.getrandbits(32), "r5": rng.getrandbits(32), "r6": rng.getrandbits(32), "r7": rng.getrandbits(32),
                        "r8": rng.getrandbits(32)}
                e.run(wclk, regs=regs)
                n += 1
                want = []
                if mode_l or mode_r or any(model["s"]):
                    for b in (0, 1):
                        mode = (mode_l, mode_r)[b]
                        nc, no, s_ = pins[2 * b], pins[2 * b + 1], model["s"][b]
                        if mode == 2:
                            w = nc if nc ^ no else s_
                        elif mode == 1:
                            if nc == s_:
                                model["c"][b], w = 0, s_
                            else:
                                c_ = model["c"][b] + 1
                                if c_ >= F_ticks:
                                    model["c"][b], w = 0, nc
                                else:
                                    model["c"][b], w = c_, s_
                        else:
                            w = 0
                        if w != s_:
                            model["s"][b] = w
                            a_ = 0x2300AA21 + 7 * prof + 16 * (b + 2)
                            want.append((table[a_ + 2 - 0x2300AA21], w, b + 2, a_ + 4, 1))
                got = [tuple(x) for x in seen]
                state = (list(e.ram(ckb + CK_S, 2)), list(e.ram(ckb + CK_C, 2)), e.ram(ckb + CK_INJ, 1)[0])
                if got != want or state != (model["s"], model["c"], 0):
                    F(f"click modes {mode_l}/{mode_r} tpms {tpms} tick {tick} pins {pins}: reports {got} want {want}; state {state} want "
                      f"{(model['s'], model['c'], 0)}")
                    break
                burst = [c for c in e.calls if c[0] == BURST]
                if len(burst) != 1 or burst[0][1:] != (regs["r0"], regs["r1"]):
                    F(f"click: the sensor burst must be reached once with the caller's r0/r1: {e.calls}")
                    break
    return n


def click_hook_cases(stock, pat, F, ckb=None, modes=None):
    """The hook on the click report function 0x230016AC (RAM code). Stock mode, mode 3 (not a mode), any button but 2 and 3, and our own
    reports (CK_INJ set) must run the function exactly as stock does (same calls, same writes, callee-saved registers kept); a
    report for left or right in fast or safe mode that is not ours must return at once, touching nothing."""
    import random
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
    rng = random.Random(23)
    ckb = STATS if ckb is None else ckb
    ramcode = lambda img: img[RAMCODE_SRC - IMAGE_BASE:RAMCODE_SRC - IMAGE_BASE + RAMCODE_LEN]
    cs = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
    body = ramcode(stock)[DISPATCH - RAMCODE_RUN:DISPATCH - RAMCODE_RUN + 0x140]
    targets = sorted({int(i.op_str[1:], 16) for i in cs.disasm(body, DISPATCH) if i.mnemonic in ("bl", "b.w") and i.op_str.startswith("#")})
    targets = [t for t in targets if not DISPATCH <= t < DISPATCH + 0x140]

    def run(img, mode, args, inj):
        e = Emu(img, 0)
        e.uc.mem_write(RAMCODE_RUN, ramcode(img))
        set_flags(e, False, *mode)
        e.uc.mem_write(ckb + CK_INJ, bytes([inj]))
        e.uc.mem_write(PL_REPORTED, struct.pack("<H", args[4]))
        for t in targets:
            e.stub(t)
        for k, v in ((0x2300AA21, bytes(range(0x50))),):
            e.uc.mem_write(k, v)
        regs = dict(zip(("r0", "r1", "r2", "r3"), args[:4]))
        regs.update({f"r{x}": 0x7000 + x for x in (4, 5, 6, 7, 8)})
        before = bytes(e.uc.mem_read(0x23000000, 0x20000))
        e.run(DISPATCH, regs=regs)
        after = bytes(e.uc.mem_read(0x23000000, 0x20000))
        changed = {0x23000000 + i: after[i] for i in range(len(after)) if after[i] != before[i]}
        kept = [e.uc.reg_read(getattr(__import__("unicorn.arm_const", fromlist=["x"]), f"UC_ARM_REG_R{x}")) == 0x7000 + x for x in (4, 5, 6, 7, 8)]
        return [c[:2] for c in e.calls], changed, all(kept)
    n = 0
    for mode in (modes or ((0, 0), (1, 1), (2, 2), (3, 3), (1, 0), (0, 2), (2, 1), (3, 1), (1, 3))):
        for idx in (0, 1, 2, 3, 4, 6):
            for inj in (0, 1):
                for pressed in (0, 1):
                    args = (rng.choice((0, 1, 2, 5)), pressed, idx, 0x2300AA21 + rng.randrange(0x30), rng.getrandbits(16))
                    a, b = run(stock, mode, args, inj), run(pat, mode, args, inj)
                    n += 1
                    dropped = idx in (2, 3) and mode[idx - 2] in (1, 2) and not inj
                    if dropped:
                        if a[0] == [] or b[0] != [] or b[1].keys() - {ckb + CK_INJ} or not b[2]:
                            F(f"click hook: mode {mode} button {idx} must be dropped: calls {b[0]} writes {sorted(hex(k) for k in b[1])} "
                              f"(stock makes {len(a[0])} calls)")
                    elif (a[0], a[1], a[2]) != (b[0], b[1], b[2]):
                        F(f"click hook: mode {mode} button {idx} inj {inj} pressed {pressed} must behave as stock: stock {a[0]} {len(a[1])} "
                          f"writes, patched {b[0]} {len(b[1])} writes, registers kept {b[2]}")
    return n


def click_edge_cases(stock, pat, F, ckb=None, modes=None, solo=False, skip=()):
    """The button-edge hook WEDG at the start of the stock edge handler: against the stock handler, the registers and RAM at the point where the 8 displaced
    bytes end must be identical (the hook only adds the click core's work); and the core's work must equal the safe-rule model: for each button with
    mode fast or safe, state := NC if NC differs from NO else state, a change is reported through the report function (action byte, 1/0, button 2/3,
    binding pointer + 4) with the injection flag set only for the call; mode stock releases a pressed button; a taken try-lock does nothing; the lock
    and the edge flag are released."""
    import random
    import unicorn.arm_const as C
    rng = random.Random(41)
    ckb = STATS if ckb is None else ckb
    n = 0
    for trial in range(600):
        ml, mr = modes[0] if modes else (rng.choice((0, 1, 2)), rng.choice((0, 1, 2)))
        flags = (ml << 1) | (mr << 3) | rng.choice((0, 1, 0x40))
        cks = [rng.getrandbits(1), rng.getrandbits(1)]
        if modes:
            cks = [0 if m_ == 0 else v for m_, v in zip((ml, mr), cks)]
        pins = [rng.getrandbits(1) for _ in range(4)]                  # nc left, no left, nc right, no right
        if solo:                                                         # (one button moves, the other is at rest: see click_cases)
            still = trial % 2
            pins[2 * still], pins[2 * still + 1] = 0, 1
        busy = rng.random() < 0.15
        regs = {f"r{i}": rng.getrandbits(32) for i in range(2, 9)}
        regs["r0"], regs["r1"] = rng.choice([x for x in (2, 3, 0x82, 0x83, 4, 5, 0, 1, 0x7F) if x not in skip]), rng.getrandbits(1)   # (skip: buttons the build owns: own_check)
        regs["sb"] = rng.getrandbits(32)
        profile, binding = rng.randrange(3), bytes(rng.getrandbits(8) for _ in range(112))
        tpms = rng.choice((1, 2, 4, 8))
        outs = []
        for tag, img in (("stock", stock), ("patched", pat)):
            e = Emu(img, 0)
            e.end(EDGE_SITE + 8 if tag == "stock" else EDGE_RESUME)
            e.stub(DISPATCH)
            e.effect[DISPATCH] = lambda uc, e=e: e.disp.append((uc.reg_read(C.UC_ARM_REG_R0), uc.reg_read(C.UC_ARM_REG_R1), uc.reg_read(C.UC_ARM_REG_R2),
                                                               uc.reg_read(C.UC_ARM_REG_R3), e.ram(ckb + CK_INJ, 1)[0]))
            e.disp = []
            e.uc.mem_write(STATS + HD_FLAGS, bytes([flags]))
            e.uc.mem_write(ckb + CK_S, bytes(cks))
            e.uc.mem_write(ckb + CK_BUSY, bytes([1 if busy else 0]))
            e.uc.mem_write(AACB_TPMS, bytes([tpms]))
            e.uc.mem_write(0x2300AE77, bytes([profile]))
            e.uc.mem_write(0x2300AA21, binding)
            e.uc.mem_write(CK_PINS[0][0] + 0xC, struct.pack("<I", (pins[0] << CK_PINS[0][1]) | (pins[1] << CK_PINS[0][2])))
            e.uc.mem_write(CK_PINS[1][0] + 0xC, struct.pack("<I", (pins[2] << CK_PINS[1][1]) | (pins[3] << CK_PINS[1][2])))
            e.run(EDGE_SITE, regs=dict(regs, lr=0x2303F001 - 1))
            r = tuple(e.uc.reg_read(getattr(C, f"UC_ARM_REG_{x.upper()}")) for x in ("r0", "r1", "r2", "r3", "r4", "r5", "r6", "r7", "r8", "sb", "lr", "sp"))
            ram = bytearray(e.ram(0x23000000, 0x3F000))
            ram[STATS - 0x23000000:STATS_END - 0x23000000] = bytes(STATS_END - STATS)
            ram[0x2302FC00 - 0x23000000:0x23030100 - 0x23000000] = bytes(0x500)      # (the stack: the hook's own pushes leave other residue below the stock pushes)
            outs.append((r, bytes(ram), e.disp, e.ram(ckb + CK_S, 2), e.ram(ckb + CK_INJ, 1)[0], e.ram(ckb + CK_EDGE, 1)[0], e.ram(ckb + CK_BUSY, 1)[0]))
        n += 1
        (rs, ms, _, _, _, _, _), (rp, mp, disp, st, inj, edge, bsy) = outs
        if rs != rp or ms != mp:
            F(f"click edge hook: registers/RAM differ from the stock handler at the end of the displaced bytes: regs {rs == rp}, RAM {ms == mp}")
        want_state, want_calls = list(cks), []
        if not busy:
            for b_, (m_, nc_, no_) in enumerate(((ml, pins[0], pins[1]), (mr, pins[2], pins[3]))):
                w = 0 if m_ == 0 else nc_ if nc_ ^ no_ else cks[b_]
                if w != cks[b_]:
                    want_state[b_] = w
                    want_calls.append((w, 2 + b_))
        got_calls = [(c[1], c[2]) for c in disp]
        if bytes(st) != bytes(want_state) or got_calls != want_calls or any(c[4] != 1 for c in disp) or inj != 0 or edge != 0 or bsy != (1 if busy else 0):
            F(f"click edge hook: modes {ml},{mr} pins {pins} state {cks} busy {busy}: state {bytes(st).hex()} want {bytes(want_state).hex()}, "
              f"calls {got_calls} want {want_calls}, inj {inj} edge {edge} busy {bsy}")
        for c in disp:
            if c[3] - c[0] != 0 and False:
                pass
    return n


def click_chain(stock, pat, F):
    """The whole chain on two-contact click traces: the firmware's own debounce engine (edge handler 0x23000E10, timer handler
    0x23000F3C, fed every edge of both contacts as the stock interrupt path does), the hook on the report function and the click
    poller (once per report tick). Reports are the writes to the pressed mask 0x2300A91E (bit 2 = left). Stock mode must report exactly
    what the same build reports without the hook; fast and safe must report only what the poller model says (the engine's own reports are dropped), so
    every click on every trace gives one press and one release and bounce adds none."""
    dp = _dp()
    from unicorn import UC_HOOK_MEM_WRITE
    from unicorn.arm_const import UC_ARM_REG_R0
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
    wclk = _bl_target(pat, 0x0E07CCF2)
    ref = bytearray(pat)                       # the same build with the report hook taken out: what stock mode has to equal
    ref[DISPATCH_FLASH - IMAGE_BASE:DISPATCH_FLASH - IMAGE_BASE + 8] = stock[DISPATCH_FLASH - IMAGE_BASE:DISPATCH_FLASH - IMAGE_BASE + 8]
    ref = bytes(ref)
    cs = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
    body = stock[DISPATCH_FLASH - IMAGE_BASE:DISPATCH_FLASH - IMAGE_BASE + 0x140]
    targets = sorted({int(i.op_str[1:], 16) - DISPATCH_FLASH + DISPATCH for i in cs.disasm(body, DISPATCH_FLASH)
                      if i.mnemonic in ("bl", "b.w") and i.op_str.startswith("#")})
    # a click: (time us, nc, no) level changes; NC rests closed (0), NO open (1)
    def click(t, hold, travel=1500, nc_bounce=(), no_bounce=()):
        ev = [(t, "nc", 1), (t + travel, "no", 0)] + [(t + travel + o, "no", v) for o, v in no_bounce]
        ev += [(t + hold, "no", 1), (t + hold + travel, "nc", 0)] + [(t + hold + travel + o, "nc", v) for o, v in nc_bounce]
        return ev
    traces = {
        "clean click": click(2000, 60000),
        "short click": click(2000, 8000, travel=900),
        "NO bounce on make": click(2000, 40000, no_bounce=((100, 1), (250, 0))),
        "NC bounce on break": click(2000, 40000, nc_bounce=((125, 1), (375, 0))),
        "NC lift without NO": [(2000, "nc", 1), (2250, "nc", 0)],
        "NC lift 2 ms without NO": [(2000, "nc", 1), (4000, "nc", 0)],
        "slow press": click(2000, 90000, travel=6000),
        "double click": click(2000, 30000) + click(90000, 30000),
        "released while still on top": [(2000, "nc", 1), (2300, "nc", 0), (2600, "nc", 1), (2900, "nc", 0)],
    }
    n = 0
    for tick_us, tpms in ((125, 8), (250, 4), (1000, 1)):
        ftk = (3 * tpms + 9) // 10
        for mode in (0, 1, 2):
            for name, ev in traces.items():
                runs = {}
                for tag, img in (("stock", ref), ("patched", pat)):
                    e = Emu(img, 0)
                    e.uc.mem_write(RAMCODE_RUN, img[RAMCODE_SRC - IMAGE_BASE:RAMCODE_SRC - IMAGE_BASE + RAMCODE_LEN])
                    e.uc.mem_write(dp.AA96, bytes((0, 4, 0, 10, 10, 0, 0)))
                    e.uc.mem_write(dp.PROFILES + 4, b"\x01"); e.uc.mem_write(dp.PROFILES + dp.PROFILE_SIZE + 7, bytes([4]))
                    e.uc.mem_write(dp.A977 + 2 * dp.BTN_SIZE, bytes([1, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0]))
                    e.uc.mem_write(AACB_TPMS, bytes([tpms]))
                    if tag == "patched":
                        set_flags(e, False, mode, 2 if mode == 0 else 0)       # the right button's mode must not touch the left one
                    for t_ in targets:
                        e.stub(t_)
                    now = {"t": 0}
                    log = []
                    timer = {"at": None}
                    e.uc.hook_add(UC_HOOK_MEM_WRITE, lambda uc, acc, addr, size, val, _, log=log, now=now: log.append(
                        (now["t"], "down" if val & 4 else "up")) if (val & 4) != (struct.unpack("<H", bytes(uc.mem_read(PL_REPORTED, 2)))[0] & 4) else None,
                        begin=PL_REPORTED, end=PL_REPORTED + 1)
                    e.stub(dp.START_TIMER)
                    e.effect[dp.START_TIMER] = lambda uc, timer=timer, now=now: timer.__setitem__(
                        "at", now["t"] + (uc.reg_read(__import__("unicorn").arm_const.UC_ARM_REG_R1) & 0xFF) * 1000)
                    levels = {"nc": 0, "no": 1}
                    q = sorted([(t, 0, k, v) for t, k, v in ev])
                    end = max(t for t, _, _, _ in q) + 20000
                    ticks = list(range(0, end, tick_us))
                    ti = qi = 0
                    while True:
                        nxt = [x for x in (ticks[ti] if ti < len(ticks) else None, q[qi][0] if qi < len(q) else None, timer["at"]) if x is not None]
                        if not nxt:
                            break
                        t = min(nxt)
                        now["t"] = t
                        if timer["at"] is not None and timer["at"] == t:
                            timer["at"] = None
                            e.run(dp.TIMER_FN, regs={"r0": 2, "r1": levels["no"]})
                            r = e.uc.reg_read(UC_ARM_REG_R0)
                            if r == 3 and levels["no"] == 1:
                                e.run(dp.EDGE_FN, regs={"r0": 2, "r1": 1})
                            elif r == 4 and levels["no"] == 0:
                                e.run(dp.EDGE_FN, regs={"r0": 2, "r1": 0})
                            continue
                        if qi < len(q) and q[qi][0] == t:
                            _, _, k, v = q[qi]; qi += 1
                            if levels[k] != v:
                                levels[k] = v
                                if tag == "patched":                             # (the pins read what they read at the time of the edge)
                                    e.uc.mem_write(CK_PINS[0][0] + 0xC, struct.pack("<I", (levels["nc"] << CK_PINS[0][1]) | (levels["no"] << CK_PINS[0][2])))
                                    e.uc.mem_write(CK_PINS[1][0] + 0xC, struct.pack("<I", 1 << CK_PINS[1][2]))
                                e.run(dp.EDGE_FN, regs={"r0": 2, "r1": v})        # the stock interrupt path: every edge reaches the engine
                            continue
                        ti += 1
                        if tag == "patched":
                            p0 = (levels["nc"] << CK_PINS[0][1]) | (levels["no"] << CK_PINS[0][2])
                            e.uc.mem_write(CK_PINS[0][0] + 0xC, struct.pack("<I", p0))
                            e.uc.mem_write(CK_PINS[1][0] + 0xC, struct.pack("<I", 1 << CK_PINS[1][2]))      # right switch idle
                            e.stub(BURST)
                            e.run(wclk, regs={"r0": 0, "r1": 0})
                    runs[tag] = log
                n += 1
                if mode == 0:
                    if runs["patched"] != runs["stock"]:
                        F(f"click chain, stock mode, '{name}' at {tick_us} us: reports {runs['patched']} differ from the same build without the hook: {runs['stock']}")
                    continue
                # model: every edge evaluates the safe rule on the levels at that moment; the poller runs on the levels at each tick
                lv = {"nc": 0, "no": 1}; q = sorted(ev); qi = 0; s_ = 0; c_ = 0; want = []
                for tk in range(0, max(t for t, _, _ in ev) + 20000, tick_us):
                    # edges are applied before the tick that follows them (same order as the run above at equal times)
                    while qi < len(q) and q[qi][0] <= tk:
                        et, ek, ev_ = q[qi]; qi += 1
                        if lv[ek] != ev_:
                            lv[ek] = ev_
                            ew = lv["nc"] if lv["nc"] ^ lv["no"] else s_
                            if ew != s_:
                                s_ = ew
                                want.append((et, "down" if ew else "up"))
                    nc, no = lv["nc"], lv["no"]
                    if mode == 2:
                        w = nc if nc ^ no else s_
                    else:
                        if nc == s_:
                            c_, w = 0, s_
                        else:
                            c_ += 1
                            if c_ >= ftk:
                                c_, w = 0, nc
                            else:
                                w = s_
                    if w != s_:
                        s_ = w
                        want.append((tk, "down" if w else "up"))
                if runs["patched"] != want:
                    F(f"click chain, mode {mode}, '{name}' at {tick_us} us: reports {runs['patched']} want {want}")
                downs = sum(1 for _, k in runs["patched"] if k == "down")
                ups = sum(1 for _, k in runs["patched"] if k == "up")
                if downs != ups:
                    F(f"click chain, mode {mode}, '{name}' at {tick_us} us: {downs} presses but {ups} releases")
    return n


def pinlog_cases(pat, F):
    """Button-pin logger: the cave function WPL (called where the report tick starts the sensor burst) against a reference: random
    port inputs, armed or not, a full ring; the burst must still be reached once with its original arguments and the caller's
    return address, and the registers a caller may rely on must be intact."""
    import random
    from unicorn.arm_const import (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_R4, UC_ARM_REG_R5,
                                   UC_ARM_REG_R6, UC_ARM_REG_R7, UC_ARM_REG_LR, UC_ARM_REG_SP)
    rng = random.Random(77)
    wpl = _bl_target(pat, 0x0E07CCF2)
    n = 0

    def state(p0, p1, p2, rep_):
        return ((p0 & PL_MASKS[0]) | ((p1 & PL_MASKS[1]) << PL_SHIFTS[1]) | ((p2 & PL_MASKS[2]) << PL_SHIFTS[2])
                | (rep_ & 12))
    for trial in range(600):
        armed = rng.choice((0, 1, 1, 2))
        ports = [rng.getrandbits(32) for _ in range(3)]
        reported = rng.getrandbits(16)
        st = state(*ports, reported)
        last = st if rng.random() < 0.4 else rng.getrandbits(32)
        head, ts = rng.randrange(PL_ENTRIES), rng.choice((0, 5, 0xFFFFFFFF, rng.getrandbits(32)))
        e = Emu(pat, 0)
        for base, v in zip(PL_PORTS, ports):
            e.uc.mem_write(base + 0xC, struct.pack("<I", v))
        e.uc.mem_write(PL_REPORTED, struct.pack("<H", reported))
        e.uc.mem_write(STATS + PL_ARMED, bytes([armed])); e.uc.mem_write(STATS + PL_HEAD, bytes([head]))
        e.uc.mem_write(STATS + PL_LAST, struct.pack("<I", last)); e.uc.mem_write(STATS + PL_TS, struct.pack("<I", ts))
        ring0 = bytes(rng.getrandbits(8) for _ in range(8 * PL_ENTRIES))
        e.uc.mem_write(STATS + PL_RING, ring0)
        e.stub(BURST)
        regs = {"r0": rng.getrandbits(32), "r1": rng.getrandbits(32), "r2": rng.getrandbits(32), "r3": rng.getrandbits(32),
                "r4": rng.getrandbits(32), "r5": rng.getrandbits(32), "r6": rng.getrandbits(32), "r7": rng.getrandbits(32)}
        e.run(wpl, regs=regs)
        n += 1
        want_ring, want_head, want_last, want_ts = bytearray(ring0), head, last, ts
        if armed:
            want_ts = (ts + 1) & 0xFFFFFFFF
            if st != last:
                want_last = st
                struct.pack_into("<II", want_ring, 8 * head, st, want_ts)
                want_head = (head + 1) % PL_ENTRIES
        got = (e.ram(STATS + PL_ARMED, 1)[0], e.ram(STATS + PL_HEAD, 1)[0], struct.unpack("<I", e.ram(STATS + PL_LAST, 4))[0],
               struct.unpack("<I", e.ram(STATS + PL_TS, 4))[0], bytes(e.ram(STATS + PL_RING, 8 * PL_ENTRIES)))
        if got != (armed, want_head, want_last, want_ts, bytes(want_ring)):
            F(f"pinlog sample: armed={armed} head={head} state={st:#x} last={last:#x}: got head {got[1]} last {got[2]:#x} ts {got[3]:#x}, "
              f"want head {want_head} last {want_last:#x} ts {want_ts:#x}, ring {'ok' if got[4] == bytes(want_ring) else 'WRONG'}")
        # the burst call: reached once, with the caller's r0..r3, and the caller's r4..r7 intact when it returns
        kept = {r: e.uc.reg_read(getattr(__import__("unicorn.arm_const", fromlist=["x"]), "UC_ARM_REG_" + r.upper())) for r in regs}
        if len(e.calls) != 1 or e.calls[0][0] != BURST or e.calls[0][1:] != (regs["r0"], regs["r1"]) \
                or any(kept[r] != regs[r] for r in ("r2", "r3", "r4", "r5", "r6", "r7")):
            F(f"pinlog: the sensor burst must be reached once with the caller's registers: {e.calls}, kept {[hex(kept[r]) for r in regs]}")
    return n


def pinscan_cases(pat, F):
    """Pin scan: the cave function WPL of the PINSCAN build against a reference: random levels on P0, P1, P2, P6, random last levels and
    counters (some at 255), armed or not. The burst must still be reached once with the caller's arguments and registers."""
    import random
    rng = random.Random(78)
    wpl = _bl_target(pat, 0x0E07CCF2)
    n = 0
    for trial in range(600):
        armed = rng.choice((0, 1, 1, 2))
        ins = [rng.getrandbits(32) for _ in PS_PORTS]
        last = [v ^ (rng.getrandbits(32) & rng.choice((0, 0x1, 0x8001, 0xFFFF, 0xFFFFFFFF, rng.getrandbits(32)))) for v in ins]
        cnt = bytes(rng.choice((0, 1, 254, 255, rng.getrandbits(8))) for _ in range(16 * len(PS_PORTS)))
        ts = rng.choice((0, 5, 0xFFFFFFFF, rng.getrandbits(32)))
        e = Emu(pat, 0)
        for port, v in zip(PS_PORTS, ins):
            e.uc.mem_write(PS_GPIO + 0x200 * port + 0xC, struct.pack("<I", v))
        e.uc.mem_write(STATS + PS_ARMED, bytes([armed]))
        e.uc.mem_write(STATS + PS_TS, struct.pack("<I", ts))
        e.uc.mem_write(STATS + PS_LAST, struct.pack("<4I", *last))
        e.uc.mem_write(STATS + PS_CNT, cnt)
        e.stub(BURST)
        regs = {r: rng.getrandbits(32) for r in ("r0", "r1", "r2", "r3", "r4", "r5", "r6", "r7")}
        e.run(wpl, regs=regs)
        n += 1
        want_cnt, want_last, want_ts = bytearray(cnt), list(last), ts
        if armed:
            want_ts = (ts + 1) & 0xFFFFFFFF
            for k, v in enumerate(ins):
                ch = (v ^ last[k]) & 0xFFFF
                for b in range(16):
                    if ch >> b & 1 and want_cnt[16 * k + b] < 255:
                        want_cnt[16 * k + b] += 1
                want_last[k] = v
        got = (e.ram(STATS + PS_ARMED, 1)[0], struct.unpack("<I", e.ram(STATS + PS_TS, 4))[0], list(struct.unpack("<4I", e.ram(STATS + PS_LAST, 16))),
               bytes(e.ram(STATS + PS_CNT, 16 * len(PS_PORTS))))
        if got != (armed, want_ts, want_last, bytes(want_cnt)):
            F(f"pinscan sample: armed={armed}: ts {got[1]:#x} want {want_ts:#x}, last {'ok' if got[2] == want_last else 'WRONG'}, "
              f"counters {'ok' if got[3] == bytes(want_cnt) else 'WRONG at ' + str([i for i in range(len(cnt)) if got[3][i] != want_cnt[i]][:6])}")
        kept = {r: e.uc.reg_read(getattr(__import__("unicorn.arm_const", fromlist=["x"]), "UC_ARM_REG_" + r.upper())) for r in regs}
        if len(e.calls) != 1 or e.calls[0][0] != BURST or e.calls[0][1:] != (regs["r0"], regs["r1"]) \
                or any(kept[r] != regs[r] for r in ("r2", "r3", "r4", "r5", "r6", "r7")):
            F(f"pinscan: the sensor burst must be reached once with the caller's registers: {e.calls}")
    return n


def pinscan_model(cmd, blob, cnf, ins):
    """Reference for the scan's commands: (STATS block after, PIN_CNF after {(k, pin): value}, reply byte). cnf holds pins 0..15 of each port."""
    b, c = bytearray(blob), dict(cnf)
    touch = list(struct.unpack_from("<4I", b, PS_TOUCH))
    for k, np_ in enumerate(PS_NPINS):                 # restore what an earlier start touched (limited to the port's pins)
        for p in range(np_):
            if touch[k] >> p & 1:
                c[k, p] = PS_RESET
    struct.pack_into("<4I", b, PS_TOUCH, 0, 0, 0, 0)
    b[PS_ARMED] = 0
    if cmd in (0xD1, 0xD2):
        return b, c, 1
    mode = {0xD7: 0, 0xD3: 1, 0xD4: 2}[cmd]
    b[PS_MODE] = mode
    struct.pack_into("<I", b, PS_TS, 0)
    b[PS_CNT:PS_END] = bytes(PS_END - PS_CNT)
    n, touch = 0, [0, 0, 0, 0]
    for k, np_ in enumerate(PS_NPINS):
        for p in range(np_):
            if mode and c[k, p] == PS_RESET:
                c[k, p] = PS_SET[mode]
                touch[k] |= 1 << p
                n += 1
        struct.pack_into("<I", b, PS_LAST + 4 * k, ins[k])
    struct.pack_into("<4I", b, PS_TOUCH, *touch)
    b[PS_ARMED] = 1
    return b, c, n & 0xFF


def radiolog_cases(pat, F):
    """Radio-slot logger: the radio wrapper (WRAD) at a slot end against a reference model of the logger block: random pre/post
    states, links, phases, read periods and histogram contents, armed or not, the capture landing late or never. The original ISR
    must run once with r0 = 0 whatever happens; while armed the lock must not touch the read timer."""
    import random
    rng = random.Random(21)
    wrad = struct.unpack_from("<I", pat, RADIO_LIT - IMAGE_BASE)[0] & ~1
    n = 0
    for trial in range(1500):
        armed = rng.choice((0, 1, 1, 1))
        pending = rng.choice((0, 1, 1, 1))
        conn, active = rng.choice((1, 1, 1, 0)), rng.choice((1, 1, 1, 0))
        pre, post = rng.choice((4, 6, 8, 8, 2)), rng.choice((4, 8, 8, 6))
        last = rng.choice((0, 4, 4, 6, 8))
        R = rng.choice((1000, 500, 250, 125, 115, 999))
        c = rng.randrange(0, R + 20) if rng.random() < 0.9 else rng.randrange(0, 3000)
        landed = rng.random() < 0.9
        flags = rng.choice((0, 1, 3, 3, 3, 2))
        prev_phi = rng.randrange(0, R) if rng.random() < 0.9 else rng.randrange(0, 3000)
        prev_d = rng.randrange(0, R)
        if rng.random() < 0.4:                              # a steady grid: the step repeats, a little drift
            prev_d = (c - prev_phi) % R + rng.choice((-3, -2, -1, 0, 0, 0, 1, 2, 3, 4, 5, -9)) if flags == 3 else prev_d
            prev_d = max(0, prev_d)
        slot0 = rng.choice((0, 5, 0xFFFE, 0xFFFFFFFE, rng.getrandbits(32)))
        head = rng.randrange(8)
        sums0 = [rng.choice((0, 5, -7, 0x7FFFFFF0, -0x7FFFFFF0, rng.getrandbits(32) - (1 << 31))) for _ in range(3)]
        hist0 = bytes(rng.getrandbits(8) if rng.random() < 0.3 else 0 for _ in range(102))
        if rng.random() < 0.15:
            hist0 = bytes([0xFF] * 102)
        ring0 = bytes(rng.getrandbits(8) for _ in range(32))
        e = Emu(pat, 0)
        base_mode(e)
        e.uc.mem_write(RSTATE + 1, bytes([conn, active])); e.uc.mem_write(RSTATE + 0x186, bytes([pre]))
        e.uc.mem_write(TIMER020_CC6, struct.pack("<I", pending))
        e.uc.mem_write(AE8A_DIV, b"\x01"); e.uc.mem_write(AACB_TPMS, bytes([rng.choice((1, 2, 4))]))
        e.uc.mem_write(REPORT_TIMER + 0x540, struct.pack("<I", R))
        blk = bytearray(RL_END)
        blk[RL_ARMED], blk[RL_HEAD], blk[RL_FLAGS], blk[RL_LASTPOST] = armed, head, flags, last
        struct.pack_into("<I", blk, RL_SLOT, slot0); struct.pack_into("<HH", blk, RL_PHI, prev_phi, prev_d)
        blk[RL_H0:RL_H0 + 102] = hist0; blk[RL_RING:RL_RING + 32] = ring0
        struct.pack_into("<3i", blk, RL_SUM, *sums0)
        e.uc.mem_write(STATS, bytes(blk))
        e.stub(RADIO_TIMER_ISR & ~1)
        e.effect[RADIO_TIMER_ISR & ~1] = lambda uc, p=post: uc.mem_write(RSTATE + 0x186, bytes([p]))
        e.timer(c, delay=rng.choice((0, 1, 3)) if landed else 50)
        e.run(wrad, regs={"r0": rng.getrandbits(32)})
        n += 1
        # reference
        w = bytearray(blk)
        valid = armed and pending and landed
        w[RL_VALID] = int(bool(valid))
        if valid:
            struct.pack_into("<HH", w, RL_PHN, c & 0xFFFF, R & 0xFFFF)
        if valid and active:
            cls = (1 if last == 4 else 0) if pre == 8 else 2 if pre in (6, 4) else 0
            w[RL_LASTPOST] = post
            struct.pack_into("<I", w, RL_SLOT, (slot0 + 1) & 0xFFFFFFFF)
            if not flags & 1:
                struct.pack_into("<H", w, RL_PHI, c & 0xFFFF); w[RL_FLAGS] = flags | 1
            else:
                d = c - prev_phi
                if d < 0:
                    d += R
                struct.pack_into("<H", w, RL_PHI, c & 0xFFFF)
                sums = list(struct.unpack_from("<3i", w, RL_SUM))
                sums[cls] = ((sums[cls] + d - (R >> 1) + (1 << 31)) & 0xFFFFFFFF) - (1 << 31)
                struct.pack_into("<3i", w, RL_SUM, *sums)
                if not flags & 2:
                    struct.pack_into("<H", w, RL_D, d & 0xFFFF); w[RL_FLAGS] = flags | 2
                else:
                    struct.pack_into("<H", w, RL_D, d & 0xFFFF)
                    e2 = d - prev_d
                    if e2 > R >> 1:
                        e2 -= R
                    if e2 < -(R >> 1):
                        e2 += R
                    b = min(8, max(-8, e2)) + 8
                    o = RL_H0 + 34 * cls + 2 * b
                    struct.pack_into("<H", w, o, (struct.unpack_from("<H", w, o)[0] + 1) & 0xFFFF)
                    if e2 > RL_EVT or e2 < -RL_EVT:
                        struct.pack_into("<I", w, RL_RING + 4 * head, ((slot0 + 1) & 0xFFFF) | ((e2 & 0xFF) << 16) | (cls << 24))
                        w[RL_HEAD] = (head + 1) & 7
        got = bytes(e.ram(STATS, RL_END))
        bad = [i for i in range(RL_END) if got[i] != w[i]]
        if bad:
            F(f"radiolog: armed={armed} pending={pending} conn={conn} active={active} pre={pre} post={post} last={last} R={R} c={c} landed={landed} "
              f"flags={flags}: bytes {bad[:6]} differ (got {[got[i] for i in bad[:6]]}, want {[w[i] for i in bad[:6]]})")
        if len(e.calls) != 1 or e.calls[0][0] != RADIO_TIMER_ISR & ~1 or e.calls[0][1] != 0:
            F(f"radiolog: the original radio ISR must run once with r0 = 0: {e.calls}")
        if e.clears or struct.unpack("<I", e.ram(REPORT_TIMER + 0x540, 4))[0] != R:
            F("radiolog: nothing may touch the read timer in this build")
    return n


def abs_cases(stock, pat, F):
    """Absolute positions (click build): the motion callback 0x0E0705F8 and the frame builder's header bytes, patched against stock.
    The callback: the same calls and RAM outside the stats block with the setting on or off; the payload is the stock sums (off) or the running
    totals as of this sample (on); the totals (sum of every sample's dx / dy, 16 bit) count every sample whatever happens to the send. The frame
    builder's header bytes: setting off, the stock bytes; setting on, header bit 3 set, dx / dy kept from the queue entry (its sample's totals) unless the
    entry is 0, 0 (a button / wheel frame), which takes the live totals; nothing else changes. The resend copy: setting on and a motion frame staged,
    dx / dy are refreshed from the totals before the copy to the radio buffer; otherwise the stock copy."""
    import random
    from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_R1
    rng = random.Random(31)
    n = 0

    def cb_run(img, flagbyte, dx, dy, accx, accy, totx, toty, absflag, sendret, state):
        e = Emu(img, 0)
        sends = []
        for a, r in ((0x0E06E448, 1), (0x0E084E98, state), (0x0E07D932, 0), (0x0E07D938, 0), (0x0E06B964, 0)):
            e.stub(a, r)

        def send_eff(uc):
            r1 = uc.reg_read(UC_ARM_REG_R1)
            sends.append((uc.reg_read(UC_ARM_REG_R0), bytes(uc.mem_read(r1 + 4, 4))))
        e.stub(SEND, sendret)
        e.effect[SEND] = send_eff
        e.end(0x0E068B64)
        e.uc.mem_write(0x23020000, bytes([flagbyte, 0]) + struct.pack("<hh", dx, dy))
        e.uc.mem_write(ACC_X, struct.pack("<H", accx)); e.uc.mem_write(ACC_Y, struct.pack("<H", accy))
        e.uc.mem_write(STATS + ABS_TX, struct.pack("<HH", totx, toty))
        e.uc.mem_write(STATS + HD_FLAGS, bytes([HD_F_ABS if absflag else 0]))
        e.run(MOTION_CB, regs={"r0": 0x23020000})
        ram = bytearray(e.ram(0x23000000, 0x3F000))
        ram[STATS - 0x23000000:STATS_END - 0x23000000] = bytes(STATS_END - STATS)
        if absflag:                                          # (the message buffer on the stack holds the totals instead of the sums: checked through the send)
            ram[0x2302FF00 - 0x23000000:0x23030010 - 0x23000000] = bytes(0x110)
        return e, sends, bytes(ram)
    for trial in range(400):
        flagbyte = rng.choice((0, 1, 1, 1, 2))
        dx, dy = rng.choice((0, 1, -1, 5, -300, 32767, -32768, rng.randrange(-32768, 32768))), rng.randrange(-2000, 2000)
        accx, accy = rng.choice((0, 0, rng.getrandbits(16))), rng.choice((0, 0, rng.getrandbits(16)))
        totx, toty = rng.choice((0, 0xFFFF, 0xFFFE, rng.getrandbits(16))), rng.getrandbits(16)
        absflag, sendret, state = rng.getrandbits(1), rng.getrandbits(1), rng.choice((8, 8, 6, 7))
        args = (flagbyte, dx, dy, accx, accy, totx, toty, absflag, sendret, state)
        es, ss, rs = cb_run(stock, *args)
        ep, sp_, rp = cb_run(pat, *args)
        n += 1
        mk = lambda e_: [(c[0], c[1], c[2] if c[0] == SEND else None) for c in e_.calls]      # (r1 is only meaningful for the send)
        if mk(es) != mk(ep) or rs != rp:
            F(f"abs callback {args}: calls/RAM differ from stock: {[hex(c[0]) for c in es.calls]} vs {[hex(c[0]) for c in ep.calls]}, "
              f"RAM {'same' if rs == rp else 'different'}")
            continue
        nx, ny = (totx + (dx if flagbyte else 0)) & 0xFFFF, (toty + (dy if flagbyte else 0)) & 0xFFFF
        got = struct.unpack("<HH", ep.ram(STATS + ABS_TX, 4))
        if got != (nx, ny):
            F(f"abs totals {args}: {got} want {(nx, ny)}")
        if len(ss) != len(sp_) or any(a[0] != b[0] for a, b in zip(ss, sp_)):
            F(f"abs send {args}: {ss} vs {sp_}")
        elif sp_ and sp_[0][1] != (struct.pack("<HH", nx, ny) if absflag else ss[0][1]):
            F(f"abs payload {args}: {sp_[0][1].hex()} (stock {ss[0][1].hex()}), totals {nx:04x} {ny:04x}")
    # the frame builder's header bytes: the stock 16 bytes against the hook + WHDR, from the same registers
    for trial in range(300):
        absflag = rng.getrandbits(1)
        dy, dx = rng.randrange(-32768, 32768), rng.randrange(-32768, 32768)
        r6, r0, r2 = rng.getrandbits(32), rng.choice((2, 2, 5)), rng.choice((1, 1, 3))
        tx_, ty_ = rng.getrandbits(16), rng.getrandbits(16)
        if rng.random() < 0.3:
            dx = dy = 0                                          # a button / wheel frame: no motion queued
        outs = []
        for img in (stock, pat):
            e = Emu(img, 0)
            e.end(ABS_HDR_SITE + 16)
            e.uc.mem_write(STATS + HD_FLAGS, bytes([HD_F_ABS if absflag else 0]))
            e.uc.mem_write(STATS + ABS_TX, struct.pack("<HH", tx_, ty_))
            e.uc.mem_write(0x23030004, struct.pack("<h", dx))
            e.uc.mem_write(0x23020100, bytes(16))
            e.run(ABS_HDR_SITE, regs={"r0": r0, "r2": r2, "r3": 0x2300B1FA, "r4": 0x23020100, "r5": dy & 0xFFFFFFFF, "r6": r6})
            import unicorn.arm_const as C
            regs = tuple(e.uc.reg_read(getattr(C, f"UC_ARM_REG_R{i}")) for i in (0, 1, 2, 3, 4))
            outs.append((regs, e.ram(0x23020100, 16), e.ram(0x2300B1F9, 2), e.calls))
        n += 1
        (rs_, buf_s, fl_s, _), (rp_, buf_p, fl_p, _) = outs
        want = bytearray(buf_s)
        want[2] = (r0 | 8) if absflag else r0
        if absflag and (dx, dy) == (0, 0):
            want[4:8] = struct.pack("<HH", tx_, ty_)
        if rs_ != rp_ or fl_s != fl_p or bytes(buf_p) != bytes(want):
            F(f"abs header absflag={absflag} r0={r0} r2={r2}: regs {rs_ == rp_}, flags {fl_s.hex()} vs {fl_p.hex()}, frame {buf_s.hex()} vs {buf_p.hex()}")
    # the resend copy of the slot-end handler: B2D4 -> B354, with the motion frame's dx / dy refreshed from the totals when the setting is on
    for trial in range(400):
        absflag = rng.getrandbits(1)
        tx_, ty_ = rng.getrandbits(16), rng.getrandbits(16)
        motion = rng.random() < 0.7
        ln = 7 if motion else rng.choice((1, 2, 6, 7, 8))
        hdr = rng.choice((0x0A, 0x0A, 0x02, 0x1A, 0xA8, 0x04)) if motion or ln != 7 else 0x0A
        stage = bytes([ln, rng.getrandbits(8), hdr, rng.getrandbits(8)]) + bytes(rng.getrandbits(8) for _ in range(12))
        outs = []
        for img in (stock, pat):
            e = Emu(img, 0)
            e.end(ABS_RTX_SITE + 16)
            e.stub(MEMCPY_RAM)

            def cp(uc):
                from unicorn.arm_const import UC_ARM_REG_R2
                a_, b_, n_ = (uc.reg_read(r) for r in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2))
                uc.mem_write(a_, bytes(uc.mem_read(b_, n_)))
            e.effect[MEMCPY_RAM] = cp
            e.uc.mem_write(STATS + HD_FLAGS, bytes([HD_F_ABS if absflag else 0]))
            e.uc.mem_write(STATS + ABS_TX, struct.pack("<HH", tx_, ty_))
            e.uc.mem_write(RAM_B2D4, stage)
            e.uc.mem_write(RAM_B2D4 + 0x80, bytes(16))
            e.run(ABS_RTX_SITE, regs={"r4": RSTATE})
            outs.append((e.ram(RAM_B2D4, 16), e.ram(RAM_B2D4 + 0x80, 16), e.uc.reg_read(__import__("unicorn.arm_const", fromlist=["x"]).UC_ARM_REG_R4)))
        n += 1
        (st_s, tx_s, _), (st_p, tx_p, _) = outs
        want = bytearray(st_s)
        if absflag and ln == 7 and hdr & 15 == 10:
            want[4:8] = struct.pack("<HH", tx_, ty_)
        wtx = bytearray(16)
        wtx[:ln + 1] = bytes(want[:ln + 1])
        if bytes(st_p) != bytes(want) or bytes(tx_p) != bytes(wtx) or (not absflag and (st_p, tx_p) != (st_s, tx_s)):
            F(f"abs resend absflag={absflag} stage {stage.hex()}: stage {st_p.hex()} want {bytes(want).hex()}, radio buffer {tx_p.hex()} want {bytes(wtx).hex()}")
    return n


def path_checks(pat, feats, F):
    """Emulation of WPTH (the decode op's tail: direct call of the motion callback when HD_F_PATH is set); returns the number of cases. The hook site must be a b.w to it."""
    import random
    import unicorn.arm_const as C
    rng = random.Random(53)
    addrs = build_cave(feats)[1]
    CB = 0x0E0705F8
    stop = 0x23038000
    n = 0
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
    sd = list(Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS).disasm(bytes(pat[LAT_DEC_SITE - IMAGE_BASE:LAT_DEC_SITE - IMAGE_BASE + 4]), LAT_DEC_SITE))
    if len(sd) != 1 or sd[0].mnemonic != "b.w" or int(sd[0].op_str[1:], 16) != addrs["WPTH"]:
        F(f"the decode site does not hold a b.w to WPTH {addrs['WPTH']:#x}: {[(i.mnemonic, i.op_str) for i in sd]}")

    def suite(img, tag):
        fails = []
        cases = 0

        def run(flags, cbptr=CB | 1, transport=1):
            e = Emu(img, 0)
            e.end(LAT_SEM_GIVE)
            e.stub(CB, 0)
            e.stub(LAT_TRANSPORT, transport)
            e.uc.mem_write(STATS + HD_FLAGS, bytes([flags]))
            e.uc.mem_write(LAT_CBPTR, struct.pack("<I", cbptr))
            regs = {f"r{i}": rng.getrandbits(32) for i in range(4, 12)}
            e.run(addrs["WPTH"], regs=dict(regs, r0=0x23005C34))
            return e, regs
        for case in range(60):
            flags = rng.getrandbits(8)
            for variant, kw in (("direct", {}), ("no callback", dict(cbptr=0)), ("wired", dict(transport=0)), ("other transport", dict(transport=2))):
                e, regs = run(flags, **kw)
                cases += 1
                calls = [(c[0], c[1]) for c in e.calls]
                keep = all(e.uc.reg_read(getattr(C, f"UC_ARM_REG_R{i}")) == regs[f"r{i}"] for i in range(4, 12))
                if flags & HD_F_PATH and variant == "direct":
                    ok = calls == [(LAT_TRANSPORT, calls[0][1]), (CB, LAT_SAMPLE)] and e.uc.reg_read(C.UC_ARM_REG_PC) == stop and keep
                else:                                    # the stock semaphore give, r0 and lr untouched, nothing called but (maybe) the transport test
                    ok = [c[0] for c in e.calls][-1:] == [LAT_SEM_GIVE] and CB not in [c[0] for c in e.calls] and e.uc.reg_read(C.UC_ARM_REG_R0) == 0x23005C34 \
                        and e.uc.reg_read(C.UC_ARM_REG_LR) & ~1 == 0x23038001 & ~1 and keep
                if not ok:
                    fails.append(f"{tag} WPTH flags={flags:#04x} {variant}: calls {[(hex(a), hex(b)) for a, b in calls]} pc {e.uc.reg_read(C.UC_ARM_REG_PC):#x}")
        return fails, cases
    f_ok, c_ok = suite(pat, "PATH")
    for x in f_ok[:6]:
        F(x)
    n += c_ok
    wp = addrs["WPTH"] - IMAGE_BASE
    k = bytes(pat[wp:wp + 0x20]).find(bytes.fromhex("12f0" "200f"))          # tst.w r2, #0x20 (the path bit test)
    if k < 0:
        F("path mutation: the bit test was not found in WPTH")
    else:
        mut = bytearray(pat)
        mut[wp + k + 2:wp + k + 4] = bytes.fromhex("400f")                      # tst.w r2, #0x40 (the abs bit)
        f_bad, _ = suite(bytes(mut), "MUT")
        n += 1
        if not f_bad:
            F("path mutation check: a build that tests the wrong flag bit passed the checker")
    return n


def lat_checks(pat, stock, feats, get, F):
    """Emulation of the latency log (WLT0, WLD, WLTH, WLTC) with a scripted read timer; returns the number of cases. A deliberately wrong build must fail the same suite."""
    import random
    import unicorn.arm_const as C
    from unicorn import UC_HOOK_MEM_WRITE
    rng = random.Random(41)
    addrs = build_cave(feats)[1]
    n = 0
    CB = 0x0E0705F8
    stop = 0x23038000

    def bins(d):
        return min(d // LAT_W, LAT_BINS - 1)

    def suite(img, tag):
        """All cases on one image; returns (failures, cases)."""
        fails = []
        cases = 0

        def mk(script, period, t0=0, td=0, t1=0, t2=0, path=0, cbptr=CB | 1, transport=1, hist=None):
            e = Emu(img, 0)
            e.stub(LAT_DRIVER_TICK); e.end(LAT_DRIVER_TICK)
            e.end(LAT_SEM_GIVE)
            e.stub(CB, 0)
            e.stub(LAT_TRANSPORT, transport)
            e.uc.mem_write(REPORT_TIMER + LAT_CC0, struct.pack("<I", period))
            e.uc.mem_write(LAT_CBPTR, struct.pack("<I", cbptr))
            for off, v in ((LAT_T0, t0), (LAT_TD, td), (LAT_T1, t1), (LAT_T2, t2)):
                e.uc.mem_write(STATS + off, struct.pack("<H", v))
            e.uc.mem_write(STATS + LAT_PATH, bytes([path]))
            if hist:
                e.uc.mem_write(STATS + LAT_HIST, hist)
            seq = list(script)
            caps = []

            def cap(uc, acc, addr, size, val, _):
                caps.append(val)
                uc.mem_write(REPORT_TIMER + LAT_CC2, struct.pack("<I", seq.pop(0) if seq else 0))
            e.uc.hook_add(UC_HOOK_MEM_WRITE, cap, begin=REPORT_TIMER + LAT_CAP, end=REPORT_TIMER + LAT_CAP + 3)
            e.caps = caps
            return e

        def hist_of(e):
            return list(struct.unpack_from("<48H", e.ram(STATS + LAT_HIST, 96)))

        def want_hist(*adds):
            h = [0] * 48
            for name, d in adds:
                h[LAT_OFF[name] // 2 - LAT_HIST // 2 + bins(d)] += 1
            return h
        deltas = (0, 1, 9, 10, 11, 39, 74, 95, 109, 110, 111, 250, 999)
        for case in range(120):
            period = rng.choice((125, 250, 500, 1000))
            t0, a, b, c = rng.randrange(period), rng.choice(deltas), rng.choice(deltas), rng.choice(deltas)
            # the scripted counter: values below the period; a wrap adds the period back
            td = (t0 + a) % period
            tdd = (td - t0) % period          # what the firmware must compute
            regs = {f"r{i}": rng.getrandbits(32) for i in range(4, 12)}
            lr = 0x23038001
            # --- WLT0
            e = mk([t0], period)
            e.run(addrs["WLT0"], regs=dict(regs, r0=1, r1=2))
            cases += 1
            if [c[0] for c in e.calls] != [LAT_DRIVER_TICK] or e.ram(STATS + LAT_T0, 2) != struct.pack("<H", t0 & 0xFFFF) or e.caps != [1] \
                    or any(e.uc.reg_read(getattr(C, f"UC_ARM_REG_R{i}")) != regs[f"r{i}"] for i in range(4, 12)) or hist_of(e) != [0] * 48:
                fails.append(f"{tag} WLT0 case {case}: calls {[hex(c[0]) for c in e.calls]} t0 {e.ram(STATS + LAT_T0, 2).hex()} caps {e.caps}")
            # --- WLD, stock path (path 0), and the three fallbacks of the direct path
            for variant, kw in (("thread", dict(path=0)), ("no callback", dict(path=1, cbptr=0)), ("wired", dict(path=1, transport=0)), ("other transport", dict(path=1, transport=2))):
                e = mk([td], period, t0=t0, **kw)
                e.run(addrs["WLD"], regs=dict(regs, r0=0x23005C34))
                cases += 1
                ok = [c[0] for c in e.calls][-1:] == [LAT_SEM_GIVE] and e.uc.reg_read(C.UC_ARM_REG_R0) == 0x23005C34 \
                    and e.uc.reg_read(C.UC_ARM_REG_LR) & ~1 == lr & ~1 and e.ram(STATS + LAT_TD, 2) == struct.pack("<H", td) \
                    and all(CB != c[0] for c in e.calls) and hist_of(e) == want_hist(("A", tdd)) \
                    and all(e.uc.reg_read(getattr(C, f"UC_ARM_REG_R{i}")) == regs[f"r{i}"] for i in range(4, 12))
                if not ok:
                    fails.append(f"{tag} WLD {variant} case {case}: calls {[hex(c[0]) for c in e.calls]} hist A {hist_of(e)[:12]} want {want_hist(('A', tdd))[:12]} r0 {e.uc.reg_read(C.UC_ARM_REG_R0):#x}")
            # --- WLD, direct path: the callback runs here, the semaphore is not given
            t1 = (td + rng.choice((0, 1, 3))) % period
            t2 = (t1 + b) % period
            e = mk([td, t1, t2], period, t0=t0, path=1)
            e.run(addrs["WLD"], regs=dict(regs, r0=0x23005C34))
            cases += 1
            c1, ct = (t1 - td) % period, (t2 - t0) % period
            cc = (t2 - t1) % period
            calls = [(c[0], c[1]) for c in e.calls]
            ok = calls == [(LAT_TRANSPORT, calls[0][1]), (CB, LAT_SAMPLE)] and hist_of(e) == want_hist(("A", tdd), ("C", cc), ("T", ct)) \
                and all(e.uc.reg_read(getattr(C, f"UC_ARM_REG_R{i}")) == regs[f"r{i}"] for i in range(4, 12)) and e.uc.reg_read(C.UC_ARM_REG_PC) == stop
            if not ok:
                fails.append(f"{tag} WLD direct case {case}: calls {[(hex(a), hex(b_)) for a, b_ in calls]} hist {hist_of(e)} want {want_hist(('A', tdd), ('C', cc), ('T', ct))}")
            # --- WLTH, the thread side
            t1 = (td + a) % period
            t2 = (t1 + c) % period
            e = mk([t1, t2], period, t0=t0, td=td, path=0)
            e.run(addrs["WLTH"], regs=dict(regs, r4=LAT_SAMPLE, r5=LAT_CBPTR))
            cases += 1
            B, Cc, T = (t1 - td) % period, (t2 - t1) % period, (t2 - t0) % period
            ok = [(c_[0], c_[1]) for c_ in e.calls] == [(CB, LAT_SAMPLE)] and hist_of(e) == want_hist(("B", B), ("C", Cc), ("T", T)) \
                and e.uc.reg_read(C.UC_ARM_REG_R4) == LAT_SAMPLE and e.uc.reg_read(C.UC_ARM_REG_R5) == LAT_CBPTR \
                and e.uc.reg_read(C.UC_ARM_REG_R6) == regs["r6"] and e.uc.reg_read(C.UC_ARM_REG_PC) == stop
            if not ok:
                fails.append(f"{tag} WLTH case {case}: calls {[(hex(a_), hex(b_)) for a_, b_ in [(c_[0], c_[1]) for c_ in e.calls]]} hist {hist_of(e)} want {want_hist(('B', B), ('C', Cc), ('T', T))}")
        return fails, cases

    f_ok, c_ok = suite(pat, "LAT")
    for x in f_ok[:6]:
        F(x)
    n += c_ok
    # the cfg replies (GET 0x96, request length 5)
    blob = bytearray(STATS_LEN)
    for i in range(48):
        struct.pack_into("<H", blob, LAT_HIST + 2 * i, (i * 7 + 3) & 0xFFFF)
    blob[LAT_PATH] = 1
    for k in list(range(48)) + [49, 60, 255]:
        e, rep, r3 = get(pat, 5, k, bytes(blob))
        want = ((k * 7 + 3) & 0xFFFF) if k < 48 else 1 if k == 49 else 0
        n += 1
        if rep[6] | rep[7] << 8 != want or rep[8] != k or r3 != 3 or e.ram(STATS, STATS_LEN) != bytes(blob):
            F(f"latency read {k}: value {rep[6] | rep[7] << 8} want {want}, reply index {rep[8]}, length {r3}")
    e, rep, r3 = get(pat, 5, 48, bytes(blob))                       # zero the histograms only
    want_ram = bytearray(blob)
    want_ram[LAT_HIST:LAT_HIST + 96] = bytes(96)
    n += 1
    if e.ram(STATS, STATS_LEN) != bytes(want_ram) or rep[8] != 48 or r3 != 3:
        F("latency reset: it must zero exactly the 96 histogram bytes")
    for k, want in ((50, 0), (51, 1)):
        e, rep, r3 = get(pat, 5, k, bytes(blob))
        n += 1
        if e.ram(STATS + LAT_PATH, 1)[0] != want or rep[8] != k:
            F(f"latency path switch {k}: byte {e.ram(STATS + LAT_PATH, 1)[0]} want {want}")
    e, rep, r3 = get(stock, 5, 1)                                   # the stock image answers a length-5 request as before
    if rep[6] != 0x5A or r3 != 1:
        F(f"stock GET 0x96 length 5: {rep[6:9].hex()} len {r3}")
    # mutations: each wrong build must fail the same suite (the direct path running when the switch is 0; the bin shift; a histogram offset; the callback's
    # argument; the semaphore also given in direct mode)
    def at(fn, pat_, size):
        o = addrs[fn] - IMAGE_BASE
        return o, bytes(pat[o:o + size]).find(pat_)
    muts = (("direct path in thread mode", "WLD", b"\x01\x2a", 0x80, lambda m, o: m.__setitem__(o, 0x00)),                 # cmp r2, #1 -> #0
            ("bin shift", "WLTB", b"\xc0\x0a", 0x30, lambda m, o: m.__setitem__(slice(o, o + 2), b"\x80\x0a")),                # lsrs #11 -> #10
            ("histogram B in A's slot", "WLTH", bytes([LAT_OFF["B"], 0x21]), 0x90, lambda m, o: m.__setitem__(o, LAT_OFF["A"])),
            ("wrong clear size", "WLTC", bytes([4 * LAT_BINS * 2 // 4, 0x23]), 0x90, lambda m, o: m.__setitem__(o, 4 * LAT_BINS * 2 // 4 - 1)))
    for name, fn, pat_, size, edit in muts:
        o, k = at(fn, pat_, size)
        if k < 0:
            F(f"latency mutation '{name}': the pattern was not found in {fn}")
            continue
        mut = bytearray(pat)
        edit(mut, o + k)
        f_bad, _ = suite(bytes(mut), "MUT")
        n += 1
        if name == "wrong clear size":                   # (the cfg reply is not part of suite(): check it directly)
            e, rep, r3 = get(bytes(mut), 5, 48, bytes(blob))
            if e.ram(STATS, STATS_LEN) == bytes(want_ram):
                F(f"latency mutation check: '{name}' passed the checker")
            continue
        if not f_bad:
            F(f"latency mutation check: '{name}' passed the checker")
    return n


def cmd_check(a):
    stock, pat = load_image(a.stock), load_image(a.patched)
    fails = []
    F = fails.append
    rd = lambda img, x: struct.unpack_from("<I", img, x - IMAGE_BASE)[0]
    S0 = STATS - 0x23000000
    ZERO = {n: 0 for n in FIELDS}

    def counters(e):
        b = bytearray(e.ram(STATS, STATS_LEN))
        if _CHAN:                                       # the CHAN diagnostic counts in its own part of the block whatever the statistics switch says
            b[CH_ACK:CH_ACK + 28] = bytes(28)
        if _SENS:                                       # so does SENS
            b[16:SN_END] = bytes(SN_END - 16)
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
    track = click = pinlog = pinscan = radiolog = sync = lat = chan = sens = False
    found = ()
    if lock and db and not stats:
        for extra in (("track", "click", "lat"), ("track", "click", "sync"), ("track", "click", "chan"), ("track", "click", "sens"), ("track", "click"), ("track",), ("pinlog",), ("pinscan",), ("radiolog",)):
            want_cave = build_cave(feats + extra)[0]
            if all(pat[a0 - IMAGE_BASE:a0 - IMAGE_BASE + len(c0)] == c0 for a0, c0 in want_cave):
                track, click, pinlog, radiolog = "track" in extra, "click" in extra, "pinlog" in extra, "radiolog" in extra
                pinscan = "pinscan" in extra
                sync, lat, chan, sens = "sync" in extra, "lat" in extra, "chan" in extra, "sens" in extra
                found = extra
                break
        build_cave(feats + (("click",) if click else ()) + (("sync",) if sync else ()) + (("lat",) if lat else ()) + (("chan",) if chan else ()) + (("sens",) if sens else ()) + (("pinscan",) if pinscan else ()))     # leave the module state matching the image (the click build retires CE mode)
    _CHK_CLICK[0] = click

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
    if lock and not radiolog:         # (the radio-log build has no phase lock)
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
                            for lead in (0, 64, 250 if click else 400):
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
        nsim = 0 if radiolog else lock_sim(pat, F, counting=int(stats))
        if track:
            nsim += track_sim(pat, F, counting=int(stats))
        if pinlog:
            nl += pinlog_cases(pat, F)
        if pinscan:
            nl += pinscan_cases(pat, F)
        if radiolog:
            nl += radiolog_cases(pat, F)
        if click:
            nl += click_cases(pat, F) + click_hook_cases(stock, pat, F) + click_chain(stock, pat, F) + hd_load_cases(pat, F) + abs_cases(stock, pat, F) + click_edge_cases(stock, pat, F)
    # 5. GET 0x96: stock reply for length 1; pages, on/off and reset for length 2
    PKT = 0x23009CE4

    def get(img, length, page=0, blob=None, en=1, lock_state=None, lead_byte=None, pre=None, hd=None):
        e = Emu(img, en); e.stub(SQUAL_POST); e.end(REPLY_DONE); e.stub(dp.SAVE)
        from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2
        e.hd_writes = []
        e.stub(HD_WRITE & ~1)
        e.effect[HD_WRITE & ~1] = lambda uc: e.hd_writes.append((uc.reg_read(UC_ARM_REG_R0), bytes(uc.mem_read(uc.reg_read(UC_ARM_REG_R1), 16)),
                                                                  uc.reg_read(UC_ARM_REG_R2)))
        if pre is not None:
            pre(e)
        e.uc.mem_write(SQUAL_BYTE, b"\x5a")
        if blob is not None:
            e.uc.mem_write(STATS, blob)
        if lock_state is not None:
            set_lock(e, *lock_state)
        if lead_byte is not None:
            e.uc.mem_write(IMG_TAIL + 5, bytes([lead_byte]))
        if hd is not None:
            e.uc.mem_write(STATS + HD_LEAD, bytes([hd[0]])); e.uc.mem_write(STATS + HD_FLAGS, bytes([hd[1]]))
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
            if click and (0x80 <= page <= 0xBF or page == 0xFA):
                continue                                    # the click build keeps the lead and the status in its own block: tested below
            e, rep, r3 = get(pat, 2, page, bytes(STATS_LEN), lock_state=(not off0, lead0))
            stats_before = bytearray(STATS_LEN)               # set_lock fills both stores before the request
            if click:
                stats_before[HD_LEAD] = lead0                   # (the click build keeps the lead in its own RAM byte, in us)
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
                ok = ok and struct.unpack_from("<H", rep, 7)[0] == (lead0 or LEAD_DEFAULT)
            if not ok:
                F(f"lock command {page:#x}: off={off_now} lead={lead_now} rep={rep[6:9].hex()} len={r3} "
                  f"saves={saves(e)}")
    if click:
        # reduced set-down smoothing: scripts B and C write 0x0C:0x4D = 0x90; with HD_FLAGS bit 7 they write 0x02, nothing else changes;
        # copy2 (1 kHz) already writes 0x02 and ignores the flag. The reference is the same script with only the two sites back to stock bytes.
        from unicorn.arm_const import UC_ARM_REG_R0 as _R0S, UC_ARM_REG_R1 as _R1S

        def script_writes(img, entry, hd_flags):
            e = Emu(img, 0)
            e.uc.mem_write(STATS + HD_FLAGS, bytes([hd_flags]))
            log = []
            e.stub(0x0E06BDB8); e.stub(0x0E06BE28)
            e.effect[0x0E06BDB8] = lambda uc: log.append((uc.reg_read(_R0S), uc.reg_read(_R1S)))
            e.run(entry)
            page, res = 0, []
            for r, v in log:
                if r == 0x7F:
                    page = v
                res.append((page, r, v))
            return res

        undone = bytearray(pat)                  # the patched image with only the two set-down sites back to stock (the downshift edits of the base stay)
        for site in SDS_SITES.values():
            undone[site - IMAGE_BASE:site - IMAGE_BASE + 4] = stock[site - IMAGE_BASE:site - IMAGE_BASE + 4]
        undone = bytes(undone)
        for name, entry in (("B", SCRIPT["B"]), ("C", SCRIPT["C"]), ("copy2", SCRIPT["copy2"])):
            ref = script_writes(undone, entry, 0)
            at = [i for i, (pg, r, v) in enumerate(ref) if (pg, r) == (0x0C, SDS_REG)]
            if len(at) != 1 or ref[at[0]][2] != (SDS_REDUCED if name == "copy2" else SDS_STOCK):
                F(f"set-down smoothing: stock script {name} does not write 0x0C:{SDS_REG:#x} once with the assumed value")
                continue
            for fl in (0x00, 0x01, 0x1E, 0x40, 0x5F, 0x80, 0x81, 0x9E, 0xC0, 0xDF):
                got = script_writes(pat, entry, fl)
                want = list(ref)
                if name != "copy2" and fl & HD_F_SDS:
                    want[at[0]] = (0x0C, SDS_REG, SDS_REDUCED)
                n += 1
                if got != want:
                    F(f"set-down smoothing {name} flags={fl:#x}: {[(a_, b_) for a_, b_ in zip(got, want) if a_ != b_][:3]} (lengths {len(got)}, {len(want)})")
            for site in ([SDS_SITES[name]] if name in SDS_SITES else []):
                if stock[site - IMAGE_BASE:site - IMAGE_BASE + 4] != SDS_OLD:
                    F(f"set-down smoothing site {site:#x} is not movs r1, #0x90; movs r0, #0x4d in stock")
        if sync:
            # sync-correction counters: the 12 bytes at SYN_SITE in the RAM-resident ACK handler, stock vs patched
            import unicorn.arm_const as _UC
            syn_ram = SYN_SITE - RAMCODE_SRC + RAMCODE_RUN
            syn_addrs = build_cave(feats + found)[1]

            def syn_case(pat_img, bytes_seq, rng_):
                """Run the site once per byte on a stock and a patched emulator (same inputs); returns the failure strings and the patched emulator."""
                out_f = []
                ep = Emu(pat_img, 0)
                ep.uc.mem_write(RAMCODE_RUN, pat_img[RAMCODE_SRC - IMAGE_BASE:RAMCODE_SRC - IMAGE_BASE + RAMCODE_LEN])
                ep.end(syn_ram + 12)
                cnt = [0] * 6
                for b in bytes_seq:
                    regs = {"r0": 0, "r1": rng_.getrandbits(32), "r2": 0x23020500, "r3": rng_.getrandbits(32), "r4": 0x23020000, "r5": 0x23020400,
                            "r6": rng_.getrandbits(32), "r7": rng_.getrandbits(32), "r8": rng_.getrandbits(32), "sb": rng_.getrandbits(32), "sl": rng_.getrandbits(32),
                            "fp": rng_.getrandbits(32)}
                    ram_in = {0x23020149: bytes([b]), 0x23020500: struct.pack("<H", rng_.getrandbits(16)), 0x23020400: bytes([rng_.getrandbits(8)])}
                    res = []
                    for tag, img, e in (("stock", stock, None), ("patched", pat_img, ep)):
                        if e is None:
                            e = Emu(img, 0)
                            e.uc.mem_write(RAMCODE_RUN, img[RAMCODE_SRC - IMAGE_BASE:RAMCODE_SRC - IMAGE_BASE + RAMCODE_LEN])
                            e.end(syn_ram + 12)
                            e.uc.mem_write(STATS + SY_TOTAL, bytes(12))
                        e.calls.clear()
                        e.run(syn_ram, regs=regs, ram=ram_in)
                        rr = [e.uc.reg_read(getattr(_UC, f"UC_ARM_REG_{n.upper()}")) for n in ("r0", "r1", "r2", "r3", "r4", "r5", "r6", "r7", "r8", "sb", "sl", "fp")]
                        mem = bytearray(e.ram(0x23020000, 0x1000))
                        res.append((rr, bytes(mem), e.calls[:]))
                    (rs, ms, cs_), (rp, mp, cp) = res
                    if rs != rp or ms != mp or [c[0] for c in cs_] != [c[0] for c in cp] or [c[0] for c in cp] != [syn_ram + 12]:
                        out_f.append(f"sync hook byte {b:#04x}: registers {'differ' if rs != rp else 'same'}, memory {'differs' if ms != mp else 'same'}, stops {[hex(c[0]) for c in cp]}")
                    cnt[0] += 1
                    cnt[1 if b == 0x28 else 2 if b == 0x32 else 3 if b >= SYN_BIG else 4] += 1
                    cnt[5] = b
                    got = list(struct.unpack_from("<6H", ep.ram(STATS + SY_TOTAL, 12)))
                    if got != cnt:
                        out_f.append(f"sync counters after byte {b:#04x}: {got} want {cnt}")
                        break
                return out_f, ep

            import random as _rnd
            rng_s = _rnd.Random(77)
            seq = [0x28, 0x32, 0x00, 0xFF, 99, 100, 106, 125, 0x27, 0x29, 0x31, 0x33] + [rng_s.getrandbits(8) for _ in range(60)]
            f_ok, ep_ok = syn_case(pat, seq, rng_s)
            for x in f_ok[:6]:
                F(x)
            n += len(seq)
            # the counters wrap at 16 bits and the reset/read command (GET 0x96, request length 4) answers; a wrong build must fail (mutation)
            wsyn = syn_addrs["WSYN"]
            mut = bytearray(pat)
            o = wsyn - IMAGE_BASE
            k = bytes(mut[o:o + 0x60]).find(b"\x28\x28")
            if k < 0:
                F("sync mutation: the byte compare was not found in WSYN")
            else:
                mut[o + k] = 0x29                                           # cmp r0, #0x28 -> #0x29
                f_bad, _ = syn_case(bytes(mut), seq, _rnd.Random(77))
                n += 1
                if not f_bad:
                    F("sync mutation check: a build that counts byte 0x28 as 'other' passed the checker")
            blob_s = bytearray(range(1, STATS_LEN + 1))
            struct.pack_into("<6H", blob_s, SY_TOTAL, 3, 1, 2, 4, 5, 0x2A)
            for k_, v_ in ((0, 3), (1, 1), (2, 2), (3, 4), (4, 5), (5, 0x2A), (7, 0), (0xFF, 0)):
                e_, rep_s, r3_s = get(pat, 4, k_, bytes(blob_s))
                n += 1
                if rep_s[6] | rep_s[7] << 8 != v_ or rep_s[8] != k_ or r3_s != 3 or [c[0] for c in e_.calls] != [REPLY_DONE] or e_.ram(STATS, STATS_LEN) != bytes(blob_s):
                    F(f"sync counters read {k_}: reply {rep_s[6:9].hex()} len {r3_s} calls {[hex(c[0]) for c in e_.calls]} (want value {v_})")
            e_, rep_s, r3_s = get(pat, 4, 6, bytes(blob_s))                 # reset
            want_ram = bytearray(blob_s)
            want_ram[SY_TOTAL:SY_TOTAL + 12] = bytes(12)
            if e_.ram(STATS, STATS_LEN) != bytes(want_ram) or rep_s[6:9] != bytes([0, 0, 6]) or r3_s != 3:
                F(f"sync counters reset: reply {rep_s[6:9].hex()} len {r3_s}, RAM differs {e_.ram(STATS, STATS_LEN) != bytes(want_ram)}")
            e_, rep_s, r3_s = get(stock, 4, 1)                              # the stock image answers a length-4 request as before
            if rep_s[6] != 0x5A or r3_s != 1:
                F(f"stock GET 0x96 length 4: {rep_s[6:9].hex()} len {r3_s}")
        elif pat[SYN_SITE - IMAGE_BASE:SYN_SITE - IMAGE_BASE + 12] != SYN_OLD:
            F("the main click build must leave the 12 bytes of the stock ACK handler at SYN_SITE alone (only the SYNC diagnostic build hooks them)")
        else:
            n += 1
        # Speed Click on by default: only these six bytes of the factory settings image change (stock 0), in click builds only
        fi = FACTORY_IMAGE - IMAGE_BASE
        want_fi = bytearray(stock[fi:fi + 656])
        if click:
            for off_ in SPEED_DEFAULT_OFFS:
                if want_fi[off_] != 0:
                    F(f"factory image byte {off_:#x} is not 0 in stock")
                want_fi[off_] = 1
        n += 1
        if bytes(pat[fi:fi + 656]) != bytes(want_fi):
            F("factory settings image: not stock plus the six Speed Click defaults" if click else "factory settings image differs from stock in a build without the click feature")
        # per-channel ack / miss counters (diagnostic build CHAN): WCHS against a model on random slot sequences, two mutations, the reply and reset commands
        if chan:
            import unicorn.arm_const as _UC
            import random as _rnd
            chan_addrs = build_cave(feats + found)[1]
            RSTATE_ = RSTATE

            def chan_case(pat_img, rng_, rounds=400):
                """Run WCHS slot after slot (the counters persist) and compare STATS + 16..43 with the model after every slot. Returns the failure strings."""
                out_f = []
                e = Emu(pat_img, 0)
                ack, miss, lst, last = [0] * 5, [0] * 5, bytes(5), 0
                fnow = 0
                for k in range(rounds):
                    pre = rng_.choice((8, 8, 8, 6, 4, 4, 7, 3, 1, 0))
                    pending = rng_.random() < 0.85
                    hop = rng_.choice((0, 1, 2, 3, 4, 4, 5, 9))
                    post = rng_.choice((8, 4, 6, 3, 8))
                    active = rng_.random() < 0.9
                    flags = pre | (0x100 if pending else 0) | (0x200 if rng_.random() < 0.9 else 0) | (0x400 if rng_.random() < 0.5 else 0) | hop << 16
                    table = bytes(rng_.randrange(256) for _ in range(5))
                    freq = rng_.getrandbits(32)
                    e.uc.mem_write(RSTATE_ + 0x186, bytes([post]))
                    e.uc.mem_write(RSTATE_ + 2, bytes([1 if active else 0]))
                    e.uc.mem_write(HOP_TABLE, table)
                    e.uc.mem_write(RADIO_FREQ, struct.pack("<I", freq))
                    regs = {"r0": rng_.getrandbits(32), "r1": rng_.getrandbits(32), "r2": rng_.getrandbits(32), "r3": rng_.getrandbits(32),
                            "r4": STATS, "r5": RSTATE_, "r6": flags, "r7": rng_.getrandbits(32), "r8": rng_.getrandbits(32)}
                    e.run(chan_addrs["WCHS"], regs=regs)
                    kept = all(e.uc.reg_read(getattr(_UC, f"UC_ARM_REG_R{i}")) == regs[f"r{i}"] for i in (4, 5, 6, 7, 8))
                    if pending and active:
                        cls = ("ack" if last == 4 else None) if pre == 8 else ("miss" if pre in (6, 4) else None)
                        last = post
                        if cls and hop < 5:
                            (ack if cls == "ack" else miss)[hop] += 1
                            lst, fnow = table, freq & 0xFF
                    want = struct.pack("<5H5H", *ack, *miss) + lst + bytes([fnow]) + bytes([last]) + b"\x00"          # (28 bytes: counters, table, FREQUENCY byte, end state, one spare)
                    got = e.ram(STATS + CH_ACK, 28)
                    if got != want or not kept:
                        out_f.append(f"WCHS slot {k} (pre {pre} post {post} pending {pending} active {active} hop {hop}): counters {'ok' if got == want else got.hex() + ' want ' + want.hex()}, registers kept {kept}")
                        break
                return out_f

            f_ok = chan_case(pat, _rnd.Random(5))
            for x in f_ok[:6]:
                F(x)
            n += 400
            wch = chan_addrs["WCHS"] - IMAGE_BASE
            for what, old_b, new_b in (("the ack test (previous state 4)", b"\x04\x29", b"\x05\x29"), ("the miss array offset", b"\x05\x20", b"\x04\x20")):
                mut = bytearray(pat)
                k = bytes(mut[wch:wch + 0x60]).find(old_b)
                if k < 0:
                    F(f"channel mutation: {what} was not found in WCHS")
                    continue
                mut[wch + k:wch + k + 2] = new_b
                n += 1
                if not chan_case(bytes(mut), _rnd.Random(5)):
                    F(f"channel mutation check: a build with a wrong {what} passed the checker")
            # the wrapper calls WCHS right after the stock slot-end handler (blx ip with ip = WCHS)
            wrad = chan_addrs["WRAD"] - IMAGE_BASE
            tgt = chan_addrs["WCHS"] | 1
            calls = bytes(pat[wrad:wrad + 0x90]).find(assemble([f"movw ip, #{tgt & 0xFFFF:#x}", f"movt ip, #{tgt >> 16:#x}", "blx ip"], 0))
            n += 1
            if calls < 0:
                F("the radio wrapper does not call WCHS")
            blob_c = bytearray(range(1, STATS_LEN + 1))
            vals = list(range(100, 100 + 13))
            for k_, v_ in enumerate(vals):
                struct.pack_into("<H", blob_c, CH_ACK + 2 * k_, v_ * 3)
            for k_, v_ in ((0, 300), (4, 312), (5, 315), (9, 327), (10, 330), (12, 336), (14, 0), (0xFF, 0)):
                e_, rep_c, r3_c = get(pat, 4, k_, bytes(blob_c))
                n += 1
                if rep_c[6] | rep_c[7] << 8 != v_ or rep_c[8] != k_ or r3_c != 3 or [c[0] for c in e_.calls] != [REPLY_DONE] or e_.ram(STATS, STATS_LEN) != bytes(blob_c):
                    F(f"channel counters read {k_}: reply {rep_c[6:9].hex()} len {r3_c} (want value {v_})")
            e_, rep_c, r3_c = get(pat, 4, 13, bytes(blob_c))                  # reset
            want_ram = bytearray(blob_c)
            want_ram[CH_ACK:CH_ACK + 28] = bytes(28)
            if e_.ram(STATS, STATS_LEN) != bytes(want_ram) or rep_c[6:9] != bytes([0, 0, 13]) or r3_c != 3:
                F(f"channel counters reset: reply {rep_c[6:9].hex()} len {r3_c}, RAM differs {e_.ram(STATS, STATS_LEN) != bytes(want_ram)}")
        else:
            n += 1
        # sensor trace (diagnostic build SENS): WSNS against a model on random sensor frames, mutations, the reply and reset commands, and that WPTH calls it
        if sens:
            import unicorn.arm_const as _UC
            import random as _rnd
            sens_addrs = build_cave(feats + found)[1]

            def sens_new():
                return {"frames": 0, "mot": 0, "lift": 0, "leak": 0, "leaksum": 0, "liftoff": 0, "land": 0, "sp32": 0, "sp128": 0, "sp512": 0, "bad": 0,
                        "first": [0] * 7, "ldur": [0] * 7, "liftrun": 0, "landwait": 0, "prevl": 0, "head": 0, "ring": [0] * 8}

            def sens_bin(v):
                return sum(1 for t in SN_BINS if v >= t)

            def sens_step(st, mot, lift, dx, dy, bd22, bd23):
                m32 = 0xFFFFFFFF
                ax, ay = abs(dx), abs(dy)
                big, tot = max(ax, ay), ax + ay
                st["frames"] = (st["frames"] + 1) & m32
                st["mot"] += bool(mot)
                st["lift"] += bool(lift)

                def ev(kind, info):
                    st["ring"][st["head"]] = (st["frames"] & 0xFFFF) | kind << 16 | info << 24
                    st["head"] = (st["head"] + 1) & 7
                if big >= 32:
                    st["sp32"] = (st["sp32"] + 1) & 0xFFFF
                    if big >= 128:
                        st["sp128"] = (st["sp128"] + 1) & 0xFFFF
                    if big >= 512:
                        st["sp512"] = (st["sp512"] + 1) & 0xFFFF
                    ev(SN_EV_SPIKE, min(big >> 2, 255))
                if lift and tot:
                    st["leak"] += 1
                    st["leaksum"] = (st["leaksum"] + tot) & m32
                prev, st["prevl"] = st["prevl"], lift
                if prev != lift:
                    if not lift:
                        st["land"] = (st["land"] + 1) & 0xFFFF
                        st["ldur"][sens_bin(st["liftrun"])] = (st["ldur"][sens_bin(st["liftrun"])] + 1) & 0xFFFF
                        st["liftrun"], st["landwait"] = 0, 1
                        ev(SN_EV_LAND, 0)
                    else:
                        st["liftoff"] = (st["liftoff"] + 1) & 0xFFFF
                        st["liftrun"], st["landwait"] = 0, 0
                        ev(SN_EV_LIFTOFF, 0)
                if lift:
                    st["liftrun"] = (st["liftrun"] + 1) & 0xFFFF
                if st["landwait"]:
                    if tot:
                        b_ = sens_bin(st["landwait"] - 1)
                        st["first"][b_] = (st["first"][b_] + 1) & 0xFFFF
                        st["landwait"] = 0
                    else:
                        st["landwait"] = (st["landwait"] + 1) & 0xFFFF
                if bd23 == 1 or (bd22 & 0xF7) != 0xB7:
                    st["bad"] = (st["bad"] + 1) & 0xFFFF
                    ev(SN_EV_BAD, bd22)

            def sens_bytes(st):
                b = bytearray(SN_END - 16)
                for name, off, fmt in (("frames", SN_FRAMES, "<I"), ("mot", SN_MOT, "<I"), ("lift", SN_LIFT, "<I"), ("leak", SN_LEAK, "<I"), ("leaksum", SN_LEAKSUM, "<I"),
                                       ("liftoff", SN_LIFTOFF, "<H"), ("land", SN_LAND, "<H"), ("sp32", SN_SP32, "<H"), ("sp128", SN_SP128, "<H"), ("sp512", SN_SP512, "<H"),
                                       ("bad", SN_BAD, "<H"), ("liftrun", SN_LIFTRUN, "<H"), ("landwait", SN_LANDWAIT, "<H"), ("prevl", SN_PREVL, "<B"), ("head", SN_HEAD, "<B")):
                    struct.pack_into(fmt, b, off - 16, st[name] & (0xFFFFFFFF if fmt == "<I" else 0xFFFF if fmt == "<H" else 0xFF))
                for i in range(7):
                    struct.pack_into("<H", b, SN_FIRST - 16 + 2 * i, st["first"][i])
                    struct.pack_into("<H", b, SN_LDUR - 16 + 2 * i, st["ldur"][i])
                for i in range(8):
                    struct.pack_into("<I", b, SN_RING - 16 + 4 * i, st["ring"][i])
                return bytes(b)

            def sens_case(pat_img, rng_, rounds=700):
                out_f = []
                e = Emu(pat_img, 0)
                st = sens_new()
                lift = 0
                for k in range(rounds):
                    if rng_.random() < (0.02 if lift else 0.01):
                        lift ^= 1
                    r = rng_.random()
                    dx = dy = 0
                    if r < 0.6:
                        dx, dy = rng_.randrange(-12, 13), rng_.randrange(-12, 13)
                    if rng_.random() < 0.08:                                        # spikes, half of them exactly at a threshold or one beside it
                        mag = rng_.choice((31, 32, 33, 127, 128, 129, 511, 512, 513)) if rng_.random() < 0.5 else rng_.randrange(32, 4000)
                        dx, dy = rng_.choice((-1, 1)) * mag, rng_.randrange(-60, 60)
                        if rng_.random() < 0.3:
                            dx, dy = dy, dx
                    mot = 1 if (dx or dy) and rng_.random() < 0.97 else (1 if rng_.random() < 0.02 else 0)
                    bd22 = rng_.choice((0xB7, 0xBF, 0xB7, 0xBF, 0xB7)) if rng_.random() < 0.97 else rng_.getrandbits(8)
                    bd23 = 0 if rng_.random() < 0.98 else 1
                    e.uc.mem_write(LAT_SAMPLE, struct.pack("<BBhh", mot, lift, dx, dy))
                    e.uc.mem_write(SENS_BD22, bytes([bd22, bd23]))
                    regs = {"r0": rng_.getrandbits(32), "r1": rng_.getrandbits(32), "r2": rng_.getrandbits(32), "r3": rng_.getrandbits(32),
                            "r4": rng_.getrandbits(32), "r5": rng_.getrandbits(32), "r6": rng_.getrandbits(32), "r7": rng_.getrandbits(32)}
                    e.run(sens_addrs["WSNS"], regs=regs)
                    kept = all(e.uc.reg_read(getattr(_UC, f"UC_ARM_REG_R{i}")) == regs[f"r{i}"] for i in (4, 5, 6, 7))
                    sens_step(st, mot, lift, dx, dy, bd22, bd23)
                    got, want = e.ram(STATS + 16, SN_END - 16), sens_bytes(st)
                    if got != want or not kept:
                        bad_at = [16 + i for i in range(len(want)) if got[i] != want[i]][:6]
                        out_f.append(f"WSNS frame {k} (mot {mot} lift {lift} dx {dx} dy {dy} obs {bd22:#04x} ok {bd23}): bytes differ at {bad_at}, registers kept {kept}")
                        break
                return out_f

            f_ok = sens_case(pat, _rnd.Random(8))
            for x in f_ok[:6]:
                F(x)
            n += 700
            wsn = sens_addrs["WSNS"] - IMAGE_BASE
            for what, old_b, new_b in (("the spike threshold", b"\x20\x29", b"\x21\x29"), ("the lift transition test", b"\xa8\x42", b"\xb0\x42")):
                mut = bytearray(pat)
                k = bytes(mut[wsn:wsn + 0x200]).find(old_b)
                if k < 0:
                    F(f"sensor mutation: {what} was not found in WSNS")
                    continue
                mut[wsn + k:wsn + k + 2] = new_b
                n += 1
                if not sens_case(bytes(mut), _rnd.Random(8)):
                    F(f"sensor mutation check: a build with a wrong {what} passed the checker")
            wp_ = sens_addrs["WPTH"] - IMAGE_BASE
            tgt = sens_addrs["WSNS"] | 1
            n += 1
            if bytes(pat[wp_:wp_ + 0x30]).find(assemble([f"movw ip, #{tgt & 0xFFFF:#x}", f"movt ip, #{tgt >> 16:#x}", "blx ip"], 0)) < 0:
                F("WPTH does not call WSNS first")
            blob_s = bytearray(range(1, STATS_LEN + 1))
            for k_, v_ in ((0, struct.unpack_from("<H", blob_s, 16)[0]), (1, struct.unpack_from("<H", blob_s, 18)[0]), (51, struct.unpack_from("<H", blob_s, 118)[0]), (52, 0), (200, 0)):
                e_, rep_s, r3_s = get(pat, 4, k_, bytes(blob_s))
                n += 1
                if rep_s[6] | rep_s[7] << 8 != v_ or rep_s[8] != k_ or r3_s != 3 or [c[0] for c in e_.calls] != [REPLY_DONE] or e_.ram(STATS, STATS_LEN) != bytes(blob_s):
                    F(f"sensor counters read {k_}: reply {rep_s[6:9].hex()} len {r3_s} (want value {v_})")
            e_, rep_s, r3_s = get(pat, 4, 0xFE, bytes(blob_s))                  # reset
            want_ram = bytearray(blob_s)
            want_ram[16:SN_END] = bytes(SN_END - 16)
            if e_.ram(STATS, STATS_LEN) != bytes(want_ram) or rep_s[6:9] != bytes([0, 0, 0xFE]) or r3_s != 3:
                F(f"sensor counters reset: reply {rep_s[6:9].hex()} len {r3_s}, RAM differs {e_.ram(STATS, STATS_LEN) != bytes(want_ram)}")
        # read-to-queue latency log and the direct-call switch (diagnostic build LAT)
        if lat:
            n += lat_checks(pat, stock, feats + found, get, F)
        else:
            for site, old in ((LAT_ISR_SITE, LAT_ISR_OLD), (LAT_THR_SITE, LAT_THR_OLD)):
                if pat[site - IMAGE_BASE:site - IMAGE_BASE + len(old)] != old:
                    F(f"the main click build must leave {site:#x} alone (only the LAT diagnostic build hooks those parts of the read tick path)")
            n += 1 + path_checks(pat, feats + found, F)
        # the flag commands moved to WFLG: ask the path (0xE7, no save), and the status reply's marker (flags | 0x20) must not disturb the other bits
        for fl in (0x00, 0x20, 0x1F, 0xDF, 0xFF):
            e_, rep_f, r3_f = get(pat, 2, 0xE7, bytes(STATS_LEN), lock_state=(True, 0), hd=(20, fl))
            n += 1
            if rep_f[6] != (fl >> 5) & 1 or r3_f != 1 or e_.hd_writes or saves(e_):
                F(f"path query flags={fl:#04x}: reply {rep_f[6]} length {r3_f}, writes {e_.hd_writes}")
            e_, rep_f, r3_f = get(pat, 2, 0xFA, bytes(STATS_LEN), lock_state=(True, 0), hd=(20, fl))
            if rep_f[8] != (fl | 0x20) or rep_f[7] != 20 or r3_f != 3:
                F(f"status reply flags={fl:#04x}: bytes {rep_f[6:9].hex()} length {r3_f}, want marker {(fl | 0x20):#04x}")
        from unicorn.arm_const import UC_ARM_REG_R0 as _R0
        # (command, (lead/4, flags) before, (lead/4, flags) after, reply)
        for page, before, after, want_rep in (
                (0xF9, (20, 0x07), (20, 0x06), 1), (0xF8, (20, 0x06), (20, 0x07), 0), (0xF0, (20, 0x1F), (20, 0x01), 0), (0xF1, (20, 0x01), (20, 0x0B), 1),
                (0xF2, (7, 0x00), (7, 0x14), 2), (0xE0, (5, 0x1F), (5, 0x19), 0), (0xE1, (5, 0x00), (5, 0x02), 1), (0xE2, (5, 0x18), (5, 0x1C), 2),
                (0xE4, (5, 0x1F), (5, 0x07), 0), (0xE5, (5, 0x06), (5, 0x0E), 1), (0xE6, (5, 0x07), (5, 0x17), 2),
                (0x80 + 21, (0, 0x1E), (84, 0x1E), 21), (0x80, (63, 0x1F), (0, 0x1F), 0), (0xBF, (0, 0x00), (252, 0x00), 63), (0x80 + 62, (3, 0x0A), (248, 0x0A), 62),
                (0x54, (0, 0x1E), (84, 0x1E), 84), (0x00, (99, 0x0A), (0, 0x0A), 0), (0x7F, (0, 0x00), (127, 0x00), 127), (0x01, (80, 0x1F), (1, 0x1F), 1), (0x53, (7, 0x03), (83, 0x03), 83),
                (0xEC, (20, 0x1E), (20, 0x5E), 1), (0xED, (20, 0x5E), (20, 0x1E), 0), (0xEC, (0, 0x00), (0, 0x40), 1), (0xED, (63, 0x1F), (63, 0x1F), 0),
                (0xE9, (20, 0x1E), (20, 0x3E), 1), (0xE8, (20, 0x3E), (20, 0x1E), 0), (0xE9, (0, 0x00), (0, 0x20), 1), (0xE8, (63, 0xFF), (63, 0xDF), 0),
                (0xE9, (7, 0xDF), (7, 0xFF), 1), (0xE8, (7, 0x00), (7, 0x00), 0), (0xEC, (20, 0x3E), (20, 0x7E), 1), (0xED, (20, 0x7E), (20, 0x3E), 0),
                (0xEB, (20, 0x20), (20, 0xA0), 1), (0xEA, (20, 0xFF), (20, 0x7F), 0),
                (0xEB, (20, 0x1E), (20, 0x9E), 1), (0xEA, (20, 0x9E), (20, 0x1E), 0), (0xEB, (0, 0x00), (0, 0x80), 1), (0xEA, (63, 0xDF), (63, 0x5F), 0),
                (0xEB, (7, 0xDF), (7, 0xDF), 1), (0xEA, (7, 0x00), (7, 0x00), 0), (0xEC, (20, 0x9E), (20, 0xDE), 1), (0xED, (20, 0xDE), (20, 0x9E), 0),
                (0xEF, (33, 0xDF), (0, HD_DEFAULT_FLAGS), 1),
                (0xEF, (33, 0x5F), (0, HD_DEFAULT_FLAGS), 1), (0xEF, (33, 0x00), (0, HD_DEFAULT_FLAGS), 1)):
            e, rep_, r3 = get(pat, 2, page, bytes(STATS_LEN), lock_state=(True, 0), hd=before)
            ram = (e.ram(STATS + HD_LEAD, 1)[0], e.ram(STATS + HD_FLAGS, 1)[0])
            other = bytearray(e.ram(STATS, STATS_LEN)); other[HD_LEAD] = other[HD_FLAGS] = 0
            ok = ram == after and rep_[6] == want_rep and r3 == 1 and not saves(e) and bytes(other) == bytes(STATS_LEN) \
                and e.hd_writes == [(HD_OFF, hd_block(*after), 16)] and e.ram(IMG_TAIL, 6) == e.tail0
            if not ok:
                F(f"click command {page:#x} from {before}: RAM {ram} want {after}, reply {rep_[6]} want {want_rep}, len {r3}, "
                  f"stock saves {len(saves(e))}, block writes {[(hex(a_), b_.hex(), n_) for a_, b_, n_ in e.hd_writes]} want {hd_block(*after).hex()}")
        # commands that are not ours (the unused mode codes) get the stock reply and write nothing
        for page in (0xE3, 0xEE, 0xF3):                      # (0xE7..0xED are the flag commands)
            e, rep_, r3 = get(pat, 2, page, bytes(STATS_LEN), lock_state=(True, 0), hd=(9, 0x0F))
            if rep_[6] != 0x5A or r3 != 1 or saves(e) or e.hd_writes or (e.ram(STATS + HD_LEAD, 1)[0], e.ram(STATS + HD_FLAGS, 1)[0]) != (9, 0x0F):
                F(f"click build: command {page:#x} must get the stock reply, reply {rep_[6]:#x} len {r3} writes {len(e.hd_writes)}")
        # the lock status: byte 7 = lead us, byte 8 = flags + 0x20; nothing is written
        for hd in ((0, 0), (21, 0x01), (255, 0x1F), (3, 0x0A), (84, 0x1E)):
            e, rep_, r3 = get(pat, 2, 0xFA, bytes(STATS_LEN), lock_state=(True, 0), hd=hd)
            if r3 != 3 or rep_[7] != (hd[0] or LEAD_DEFAULT) or rep_[8] != hd[1] + 0x20 or rep_[6] != 1 or saves(e) or e.hd_writes:
                F(f"lock status with block {hd}: {rep_[6:9].hex()}")
        # a command's block, loaded by the boot hook into a fresh emulator, gives the same two RAM bytes
        for page, before in ((0xF2, (7, 0x01)), (0xE5, (50, 0x00)), (0x80 + 33, (0, 0x0F)), (0x53, (0, 0x0F))):
            e, rep_, r3 = get(pat, 2, page, bytes(STATS_LEN), lock_state=(True, 0), hd=before)
            (_, blk, _), = e.hd_writes
            got = hd_load_run(pat, blk)
            want = (e.ram(STATS + HD_LEAD, 1)[0], e.ram(STATS + HD_FLAGS, 1)[0])
            if got != want:
                F(f"click: the block written by command {page:#x} loads as {got}, want {want}")
    if pinlog:
        import random
        rng = random.Random(5)
        ctrl = lambda e: (e.ram(STATS + PL_ARMED, 1)[0], e.ram(STATS + PL_HEAD, 1)[0], e.ram(STATS + PL_PTR, 1)[0],
                          struct.unpack("<I", e.ram(STATS + PL_LAST, 4))[0], struct.unpack("<I", e.ram(STATS + PL_TS, 4))[0])
        blob = bytearray(rng.getrandbits(8) for _ in range(STATS_LEN))
        # start: armed, empty ring (head 0, count 0, last = all ones so the first sample is logged); stop; reader pointer
        e, rep_, r3 = get(pat, 2, 0xD0, bytes(blob), lock_state=(True, 0))
        exp = bytearray(blob); exp[PL_ARMED], exp[PL_HEAD] = 1, 0; exp[PL_LAST:PL_LAST + 4] = b"\xff" * 4; exp[PL_TS:PL_TS + 4] = bytes(4)
        exp[PL_RING:PL_RING + 8 * PL_ENTRIES] = bytes(8 * PL_ENTRIES)
        if bytes(e.ram(STATS, STATS_LEN)) != bytes(exp) or rep_[6] != 1 or r3 != 1 or saves(e):
            F(f"pinlog start: reply {rep_[6]} len {r3} RAM changed {[i for i in range(STATS_LEN) if e.ram(STATS, STATS_LEN)[i] != exp[i]]}")
        e, rep_, r3 = get(pat, 2, 0xD1, bytes(blob), lock_state=(True, 0))
        exp = bytearray(blob); exp[PL_ARMED] = 0
        if bytes(e.ram(STATS, STATS_LEN)) != bytes(exp) or rep_[6] != 0 or r3 != 1 or saves(e):
            F(f"pinlog stop: reply {rep_[6]} len {r3}")
        e, rep_, r3 = get(pat, 2, 0xD6, bytes(blob), lock_state=(True, 0))
        exp = bytearray(blob); exp[PL_PTR] = 0
        if bytes(e.ram(STATS, STATS_LEN)) != bytes(exp) or rep_[6] != 0 or r3 != 1:
            F(f"pinlog reset pointer: reply {rep_[6]} len {r3}")
        for ptr in (0, 3, 60, 159, 162):
            b2 = bytearray(blob); b2[PL_PTR] = ptr
            e, rep_, r3 = get(pat, 2, 0xD5, bytes(b2), lock_state=(True, 0))
            exp = bytearray(b2); exp[PL_PTR] = ptr + 3
            if bytes(e.ram(STATS, STATS_LEN)) != bytes(exp) or bytes(rep_[6:9]) != bytes(b2[ptr:ptr + 3]) or r3 != 3:
                F(f"pinlog read at {ptr}: reply {bytes(rep_[6:9]).hex()} want {bytes(b2[ptr:ptr + 3]).hex()} len {r3}")
        # PIN_CNF dump: every one of the 12 words, disarmed
        cfg = {}

        def seed(e):
            for k, pin in enumerate(PL_PINS):
                cfg[k] = rng.getrandbits(32)
                e.uc.mem_write(PL_PORTS[0] + 0x200 * (pin >> 5) + 0x80 + 4 * (pin & 31), struct.pack("<I", cfg[k]))
        e, rep_, r3 = get(pat, 2, 0xD2, bytes(blob), lock_state=(True, 0), pre=seed)
        exp = bytearray(blob); exp[PL_ARMED] = 0
        for k in range(len(PL_PINS)):
            struct.pack_into("<I", exp, PL_CFG + 4 * k, cfg[k])
        if bytes(e.ram(STATS, STATS_LEN)) != bytes(exp) or rep_[6] != 1 or r3 != 1 or saves(e):
            F(f"pinlog PIN_CNF dump: reply {rep_[6]} len {r3} RAM changed {[i for i in range(STATS_LEN) if e.ram(STATS, STATS_LEN)[i] != exp[i]]}")
    if pinscan:
        import random
        rng = random.Random(9)
        for trial in range(160):
            cmd = rng.choice((0xD7, 0xD3, 0xD4, 0xD1, 0xD2, 0xD3, 0xD4))
            blob = bytearray(rng.getrandbits(8) for _ in range(STATS_LEN))
            if rng.random() < 0.5:                       # a clean block (fresh power-up) half the time
                blob[:PS_END] = bytes(PS_END)
            cnf = {(k, p): rng.choice((PS_RESET, PS_RESET, 0, 0xC, 3, 0x6, PS_RESET | 0x10000000, PS_RESET | 0x30000, rng.getrandbits(32)))
                   for k in range(len(PS_PORTS)) for p in range(16)}
            ins = [rng.getrandbits(32) for _ in PS_PORTS]
            gw = []

            def seed(e):
                from unicorn import UC_HOOK_MEM_WRITE
                for (k, p), v in cnf.items():
                    e.uc.mem_write(PS_GPIO + 0x200 * PS_PORTS[k] + 0x80 + 4 * p, struct.pack("<I", v))
                for k, v in enumerate(ins):
                    e.uc.mem_write(PS_GPIO + 0x200 * PS_PORTS[k] + 0xC, struct.pack("<I", v))
                e.uc.hook_add(UC_HOOK_MEM_WRITE, lambda uc, acc, a_, sz, v, _: gw.append((a_, sz, v)), begin=PS_GPIO, end=PS_GPIO + 0xFFF)
            e, rep_, r3 = get(pat, 2, cmd, bytes(blob), lock_state=(True, 0), pre=seed)
            want_b, want_c, want_rep = pinscan_model(cmd, blob, cnf, ins)
            got_c = {(k, p): struct.unpack("<I", e.uc.mem_read(PS_GPIO + 0x200 * PS_PORTS[k] + 0x80 + 4 * p, 4))[0] for (k, p) in cnf}
            bad_w = [(hex(a_), sz, hex(v)) for a_, sz, v in gw if sz != 4 or not any(a_ == PS_GPIO + 0x200 * PS_PORTS[k] + 0x80 + 4 * p
                                                                                     for k in range(len(PS_PORTS)) for p in range(PS_NPINS[k]))]
            if bytes(e.ram(STATS, STATS_LEN)) != bytes(want_b) or got_c != want_c or rep_[6] != want_rep or r3 != 1 or saves(e) or bad_w:
                F(f"pinscan command {cmd:#x}: reply {rep_[6]} want {want_rep}, len {r3}, RAM diff at {[i for i in range(STATS_LEN) if e.ram(STATS, STATS_LEN)[i] != want_b[i]][:8]}, "
                  f"PIN_CNF diff {[(k, p, hex(got_c[k, p]), hex(want_c[k, p])) for k, p in cnf if got_c[k, p] != want_c[k, p]][:4]}, other GPIO writes {bad_w[:4]}")
        # a start, then a stop: every PIN_CNF back where it was
        cnf = {(k, p): (PS_RESET if (k + p) % 3 else 0xC) for k in range(len(PS_PORTS)) for p in range(16)}
        state = {}

        def seed2(e):
            for (k, p), v in (state.get("cnf") or cnf).items():
                e.uc.mem_write(PS_GPIO + 0x200 * PS_PORTS[k] + 0x80 + 4 * p, struct.pack("<I", v))
        e, _, _ = get(pat, 2, 0xD4, bytes(STATS_LEN), lock_state=(True, 0), pre=seed2)
        state["cnf"] = {(k, p): struct.unpack("<I", e.uc.mem_read(PS_GPIO + 0x200 * PS_PORTS[k] + 0x80 + 4 * p, 4))[0] for (k, p) in cnf}
        e2, rep_, _ = get(pat, 2, 0xD1, bytes(e.ram(STATS, STATS_LEN)), lock_state=(True, 0), pre=seed2)
        back = {(k, p): struct.unpack("<I", e2.uc.mem_read(PS_GPIO + 0x200 * PS_PORTS[k] + 0x80 + 4 * p, 4))[0] for (k, p) in cnf}
        if back != cnf or rep_[6] != 1:
            F(f"pinscan start then stop: PIN_CNF not restored at {[(k, p) for k, p in cnf if back[k, p] != cnf[k, p]][:6]}")
        for ptr in (0, 3, 60, 101):                       # the logger's read commands
            b2 = bytearray(rng.getrandbits(8) for _ in range(STATS_LEN)); b2[PL_PTR] = ptr
            e, rep_, r3 = get(pat, 2, 0xD5, bytes(b2), lock_state=(True, 0))
            exp = bytearray(b2); exp[PL_PTR] = ptr + 3
            if bytes(e.ram(STATS, STATS_LEN)) != bytes(exp) or bytes(rep_[6:9]) != bytes(b2[ptr:ptr + 3]) or r3 != 3:
                F(f"pinscan read at {ptr}: reply {bytes(rep_[6:9]).hex()} want {bytes(b2[ptr:ptr + 3]).hex()} len {r3}")
        b2 = bytearray(rng.getrandbits(8) for _ in range(STATS_LEN))
        e, rep_, r3 = get(pat, 2, 0xD6, bytes(b2), lock_state=(True, 0))
        exp = bytearray(b2); exp[PL_PTR] = 0
        if bytes(e.ram(STATS, STATS_LEN)) != bytes(exp) or rep_[6] != 0 or r3 != 1:
            F(f"pinscan reset pointer: reply {rep_[6]} len {r3}")
    if radiolog:
        import random
        rng = random.Random(6)
        blob = bytearray(rng.getrandbits(8) for _ in range(STATS_LEN))
        e, rep_, r3 = get(pat, 2, 0xD0, bytes(blob), lock_state=(True, 0))
        exp = bytearray(blob); exp[:RL_END] = bytes(RL_END); exp[RL_ARMED] = 1
        if bytes(e.ram(STATS, STATS_LEN)) != bytes(exp) or rep_[6] != 1 or r3 != 1 or saves(e):
            F(f"radiolog start: reply {rep_[6]} len {r3} RAM changed {[i for i in range(STATS_LEN) if e.ram(STATS, STATS_LEN)[i] != exp[i]]}")
        e, rep_, r3 = get(pat, 2, 0xD1, bytes(blob), lock_state=(True, 0))
        exp = bytearray(blob); exp[RL_ARMED] = 0
        if bytes(e.ram(STATS, STATS_LEN)) != bytes(exp) or rep_[6] != 0 or r3 != 1 or saves(e):
            F(f"radiolog stop: reply {rep_[6]} len {r3}")
        e, rep_, r3 = get(pat, 2, 0xD6, bytes(blob), lock_state=(True, 0))
        exp = bytearray(blob); exp[RL_PTR] = 0
        if bytes(e.ram(STATS, STATS_LEN)) != bytes(exp) or rep_[6] != 0 or r3 != 1:
            F(f"radiolog reset pointer: reply {rep_[6]} len {r3}")
        for ptr in (0, 3, 60, 156, 159):
            b2 = bytearray(blob); b2[RL_PTR] = ptr
            e, rep_, r3 = get(pat, 2, 0xD5, bytes(b2), lock_state=(True, 0))
            exp = bytearray(b2); exp[RL_PTR] = ptr + 3
            if bytes(e.ram(STATS, STATS_LEN)) != bytes(exp) or bytes(rep_[6:9]) != bytes(b2[ptr:ptr + 3]) or r3 != 3:
                F(f"radiolog read at {ptr}: reply {bytes(rep_[6:9]).hex()} want {bytes(b2[ptr:ptr + 3]).hex()} len {r3}")
        for page in (0xD2, 0xD3, 0xD4):                         # the pin logger's other codes are not ours: stock reply, nothing written
            e, rep_, r3 = get(pat, 2, page, bytes(blob), lock_state=(True, 0))
            if rep_[6] != 0x5A or r3 != 1 or bytes(e.ram(STATS, STATS_LEN)) != bytes(blob):
                F(f"radiolog build: command {page:#x} must get the stock reply, reply {rep_[6]:#x} len {r3}")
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
    if list(tb) != [DISPATCH_EXIT_IDX, 0x27, DISPATCH_EXIT_IDX, 0x03, DISPATCH_EXIT_IDX if click else 0x10]:
        F(f"dispatch table {tb.hex()}")
    # 7. outside the caves, only the hook words point into the cave; no bl/b reaches the caves
    allowed = ({0x0E086494, 0x0E086498, 0x0E070934, 0x0E070990} if stats else set()) | ({RADIO_LIT} if lock else set()) \
        | ({dp.LIFT_LIT} if db and not stats else set()) | ({DISPATCH_FLASH + 4, EDGE_SITE + 4} if click else set())
    for k in range(0, len(pat) - 3, 2):
        w = struct.unpack_from("<I", pat, k)[0] & ~1
        if in_cave(w) and not in_cave(IMAGE_BASE + k) and IMAGE_BASE + k not in allowed:
            F(f"pointer into the cave at 0x{IMAGE_BASE + k:08X}: {w:#x}")
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
    cs = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
    hook_sites = ({0x0E07CCF2, 0x0E07D1FE, 0x0E0706B6, 0x0E07D01E, 0x0E07D02C, 0x0E07D032, 0x0E07D060, 0x0E06F66C}
                  if stats else {0x0E06F66C} | ({0x0E07CCF2} if pinlog or pinscan or click else set()) | ({HD_LOAD_CALL, ABS_ACC_SITE, ABS_SEND_SITE, *SDS_SITES.values()} if click else set()) | ({LAT_DEC_SITE} if click else set()) | ({LAT_ISR_SITE, LAT_THR_SITE} if lat else set())) | ({g + 2 for g in dp.GETTERS}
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
          f"dispatch table; reference scan" + ("; pin scan: 600 tick cases, 160 command cases with every PIN_CNF write, start/stop restore, read commands"
                                               if pinscan else ""))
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
    sp.add_argument("--pinscan-broken", choices=("nores", "anypin", "nosat"), help=argparse.SUPPRESS)
    c = sub.add_parser("check"); c.add_argument("stock"); c.add_argument("patched")
    c.add_argument("--pinscan-broken", choices=("nores", "anypin", "nosat"), help=argparse.SUPPRESS)   # tests: recognise a planted pin-scan fault's layout (the checks stay the reference's)
    a = ap.parse_args(argv)
    global PS_BROKEN
    if a.cmd == "spec":
        PS_BROKEN = a.pinscan_broken
        cmd_spec(a); return 0
    PS_BROKEN = a.pinscan_broken
    return cmd_check(a)


if __name__ == "__main__":
    sys.exit(main())
