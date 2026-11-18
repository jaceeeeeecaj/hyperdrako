#!/usr/bin/env python3
"""rx_chainstat_patch.py -- live statistics of the dongle's report chain, radio frame to USB host (dongle feature `chainstat`; plan/19 §12).

    rx_chainstat_patch.py build IN.hex -o OUT.hex [--clock 128]       # IN.hex: any dongle radio core (stock or patched), before rxspaceprobe
    rx_chainstat_patch.py check IN.hex OUT.hex [--mutations]
    rx_chainstat_patch.py asm                                         # the stored code against the assembler (needs keystone; the build does not)

The clock is TIMER021, the radio core's local timer (free and usable on the dongle: rxprobe, M), 32-bit at a nominal 16 ticks per us; the host
measures the real rate from the 125 us SOF interval. (The first version used the DWT cycle counter: on the user's dongle it reads but does not count,
M 2026-11-17, very likely the chip's debug authentication.) Each context captures through its own register (radio interrupt CC0, USB interrupt
CC1, the cooperative threads CC2), so a capture / read pair is never split. `ko1 chain start` (group 6 cmd 0x76 op 1, the protocol thread) starts the
timer and zeroes the block; until then, and after `stop`, every hook costs its magic check only. Conflicts with `ruler` (which owns TIMER021). Five hooks, at the sites RXTIMELOG ran on hardware (out/analysis/rxlog_build.md),
each chained in front of whatever a pass before this one put there (fine's ARM / COLLECT stubs, abs's SOF stub), with every register and the flags
as that code expects them:
    RX       egu_trigger 0x23000FEC (radio interrupt, after the ACK is prepared): 12 bytes -> ldr.w pc; the EGU write first, then the stamp
    SUBMIT   the HID write veneer's literal (flash 0x0E0C63D8): a report handed to the USB stack (thread)
    ARM      bl at 0x0E0C1682 (dwc2 thread): an IN endpoint armed; endpoint 0x81 (the mouse's) only, as fine v9
    COLLECT  0x0E0B817C (USB interrupt, IN branch): the host took the report; IN endpoint 1 XferCompl (DIEPINT1 bit 0) only, as fine v9
    SOF      0x0E0B80CE (USB interrupt, SOF branch)
Statistics (each: count, min, max, sum of cycles, 8 histogram buckets of 2^shift cycles; the shift scales with the build's clock):
    0 rx_gap      RX -> RX                 frame spacing as received
    1 rx_to_sub   last RX -> SUBMIT        the newest frame's age when its report goes to USB (processing + queue wait)
    2 sub_to_arm  SUBMIT -> ARM            the hop to the dwc2 thread
    3 arm_to_col  ARM -> COLLECT           waiting for the host's poll
    4 col_phase   last SOF -> COLLECT      where in the microframe the host collects
    5 col_gap     COLLECT -> COLLECT       the host's collection interval
    6 rx_to_col   RX at SUBMIT -> COLLECT  frame to host, for the report in flight
    7 sof_gap     SOF -> SOF               the microframe in cycles: the host calibrates the clock from it
Each statistic is written in one context only (RX: radio interrupt; SUBMIT, ARM: cooperative threads; COLLECT, SOF: the USB interrupt). The flags
are bytes with one writer for each set and clear, so no read-modify-write crosses contexts. RAM: BLOCK 0x23028300..0x23028438 (behind chanset's
scan block; the 16 KiB RXTIMELOG proved). A stale magic after a warm reset (RAM survives a reflash) only keeps the hooks counting with whatever the
timer does then (stopped: zeros): nothing but the block is ever written.
Group 6 cmd 0x76: [6] op. 0 = read page [7] (0..9: 32 bytes of the block), 1 = start, 2 = stop; reply [6] 'T', [7] page / 0 / 0xEE.
Cost (MRAM code, counted in the check): see the check's output; the off path is the magic check.
"""
import argparse
import os
import random
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, ROOT, os.path.join(ROOT, "work")]
import ko1_flash  # noqa: E402
import rx_relink_patch as rr  # noqa: E402

IMAGE_BASE, STOCK_LEN, PAGE_END = rr.IMAGE_BASE, rr.STOCK_LEN, rr.PAGE_END
RAM_DELTA = 0x14F3C2E4
SITE_RX, RX_HEAD = 0x23000FEC, bytes.fromhex("0122014b1a607047")             # movs r2, #1; ldr r3, [pc, #4]; str r2, [r3]; bx lr (.word EGU020 behind)
EGU_TASK = 0x53025000
SITE_SUB, SUB_OLD = 0x0E0C63D8, 0x0E0BFF3D                                  # the HID write veneer's literal (RAM veneer 0x230026B8)
SITE_ARM, ARM_STOCK = 0x0E0C1682, 0x0E0C0CF4                                # bl dwc2_xfer_next (r1 = the endpoint config, its address at +0x18)
SITE_COL, COL_OLD = 0x0E0B817C, bytes.fromhex("63681f69")                   # ldr r3, [r4, #4]; ldr r7, [r3, #0x10]
SITE_SOF, SOF_OLD = 0x0E0B80CE, bytes.fromhex("05232269")                   # movs r3, #5; ldr r2, [r4, #0x10]
EP_ADDR_OFF, EP_MOUSE, DIEPINT1 = 0x18, 0x81, 0x2F700928
SITE_CMD, STOCK_GROUP6, REPLY, CMD = 0x0E0B2E2A, 0x0E0B29B0, 0x23006D08, 0x76
MARK, REFUSED = 0x54, 0xEE                                                  # 'T'
T021 = 0x53029000                                                           # the clock: TIMER021, the radio core's local timer (free: rxprobe, M)
T_START, T_STOP, T_CLEAR, T_CAPTURE, T_BITMODE, T_PRESCALER, T_CC = 0x000, 0x004, 0x00C, 0x040, 0x508, 0x510, 0x540
PRESCALER, NOMINAL_TPU = 1, 16                                              # 32 MHz / 2 = 16 ticks per us (nominal; the host measures it from the SOF interval)
CAP = {"RX": 0, "COL": 1, "SOF": 1, "SUB": 2, "ARM": 2}                    # one capture register per context: radio interrupt, USB interrupt, the threads
BLOCK, MAGIC, VERSION = 0x23028300, 0x314E4843, 1                           # "CHN1"
O_VER, O_CLK, O_SOFS = 4, 5, 8
O_TRX, O_TSOF, O_TSUB, O_TARM, O_TCOL, O_INFL = 16, 20, 24, 28, 32, 36
F_RX, F_SUB, F_ARM, F_INFL, F_COL, F_SOF = 44, 45, 46, 47, 48, 49           # one byte each
O_ST, NST, ST = 56, 8, 32                                                   # stat: n, min, max, sum (u32), hist[8] (u16)
S_N, S_MIN, S_MAX, S_SUM, S_HIST = 0, 4, 8, 12, 16
BLOCK_LEN = O_ST + NST * ST                                                 # 312
PAGES = (BLOCK_LEN + 31) // 32
STATS = ("rx_gap", "rx_to_sub", "sub_to_arm", "arm_to_col", "col_phase", "col_gap", "rx_to_col", "sof_gap")
SHIFTS = (10, 7, 7, 9, 8, 10, 10, 9)                                        # bucket widths at 16 ticks / us: 64, 8, 8, 32, 16, 64, 64, 32 us (the gaps: 250 / 125 us
                                                                            # sit mid-scale; hardware 2026-11-17 showed 32 us buckets put every gap in the last one)
BROKEN = ("noegu", "rxlate", "nomagic", "noep", "noxfer", "colload", "sofmovs", "noflags", "minmax", "bucket", "nochain", "infl", "start", "page", "capreg", "nocap")


def shifts(clock=None):
    """The histogram shifts (in timer ticks; the CPU clock does not matter: the timer runs on its own)."""
    return SHIFTS


def _i(r, v):
    return [f"movw {r}, #{v & 0xFFFF:#x}", f"movt {r}, #{v >> 16:#x}"]


def _on(tag, r="r3", t="r2"):
    """r3 = BLOCK if the magic is set, else branch to tag (r2 scratch)."""
    return _i(r, BLOCK) + [f"ldr {t}, [{r}]"] + _i("ip", MAGIC) + [f"cmp {t}, ip", f"bne.w {tag}"]


def stat_lines(b=None):
    """st: r0 = delta (cycles), r1 = the stat, r2 = shift. Clobbers r0..r2, ip. (Each hook part carries its own copy.)"""
    L = ["st:", f"ldr ip, [r1, #{S_N}]", "add.w ip, ip, #1", f"str ip, [r1, #{S_N}]"]
    if b != "minmax":
        L += [f"ldr ip, [r1, #{S_MIN}]", "cmp r0, ip", "it lo", f"strlo r0, [r1, #{S_MIN}]"]
    L += [f"ldr ip, [r1, #{S_MAX}]", "cmp r0, ip", "it hi", f"strhi r0, [r1, #{S_MAX}]",
          f"ldr ip, [r1, #{S_SUM}]", "add ip, r0", f"str ip, [r1, #{S_SUM}]",
          "lsr.w r0, r0, r2", f"cmp r0, #{8 if b == 'bucket' else 7}", "it hi", f"movhi r0, #{8 if b == 'bucket' else 7}",
          "add.w r1, r1, r0, lsl #1", f"ldrh r0, [r1, #{S_HIST}]", "adds r0, #1", f"strh r0, [r1, #{S_HIST}]", "bx lr"]
    return L


TAIL = [".align 2", "chn:", ".word 0", "sht:", ".word 0", ".word 0"]      # every hook part ends with its chain target and the shift table (filled at build)
def SAVE(b=None):
    return ["push {r0, r1, r2, r3, r4, ip, lr}"] + (["push {r4}"] if b == "noflags" else ["mrs r4, apsr", "push {r4}"])


def RESTORE(b=None):
    return (["pop {r4}"] if b == "noflags" else ["pop {r4}", "msr apsr_nzcvq, r4"]) + ["pop {r0, r1, r2, r3, r4, ip, lr}"]


def _stamp(dst, n, b=None):
    """dst = TIMER021 now, through this context's own capture register n."""
    L = _i("ip", T021) + [f"movs {dst}, #1"]
    L += [] if b == "nocap" else [f"str.w {dst}, [ip, #{T_CAPTURE + 4 * n:#x}]"]
    return L + [f"ldr.w {dst}, [ip, #{T_CC + 4 * n:#x}]"]


class _U:
    """Stat updates with unique skip labels; r3 = BLOCK, r4 = now."""
    def __init__(self):
        self.n = 0

    def __call__(self, k, delta_from, flag=None):
        self.n += 1
        lab = f"u{self.n}"
        L = [f"ldrb r0, [r3, #{flag}]", "cmp r0, #0", f"beq.w {lab}"] if flag is not None else []
        L += [f"ldr r0, [r3, #{delta_from}]", "sub.w r0, r4, r0", f"add.w r1, r3, #{O_ST + ST * k}", "adr r2, sht", f"ldrb r2, [r2, #{k}]", "bl st"]
        return L + ([f"{lab}:"] if flag is not None else [])


def rx_lines(b=None):
    """RX: the EGU write first (the dispatcher waits on it), then the stamp. Leaves r2 = 1, r3 = EGU020 as stock does."""
    N = CAP["RX"] if b != "capreg" else 1
    u = _U()
    L = ["h:", *SAVE(b)]
    if b == "rxlate":
        L += [*_on("x"), *_stamp("r4", N, b)]
    L += [] if b == "noegu" else ["movs r2, #1"] + _i("r3", EGU_TASK) + ["str r2, [r3]"]
    L += [*_on("x")] + ([] if b == "rxlate" else _stamp("r4", N, b)) + u(0, O_TRX, F_RX) + [f"str r4, [r3, #{O_TRX}]", "movs r0, #1", f"strb r0, [r3, #{F_RX}]",
          "x:", *RESTORE(b), "movs r2, #1"] + _i("r3", EGU_TASK) + ["bx lr"]
    return L + stat_lines(b) + TAIL


def sub_lines(b=None):
    """SUBMIT: r0..r3 are the HID write's arguments, kept; then the write (chn = its address, as the veneer's literal held)."""
    N = CAP["SUB"]
    u = _U()
    L = ["h:", *SAVE(b), *(["b.w x"] if b == "nomagic" else []), *_on("x"), *_stamp("r4", N, b)]
    L += u(1, O_TRX, F_RX) + [f"str r4, [r3, #{O_TSUB}]", "movs r0, #1", f"strb r0, [r3, #{F_SUB}]"]
    L += [] if b == "infl" else [f"ldrb r0, [r3, #{F_RX}]", "cmp r0, #0", "beq.w y", f"ldr r0, [r3, #{O_TRX}]", f"str r0, [r3, #{O_INFL}]", "movs r0, #1",
                                 f"strb r0, [r3, #{F_INFL}]", "y:"]
    return L + ["x:", *RESTORE(b), "ldr.w pc, chn"] + stat_lines(b) + TAIL


def arm_lines(b=None):
    """ARM: r1 = the endpoint config; the mouse's endpoint only. Then the call this stands in for (chn: stock or the pass before)."""
    N = CAP["ARM"]
    u = _U()
    L = ["h:", *SAVE(b), *_on("x")]
    L += [] if b == "noep" else [f"ldrb r0, [r1, #{EP_ADDR_OFF}]", f"cmp r0, #{EP_MOUSE:#x}", "bne.w x"]
    L += [*_stamp("r4", N, b)] + u(2, O_TSUB, F_SUB) + ["movs r0, #0", f"strb r0, [r3, #{F_SUB}]", f"str r4, [r3, #{O_TARM}]", "movs r0, #1", f"strb r0, [r3, #{F_ARM}]"]
    return L + ["x:", *RESTORE(b), "ldr.w pc, chn"] + stat_lines(b) + TAIL


def col_lines(chained, b=None):
    """COLLECT: IN endpoint 1 XferCompl only. Then the two stock loads, or the pass before (chn), which does them."""
    N = CAP["COL"]
    u = _U()
    L = ["h:", *SAVE(b), *_on("x")]
    L += [] if b == "noxfer" else _i("ip", DIEPINT1) + ["ldr.w r0, [ip]", "tst r0, #1", "beq.w x"]
    L += [*_stamp("r4", N, b)] + u(3, O_TARM, F_ARM) + u(4, O_TSOF, F_SOF) + u(5, O_TCOL, F_COL) + u(6, O_INFL, F_INFL)
    L += ["movs r0, #0", f"strb r0, [r3, #{F_ARM}]", f"strb r0, [r3, #{F_INFL}]", f"str r4, [r3, #{O_TCOL}]", "movs r0, #1", f"strb r0, [r3, #{F_COL}]", "x:", *RESTORE(b)]
    if chained and b != "nochain":
        L += ["ldr.w pc, chn"]
    else:
        L += ["ldr r3, [r4, #4]"] + ([] if b == "colload" else ["ldr r7, [r3, #0x10]"]) + ["bx lr"]
    return L + stat_lines(b) + TAIL


def sof_lines(chained, b=None):
    """SOF: the count and the microframe. Then the stock code (movs r3, #5 leaves N / Z as stock does), or the pass before (chn)."""
    N = CAP["SOF"]
    u = _U()
    L = ["h:", *SAVE(b), *_on("x"), *_stamp("r4", N, b)]
    L += u(7, O_TSOF, F_SOF) + [f"str r4, [r3, #{O_TSOF}]", "movs r0, #1", f"strb r0, [r3, #{F_SOF}]", f"ldr r0, [r3, #{O_SOFS}]", "adds r0, #1", f"str r0, [r3, #{O_SOFS}]",
                                "x:", *RESTORE(b)]
    if chained:
        L += ["ldr.w pc, chn"]
    else:
        L += (["mov.w r3, #5"] if b == "sofmovs" else ["movs r3, #5"]) + ["ldr r2, [r4, #0x10]", "bx lr"]
    return L + stat_lines(b) + TAIL


def cmd_lines(b=None):
    """Group 6 cmd 0x76; anything else -> the old handler (b.w patched into the two nops). The clock byte is data (clk, filled at build)."""
    L = ["lc:"] + _i("r2", REPLY) + ["ldrb r3, [r2, #5]", f"cmp r3, #{CMD:#x}", "beq lgo", "nop", "nop",
         "lgo:", "push {r4, lr}", "ldrb r0, [r2, #6]", "ldrb r1, [r2, #7]", f"movs r3, #{MARK:#x}", "strb r3, [r2, #6]"] + _i("r4", BLOCK)
    L += ["cmp r0, #1", "beq.w lst", "cmp r0, #2", "beq.w lsp", "cmp r0, #0", "bne.w lbad",
          f"cmp r1, #{PAGES + (1 if b == 'page' else 0)}", "bhs.w lbad", "strb r1, [r2, #7]", "add.w r1, r4, r1, lsl #5", "movs r3, #0",
          "ll:", "ldrb r0, [r1, r3]", "add.w ip, r2, r3", "strb.w r0, [ip, #8]", "adds r3, #1", "cmp r3, #32", "blo.w ll", "pop {r4, pc}",
          # start: TIMER021 (re)started free-running (stop, prescaler, 32 bit, clear, start: the ruler's set-up, finer), the block zeroed (min = all
          # ones), version, the nominal ticks per us, then the magic last
          "lst:", "movs r0, #0", "str r0, [r4]"] + _i("ip", T021) + ["movs r0, #1", f"str.w r0, [ip, #{T_STOP:#x}]", f"movs r0, #{PRESCALER}",
          f"str.w r0, [ip, #{T_PRESCALER:#x}]", "movs r0, #3", f"str.w r0, [ip, #{T_BITMODE:#x}]", "movs r0, #1", f"str.w r0, [ip, #{T_CLEAR:#x}]"]
    L += [] if b == "start" else ["movs r0, #1", f"str.w r0, [ip, #{T_START:#x}]"]
    L += ["movs r0, #0", "movs r3, #4", "lz:", "str r0, [r4, r3]", "adds r3, #4", f"cmp r3, #{BLOCK_LEN}", "blo.w lz", "mov.w r0, #-1"]
    L += [f"str r0, [r4, #{O_ST + ST * k + S_MIN}]" for k in range(NST)]
    L += [f"movs r0, #{VERSION}", f"strb r0, [r4, #{O_VER}]", f"movs r0, #{NOMINAL_TPU}", f"strb r0, [r4, #{O_CLK}]", "dmb"] + _i("r0", MAGIC) + ["str r0, [r4]", "b.w lok",
          "lsp:", "movs r0, #0", "str r0, [r4]",
          "lok:", "movs r0, #0", "strb r0, [r2, #7]", "pop {r4, pc}",
          "lbad:", f"movs r0, #{REFUSED:#x}", "strb r0, [r2, #7]", "pop {r4, pc}",
          ".align 2", "clk:", ".word 0"]
    return L


FAR_AT = 14
PARTS = {"CMD": cmd_lines, "RX": rx_lines, "SUB": sub_lines, "ARM": arm_lines,
         "COLs": lambda b=None: col_lines(False, b), "COLc": lambda b=None: col_lines(True, b),
         "SOFs": lambda b=None: sof_lines(False, b), "SOFc": lambda b=None: sof_lines(True, b)}
STORED = {                                               # name -> the assembled part (position independent: the build needs no keystone; `asm` checks them)
    "CMD": "46f60852c2f200325379762b01d000bf00bf10b59079d1795423937148f20034c2f20234012800f01780022800f04d80002840f04f800a2980f04c80d17104eb41110023c85c02eb030c8cf808000133202bfff4f7af10bd0020206049f2000cc5f2023c0120ccf804000120ccf810050320ccf808050120ccf80c000120ccf8000000200423e0500433b3f59c7ffff4faaf4ff0ff30e063e065e067c4f89c00c4f8bc00c4f8dc00c4f8fc00c4f81c010120207110206071bff35f8f44f64300c3f24e10206000f002b8002020600020d07110bdee20d07110bd00bf00000000",
    "RX": "2de91f50eff3008410b4012245f20003c5f202331a6048f20033c2f202331a6844f6430cc3f24e1c624540f01b8049f2000cc5f2023c0124ccf84040dcf8404593f82c00002800f009801869a4eb000003f138011aa2127800f00ff81c61012083f82c0010bc84f30088bde81f50012245f20003c5f202337047d1f800c00cf1010cc1f800c0d1f804c0604538bf4860d1f808c0604588bf8860d1f80cc08444c1f80cc020fa02f0072888bf072001eb4001088a01300882704700bf000000000000000000000000",
    "SUB": "2de91f50eff3008410b448f20033c2f202331a6844f6430cc3f24e1c624540f0258049f2000cc5f2023c0124ccf84840dcf8484593f82c00002800f009801869a4eb000003f158011da2527800f015f89c61012083f82d0093f82c00002800f0058018695862012083f82f0010bc84f30088bde81f50dff844f0d1f800c00cf1010cc1f800c0d1f804c0604538bf4860d1f808c0604588bf8860d1f80cc08444c1f80cc020fa02f0072888bf072001eb4001088a01300882704700bf000000000000000000000000",
    "ARM": "2de91f50eff3008410b448f20033c2f202331a6844f6430cc3f24e1c624540f02280087e812840f01e8049f2000cc5f2023c0124ccf84840dcf8484593f82d00002800f009809869a4eb000003f1780119a2927800f00ef8002083f82d00dc61012083f82e0010bc84f30088bde81f50dff840f0d1f800c00cf1010cc1f800c0d1f804c0604538bf4860d1f808c0604588bf8860d1f80cc08444c1f80cc020fa02f0072888bf072001eb4001088a013008827047000000000000000000000000",
    "COLs": "2de91f50eff3008410b448f20033c2f202331a6844f6430cc3f24e1c624540f0548040f6281cc2f6707cdcf8000010f0010f00f04a8049f2000cc5f2023c0124ccf84440dcf8444593f82e00002800f00980d869a4eb000003f1980130a2d27800f03bf893f83100002800f009805869a4eb000003f1b80129a2127900f02df893f83000002800f00980186aa4eb000003f1d80122a2527900f01ff893f82f00002800f00980586aa4eb000003f1f8011ba2927900f011f8002083f82e0083f82f001c62012083f8300010bc84f30088bde81f5063681f697047d1f800c00cf1010cc1f800c0d1f804c0604538bf4860d1f808c0604588bf8860d1f80cc08444c1f80cc020fa02f0072888bf072001eb4001088a01300882704700bf000000000000000000000000",
    "COLc": "2de91f50eff3008410b448f20033c2f202331a6844f6430cc3f24e1c624540f0548040f6281cc2f6707cdcf8000010f0010f00f04a8049f2000cc5f2023c0124ccf84440dcf8444593f82e00002800f00980d869a4eb000003f198012fa2d27800f03af893f83100002800f009805869a4eb000003f1b80128a2127900f02cf893f83000002800f00980186aa4eb000003f1d80121a2527900f01ef893f82f00002800f00980586aa4eb000003f1f8011aa2927900f010f8002083f82e0083f82f001c62012083f8300010bc84f30088bde81f50dff840f0d1f800c00cf1010cc1f800c0d1f804c0604538bf4860d1f808c0604588bf8860d1f80cc08444c1f80cc020fa02f0072888bf072001eb4001088a013008827047000000000000000000000000",
    "SOFs": "2de91f50eff3008410b448f20033c2f202331a6844f6430cc3f24e1c624540f01e8049f2000cc5f2023c0124ccf84440dcf8444593f83100002800f009805869a4eb000003f58c711aa2d27900f00ff85c61012083f8310098680130986010bc84f30088bde81f50052322697047d1f800c00cf1010cc1f800c0d1f804c0604538bf4860d1f808c0604588bf8860d1f80cc08444c1f80cc020fa02f0072888bf072001eb4001088a01300882704700bf000000000000000000000000",
    "SOFc": "2de91f50eff3008410b448f20033c2f202331a6844f6430cc3f24e1c624540f01e8049f2000cc5f2023c0124ccf84440dcf8444593f83100002800f009805869a4eb000003f58c7119a2d27900f00ef85c61012083f8310098680130986010bc84f30088bde81f50dff840f0d1f800c00cf1010cc1f800c0d1f804c0604538bf4860d1f808c0604588bf8860d1f80cc08444c1f80cc020fa02f0072888bf072001eb4001088a013008827047000000000000000000000000",
}


def ks_asm(L, addr=0x0E0C8800):
    from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB
    return bytes(Ks(KS_ARCH_ARM, KS_MODE_THUMB).asm("\n".join(L), addr)[0])


def part(name, broken=None):
    if broken is None and STORED.get(name):
        return bytes.fromhex(STORED[name])
    return ks_asm(PARTS[name](broken))


def load(path):
    base, img = ko1_flash.load_hex(path)
    if base != IMAGE_BASE:
        raise SystemExit(f"{path}: not a dongle radio core (base {base:#x})")
    return bytes(img)


def _rd(data, a, n):
    return bytes(data[a - IMAGE_BASE:a - IMAGE_BASE + n])


def _bl(src, dst):
    b = rr.enc_bw(src, dst)
    return b[:2] + struct.pack("<H", struct.unpack("<H", b[2:])[0] | 0x4000)


def _bl_target(data, a):
    hw1, hw2 = struct.unpack("<HH", _rd(data, a, 4))
    t = rr.bl_target(hw1, hw2, a)
    return t if t is not None and hw2 & 0xD000 == 0xD000 else None


def locate(data):
    """-> dict(at, chain, target): where the code goes, what each chained site calls now, the group-6 handler to chain to."""
    if len(data) < STOCK_LEN:
        raise SystemExit("not a dongle radio core (too short)")
    if _rd(data, SITE_RX - RAM_DELTA, 8) != RX_HEAD or _rd(data, SITE_RX - RAM_DELTA + 8, 4) != struct.pack("<I", EGU_TASK):
        raise SystemExit("egu_trigger is not stock (the image carries chainstat or the timing log)")
    if struct.unpack("<I", _rd(data, SITE_SUB, 4))[0] != SUB_OLD:
        raise SystemExit("the HID write veneer's literal is not stock")
    chain = {}
    t = _bl_target(data, SITE_ARM)
    if t is None or not (t == ARM_STOCK or 0x0E0C8000 <= t < PAGE_END):
        raise SystemExit(f"the endpoint-arm call at {SITE_ARM:#x} is neither stock nor a tail stub")
    chain["ARM"] = t
    for name, site, old in (("COL", SITE_COL, COL_OLD), ("SOF", SITE_SOF, SOF_OLD)):
        if _rd(data, site, 4) == old:
            chain[name] = None
        else:
            t = _bl_target(data, site)
            if t is None or not 0x0E0C8000 <= t < PAGE_END:
                raise SystemExit(f"the {name} site at {site:#x} is neither stock nor a bl to a tail stub ({_rd(data, site, 4).hex()})")
            chain[name] = t
    target = _bl_target(data, SITE_CMD)
    if target is None or not (target == STOCK_GROUP6 or 0x0E0C8000 <= target < PAGE_END):
        raise SystemExit(f"the group-6 call at {SITE_CMD:#x} goes to {target}: neither the stock handler nor a tail stub")
    return dict(at=(IMAGE_BASE + len(data) + 15) & ~15, chain=chain, target=target)


def code(loc, clock=128, broken=None):
    """-> (bytes, {hook: address}). Each part 4-aligned; the data words filled: CMD's far branch and clock, each hook's chain target and shifts."""
    sh = shifts(clock)
    ch = loc["chain"]
    names = ["CMD", "RX", "SUB", "ARM", "COLc" if ch["COL"] is not None else "COLs", "SOFc" if ch["SOF"] is not None else "SOFs"]
    targets = {"SUB": SUB_OLD, "ARM": ch["ARM"] | 1, "COLc": (ch["COL"] or 0) | 1, "SOFc": (ch["SOF"] or 0) | 1}
    out, addrs = bytearray(), {}
    for nm in names:
        while len(out) % 4:
            out += b"\x00\xbf"
        a = len(out)
        p = bytearray(part(nm, broken))
        if nm == "CMD":
            if p[FAR_AT:FAR_AT + 4] != bytes.fromhex("00bf00bf") or p[-4:] != bytes(4):
                raise SystemExit("the command stub's far-branch slot or clock word is not where it is expected")
            p[FAR_AT:FAR_AT + 4] = rr.enc_bw(loc["at"] + a + FAR_AT, loc["target"])
            p[-4] = clock
        else:
            if p[-12:] != bytes(12):
                raise SystemExit(f"the {nm} part's data words are not where they are expected")
            p[-12:-8] = struct.pack("<I", targets.get(nm, 0))
            p[-8:] = bytes(sh)
        addrs[nm[:3] if nm != "CMD" else "CMD"] = loc["at"] + a
        out += p
    return bytes(out), addrs


def edits(data, addrs):
    rx_new = bytes.fromhex("dff800f0") + struct.pack("<I", addrs["RX"] | 1)           # ldr.w pc, [pc, #0]; .word h_rx (0x23000FEC is 4-aligned)
    return [(SITE_CMD, _rd(data, SITE_CMD, 4), _bl(SITE_CMD, addrs["CMD"]), f"protocol thread, group 6: the chain statistics (cmd {CMD:#x}), then the old handler"),
            (SITE_RX - RAM_DELTA, RX_HEAD, rx_new, "egu_trigger (radio interrupt): h_rx, which does the EGU write, then the stamp"),
            (SITE_SUB, _rd(data, SITE_SUB, 4), struct.pack("<I", addrs["SUB"] | 1), "the HID write veneer's literal: h_sub, then the write"),
            (SITE_ARM, _rd(data, SITE_ARM, 4), _bl(SITE_ARM, addrs["ARM"]), "dwc2 thread, endpoint armed: h_arm, then the call that was here"),
            (SITE_COL, _rd(data, SITE_COL, 4), _bl(SITE_COL, addrs["COL"]), "USB interrupt, IN branch: h_col, then the stock loads or the stub that was here"),
            (SITE_SOF, _rd(data, SITE_SOF, 4), _bl(SITE_SOF, addrs["SOF"]), "USB interrupt, SOF branch: h_sof, then the stock code or the stub that was here")]


def build(data, clock=128, broken=None):
    loc = locate(data)
    blob, addrs = code(loc, clock, broken)
    if loc["at"] + len(blob) > PAGE_END:
        raise SystemExit(f"no room for chainstat below {PAGE_END:#x}")
    img = bytearray(data)
    for a, _, new, _ in edits(data, addrs):
        img[a - IMAGE_BASE:a - IMAGE_BASE + len(new)] = new
    img += b"\xff" * (loc["at"] - IMAGE_BASE - len(img)) + blob
    return bytes(img), loc, addrs


# ------------------------------------------------------------------------------------------------ reference model (the block, byte for byte)
class Model:
    def __init__(self, clock=128):
        self.b = bytearray(BLOCK_LEN)
        self.sh = shifts(clock)
        self.clock = clock

    def g(self, o, n=4):
        return int.from_bytes(self.b[o:o + n], "little")

    def s(self, o, v, n=4):
        self.b[o:o + n] = (v & (2 ** (8 * n) - 1)).to_bytes(n, "little")

    def on(self):
        return self.g(0) == MAGIC

    def start(self):
        self.b[:] = bytes(BLOCK_LEN)
        for k in range(NST):
            self.s(O_ST + ST * k + S_MIN, 0xFFFFFFFF)
        self.b[O_VER], self.b[O_CLK] = VERSION, NOMINAL_TPU
        self.s(0, MAGIC)

    def stop(self):
        self.s(0, 0)

    def stat(self, k, d):
        d &= 0xFFFFFFFF
        o = O_ST + ST * k
        self.s(o + S_N, self.g(o + S_N) + 1)
        if d < self.g(o + S_MIN):
            self.s(o + S_MIN, d)
        if d > self.g(o + S_MAX):
            self.s(o + S_MAX, d)
        self.s(o + S_SUM, self.g(o + S_SUM) + d)
        h = o + S_HIST + 2 * min(7, d >> self.sh[k])
        self.s(h, self.g(h, 2) + 1, 2)

    def upd(self, k, now, frm, flag=None):
        if flag is None or self.b[flag]:
            self.stat(k, now - self.g(frm))

    def rx(self, now):
        if not self.on():
            return
        self.upd(0, now, O_TRX, F_RX)
        self.s(O_TRX, now)
        self.b[F_RX] = 1

    def sub(self, now):
        if not self.on():
            return
        self.upd(1, now, O_TRX, F_RX)
        self.s(O_TSUB, now)
        self.b[F_SUB] = 1
        if self.b[F_RX]:
            self.s(O_INFL, self.g(O_TRX))
            self.b[F_INFL] = 1

    def arm(self, now, ep):
        if not self.on() or ep != EP_MOUSE:
            return
        self.upd(2, now, O_TSUB, F_SUB)
        self.b[F_SUB] = 0
        self.s(O_TARM, now)
        self.b[F_ARM] = 1

    def col(self, now, xfer):
        if not self.on() or not xfer & 1:
            return
        self.upd(3, now, O_TARM, F_ARM)
        self.upd(4, now, O_TSOF, F_SOF)
        self.upd(5, now, O_TCOL, F_COL)
        self.upd(6, now, O_INFL, F_INFL)
        self.b[F_ARM] = self.b[F_INFL] = 0
        self.s(O_TCOL, now)
        self.b[F_COL] = 1

    def sof(self, now):
        if not self.on():
            return
        self.upd(7, now, O_TSOF, F_SOF)
        self.s(O_TSOF, now)
        self.b[F_SOF] = 1
        self.s(O_SOFS, self.g(O_SOFS) + 1)


# ------------------------------------------------------------------------------------------------ checks on the real image
def _emu(img):
    import tempfile
    import sof_servo_model as sm
    with tempfile.TemporaryDirectory() as tmp:
        p = os.path.join(tmp, "image.hex")
        ko1_flash.write_hex(p, IMAGE_BASE, img)
        d = sm.DongleCode(p)
    f = SITE_RX - RAM_DELTA                                     # the harness stubs egu_trigger (DONGLE_STUBS): the image's own bytes back
    d.uc.mem_write(SITE_RX, bytes(img[f - IMAGE_BASE:f - IMAGE_BASE + 12]))
    for a in (0x2F700000,):
        try:
            d.uc.mem_map(a, 0x1000)
        except Exception:
            pass
    return d


REGS = ("r0", "r1", "r2", "r3", "r4", "r5", "r6", "r7", "r8", "r9", "r10", "r11", "r12", "lr")


def check_image(base, out, F, steps=3000, seed=13, clock=128, exact=True):
    """Byte layout; every site edit; then random event streams (RX, SUBMIT, ARM on any endpoint, COLLECT with XferCompl set or not, SOF) with a
    rising timer (each capture task sets its CC to now; stale CCs before), the hooks entered through their real sites (egu_trigger at its RAM address, the veneer through its literal, the three
    bl sites executed from the site itself): the block equal to the model after every event, magic on and off; every register, the flags and the
    stack as the code stood in for leaves them (the stock loads / movs, or the chained stub entered with the registers the bl would give it); no
    write outside the block, the stack and the EGU task. Then the command: start (the counter on, the block reset), stop, every page. Returns
    (cases, instructions per hook)."""
    from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_WRITE
    import unicorn.arm_const as C
    import sof_servo_model as sm
    loc = locate(base)
    blob, addrs = code(loc, clock)
    if exact:
        want = bytearray(base)
        for a, _, new, _ in edits(base, addrs):
            want[a - IMAGE_BASE:a - IMAGE_BASE + len(new)] = new
        want += b"\xff" * (loc["at"] - IMAGE_BASE - len(want)) + blob
        if bytes(out) != bytes(want):
            F("the image is not the base + the six edits + the code behind the end")
    d = _emu(out)
    uc = d.uc
    hi = loc["at"] + 0x800
    cnt, writes, caps, clk = [0], [], [], [0]

    def on_write(u, acc, a, sz, v, _):
        writes.append(a)
        if T021 + T_CAPTURE <= a < T021 + T_CAPTURE + 0x20 and v == 1:      # a capture: CC[n] = the timer now (the emulator's peripherals are memory)
            n = (a - T021 - T_CAPTURE) // 4
            caps.append(n)
            u.mem_write(T021 + T_CC + 4 * n, struct.pack("<I", clk[0]))
    uc.hook_add(UC_HOOK_CODE, lambda u, a, s, _: cnt.__setitem__(0, cnt[0] + 1), begin=loc["at"], end=hi)
    uc.hook_add(UC_HOOK_MEM_WRITE, on_write)
    rng = random.Random(seed)
    m = Model(clock)
    uc.mem_write(BLOCK, bytes(BLOCK_LEN))
    now = rng.getrandbits(32)
    costs, n = {}, 0
    chain = loc["chain"]
    # where each event enters, and where it must leave: (start pc, stop pc)
    entry = {"RX": (SITE_RX, None), "SUB": (0x230026B8, SUB_OLD & ~1), "ARM": (SITE_ARM, chain["ARM"]),
             "COL": (SITE_COL, chain["COL"] if chain["COL"] is not None else SITE_COL + 4),
             "SOF": (SITE_SOF, chain["SOF"] if chain["SOF"] is not None else SITE_SOF + 4)}
    for k in range(steps):
        r = rng.random()
        if r < 0.02:
            m.start() if rng.random() < 0.7 else m.stop()
            uc.mem_write(BLOCK, bytes(m.b))
            continue
        ev = rng.choice(("RX", "RX", "SUB", "ARM", "ARM", "COL", "COL", "SOF", "SOF", "SOF"))
        now = (now + (rng.randrange(0, 2 ** 32) if rng.random() < 0.02 else rng.randrange(0, 40000))) & 0xFFFFFFFF   # mostly rising; now and then a jump (the counter wraps)
        clk[0] = now
        for n_ in range(3):
            uc.mem_write(T021 + T_CC + 4 * n_, struct.pack("<I", rng.getrandbits(32)))      # stale captures: only a fresh one may be used
        regs = {rn: rng.getrandbits(32) for rn in REGS}
        cfg = 0x23010000                                    # an endpoint config for ARM (r1), an endpoint record for COL / SOF (r4 -> +4 -> +0x10)
        ep = rng.choice((EP_MOUSE, EP_MOUSE, 0x82, 0x01, 0x80))
        xfer = rng.getrandbits(32) | (1 if rng.random() < 0.7 else 0) if rng.random() < 0.9 else rng.getrandbits(32) & ~1
        uc.mem_write(cfg + EP_ADDR_OFF, bytes([ep]))
        uc.mem_write(DIEPINT1, struct.pack("<I", xfer))
        rec = 0x23011000
        uc.mem_write(rec + 4, struct.pack("<I", rec + 0x40))
        uc.mem_write(rec + 0x40 + 0x10, struct.pack("<I", rng.getrandbits(32)))
        uc.mem_write(rec + 0x10, struct.pack("<I", rng.getrandbits(32)))
        if ev == "ARM":
            regs["r1"] = cfg
        if ev in ("COL", "SOF"):
            regs["r4"] = rec
        cpsr = rng.choice((0, 0x80000000, 0x40000000, 0x20000000, 0x10000000, 0xF0000000)) | 0x01000000      # flags N Z C V (thumb bit kept)
        for rn, v in regs.items():
            uc.reg_write(getattr(C, "UC_ARM_REG_" + rn.upper()), v)
        uc.reg_write(C.UC_ARM_REG_SP, 0x2303E000)
        uc.reg_write(C.UC_ARM_REG_CPSR, (uc.reg_read(C.UC_ARM_REG_CPSR) & 0x0FFFFFFF) | (cpsr & 0xF0000000))
        start, stop = entry[ev]
        if ev in ("RX", "SUB"):
            uc.reg_write(C.UC_ARM_REG_LR, sm.SENTINEL | 1)
            stop = sm.SENTINEL if stop is None else stop
        uc.mem_write(EGU_TASK, bytes(4))
        writes.clear()
        caps.clear()
        cnt[0] = 0
        try:
            uc.emu_start(start | 1, stop, count=4000)
        except Exception as x:
            F(f"step {k} ({ev}): fault {x}")
            break
        pc = uc.reg_read(C.UC_ARM_REG_PC) & ~1
        {"RX": lambda: m.rx(now), "SUB": lambda: m.sub(now), "ARM": lambda: m.arm(now, ep), "COL": lambda: m.col(now, xfer), "SOF": lambda: m.sof(now)}[ev]()
        bad = []
        if pc != stop:
            bad.append(f"stopped at {pc:#x}, not {stop:#x}")
        stamped = m.on() and not (ev == "ARM" and ep != EP_MOUSE) and not (ev == "COL" and not xfer & 1)
        if caps != ([CAP[ev]] if stamped else []):
            bad.append(f"captures {caps}, want {[CAP[ev]] if stamped else []} (each context its own capture register)")
        got = bytes(uc.mem_read(BLOCK, BLOCK_LEN))
        if got != bytes(m.b):
            diff = [i for i in range(BLOCK_LEN) if got[i] != m.b[i]][:6]
            bad.append(f"block differs at {diff}")
        want = dict(regs)
        if ev == "RX":
            want.update(r2=1, r3=EGU_TASK)
            want["lr"] = sm.SENTINEL | 1
            if struct.unpack("<I", uc.mem_read(EGU_TASK, 4))[0] != 1:
                bad.append("the EGU task was not written")
        elif ev == "SUB":
            want["lr"] = sm.SENTINEL | 1
        elif ev in ("ARM",) or (ev in ("COL", "SOF") and chain[ev] is not None):
            want["lr"] = (SITE_ARM if ev == "ARM" else SITE_COL if ev == "COL" else SITE_SOF) + 5        # the bl's return (thumb bit), as the old bl gave it
        elif ev == "COL":
            r3 = rec + 0x40
            want.update(r3=r3, r7=struct.unpack("<I", uc.mem_read(r3 + 0x10, 4))[0], lr=SITE_COL + 5)
        elif ev == "SOF":
            want.update(r3=5, r2=struct.unpack("<I", uc.mem_read(rec + 0x10, 4))[0], lr=SITE_SOF + 5)
        for rn, v in want.items():
            g = uc.reg_read(getattr(C, "UC_ARM_REG_" + rn.upper()))
            if rn == "lr" and ev in ("COL", "SOF") and chain[ev] is None:
                continue                                    # lr after a stock-code stand-in: the bl's own, not observable by the code after it
            if g != v:
                bad.append(f"{rn} = {g:#x}, want {v:#x}")
        fl = uc.reg_read(C.UC_ARM_REG_CPSR) & 0xF0000000
        wantfl = cpsr & 0xF0000000
        if (ev == "SOF" and chain["SOF"] is None) or ev == "RX":
            wantfl = wantfl & 0x30000000                   # stock's own movs (r3, #5 / r2, #1): N = 0, Z = 0, C and V kept
        if fl != wantfl:
            bad.append(f"flags {fl >> 28:04b}, want {wantfl >> 28:04b}")
        if uc.reg_read(C.UC_ARM_REG_SP) != 0x2303E000:
            bad.append("sp moved")
        stray = [hex(a) for a in writes if not (BLOCK <= a < BLOCK + BLOCK_LEN or 0x2303D000 <= a < 0x2303E000 or a == EGU_TASK
                                                or T021 + T_CAPTURE <= a < T021 + T_CAPTURE + 0x20)]
        if stray:
            bad.append(f"stray writes {stray[:3]}")
        if bad:
            F(f"step {k} ({ev}, on {m.on()}, ep {ep:#x}, xfer {xfer & 1}): " + "; ".join(bad[:4]))
            break
        costs.setdefault(f"{ev} {'on' if m.on() else 'off'}", []).append(cnt[0])
        n += 1
    # the command
    uc.mem_write(loc["target"], bytes.fromhex("4ff0ff337047"))           # the old handler: mvn r3, #0; bx lr
    for op, page in [(1, 0), (0, 0), (0, 3), (0, PAGES - 1), (0, PAGES), (0, 0xFF), (2, 0), (0, 1), (7, 0), (1, 0)]:
        uc.mem_write(BLOCK, rng.randbytes(BLOCK_LEN))
        writes.clear()
        before = bytes(uc.mem_read(BLOCK, BLOCK_LEN))
        uc.mem_write(REPLY, bytes(64))
        uc.mem_write(REPLY, bytes([0xA0, 0, 0, 3, 6, CMD, op, page]))
        uc.reg_write(C.UC_ARM_REG_R3, 0)
        d.call(addrs["CMD"])
        rep = bytes(uc.mem_read(REPLY, 64))
        blk = bytes(uc.mem_read(BLOCK, BLOCK_LEN))
        if op == 1:
            m2 = Model(clock)
            m2.start()
            if blk != bytes(m2.b):
                F("start: the block is not reset as the model")
            tw = [a - T021 for a in writes if T021 <= a < T021 + 0x1000]
            if tw != [T_STOP, T_PRESCALER, T_BITMODE, T_CLEAR, T_START]:
                F(f"start: TIMER021 writes {[hex(x) for x in tw]}, want stop, prescaler, bitmode, clear, start")
            elif (struct.unpack("<I", uc.mem_read(T021 + T_PRESCALER, 4))[0], struct.unpack("<I", uc.mem_read(T021 + T_BITMODE, 4))[0]) != (PRESCALER, 3):
                F("start: TIMER021 prescaler / bit mode")
            want = bytes([MARK, 0])
        elif op == 2:
            if blk[:4] != bytes(4) or blk[4:] != before[4:]:
                F("stop: only the magic may change")
            want = bytes([MARK, 0])
        elif op == 0 and page < PAGES:
            want = bytes([MARK, page]) + bytes(uc.mem_read(BLOCK + 32 * page, 32))
            if blk != before:
                F("read: the block changed")
        else:
            want = bytes([MARK, REFUSED])
        if rep[6:6 + len(want)] != want or uc.reg_read(C.UC_ARM_REG_R3) == 0xFFFFFFFF:
            F(f"cmd op {op} page {page}: reply {rep[6:14].hex()}.., want {want[:8].hex()}..")
        n += 1
    for c in [x for x in range(256) if x != CMD][::9] + [CMD - 1, CMD + 1, 0x75, 0x78]:
        req = bytes([0xA0, 0, 0, 3, 6, c, 1, 2, 3])
        uc.mem_write(REPLY, bytes(64))
        uc.mem_write(REPLY, req)
        d.call(addrs["CMD"])
        if uc.reg_read(C.UC_ARM_REG_R3) != 0xFFFFFFFF or bytes(uc.mem_read(REPLY, len(req))) != req:
            F(f"cmd {c:#x}: not passed on untouched")
        n += 1
    return n, {k: (min(v), max(v)) for k, v in costs.items()}


def clock_of(out):
    """The clock a chainstat image was built for (the CMD part's clock word, its last 4 bytes)."""
    at = _bl_target(out, SITE_CMD)
    n = len(part("CMD"))
    c = _rd(out, at + n - 4, 1)[0]
    if c not in (64, 128, 256):
        raise SystemExit("not a chainstat image")
    return c


def check(inp, outp, quick=False):
    base, out = load(inp), load(outp)
    fails = []
    n, costs = check_image(base, out, fails.append, steps=1200 if quick else 3000, clock=clock_of(out))
    for f in fails[:20]:
        print("  [FAIL]", f)
    if not fails:
        print(f"  [PASS] chainstat: {n} cases through the real sites; instructions per hook (ours, min..max): "
              + ", ".join(f"{k} {a}..{b}" for k, (a, b) in sorted(costs.items())))
    print("RESULT:", "PASS" if not fails else "FAIL")
    return 1 if fails else 0


def mutations(inp, clock=128):
    base = load(inp)
    missed = 0
    for mu in BROKEN:
        img, _, _ = build(base, clock, mu)
        fails = []
        try:
            check_image(base, img, fails.append, steps=1500, exact=False, clock=clock)
        except Exception as x:
            fails.append(f"crash: {x}")
        print(f"  mutation {mu:8s}: {len(fails):3d} failures" + (f"   ({fails[0][:110]})" if fails else "   <- NOT CAUGHT"))
        missed += not fails
    return missed


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("check", "build", "asm"))
    ap.add_argument("inp", nargs="?")
    ap.add_argument("out", nargs="?")
    ap.add_argument("-o", "--output")
    ap.add_argument("--clock", type=int, default=128, help="the radio core's clock the image runs at (64, 128, 256 MHz): sets the histogram widths")
    ap.add_argument("--mutations", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "asm":
        bad = 0
        for nm, f in PARTS.items():
            ok = ks_asm(f()).hex() == STORED.get(nm)
            print(f"  {nm}: {'ok' if ok else 'DIFFERS'}")
            bad += not ok
        return 1 if bad else 0
    if a.cmd == "build":
        img, loc, addrs = build(load(a.inp), a.clock)
        ko1_flash.write_hex(a.output, IMAGE_BASE, img)
        print(f"wrote {a.output}: code {len(img) - (loc['at'] - IMAGE_BASE)} bytes at {loc['at']:#x} "
              f"({', '.join(f'{k} {v:#x}' for k, v in addrs.items())}); chained: " + ", ".join(f"{k} {'stock' if v in (None, ARM_STOCK) else hex(v)}" for k, v in loc["chain"].items()))
        return 0
    rc = check(a.inp, a.out)
    if a.mutations:
        rc |= 1 if mutations(a.inp) else 0
    return rc


if __name__ == "__main__":
    sys.exit(main())
