#!/usr/bin/env python3
"""rx_chanset_patch.py -- the dongle's link channels chosen by a setting (dongle feature `chanset`; plan/20 H2, the static mode of §6c).

    rx_chanset_patch.py build IN.hex -o OUT.hex [--channels 2404,2424,2444,2459,2474 | --channels 2478]   # IN.hex: any dongle radio core, before rxspaceprobe
    rx_chanset_patch.py check IN.hex OUT.hex [--mutations]
    rx_chanset_patch.py asm                              # the stored code against the assembler (needs keystone)

What stock does (out/analysis/hop_static.md S1, V): at every link start and every connect request, the generator 0x23000E90 (RAM-resident; its flash
copy at 0x0E0C4BAC) fills the 5-entry hop table 0x230083C6 with one channel per fixed sub-band, picked by a Park-Miller generator seeded with the
pairing address: the same set every time. The set reaches the mouse in the 0xAD connect reply, and the mouse takes whatever arrives, so this is a
dongle-only change. Stock hopping (on silence) is unchanged: only WHICH 5 channels it walks.
What this does:
  * The generator's first 8 bytes (push.w, movs, mov) become `ldr.w pc, [pc]` + the address of GEN, our wrapper. GEN runs the stock generator
    unchanged first (the 8 bytes relocated, then back into it: every side effect of stock stays, the seed write-back included), then replaces the
    table with the configured set if there is one and it is valid.
  * The set: the run-time override in RAM (OVR: magic "CHAN" + 5 channels, set with group 6 cmd 0x78; forgotten at every boot: power-up, replug,
    reflash) if present, else the set
    built in (--channels; none built in = stock unless overridden).
  * Valid (checked again in the dongle, the same as `ko1`): each value 2..80 (2402..2480 MHz), and none within 2 MHz of the active pair of search
    channels (0x23002EA7 + 2 * mode for the search mode [0x23006DE6] 0 or 1; no check for another mode, as stock). Invalid -> the stock table stays.
    Duplicates and neighbours closer than 22 MHz are refused / warned about by `ko1`, not by the dongle.
  * GEN records what it did in OVR+12 (0 stock, 1 built-in set, 2 override, 3 refused) and counts its calls in OVR+13.
  * Group 6 cmd 0x78: [6] op. 0 = read, 1 = set the override from [7..12), 2 = clear it, 3 = switch now: the override into the hop table at once
    (the dongle's next stock hop takes its radio there; the mouse follows through link loss and a new connect: plan/20 §3b stage S1, the
    outage measured by `ko1 link channels switch`; refused without an override; counted in OVR+14). Reply [6] 'C', [7] status (0 ok, 0xEE bad op),
    [8..14) the built-in config (flag, 5 channels), [14..30) OVR (16 bytes), [30..35) the hop table, [35..39) the 4 search channels, [39] the search
    mode (32 bytes from [8], as every group-6 reply). The new set takes effect at the next link-up (switch the mouse off and on).
RAM: OVR = 0x23028180..0x23028190 (behind linkstat's block, in the 16 KiB proved by RXTIMELOG; plan/19 §9 keeps 0x23028200.. for the tracer).
Single mode (all 5 entries one channel, user 2026-11-16): the slot-timer interrupt's hop step (the silent-slot miss count, the index step and
set_freq's re-tune of the running receiver, 100..280 times a second) is skipped: its two entries (0x2300112C states 4 / 6, 0x2300117E state 8)
jump to HOP1 / HOP2, which return from the interrupt when the table is one channel and the radio is on it, else run the 4 replaced
instructions and go back into stock. The mouse keeps its own (stock) hop step: it ramps the radio every slot, so a same-channel set_freq costs it
nothing (hop_static.md S5).
Cost: slot-timer interrupt (level 0): single mode 30 instructions instead of the hop step; otherwise +13..36 in front of it. Nothing else on a
hot path. GEN runs at link start (thread) and on a connect request (radio interrupt, once per link-up): ~60 instructions on top of
the generator.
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
RAM_DELTA = 0x14F3C2E4                                   # dongle RAM-resident block: RAM = flash + delta
GEN_RAM = 0x23000E90                                     # the stock channel generator
GEN_FLASH = GEN_RAM - RAM_DELTA                          # 0x0E0C4BAC: its copy in the image
GEN_HEAD = bytes.fromhex("2de9f74f00221646")             # push.w {r0, r1, r2, r4-r11, lr}; movs r2, #0; mov r6, r2
HOP_TAB, SEARCH, SMODE, HOP_IDX = 0x230083C6, 0x23002EA7, 0x23006DE6, 0x2300800A
SITE_CMD, STOCK_GROUP6, REPLY, CMD = 0x0E0B2E2A, 0x0E0B29B0, 0x23006D08, 0x78
MARK, REFUSED = 0x43, 0xEE                               # 'C'
OVR, OVR_LEN, MAGIC = 0x23028180, 16, 0x4E414843         # "CHAN"
O_CH, O_ST, O_N, O_SW = 4, 12, 13, 14                   # OVR: magic u32, 5 channels at +4, status at +12, call count at +13, switch count at +14
ST_STOCK, ST_BUILTIN, ST_OVR, ST_REFUSED, ST_AUTO = 0, 1, 2, 3, 4
CH_MIN, CH_MAX, GUARD = 2, 80, 2
CONF_STATIC, CONF_AUTO = 1, 2                            # the built-in config's flag byte
# auto: one scan at the first link start (main() calls the link start 0x0E0B4B40 once at boot; it calls the generator through LIT_LS)
LIT_LS = 0x0E0B4C28                                      # link start's literal 0x23000E91 (ldr r3, [pc, #0x9c] at 0x0E0B4B8A; blx r3 at 0x0E0B4B90)
SCAN, SCAN_LEN, SMAGIC = 0x23028200, 136, 0x4E414353     # "SCAN"
S_SET, S_ST, S_PASS, S_NCH, S_PEAK, S_SUM = 4, 9, 10, 11, 12, 52   # SCAN: magic, the set (best x 5), status, passes done, candidates, peak[40] (min -dBm), sum u16[40]
NCAND, NPASS, NSAMP = 40, 4, 8                           # candidates 2402, 2404 .. 2480 MHz; 4 passes over all; 8 RSSI samples per visit
SC_OK, SC_TIMEOUT, SC_NONE = 0, 1, 2
SPACE, SETTLE, TIMEOUT = 400, 64, 60000                  # spin counts: between samples (~10..20 us), RSSI settle (~2..4 us), a state wait's bound
RADIO, NVIC_ISER1, IRQ_MASK = 0x5302C000, 0xE000E104, 0x1100      # IRQ 40 (slot timer) and 44 (radio): ISER1 bits 8 and 12
# single mode: the dongle's silent-slot hop step is skipped (user, 2026-11-16). The slot-timer interrupt 0x230010D8 enters it at two places:
HOP1_RAM, HOP1_HEAD = 0x2300112C, bytes.fromhex("3a493b4a08781368")   # states 4 / 6: ldr r1, =0x23008418; ldr r2, =0x23006FA8; ldrb r0, [r1]; ldr r3, [r2]
HOP2_RAM, HOP2_HEAD = 0x2300117E, bytes.fromhex("284b1968264b481e")   # state 8: ldr r3, =0x23006FA4; ldr r1, [r3]; ldr r3, =0x23006FA8; subs r0, r1, #1
CUR_CH, MISS, MISS_FLAG, SLOT_STATE = 0x23008423, 0x23006FA8, 0x23008418, 0x23006E18 + 0x189
EV_CLEAR = (0x200, 0x204, 0x208, 0x20C, 0x214, 0x218, 0x21C, 0x220, 0x22C, 0x230)
BROKEN = ("nostock", "noguard", "range", "pair", "nomagic", "noconf", "copy4", "nostatus", "noclear", "cmdcopy", "switch4", "nswcount",
          "nopeak", "nosum", "sguard", "tie", "norestore", "nomask", "keepovr", "noauto", "spage",
          "hsingle4", "hnocur", "hnofreq", "hreloc1", "hreloc2", "hret")


def _i(r, v):
    return [f"movw {r}, #{v & 0xFFFF:#x}", f"movt {r}, #{v >> 16:#x}"]


def gen_lines(b=None):
    """GEN: r4 = the source of the set, r0 = the status to record. The stock generator first (GTR), then validation and the copy."""
    L = ["gen:", "push {r4, r5, r6, lr}"]
    L += [] if b == "nostock" else ["bl gtr"]
    L += _i("r6", OVR) + ["ldrb r3, [r6, #13]", "adds r3, #1", "strb r3, [r6, #13]"]
    L += ["ldr r3, [r6]"] + _i("r2", MAGIC) + ["cmp r3, r2"] + (["b.w gfl"] if b == "nomagic" else ["bne.w gfl"])
    L += ["adds r4, r6, #4", f"movs r0, #{ST_OVR}", "b.w gval",
          "gfl:", "adr r4, conf", "ldrb r3, [r4]", f"cmp r3, #{CONF_STATIC}"] + (["b.w gok"] if b == "noconf" else ["beq.w gok"])
    L += [f"cmp r3, #{CONF_AUTO}", "bne.w gstk"] + _i("r4", SCAN) + ["ldr r3, [r4]"] + _i("r2", SMAGIC) + ["cmp r3, r2", "bne.w gstk"]
    L += ([] if b == "noauto" else [f"ldrb r3, [r4, #{S_ST}]", "cmp r3, #0", "bne.w gstk"]) + [f"adds r4, #{S_SET}", f"movs r0, #{ST_AUTO}", "b.w gval"]
    L += ["gok:", "adds r4, #1", f"movs r0, #{ST_BUILTIN}",
          "gval:", "movs r1, #0",
          "gl:", "ldrb r2, [r4, r1]"]
    if b != "range":
        L += [f"cmp r2, #{CH_MIN}", "blo.w gref", f"cmp r2, #{CH_MAX}", "bhi.w gref"]
    if b != "noguard":
        L += _i("r3", SMODE) + ["ldrb r3, [r3]", "cmp r3, #1", "bhi.w gnx"]
        L += _i("r5", SEARCH) + (["add.w r5, r5, r3"] if b == "pair" else ["add.w r5, r5, r3, lsl #1"])
        L += ["ldrb r3, [r5]", "subs r3, r2, r3", "it mi", "negmi r3, r3", f"cmp r3, #{GUARD}", "bls.w gref",
              "ldrb r3, [r5, #1]", "subs r3, r2, r3", "it mi", "negmi r3, r3", f"cmp r3, #{GUARD}", "bls.w gref"]
    L += ["gnx:", "adds r1, #1", "cmp r1, #5", "blo.w gl"] + _i("r2", HOP_TAB) + ["movs r1, #0",
          "gcp:", "ldrb r3, [r4, r1]", "strb r3, [r2, r1]", "adds r1, #1", f"cmp r1, #{4 if b == 'copy4' else 5}", "blo.w gcp", "b.w gst",
          "gref:", f"movs r0, #{ST_REFUSED}", "b.w gst",
          "gstk:", f"movs r0, #{ST_STOCK}",
          "gst:"] + ([] if b == "nostatus" else ["strb r0, [r6, #12]"]) + ["pop {r4, r5, r6, pc}",
          "gtr:", "push.w {r0, r1, r2, r4, r5, r6, r7, r8, sb, sl, fp, lr}", "movs r2, #0", "mov r6, r2", "ldr.w pc, gret",
          ".align 2", "gret:", ".word 0x23000E99",
          "conf:", ".word 0", ".word 0"]                                   # flag, 5 channels, pad (filled at build)
    return L


def cmd_lines(b=None):
    """Group 6 cmd 0x78; anything else -> the old handler (b.w patched into the two nops)."""
    L = ["lc:"] + _i("r2", REPLY) + ["ldrb r3, [r2, #5]", f"cmp r3, #{CMD:#x}", "beq lgo", "nop", "nop",
         "lgo:", "push {r4, r5, lr}", "ldrb r0, [r2, #6]", "movs r5, #0"] + _i("r4", OVR)     # r5 = the status (written after the request is read)
    L += ["cmp r0, #1", "beq.w lset", "cmp r0, #2", "beq.w lclr", "cmp r0, #3", "beq.w lsw", "cmp r0, #5", "beq.w lsp", "cmp r0, #0", "beq.w lrd", f"movs r5, #{REFUSED:#x}", "b.w lrd",
          "lsw:", "ldr r3, [r4]"] + _i("r1", MAGIC) + ["cmp r3, r1", "beq.w lsg", f"movs r5, #{REFUSED:#x}", "b.w lrd",       # switch now: the override into the table
          "lsg:"] + _i("r1", HOP_TAB) + ["movs r3, #0",
          "lsc:", "adds r0, r4, r3", "ldrb r0, [r0, #4]", "strb r0, [r1, r3]", "adds r3, #1", f"cmp r3, #{4 if b == 'switch4' else 5}", "blo.w lsc"]
    L += [] if b == "nswcount" else ["ldrb r3, [r4, #14]", "adds r3, #1", "strb r3, [r4, #14]"]
    L += ["b.w lrd",
          "lsp:", "ldrb r1, [r2, #7]", f"cmp r1, #{(SCAN_LEN + 31) // 32}", "bhs.w lspb"] + _i("r3", SCAN) + ["add.w r3, r3, r1, lsl #5", f"movs r0, #{MARK:#x}",
          "strb r0, [r2, #6]", "movs r0, #0",
          "lsq:", "ldrb r1, [r3, r0]", "adds r5, r2, r0", "strb r1, [r5, #8]", "adds r0, #1", f"cmp r0, #{31 if b == 'spage' else 32}", "blo.w lsq", "pop {r4, r5, pc}",
          "lspb:", f"movs r0, #{MARK:#x}", "strb r0, [r2, #6]", f"movs r0, #{REFUSED:#x}", "strb r0, [r2, #7]", "pop {r4, r5, pc}",
          "lset:", "movs r1, #0",
          "ls:", "adds r3, r2, r1", "ldrb r3, [r3, #7]", "adds r0, r4, r1", "strb r3, [r0, #4]", "adds r1, #1", "cmp r1, #5", "blo.w ls"]
    L += _i("r3", MAGIC) + ["str r3, [r4]", "b.w lrd",
                            "lclr:"] + ([] if b == "noclear" else ["movs r3, #0", "str r3, [r4]"])
    L += ["lrd:", f"movs r3, #{MARK:#x}", "strb r3, [r2, #6]", "strb r5, [r2, #7]", "adr r1, conf2", "ldr r1, [r1]", "movs r3, #0",                              # the built-in config's address (a literal set at build)
          "l1:", "ldrb r0, [r1, r3]", "adds r5, r2, r3", "strb r0, [r5, #8]", "adds r3, #1", "cmp r3, #6", "blo.w l1",
          "movs r3, #0",
          "l2:", "ldrb r0, [r4, r3]", "adds r5, r2, r3", "strb r0, [r5, #14]", "adds r3, #1", f"cmp r3, #{OVR_LEN - (1 if b == 'cmdcopy' else 0)}", "blo.w l2"]
    L += _i("r1", HOP_TAB) + ["movs r3, #0",
          "l3:", "ldrb r0, [r1, r3]", "adds r5, r2, r3", "strb r0, [r5, #30]", "adds r3, #1", "cmp r3, #5", "blo.w l3"]
    L += _i("r1", SEARCH) + ["ldr r0, [r1]", "strb r0, [r2, #35]", "lsrs r0, r0, #8", "strb r0, [r2, #36]", "lsrs r0, r0, #8", "strb r0, [r2, #37]",
                             "lsrs r0, r0, #8", "strb r0, [r2, #38]"]
    L += _i("r1", SMODE) + ["ldrb r0, [r1]", "strb r0, [r2, #39]", "pop {r4, r5, pc}",
          ".align 2", "conf2:", ".word 0"]
    return L


def scan_lines(b=None):
    """SCAN (link start: main() calls it once per boot): forget the run-time override (RAM survives a reflash or a warm reset; a boot is the point
    where a built-in setting must win), then with the auto config measure every candidate, pick the quietest, then
    tail into the generator (GEN) as the link start's call did. r4 = SCAN, r5 = candidate, r6 = saved ISER1 bits, r7 = RADIO, r8 / r9 / sl = saved
    SHORTS / FREQUENCY / MODE, fp = pass; selection: r0 = best peak, lr = best sum, fp = best index."""
    L = ["scan:", "push.w {r4, r5, r6, r7, r8, r9, sl, fp, lr}"]
    L += [] if b == "keepovr" else _i("r4", OVR) + ["movs r1, #0", "str r1, [r4]"]       # a boot (power-up, replug, reflash): the run-time override is forgotten
    L += ["adr r0, conf3", "ldr r0, [r0]", "ldrb r1, [r0]", f"cmp r1, #{CONF_AUTO}", "bne.w sdone"] + _i("r4", SCAN)   # auto: a fresh scan at every boot
    L += ["movs r1, #0", "movs r3, #0", "sz:", "str r1, [r4, r3]", "adds r3, #4", f"cmp r3, #{SCAN_LEN}", "blo.w sz",
          "movs r1, #0xff", "movs r3, #0", "sp0:", "adds r2, r4, r3", f"strb r1, [r2, #{S_PEAK}]", "adds r3, #1", f"cmp r3, #{NCAND}", "blo.w sp0",
          f"movs r1, #{NCAND}", f"strb r1, [r4, #{S_NCH}]"]
    L += _i("r5", NVIC_ISER1) + ["ldr r6, [r5]", f"and r6, r6, #{IRQ_MASK:#x}"]
    L += [] if b == "nomask" else [f"mov.w r1, #{IRQ_MASK:#x}", "str.w r1, [r5, #0x80]", "dsb", "isb"]
    L += _i("r7", RADIO) + ["ldr.w r8, [r7, #0x400]", "ldr.w r9, [r7, #0x708]", "ldr.w sl, [r7, #0x500]", "movs r1, #0", "str.w r1, [r7, #0x400]",
                            "movs r1, #9", "str.w r1, [r7, #0x500]", "bl sdis", "cmp r0, #0", "bne.w sfail", "mov.w fp, #0",
          "spass:", "movs r5, #0",
          "sch:", "lsls r1, r5, #1", "adds r1, #2", "str.w r1, [r7, #0x708]", "movs r1, #1", "str.w r1, [r7, #4]", f"movw r2, #{TIMEOUT}",
          "sw1:", "ldr.w r1, [r7, #0x520]", "cmp r1, #2", "beq.w sg1", "subs r2, #1", "bne.w sw1", "b.w sfaild",
          "sg1:", "movs r1, #1", "str.w r1, [r7, #8]", f"movw r2, #{TIMEOUT}",
          "sw2:", "ldr.w r1, [r7, #0x520]", "cmp r1, #3", "beq.w sg2", "subs r2, #1", "bne.w sw2", "b.w sfaild",
          "sg2:", "movs r3, #0",
          "ss:", f"movw r2, #{SPACE}", "sd:", "subs r2, #1", "bne.w sd", "movs r1, #1", "str.w r1, [r7, #0x14]", f"movs r2, #{SETTLE}", "sd2:", "subs r2, #1", "bne.w sd2",
          "ldr.w r1, [r7, #0x718]", "and r1, r1, #0x7f"]
    L += [] if b == "nopeak" else ["adds r2, r4, r5", f"ldrb r0, [r2, #{S_PEAK}]", "cmp r1, r0", "it lo", f"strblo r1, [r2, #{S_PEAK}]"]
    L += [] if b == "nosum" else ["add.w r2, r4, r5, lsl #1", f"ldrh r0, [r2, #{S_SUM}]", "add r0, r1", f"strh r0, [r2, #{S_SUM}]"]
    L += ["adds r3, #1", f"cmp r3, #{NSAMP}", "blo.w ss", "bl sdis", "cmp r0, #0", "bne.w sfail",
          "adds r5, #1", f"cmp r5, #{NCAND}", "blo.w sch", "add.w fp, fp, #1", f"strb.w fp, [r4, #{S_PASS}]", f"cmp.w fp, #{NPASS}", "blo.w spass"]
    # selection
    L += ["movs r5, #0", "mov.w fp, #-1", "movs r0, #0", "mov.w lr, #0",
          "sel:", "lsls r1, r5, #1", "adds r1, #2"]
    if b != "sguard":
        L += _i("r2", SMODE) + ["ldrb r2, [r2]", "cmp r2, #1", "bhi.w sok"] + _i("r3", SEARCH) + ["add.w r3, r3, r2, lsl #1",
              "ldrb r2, [r3]", "subs r2, r1, r2", "it mi", "negmi r2, r2", f"cmp r2, #{GUARD}", "bls.w snext",
              "ldrb r2, [r3, #1]", "subs r2, r1, r2", "it mi", "negmi r2, r2", f"cmp r2, #{GUARD}", "bls.w snext"]
    L += ["sok:", "adds r2, r4, r5", f"ldrb r2, [r2, #{S_PEAK}]", "add.w r3, r4, r5, lsl #1", f"ldrh r3, [r3, #{S_SUM}]",
          "cmn.w fp, #1", "beq.w stake", "cmp r2, r0", "bhi.w stake", "bne.w snext", "cmp r3, lr", ("bhs.w snext" if b == "tie" else "bls.w snext"),
          "stake:", "mov r0, r2", "mov lr, r3", "mov fp, r5",
          "snext:", "adds r5, #1", f"cmp r5, #{NCAND}", "blo.w sel",
          "cmn.w fp, #1", "beq.w snone", "lsl.w r1, fp, #1", "adds r1, #2"]
    L += [f"strb r1, [r4, #{S_SET + k}]" for k in range(5)] + [f"movs r0, #{SC_OK}", "b.w send",
          "snone:", f"movs r0, #{SC_NONE}", "b.w send",
          "sfaild:", "bl sdis",
          "sfail:", f"movs r0, #{SC_TIMEOUT}",
          "send:", f"strb r0, [r4, #{S_ST}]"]
    L += [] if b == "norestore" else ["str.w r8, [r7, #0x400]", "str.w r9, [r7, #0x708]", "str.w sl, [r7, #0x500]"]
    L += ["movs r1, #0"] + [f"str.w r1, [r7, #{e:#x}]" for e in EV_CLEAR]
    L += _i("r5", NVIC_ISER1) + ["mov.w r1, #0x1000", "str.w r1, [r5, #0x180]", "str r6, [r5]"]          # radio pending cleared (ICPR1), IRQ 40 / 44 as before
    L += _i("r2", SMAGIC) + ["str r2, [r4]",
          "sdone:", "pop.w {r4, r5, r6, r7, r8, r9, sl, fp, lr}", "ldr.w pc, sgen",
          "sdis:", "movs r1, #1", "str.w r1, [r7, #0x10]", f"movw r2, #{TIMEOUT}",
          "sdl:", "ldr.w r1, [r7, #0x520]", "cmp r1, #0", "beq.w sdok", "subs r2, #1", "bne.w sdl", "movs r0, #1", "bx lr",
          "sdok:", "movs r0, #0", "bx lr",
          ".align 2", "sgen:", ".word 0x23000E91", "conf3:", ".word 0"]
    return L


def hop_lines(b=None):
    """HOP1 / HOP2: jumped to (not called) from the two hop entries of the slot-timer interrupt, its push {r4, lr} on the stack. Single mode = the
    5 table entries equal, the current channel variable that one AND the radio tuned to it (FREQUENCY, and +0x70C bit 31 clear, both as set_freq
    leaves them): return from the interrupt (`pop {r4, pc}`, as stock does after the step). The radio check is what the first version lacked:
    the connect reply sets the variable but leaves the radio on the search channel, and only stock's next hop step tunes it (hardware,
    2026-11-16: the mouse never linked). Else
    the 4 replaced instructions, then back into stock. r0..r3 / ip are free at both entries (stock loads them next)."""
    def single(tag):
        n = 3 if b == "hsingle4" else 4
        L = _i("r3", HOP_TAB) + ["ldrb r0, [r3]"]
        for k in range(1, n + 1):
            L += [f"ldrb r1, [r3, #{k}]", "cmp r1, r0", f"bne.w {tag}s"]
        L += [] if b == "hnocur" else _i("r2", CUR_CH) + ["ldrb r1, [r2]", "cmp r1, r0", f"bne.w {tag}s"]
        if b != "hnofreq":                                          # the radio itself on that channel, with nothing left for set_freq to do: after a
            L += _i("r2", RADIO) + ["ldr.w r1, [r2, #0x708]", "and r1, r1, #0x7f", "cmp r1, r0", f"bne.w {tag}s",   # connect the variable is set
                                    "ldr.w r1, [r2, #0x70c]", "cmp r1, #0", f"blt.w {tag}s"]                    # before the radio is tuned (by a hop)
        return L + ["pop {r4, pc}"]
    L = ["hop1:"] + single("h1") + ["h1s:"] + _i("r1", MISS_FLAG) + _i("r2", MISS) + (["ldr r3, [r2]"] if b == "hreloc1" else ["ldrb r0, [r1]", "ldr r3, [r2]"])
    L += ["ldr.w pc, h1r", ".align 2", "h1r:", f".word {HOP1_RAM + 8 | 1:#x}"]
    L += ["hop2:"] + single("h2") + ["h2s:"] + _i("r3", 0x23006FA4) + ["ldr r1, [r3]"] + _i("r3", MISS) + ([] if b == "hreloc2" else ["subs r0, r1, #1"])
    L += ["ldr.w pc, h2r", ".align 2", "h2r:", f".word {HOP2_RAM + 8 + (2 if b == 'hret' else 0) | 1:#x}"]
    return L


FAR_AT = 14                                               # the command stub's two nops (movw, movt, ldrb, cmp, beq)
STORED = {                                               # name -> the assembled part (the build needs no keystone; `asm` checks them)
    "CMD": "46f60852c2f200325379782b01d000bf00bf30b59079002548f28014c2f20234012800f04580022800f05280032800f00980052800f02280002800f04b80ee2500f048b8236844f64301c4f641618b4200f00380ee2500f03db848f2c631c2f200310023e0180079c8540133052bfff4f9afa37b0133a37300f02cb8d179052980f0118048f20023c2f2023303eb4113432090710020195c1518297201302028fff4f9af30bd43209071ee20d07130bd00215318db796018037101310529fff4f8af44f64303c4f64163236000f002b80023236043239371d5711ba109680023c85cd51828720133062bfff4f9af0023e05cd518a8730133102bfff4f9af48f2c631c2f200310023c85cd518a8770133052bfff4f9af42f6a761c2f20031086882f82300000a82f82400000a82f82500000a82f8260046f6e651c2f20031087882f8270030bd00bf00000000",
    "GEN": "70b500f06cf848f28016c2f20236737b01337373336844f64302c4f64162934240f00480341d022000f01eb830a42378012b00f01780022b40f04e8048f20024c2f20234236844f25332c4f64162934240f04280637a002b40f03e800434042000f002b8013401200021625c022ac0f03080502a00f22d8046f6e653c2f200331b78012b00f2148042f6a765c2f2003505eb43052b78d31a48bf5b42022b40f218806b78d31a48bf5b42022b40f2118001310529fff4d9af48f2c632c2f200320021635c535401310529fff4faaf00f004b8032000f001b80020307370bd2de9f74f00221646dff804f000bf990e00230000000000000000",
    "SCAN": "2de9f04f48f28014c2f202340021216092a000680178022940f0098148f20024c2f2023400210023e1500433882bfff4fbafff210023e21811730133282bfff4faaf2821e1724ef20415cef200052e6806f488564ff48851c5f88010bff34f8fbff36f8f4cf20007c5f20237d7f80084d7f80897d7f800a50021c7f800140921c7f8001500f0d7f8002840f0a5804ff0000b002569000231c7f808170121c7f804104ef66022d7f82015022900f00580013a7ff4f8af00f08db80121c7f808104ef66022d7f82015032900f00580013a7ff4f8af00f07eb8002340f29012013a7ff4fdaf0121c7f814104022013a7ff4fdafd7f8181701f07f016219107b814238bf117304eb4502908e084490860133082bfff4e2af00f08ef8002840f05c800135282dfff4b6af0bf1010b84f80ab0bbf1040ffff4adaf00254ff0ff3b00204ff0000e6900023146f6e652c2f200321278012a00f2148042f6a763c2f2003303eb42031a788a1a48bf5242022a40f21b805a788a1a48bf5242022a40f214806219127b04eb45039b8e1bf1010f00f00880824200f2058040f00680734540f2038010469e46ab460135282dfff4caaf1bf1010f00f00b804fea4b01023121716171a171e1712172002000f006b8022000f003b800f02ff801206072c7f80084c7f80897c7f800a50021c7f80012c7f80412c7f80812c7f80c12c7f81412c7f81812c7f81c12c7f82012c7f82c12c7f830124ef20415cef200054ff48051c5f880112e6044f25332c4f641622260bde8f04fdff824f00121c7f810104ef66022d7f82015002900f00580013a7ff4f8af0120704700207047910e002300000000",
    "HOP": "48f2c633c2f2003318785978814240f025809978814240f02180d978814240f01d801979814240f0198048f22342c2f200321178814240f011804cf20002c5f20232d2f8081701f07f01814240f00680d2f80c170029c0f2018010bd48f21841c2f2003146f6a872c2f2003208781368dff800f03511002348f2c633c2f2003318785978814240f025809978814240f02180d978814240f01d801979814240f0198048f22342c2f200321178814240f011804cf20002c5f20232d2f8081701f07f01814240f00680d2f80c170029c0f2018010bd46f6a473c2f20033196846f6a873c2f20033481edff800f087110023",
}


def ks_asm(L, addr=0x0E0C8800):
    from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB
    return bytes(Ks(KS_ARCH_ARM, KS_MODE_THUMB).asm("\n".join(L), addr)[0])


PARTS = (("CMD", cmd_lines), ("GEN", gen_lines), ("SCAN", scan_lines), ("HOP", hop_lines))


def part(name, broken=None):
    if broken is None and STORED.get(name):
        return bytes.fromhex(STORED[name])
    return ks_asm(dict(PARTS)[name](broken))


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


def parse_channels(text):
    """'2404,2424,...' (MHz) or '4,24,...' (offsets) -> 5 offsets; ValueError with the reason. One channel ('2478') -> that channel 5 times: every
    stock hop (both ends) then lands on the same frequency, so the link never changes channel (single-channel mode; the search mode after a link
    loss still uses the two search channels). The dongle's run-time guard against the search
    channels is not checked here (the search pair depends on the pairing address); ko1 checks it against a reading (`ko1 link channels`)."""
    if str(text).strip().lower() == "auto":
        return "auto"
    vals = [int(x) for x in str(text).replace(" ", "").split(",") if x]
    vals = [v - 2400 if v >= 2400 else v for v in vals]
    if len(vals) == 1:
        vals = vals * 5
    elif len(vals) != 5:
        raise ValueError(f"1 channel (single-channel mode) or 5 channels are needed, got {len(vals)}")
    if any(not CH_MIN <= v <= CH_MAX for v in vals):
        raise ValueError(f"every channel must be 2402..2480 MHz: {[2400 + v for v in vals]}")
    if len(set(vals)) not in (1, 5):
        raise ValueError(f"the 5 channels must differ (or give one channel for single-channel mode): {[2400 + v for v in vals]}")
    return vals


def spacing_warnings(vals):
    """Neighbours in the hop order (cyclic) closer than 22 MHz: a retry can land in the same Wi-Fi channel (plan/20 §4.2)."""
    w = []
    if vals == "auto":
        return []
    if vals and len(set(vals)) == 1:
        return [f"single channel {2400 + vals[0]} MHz: no frequency diversity, a busy Wi-Fi channel there stalls the link for whole bursts (plan/20 §3, scheme A)"]
    for k in range(len(vals)):
        a, b = vals[k], vals[(k + 1) % len(vals)]
        if abs(a - b) < 22:
            w.append(f"{2400 + a} -> {2400 + b} MHz are only {abs(a - b)} MHz apart")
    return w


def guard_ok(vals, search, mode):
    """The dongle's run-time rule (the stock generator's own rule for its picks)."""
    if mode > 1:
        return True
    pair = search[2 * mode:2 * mode + 2]
    return all(abs(v - s) > GUARD for v in vals for s in pair)


def locate(data):
    if len(data) < STOCK_LEN:
        raise SystemExit("not a dongle radio core (too short)")
    if _rd(data, GEN_FLASH, 8) != GEN_HEAD:
        raise SystemExit(f"the channel generator's entry at {GEN_FLASH:#x} is not stock ({_rd(data, GEN_FLASH, 8).hex()}): the image carries chanset already")
    for ram, head in ((HOP1_RAM, HOP1_HEAD), (HOP2_RAM, HOP2_HEAD)):
        if _rd(data, ram - RAM_DELTA, 8) != head:
            raise SystemExit(f"the slot-timer interrupt's hop step at {ram:#x} is not stock ({_rd(data, ram - RAM_DELTA, 8).hex()})")
    if _rd(data, LIT_LS, 4) != struct.pack("<I", GEN_RAM | 1):
        raise SystemExit(f"the link start's literal at {LIT_LS:#x} is not the generator ({_rd(data, LIT_LS, 4).hex()})")
    hw1, hw2 = struct.unpack("<HH", _rd(data, SITE_CMD, 4))
    target = rr.bl_target(hw1, hw2, SITE_CMD)
    if target is None or hw2 & 0xD000 != 0xD000:
        raise SystemExit(f"the group-6 call at {SITE_CMD:#x} is not a bl ({_rd(data, SITE_CMD, 4).hex()})")
    if not (target == STOCK_GROUP6 or 0x0E0C8000 <= target < PAGE_END):
        raise SystemExit(f"the group-6 call goes to {target:#x}: neither the stock handler nor a tail stub")
    return dict(target=target, at=(IMAGE_BASE + len(data) + 15) & ~15)


def _find(blob, word, start=0):
    i = blob.find(word, start)
    if i < 0 or i % 4:
        raise SystemExit("a literal slot is not where it is expected")
    return i


def code(loc, channels=None, broken=None):
    """-> (bytes, {name: address, 'conf': address})."""
    out, addrs = bytearray(), {}
    for name, _ in PARTS:
        while len(out) % 4:
            out += b"\x00\xbf"
        addrs[name] = loc["at"] + len(out)
        out += part(name, broken)
    c = addrs["CMD"] - loc["at"]
    if out[c + FAR_AT:c + FAR_AT + 4] != bytes.fromhex("00bf00bf"):
        raise SystemExit("the command stub's far-branch slot is not where it is expected")
    out[c + FAR_AT:c + FAR_AT + 4] = rr.enc_bw(addrs["CMD"] + FAR_AT, loc["target"])
    g = addrs["GEN"] - loc["at"]
    ret = _find(out, struct.pack("<I", 0x23000E99), g)
    conf = ret + 4
    if out[conf:conf + 8] != bytes(8):
        raise SystemExit("the config slot is not where it is expected")
    if channels == "auto":
        out[conf] = CONF_AUTO
    elif channels:
        out[conf:conf + 6] = bytes([CONF_STATIC] + list(channels))
    addrs["conf"] = loc["at"] + conf
    lit = c + len(part("CMD", broken)) - 4                   # CMD's conf2 literal: its last word
    if out[lit:lit + 4] != bytes(4):
        raise SystemExit("the command's config literal is not where it is expected")
    out[lit:lit + 4] = struct.pack("<I", addrs["conf"])
    sc = addrs["SCAN"] - loc["at"]
    lit = sc + len(part("SCAN", broken)) - 4                 # SCAN's conf3 literal: its last word, after sgen = 0x23000E91
    if out[lit:lit + 4] != bytes(4) or out[lit - 4:lit] != struct.pack("<I", 0x23000E91):
        raise SystemExit("the scan's config literal is not where it is expected")
    out[lit:lit + 4] = struct.pack("<I", addrs["conf"])
    h = addrs["HOP"] - loc["at"]
    addrs["HOP1"] = addrs["HOP"]
    addrs["HOP2"] = loc["at"] + _find(out, struct.pack("<I", (HOP1_RAM + 8) | 1), h) + 4    # HOP2 starts right behind HOP1's return literal
    return bytes(out), addrs


def edits(data, addrs):
    thunk = bytes.fromhex("dff800f0") + struct.pack("<I", addrs["GEN"] | 1)      # ldr.w pc, [pc, #0]; .word GEN (0x23000E90 is 4-aligned)
    return [(SITE_CMD, _rd(data, SITE_CMD, 4), _bl(SITE_CMD, addrs["CMD"]), f"protocol thread, group 6: the channel setting (cmd {CMD:#x}), then the old handler"),
            (GEN_FLASH, _rd(data, GEN_FLASH, 8), thunk, "the channel generator's entry (RAM 0x23000E90): GEN, which runs the stock generator and then the setting"),
            (LIT_LS, _rd(data, LIT_LS, 4), struct.pack("<I", addrs["SCAN"] | 1), "the link start's call of the generator (once, at boot): SCAN (the auto scan), which then calls it"),
            (HOP1_RAM - RAM_DELTA, _rd(data, HOP1_RAM - RAM_DELTA, 8), bytes.fromhex("dff800f0") + struct.pack("<I", addrs["HOP1"] | 1),
             "slot-timer interrupt, the hop step of states 4 / 6 (RAM 0x2300112C): HOP1, skipped in single mode"),
            (HOP2_RAM - RAM_DELTA, _rd(data, HOP2_RAM - RAM_DELTA, 8), bytes.fromhex("dff802f0") + struct.pack("<I", addrs["HOP2"] | 1),
             "slot-timer interrupt, the hop step of state 8 (RAM 0x2300117E, 2 mod 4: ldr.w pc, [pc, #2]): HOP2, skipped in single mode")]


def build(data, channels=None, broken=None):
    loc = locate(data)
    blob, addrs = code(loc, channels, broken)
    if loc["at"] + len(blob) > PAGE_END:
        raise SystemExit(f"no room for chanset below {PAGE_END:#x}")
    img = bytearray(data)
    for a, _, new, _ in edits(data, addrs):
        img[a - IMAGE_BASE:a - IMAGE_BASE + len(new)] = new
    img += b"\xff" * (loc["at"] - IMAGE_BASE - len(img)) + blob
    return bytes(img), loc, addrs


def built_in(data):
    """-> the built-in channel list of a chanset image, or None (stock unless overridden)."""
    if _rd(data, GEN_FLASH, 4) != bytes.fromhex("dff800f0"):
        raise SystemExit("not a chanset image")
    gen = struct.unpack("<I", _rd(data, GEN_FLASH + 4, 4))[0] & ~1
    blob = _rd(data, gen, 0x200)
    conf = gen + _find(blob, struct.pack("<I", 0x23000E99)) + 4
    c = _rd(data, conf, 6)
    return "auto" if c[0] == CONF_AUTO else list(c[1:6]) if c[0] == CONF_STATIC else None


# ------------------------------------------------------------------------------------------------ reference model
def model(stock_table, ovr, conf, search, mode, scan=None):
    """-> (table, status, ovr after) for one GEN call: ovr = the 16 OVR bytes before, conf = (flag, 5 channels), scan = the SCAN block (auto)."""
    o = bytearray(ovr)
    o[O_N] = (o[O_N] + 1) & 0xFF
    if struct.unpack_from("<I", o, 0)[0] == MAGIC:
        src, st = list(o[O_CH:O_CH + 5]), ST_OVR
    elif conf[0] == CONF_STATIC:
        src, st = list(conf[1:6]), ST_BUILTIN
    elif conf[0] == CONF_AUTO and scan is not None and struct.unpack_from("<I", scan, 0)[0] == SMAGIC and scan[S_ST] == SC_OK:
        src, st = list(scan[S_SET:S_SET + 5]), ST_AUTO
    else:
        o[O_ST] = ST_STOCK
        return list(stock_table), ST_STOCK, bytes(o)
    if any(not CH_MIN <= v <= CH_MAX for v in src) or not guard_ok(src, search, mode):
        o[O_ST] = ST_REFUSED
        return list(stock_table), ST_REFUSED, bytes(o)
    o[O_ST] = st
    return src, st, bytes(o)


def scan_model(noise, search, mode, dead_at=None):
    """The SCAN block after one scan: noise(f, k) = the k-th RSSI sample (-dBm, 0..127) on channel f; dead_at = the visit index whose ramp never
    completes (a radio that does not answer), or None."""
    b = bytearray(SCAN_LEN)
    b[S_NCH] = NCAND
    peak, tot, cnt, visit = [0xFF] * NCAND, [0] * NCAND, {}, 0
    status = SC_OK
    for ps in range(NPASS):
        for i in range(NCAND):
            if dead_at is not None and visit == dead_at:
                status = SC_TIMEOUT
                break
            visit += 1
            f = 2 + 2 * i
            for _ in range(NSAMP):
                k = cnt.get(f, 0)
                cnt[f] = k + 1
                v = noise(f, k) & 0x7F
                peak[i] = min(peak[i], v)
                tot[i] = (tot[i] + v) & 0xFFFF
        if status != SC_OK:
            break
        b[S_PASS] = ps + 1
    b[S_PEAK:S_PEAK + NCAND] = bytes(peak)
    for i in range(NCAND):
        struct.pack_into("<H", b, S_SUM + 2 * i, tot[i])
    if status == SC_OK:
        best = None
        for i in range(NCAND):
            f = 2 + 2 * i
            if not guard_ok([f], search, mode):
                continue
            if best is None or peak[i] > peak[best] or (peak[i] == peak[best] and tot[i] > tot[best]):
                best = i
        if best is None:
            status = SC_NONE
        else:
            b[S_SET:S_SET + 5] = bytes([2 + 2 * best] * 5)
    b[S_ST] = status
    struct.pack_into("<I", b, 0, SMAGIC)
    return bytes(b)


# ------------------------------------------------------------------------------------------------ checks on the real image
def _emu(img):
    import tempfile
    import sof_servo_model as sm
    with tempfile.TemporaryDirectory() as tmp:
        p = os.path.join(tmp, "image.hex")
        ko1_flash.write_hex(p, IMAGE_BASE, img)
        return sm.DongleCode(p)


SEARCH_TABLE = (11, 12, 13, 16, 17, 18, 21, 22, 23, 26, 27, 28, 31, 32, 33, 37, 38, 39, 41, 42, 43, 46, 47, 48, 51, 52, 53, 56, 57, 58, 61, 62, 63,
                66, 67, 68, 71, 72, 73)                  # the stock 39-entry table at 0x23002E80 (flash 0x0E0C6B9C), plan/04
SENTINEL = None                                           # set from sof_servo_model on first use
SIDE = ((0x23006DB4, 4), (0x23002A80, 4), (HOP_TAB, 5))     # what the stock generator writes


def check_image(base, out, F, steps=1500, seed=11, exact=True, channels=None):
    """Byte layout; then the real generator on random seeds, search pairs and modes, in the stock image (the reference) and through the patched entry
    (GEN), with random override RAM: the table equal to the model on top of the stock table, the stock side effects (seed word, 0x23002A80) equal,
    r4..r11 kept, no write outside the generator's own variables, OVR and the stack. Then the command: read / set / clear / a bad op, every reply
    byte, and every other command passed on. Returns (cases, instruction counts)."""
    from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_WRITE
    import unicorn.arm_const as C
    loc = locate(base)
    blob, addrs = code(loc, channels)
    if exact:
        want = bytearray(base)
        for a, _, new, _ in edits(base, addrs):
            want[a - IMAGE_BASE:a - IMAGE_BASE + len(new)] = new
        want += b"\xff" * (loc["at"] - IMAGE_BASE - len(want)) + blob
        if bytes(out) != bytes(want):
            F("the image is not the base + the edits + the code behind the end")
    if _rd(out, GEN_FLASH, 4) != bytes.fromhex("dff800f0"):
        F("the generator's entry is not the thunk")
        return 0, {}
    gen = struct.unpack("<I", _rd(out, GEN_FLASH + 4, 4))[0] & ~1
    conf_at = gen + _find(_rd(out, gen, 0x200), struct.pack("<I", 0x23000E99)) + 4
    conf = _rd(out, conf_at, 6)
    hw1, hw2 = struct.unpack("<HH", _rd(out, SITE_CMD, 4))
    addrs = dict(addrs, CMD=rr.bl_target(hw1, hw2, SITE_CMD), GEN=gen, SCAN=struct.unpack("<I", _rd(out, LIT_LS, 4))[0] & ~1)   # the image's own, not the build's
    import sof_servo_model as sm
    global SENTINEL
    SENTINEL = sm.SENTINEL
    ref, d = _emu(base), _emu(out)
    uc = d.uc
    writes, cnt = [], [0]
    uc.hook_add(UC_HOOK_MEM_WRITE, lambda u, acc, a, sz, v, _: writes.append(a))
    hi = loc["at"] + len(blob)
    hcount = uc.hook_add(UC_HOOK_CODE, lambda u, a, s, _: cnt.__setitem__(0, cnt[0] + 1), begin=loc["at"], end=hi)
    rng = random.Random(seed)
    keep = {f"r{j}": 0x1000 * j + 3 for j in range(4, 12)}
    allowed = [(a, a + n) for a, n in SIDE] + [(OVR, OVR + OVR_LEN), (0x2303D000, 0x2303E000)]
    costs, n = {}, 0
    for k in range(steps):
        s = rng.getrandbits(32) if rng.random() < 0.7 else rng.choice((0, 1, 0x7FFFFFFF, 0x80000000, 0xFFFFFFFF))
        search = [rng.choice(SEARCH_TABLE) for _ in range(4)]          # the search pair always comes from the 39-entry table (S1)
        mode = rng.choice((0, 0, 1, 1, 2, 7))
        ovr = bytearray(rng.randbytes(OVR_LEN))
        r = rng.random()
        if r < 0.45:                                       # a set override: often valid, sometimes near a search channel or out of range
            struct.pack_into("<I", ovr, 0, MAGIC)
            vals = rng.sample(range(2, 81), 5) if rng.random() < 0.85 else [rng.randrange(2, 81)] * 5     # 5 channels, or single-channel mode
            if rng.random() < 0.25:
                vals[rng.randrange(5)] = search[2 * min(mode, 1) + rng.randrange(2)] + rng.choice((-2, -1, 0, 1, 2, 3))
            if rng.random() < 0.15:
                vals[rng.randrange(5)] = rng.choice((0, 1, 81, 127, 255))
            ovr[O_CH:O_CH + 5] = bytes(v & 0xFF for v in vals)
        for e in (ref, d):
            e.w(0x23006DB4, s)
            e.w(0x23006DDC + 0xC, s)
            e.uc.mem_write(SEARCH, bytes(search))
            e.b(SMODE, mode)
            e.uc.mem_write(HOP_TAB, bytes(5))
            e.w(0x23002A80, 0)
        uc.mem_write(OVR, bytes(ovr))
        scan = bytearray(rng.randbytes(SCAN_LEN))                          # whatever a scan left (or power-up garbage)
        if rng.random() < 0.6:
            struct.pack_into("<I", scan, 0, SMAGIC)
            scan[S_ST] = rng.choice((SC_OK, SC_OK, SC_OK, SC_TIMEOUT, SC_NONE))
            scan[S_SET:S_SET + 5] = bytes([rng.randrange(0, 90)] * 5)
        uc.mem_write(SCAN, bytes(scan))
        try:
            ref.call(GEN_RAM, count=200000)
        except Exception as x:
            F(f"step {k}: the stock generator faulted in the reference: {x}")
            break
        if ref.uc.reg_read(C.UC_ARM_REG_PC) & ~1 != SENTINEL:
            F(f"step {k}: the stock generator did not return in the reference (seed {s:#x}, search {search}, mode {mode})")
            break
        stock_table = bytes(ref.uc.mem_read(HOP_TAB, 5))
        writes.clear()
        cnt[0] = 0
        for rn, v in keep.items():
            uc.reg_write(getattr(C, "UC_ARM_REG_" + rn.upper()), v)
        try:
            d.call(GEN_RAM, count=200000)
        except Exception as x:
            F(f"step {k}: fault {x}")
            break
        if uc.reg_read(C.UC_ARM_REG_PC) & ~1 != SENTINEL:
            F(f"step {k}: GEN did not return")
            break
        table, st, ovr_after = model(stock_table, ovr, conf, search, mode, bytes(scan))
        bad = []
        got = bytes(uc.mem_read(HOP_TAB, 5))
        if got != bytes(table):
            bad.append(f"table {got.hex()} want {bytes(table).hex()} (stock {stock_table.hex()}, status {st})")
        if bytes(uc.mem_read(OVR, OVR_LEN)) != ovr_after:
            bad.append(f"OVR {bytes(uc.mem_read(OVR, OVR_LEN)).hex()} want {ovr_after.hex()}")
        for a, ln in SIDE[:2]:
            if bytes(uc.mem_read(a, ln)) != bytes(ref.uc.mem_read(a, ln)):
                bad.append(f"stock side effect at {a:#x} differs")
        if any(uc.reg_read(getattr(C, "UC_ARM_REG_" + rn.upper())) != v for rn, v in keep.items()):
            bad.append("r4..r11 not kept")
        stray = [hex(a) for a in writes if not any(lo <= a < hi_ for lo, hi_ in allowed)]
        if stray:
            bad.append(f"stray writes {stray[:3]}")
        if bad:
            F(f"step {k}: " + "; ".join(bad))
            break
        costs.setdefault(("stock", "built-in", "override", "refused", "auto")[st], []).append(cnt[0])
        n += 1
    uc.hook_del(hcount)
    n += check_scan(base, out, F, d, ref, addrs, conf, writes, rng)
    hn, hcost = check_hop(base, out, F, rng)
    n += hn + check_connect(base, out, F, rng)
    costs.update(hcost)
    # the command (OVR and SCAN hold random bytes: every reply byte is checked)
    uc.mem_write(OVR, rng.randbytes(OVR_LEN))
    uc.mem_write(SCAN, rng.randbytes(SCAN_LEN + 32))
    uc.mem_write(loc["target"], bytes.fromhex("4ff0ff337047"))           # the old handler: mvn r3, #0; bx lr
    for page in list(range((SCAN_LEN + 31) // 32 + 2)) + [0x7F, 0xFF]:
        uc.mem_write(REPLY, bytes(64))
        uc.mem_write(REPLY, bytes([0xA0, 0, 0, 3, 6, CMD, 5, page]))
        uc.reg_write(C.UC_ARM_REG_R3, 0)
        d.call(addrs["CMD"])
        rep_ = bytes(uc.mem_read(REPLY, 64))
        want = bytes([MARK, page]) + bytes(uc.mem_read(SCAN + 32 * page, 32)) if page < (SCAN_LEN + 31) // 32 else bytes([MARK, REFUSED])
        if rep_[6:6 + len(want)] != want or uc.reg_read(C.UC_ARM_REG_R3) == 0xFFFFFFFF:
            F(f"cmd op 5 page {page}: reply {rep_[6:14].hex()}.. want {want[:8].hex()}..")
        n += 1
    for op in (0, 1, 2, 3, 0, 1, 3, 4, 0x7F, 2):
        chans = rng.sample(range(2, 81), 5)
        before = bytes(uc.mem_read(OVR, OVR_LEN))
        uc.mem_write(REPLY, bytes(64))
        uc.mem_write(REPLY, bytes([0xA0, 0, 0, 7, 6, CMD, op] + chans))
        uc.reg_write(C.UC_ARM_REG_R3, 0)
        d.call(addrs["CMD"])
        rep = bytes(uc.mem_read(REPLY, 64))
        o = bytearray(before)
        if op == 1:
            struct.pack_into("<I", o, 0, MAGIC)
            o[O_CH:O_CH + 5] = bytes(chans)
        elif op == 2:
            struct.pack_into("<I", o, 0, 0)
        ok = op in (0, 1, 2) or (op == 3 and struct.unpack_from("<I", before, 0)[0] == MAGIC)
        if op == 3 and ok:
            o[O_SW] = (o[O_SW] + 1) & 0xFF
            if bytes(uc.mem_read(HOP_TAB, 5)) != bytes(o[O_CH:O_CH + 5]):
                F(f"cmd op 3: table {bytes(uc.mem_read(HOP_TAB, 5)).hex()} want {bytes(o[O_CH:O_CH + 5]).hex()}")
        want = (bytes([MARK, 0 if ok else REFUSED]) + conf + bytes(o) + bytes(uc.mem_read(HOP_TAB, 5)) + bytes(uc.mem_read(SEARCH, 4))
                + bytes(uc.mem_read(SMODE, 1)))
        if bytes(uc.mem_read(OVR, OVR_LEN)) != bytes(o):
            F(f"cmd op {op}: OVR {bytes(uc.mem_read(OVR, OVR_LEN)).hex()} want {bytes(o).hex()}")
        if rep[6:6 + len(want)] != want or uc.reg_read(C.UC_ARM_REG_R3) == 0xFFFFFFFF:
            F(f"cmd op {op}: reply {rep[6:6 + len(want)].hex()} want {want.hex()}")
        n += 1
    for c in [x for x in range(256) if x != CMD][::9] + [CMD - 1, CMD + 1, 0x74, 0x75, 0x76, 0x77]:
        req = bytes([0xA0, 0, 0, 3, 6, c, 1, 2, 3])
        uc.mem_write(REPLY, bytes(64))
        uc.mem_write(REPLY, req)
        d.call(addrs["CMD"])
        if uc.reg_read(C.UC_ARM_REG_R3) != 0xFFFFFFFF or bytes(uc.mem_read(REPLY, len(req))) != req:
            F(f"cmd {c:#x}: not passed on untouched")
        n += 1
    return n, {k: (min(v), max(v)) for k, v in costs.items()}


def check_scan(base, out, F, d, ref, addrs, conf, writes, rng, cases=14):
    """SCAN through the link start's literal, with a simulated radio (RXEN -> RxIdle, START -> Rx, DISABLE -> Disabled; RSSISTART -> the next sample of
    a scripted noise field) and the NVIC mapped: the SCAN block equal to scan_model, the table GEN then writes equal to the model, SHORTS / FREQUENCY /
    MODE restored, the events cleared, IRQ 40 / 44 masked during the scan and restored after (radio pending cleared), the scan run at every boot
    (a block left from before the boot is replaced), the run-time override forgotten at every boot (auto or not), a radio that stops answering ->
    SC_TIMEOUT and stock, no radio or NVIC write at all when the image is not auto."""
    from unicorn import UC_HOOK_MEM_WRITE
    import unicorn.arm_const as C
    uc = d.uc
    try:
        uc.mem_map(0xE000E000, 0x1000)
    except Exception:
        pass
    sim = {"noise": None, "cnt": {}, "dead_at": None, "rxen": 0, "nvic": [], "radio": []}

    def on_write(u, acc, a, sz, v, _):
        if 0xE000E000 <= a < 0xE000F000:
            sim["nvic"].append((a, v))
        elif RADIO <= a < RADIO + 0x1000:
            sim["radio"].append(a)
            if a == RADIO + 0x04:
                live = sim["dead_at"] is None or sim["rxen"] != sim["dead_at"]
                sim["rxen"] += 1
                if live:
                    u.mem_write(RADIO + 0x520, struct.pack("<I", 2))
            elif a == RADIO + 0x08 and struct.unpack("<I", u.mem_read(RADIO + 0x520, 4))[0] == 2:
                u.mem_write(RADIO + 0x520, struct.pack("<I", 3))
            elif a == RADIO + 0x10:
                u.mem_write(RADIO + 0x520, struct.pack("<I", 0))
            elif a == RADIO + 0x14:
                f = struct.unpack("<I", u.mem_read(RADIO + 0x708, 4))[0] & 0x7F
                k = sim["cnt"].get(f, 0)
                sim["cnt"][f] = k + 1
                u.mem_write(RADIO + 0x718, struct.pack("<I", sim["noise"](f, k) | (0x380 if k & 1 else 0)))
    h = uc.hook_add(UC_HOOK_MEM_WRITE, on_write)
    auto = conf[0] == CONF_AUTO
    n = 0
    try:
        for c in range(cases):
            search = [rng.choice(SEARCH_TABLE) for _ in range(4)]
            mode = rng.choice((0, 1, 1, 0, 2))
            base_lvl = {f: rng.randrange(85, 112) for f in range(2, 81, 2)}
            busy = set(rng.sample(sorted(base_lvl), rng.randrange(0, 25)))
            if c == 1:                                                         # a flat field: ties everywhere, the sum decides, then the lowest index
                base_lvl = {f: 100 for f in base_lvl}
                busy = set()
            burst = {f: (rng.randrange(30, 70), rng.random() * 0.4) for f in busy}
            if c in (2, 7, 11):                                                # the quietest channel within 2 MHz of the active search pair
                mode = c % 2
                sch = search[2 * mode] & ~1
                base_lvl = {f: rng.randrange(85, 100) for f in base_lvl}
                base_lvl[min(80, max(2, sch))] = 120
                burst = {}

            def noise(f, k, base_lvl=base_lvl, burst=burst, seed=rng.getrandbits(32)):
                r = random.Random((seed << 8) ^ (f << 16) ^ k)
                if f in burst and r.random() < burst[f][1]:
                    return burst[f][0] + r.randrange(0, 6)
                return base_lvl.get(f, 100) + r.randrange(-2, 3)
            sim.update(noise=noise, cnt={}, rxen=0, nvic=[], radio=[], dead_at=(rng.randrange(0, NCAND * NPASS) if c in (3, 9) else None))
            present = c == 5
            before = bytearray(rng.randbytes(SCAN_LEN))
            if present:
                before = bytearray(scan_model(noise, search, mode))
                before[S_SET:S_SET + 5] = bytes([rng.randrange(2, 81)] * 5)
            iser = rng.getrandbits(32)
            regs = {0x400: rng.getrandbits(32), 0x708: rng.randrange(128), 0x500: rng.choice((0, 9, 3)), 0x520: rng.choice((0, 2, 3))}
            seed_w = rng.getrandbits(32)
            for e in (ref, d):
                e.w(0x23006DB4, seed_w)
                e.w(0x23006DDC + 0xC, seed_w)
                e.uc.mem_write(SEARCH, bytes(search))
                e.b(SMODE, mode)
                e.uc.mem_write(HOP_TAB, bytes(5))
                e.w(0x23002A80, 0)
            ovr = bytearray(rng.randbytes(OVR_LEN))                            # RAM from before the boot: often a valid override (a reflash keeps RAM)
            if rng.random() < 0.6:
                struct.pack_into("<I", ovr, 0, MAGIC)
                ovr[O_CH:O_CH + 5] = bytes([rng.randrange(2, 81)] * 5)
            uc.mem_write(OVR, bytes(ovr))
            ovr_boot = bytearray(ovr)
            struct.pack_into("<I", ovr_boot, 0, 0)
            uc.mem_write(SCAN, bytes(before))
            uc.mem_write(NVIC_ISER1, struct.pack("<I", iser))
            for o, v in regs.items():
                uc.mem_write(RADIO + o, struct.pack("<I", v))
            for e in EV_CLEAR:
                uc.mem_write(RADIO + e, struct.pack("<I", 1))
            ref.call(GEN_RAM, count=200000)
            stock_table = bytes(ref.uc.mem_read(HOP_TAB, 5))
            try:
                d.call(addrs["SCAN"], count=40_000_000)
            except Exception as x:
                F(f"scan case {c}: fault {x}")
                break
            bad = []
            if uc.reg_read(C.UC_ARM_REG_PC) & ~1 != SENTINEL:
                bad.append("SCAN did not return")
            got = bytes(uc.mem_read(SCAN, SCAN_LEN))
            scanned = auto
            want = scan_model(noise, search, mode, sim["dead_at"]) if scanned else bytes(before)
            if got != want:
                diff = [i for i in range(SCAN_LEN) if got[i] != want[i]][:6]
                bad.append(f"SCAN block differs at {diff} (got {got[:12].hex()}.., want {want[:12].hex()}..)")
            table, st, ovr_after = model(stock_table, bytes(ovr_boot), conf, search, mode, want)
            if bytes(uc.mem_read(OVR, OVR_LEN)) != ovr_after:
                bad.append(f"OVR {bytes(uc.mem_read(OVR, OVR_LEN)).hex()} want {ovr_after.hex()} (the override must be forgotten at boot)")
            if bytes(uc.mem_read(HOP_TAB, 5)) != bytes(table):
                bad.append(f"table {bytes(uc.mem_read(HOP_TAB, 5)).hex()} want {bytes(table).hex()} (status {st})")
            if scanned:
                for o in (0x400, 0x708, 0x500):
                    if struct.unpack("<I", uc.mem_read(RADIO + o, 4))[0] != regs[o]:
                        bad.append(f"RADIO+{o:#x} not restored")
                if any(struct.unpack("<I", uc.mem_read(RADIO + e, 4))[0] for e in EV_CLEAR):
                    bad.append("events left set")
                nv = sim["nvic"]
                if not nv or nv[0] != (NVIC_ISER1 + 0x80, IRQ_MASK) or nv[-2:] != [(NVIC_ISER1 + 0x180, 0x1000), (NVIC_ISER1, iser & IRQ_MASK)]:
                    bad.append(f"NVIC writes {[(hex(a), hex(v)) for a, v in nv]}")
            elif sim["radio"] or sim["nvic"]:
                bad.append(f"radio / NVIC touched without a scan ({len(sim['radio'])} radio writes)")
            if bad:
                F(f"scan case {c} (auto {auto}, present {present}, dead {sim['dead_at']}): " + "; ".join(bad))
                break
            n += 1
    finally:
        uc.hook_del(h)
    return n


HOP_KEEP = [(MISS, 4), (MISS_FLAG, 1), (HOP_IDX, 1), (CUR_CH, 1), (RADIO + 0x708, 4), (RADIO + 0x70C, 4), (RADIO + 0x7C, 4)]


def check_hop(base, out, F, rng, steps=1500):
    """The real slot-timer interrupt (0x230010D8) in the stock image and in this one, from the same random state (every slot state, the frame-wait
    and link-loss counters, the miss count and flag, the threshold, the index, single / near-single / random tables, the current channel on or off
    the table, the search mode): this image must end exactly as stock does, except that when the table is one channel, the current channel is that
    one and stock reached its hop step, the hop step's variables and the re-tune registers (HOP_KEEP) stay as they were. Returns (cases, costs)."""
    from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_WRITE
    import unicorn.arm_const as C
    ref, d = _emu(base), _emu(out)
    seen, wr = {"ref": False}, {"ref": set(), "d": set()}
    for name, e in (("ref", ref), ("d", d)):
        e.uc.hook_add(UC_HOOK_MEM_WRITE, lambda u, acc, a, sz, v, _, name=name: wr[name].update(range(a, a + sz)))
    for a in (HOP1_RAM, HOP2_RAM):
        ref.uc.hook_add(UC_HOOK_CODE, lambda u, a_, s_, _: seen.__setitem__("ref", True), begin=a, end=a)
    cnt = [0]
    loc = locate(base)
    d.uc.hook_add(UC_HOOK_CODE, lambda u, a, s_, _: cnt.__setitem__(0, cnt[0] + 1), begin=loc["at"], end=loc["at"] + 0x1000)
    keep = set()
    for a, ln in HOP_KEEP:
        keep.update(range(a, a + ln))
    n, costs = 0, {}
    for k in range(steps):
        t = rng.random()
        ch = rng.randrange(2, 81)
        table = [ch] * 5 if t < 0.5 else [rng.randrange(2, 81) for _ in range(5)]
        if 0.5 <= t < 0.75:                                             # one entry off: not single
            table = [ch] * 5
            table[rng.randrange(1, 5)] = (ch + rng.randrange(1, 70)) % 81
        cur = table[0] if rng.random() < 0.75 else rng.randrange(0, 128)
        st = {SLOT_STATE: rng.choice((1, 2, 3, 4, 4, 4, 5, 6, 6, 7, 8, 8, 8, 0, 9)), 0x23006E1C: rng.choice((0, 1, 1)), 0x23006E20: rng.choice((0, 1)),
              0x2300840E: rng.choice((0, 1, 2, 2, 3)), MISS_FLAG: rng.choice((0, 1)), HOP_IDX: rng.randrange(5), CUR_CH: cur & 0xFF,
              0x23008422: rng.getrandbits(8), 0x2300841F: rng.choice((0, 1, 2))}
        words = {MISS: rng.randrange(0, 14), 0x23006FA4: rng.choice((4, 6, 8, 12)),
                 RADIO + 0x708: (ch | rng.choice((0, 0x100))) if rng.random() < 0.6 else rng.randrange(128),
                 RADIO + 0x70C: rng.getrandbits(31) if rng.random() < 0.7 else rng.getrandbits(32) | 0x80000000,
                 RADIO + 0x400: rng.getrandbits(32)}
        for e in (ref, d):
            for a, v in st.items():
                e.b(a, v)
            for a, v in words.items():
                e.w(a, v)
            e.uc.mem_write(HOP_TAB, bytes(table))
            e.uc.mem_write(SEARCH, bytes(rng.choice(SEARCH_TABLE) for _ in range(5)) if e is ref else bytes(ref.uc.mem_read(SEARCH, 5)))
        seen["ref"] = False
        wr["ref"].clear(), wr["d"].clear()
        cnt[0] = 0
        try:
            ref.call(0x230010D8, count=20000)
        except Exception:
            continue                                                    # a path stock itself cannot run here (the link-loss tail's kernel calls)
        if ref.uc.reg_read(C.UC_ARM_REG_PC) & ~1 != SENTINEL:
            continue
        try:
            d.call(0x230010D8, count=20000)
        except Exception as x:
            F(f"hop step {k}: fault {x} (stock ran)")
            break
        bad = []
        if d.uc.reg_read(C.UC_ARM_REG_PC) & ~1 != SENTINEL:
            bad.append("did not return")
        single = (len(set(table)) == 1 and (cur & 0xFF) == table[0] and words[RADIO + 0x708] & 0x7F == table[0]
                  and not words[RADIO + 0x70C] & 0x80000000)
        skip = single and seen["ref"]
        for a in sorted(wr["ref"] | wr["d"]):
            got = d.uc.mem_read(a, 1)[0]
            want = ref.uc.mem_read(a, 1)[0]
            if skip and a in keep:
                want = None
            if want is None:
                if a in wr["d"]:
                    bad.append(f"{a:#x} written in single mode")
            elif got != want:
                bad.append(f"{a:#x} = {got:#x}, stock {want:#x}")
            if len(bad) > 3:
                break
        if bad:
            F(f"hop step {k} (state {st[SLOT_STATE]}, table {table}, cur {cur}, single {single}, stock reached the step {seen['ref']}): " + "; ".join(bad))
            break
        if seen["ref"]:
            costs.setdefault("slot end, single" if single else "slot end, hop step", []).append(cnt[0])
        n += 1
    return n, {k: (min(v), max(v)) for k, v in costs.items()}


def check_connect(base, out, F, rng, cases=40):
    """The state a connect reply leaves (V, 0x23001BE4..: hop index 0, the current channel variable = table[0], the radio still on a search
    channel), then silent slot ends through the real slot-timer interrupt: in this image, as in stock, the radio must reach the link channel, and
    within the same number of slot ends. (The first single-mode version failed exactly this on hardware.) Returns cases."""
    import unicorn.arm_const as C
    ref, d = _emu(base), _emu(out)
    n = 0
    for c in range(cases):
        ch = rng.randrange(2, 81)
        sch = rng.choice(SEARCH_TABLE)
        if sch == ch:
            continue
        table = [ch] * 5 if c % 3 else rng.sample(range(2, 81), 5)
        thr = rng.choice((4, 6, 8, 12))
        reached = {}
        for name, e in (("ref", ref), ("d", d)):
            e.uc.mem_write(HOP_TAB, bytes(table))
            e.b(HOP_IDX, 0)
            e.b(CUR_CH, table[0])
            e.w(RADIO + 0x708, sch)
            e.w(RADIO + 0x70C, rng.getrandbits(31))
            e.w(MISS, 0)
            e.b(MISS_FLAG, 0)
            e.w(0x23006FA4, thr)
            e.b(0x23006E1C, 1)                                    # linked: the frame-wait counter path is not taken
            e.b(0x2300840E, 0)
            reached[name] = None
            for k in range(64):
                e.b(SLOT_STATE, 4)                                # waiting for a frame, slot after slot (the mouse not heard yet)
                e.call(0x230010D8, count=20000)
                if e.uc.reg_read(C.UC_ARM_REG_PC) & ~1 != SENTINEL:
                    break
                if struct.unpack("<I", e.uc.mem_read(RADIO + 0x708, 4))[0] & 0x7F in table:
                    reached[name] = k
                    break
        if reached["ref"] is None:
            continue                                              # stock does not tune from this state either (not the connect case)
        if reached["d"] != reached["ref"]:
            F(f"connect case {c} (table {table}, search {sch}, threshold {thr}): the radio reached the link channel after "
              f"{reached['d']} slot ends, stock after {reached['ref']}")
            break
        n += 1
    if n < cases // 2:
        F(f"connect: only {n} cases where stock tunes (the scenario is not exercised)")
    return n


def check(inp, outp, quick=False):
    base, out = load(inp), load(outp)
    fails = []
    n, costs = check_image(base, out, fails.append, steps=600 if quick else 1500, channels=built_in(out))
    for f in fails[:20]:
        print("  [FAIL]", f)
    if not fails:
        print(f"  [PASS] chanset: {n} cases on the real generator and wrapper; instructions in GEN per outcome (ours, min..max): "
              + ", ".join(f"{k} {a}..{b}" for k, (a, b) in sorted(costs.items())))
    print("RESULT:", "PASS" if not fails else "FAIL")
    return 1 if fails else 0


def mutations(inp, channels=(4, 24, 44, 59, 74)):
    base = load(inp)
    missed = 0
    for m in BROKEN:
        img, _, _ = build(base, list(channels) if m != "noconf" else None, m)
        fails = []
        try:
            check_image(base, img, fails.append, steps=400, exact=False, channels=list(channels))
        except Exception as x:
            fails.append(f"crash: {x}")
        print(f"  mutation {m:9s}: {len(fails):3d} failures" + (f"   ({fails[0][:110]})" if fails else "   <- NOT CAUGHT"))
        missed += not fails
    return missed


def asm_check():
    bad = 0
    for name, f in PARTS:
        got = ks_asm(f()).hex()
        ok = got == STORED.get(name)
        print(f"  {name}: {'ok' if ok else 'DIFFERS ' + got}")
        bad += not ok
    return bad


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("check", "asm", "build"))
    ap.add_argument("inp", nargs="?")
    ap.add_argument("out", nargs="?")
    ap.add_argument("-o", "--output")
    ap.add_argument("--channels", default=None, help="the built-in set, e.g. 2404,2424,2444,2459,2474 (default: none, stock unless overridden)")
    ap.add_argument("--mutations", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "asm":
        return 1 if asm_check() else 0
    if a.cmd == "build":
        ch = parse_channels(a.channels) if a.channels else None
        for w in spacing_warnings(ch or []):
            print("  warning:", w)
        img, loc, addrs = build(load(a.inp), ch)
        ko1_flash.write_hex(a.output, IMAGE_BASE, img)
        print(f"wrote {a.output}: code {len(img) - (loc['at'] - IMAGE_BASE)} bytes at {loc['at']:#x} ({', '.join(f'{k} {v:#x}' for k, v in addrs.items())})")
        return 0
    rc = check(a.inp, a.out)
    if a.mutations:
        rc |= 1 if mutations(a.inp) else 0
    return rc


if __name__ == "__main__":
    sys.exit(main())
