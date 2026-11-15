#!/usr/bin/env python3
"""rx_fine_patch.py -- v8: one gated phase estimator owns the dongle's SOF servo (profiles RXFINE, RXFINEOFF). out/analysis/sof_sync_research.md, README_rxfine.md.

    rx_fine_patch.py spec  STOCK_CPURAD.hex [--off] [-o out/patch_spec_RXFINE_RAD.json]
    rx_fine_patch.py build STOCK_CPURAD.hex [--off] -o patched_RXFINE_RAD.hex [--broken NAME]
    rx_fine_patch.py check STOCK_CPURAD.hex PATCHED_CPURAD.hex [--off] [--mutations] [--cases N]

RXSERVO (--off: RXSERVOOFF) plus five edits. On by default (v9): the first link-up after power-up sets v8 up adaptive from set point 30; `ko1 cfg rxservo fine off` holds until a power cycle
(CC5 bit 1), `fine on --setpoint N [--adaptive] [--measure]` overrides. The edits:
  * evaluation entry: the 4 bytes at 0x2300215A become `bl <veneer>`. With v8 set, rf_eval does the whole evaluation and leaves through stock's do-nothing exit (0x230021B8), so none of stock's
    branches (+40, 200 - d, the blind +50) runs. Otherwise it does what the two replaced instructions did, and the evaluation is RXSERVO's.
  * the veneer of sof_sm_start holds rf_entry: the evaluation by lr, link-up otherwise. Link-up counts in CC5 22..23 and, with v8 set, clears stock's servo state and puts the estimator back to acquiring.
  * group 6: cmd 0x6A set [6] = set point (0 off, 15..50), cmd 0x6B status; anything else goes on to rs_cmd.
The law is sof_servo_model.fine8_eval, integer for integer: per evaluation the d of this frame (a capture now minus the USB interrupt's SOF capture CC1) against the estimate phi. Inside the gate it moves phi
and drives a sigma-delta of 1 us stretches; outside it only feeds a shadow estimate, and 16 shadow samples that agree with each other move phi there (acquisition and a real grid move alike). An estimate more
than F8_JUMP_AT from the set point gets one computed stretch, (sp - phi) mod 125, that lands on it. Unusable SOF pairs (gap, a SOF still pending in the USB core) count and change nothing.

State: 32 bytes of dongle RAM at F8_BASE (0x23028000; no code in the image names 0x2301F000..0x23030000, the timing log ran there on hardware; out/analysis/sof_sync_research.md), behind a magic word.
`fine on` writes it; a wrong magic means v8 acts as off, and the status says so.
    +0 magic   +4 phi (Q8)   +6 shadow (Q8)   +8 acc (s32, Q8)   +12 state (1 acquire, 2 locked, 3 stretch in flight)   +13 run   +14 jump byte   +15 last d
    +16 last innovation (s16, Q8)   +18 rejects   +20 unusable SOF   +22 corrections   +24 jumps   +26 estimate moves   +28 evaluations taken over from stock   (16-bit counters, wrap)
CC5: bit 0 on (rx_servo_patch), 8..15 shift, 16..21 set point, 22..23 link-up count. `rxservo on|off` rewrites CC5 and so turns v8 off.
"""
import argparse
import hashlib
import json
import os
import random
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "work"))

import rx_abs_patch as ra  # noqa: E402
import rx_servo_patch as rs  # noqa: E402
import sof_servo_model as sm  # noqa: E402

PROFILE = "RXFINE"
TIMER = rs.TIMER
CC5 = rs.CC5
CC1, CC2 = ra.SOF_CC1, ra.SOF_CC2                     # the USB interrupt's SOF captures (RXABSSOF): latest, previous
TASK_CAPTURE0, CC0 = 0x40, 0x540
ARRIVAL, CUR, BYTE, FLAG = sm.V["arrival"], sm.V["cur"], sm.V["byte"], sm.V["flag"]
RAM_DELTA = rs.RAM_DELTA
SITE_EVAL = 0x2300215A - RAM_DELTA
EVAL_OLD = bytes.fromhex("2c4a1378")                  # ldr r2, =cur; ldrb r3, [r2]
EVAL_RET = 0x2300215E
SKIP_EXIT = 0x230021B8                                # movs r3, #0xff; strb r3, [r2]; b 0x23001E6C: stock's way out of an evaluation that does nothing
VENEER = 0x23002610                                   # ldr.w pc: the literal is SITE_START
NVIC_ISPR4 = 0xE000E210                               # IRQ 128..159 pending; +0x100 active. USBHS is IRQ 134 (SVD; the sw ISR table holds usbhs_isr at index 134)
USB_IRQ_BIT = 1 << (134 - 128)
GINTSTS, GINTSTS_SOF = 0x2F700014, 0x08              # dwc2 core (base from the device's static config 0x0E0C3CC0 + 0x10); usbhs_isr clears SOF at 0x0E0B80B8
RADIO_FREQUENCY = 0x5302C708                          # RADIO_S + FREQUENCY (SVD): read only, for hop counting
F8_BASE, F8_LEN = 0x23028000, 64                     # 0..31 the estimator (v8), 32..63 the stage measurement and adaptive set point (v9)
F8_MAGIC = 0x384E4946                                 # "FIN8"
CMD_FINE, CMD_FINE_STATUS, CMD_FINE_STATUS2 = 0x6A, 0x6B, 0x6C
SITE_ARM, ARM_TARGET = 0x0E0C1682, 0x0E0C0CF4         # dwc2 thread, IN-endpoint new-transfer path: bl dwc2_xfer_next (r0 dev, r1 the endpoint config; its address at +0x18). Hooked by RXTIMELOG on hardware
SITE_COLLECT, COLLECT_OLD = 0x0E0B817C, bytes.fromhex("63681f69")   # USB interrupt, IN-endpoint branch: ldr r3, [r4, #4]; ldr r7, [r3, #0x10]. Hooked by RXTIMELOG on hardware
DIEPINT1 = 0x2F700928                                 # dwc2 IN endpoint 1 interrupt; bit 0 XferCompl, read before the driver clears it
TASK_CAPTURE4, CC4 = 0x50, 0x550                      # free since v8
O9_PQ, O9_CQ, O9_AD, O9_TGT, O9_ARM, O9_COLL, O9_BIG, O9_UPD, O9_MEAS, O9_HIST = 32, 36, 40, 41, 42, 44, 46, 48, 50, 52
DEFAULT_SP = 30                                       # on from power-up: v8 with the adaptive set point starting here (it walks to the measured target)
USER_OFF = 1 << 1                                     # CC5 bit 1: `fine off` since power-up; the default is not applied again until a power cycle (CC5 resets)
O_MAGIC, O_PHI, O_SHADOW, O_ACC, O_STATE, O_RUN, O_JUMP, O_LASTD, O_LASTE = 0, 4, 6, 8, 12, 13, 14, 15, 16
O_REJ, O_SOF, O_CORR, O_NJUMP, O_MOVE, O_BYPASS = 18, 20, 22, 24, 26, 28
ST_LEN = 45                                           # status (0x6B): [6] set point, [7] magic ok, [8..40) block 0..31, [40] link-ups, [41] channel, [42] byte, [43] pending flag; status2 (0x6C): [8..40) block 32..63
BROKEN = ("magic", "rate", "pending", "gate", "agree", "alpha", "jumpat", "round", "busy", "law", "window", "bypass", "link", "setinit", "status", "corrbusy", "bound", "shadow", "nsof",
          "ep", "big", "up", "every", "ceil", "margin", "adapt", "cq", "xfer", "status2", "adinit", "gate9", "fold", "meinit", "defsp", "deflag", "offbit", "dead")


def tail_lines(broken=None):
    b = broken
    i = rs.imm
    P, Q = sm.F8_PER, sm.F8_Q
    gate = sm.F8_GATE + (Q if b == "gate" else 0)
    jat = sm.F8_JUMP_AT * Q + (Q if b == "jumpat" else 0)
    win = sm.FINE_WINDOW * Q + (Q if b == "window" else 0)
    T = sm.F8_T - (Q if b == "law" else 0)
    agree = sm.F8_AGREE - (1 if b == "agree" else 0)
    n = [0]

    def lab():
        n[0] += 1
        return f"rf8_{n[0]}"

    def wrap(r, t="ip"):                              # r into [-P/2, P/2): sof_servo_model.f8_wrap for |r| < 1.5 P
        a, c, e = lab(), lab(), lab()
        return [f"movw {t}, #{P // 2}", f"{a}:", f"cmp {r}, {t}", f"blt {c}", f"sub.w {r}, {r}, #{P}", f"b {a}", f"{c}:", f"cmn {r}, {t}", f"bge {e}", f"add.w {r}, {r}, #{P}", f"b {c}", f"{e}:"]

    def modp(r):                                      # r into [0, P) for r in [-P, 2P)
        return [f"cmp {r}, #0", "it lt", f"addlt.w {r}, {r}, #{P}", f"cmp.w {r}, #{P}", "it ge", f"subge.w {r}, {r}, #{P}"]

    def inc(off, t="r3"):
        return [f"ldrh {t}, [r7, #{off}]", f"adds {t}, #1", f"strh {t}, [r7, #{off}]"]

    def outside(r, limit, target):                    # |r| > limit -> target
        return [f"cmp.w {r}, #{limit}", f"bgt {target}", f"cmn.w {r}, #{limit}", f"blt {target}"]

    return [
        # the veneer's callers: the evaluation entry (radio interrupt), else link-up. ip is free at both
        "rf_entry:", *i("ip", EVAL_RET | 1), "cmp lr, ip", "beq rf_eval",
        *i("r3", TIMER), f"ldr.w r0, [r3, #{CC5:#x}]", "ubfx ip, r0, #22, #2", "add ip, ip, #1", "bfi r0, ip, #22, #2", f"str.w r0, [r3, #{CC5:#x}]",
        # on by default: the first link-up after power-up with no set point and no `fine off` sets v8 up adaptive (the block, then the set point); then as any link-up with v8 set
        "tst r0, #0x3f0000", "bne rf_hs", f"tst r0, #{USER_OFF}", "nop" if b == "deflag" else "bne rf_gate",
        *i("ip", F8_BASE), *i("r0", F8_MAGIC), "str.w r0, [ip]", "movs r0, #0", *[f"str.w r0, [ip, #{o}]" for o in range(4, F8_LEN, 4)], "movs r0, #1", f"strb.w r0, [ip, #{O_STATE}]",
        "rf_dad:", "movs r0, #1", f"strb.w r0, [ip, #{O9_AD}]", *i("r0", sm.F9_P0), f"str.w r0, [ip, #{O9_PQ}]", *i("r0", sm.F9_C0), f"str.w r0, [ip, #{O9_CQ}]",     # rf_dad, rf_dsp: patched by `variant` (ko1 install --fine-setpoint)
        f"ldr.w r0, [r3, #{CC5:#x}]", "rf_dsp:", f"mov.w ip, #{DEFAULT_SP + (1 if b == 'defsp' else 0)}", "bfi r0, ip, #16, #6", f"str.w r0, [r3, #{CC5:#x}]",
        "rf_hs:", "movs r0, #0", *i("r3", rs.STATE), "strb r0, [r3]", *i("r3", rs.PENDING), "strb r0, [r3]", *i("r3", rs.HITS), "strb r0, [r3]",
        *i("r3", F8_BASE), "ldr r0, [r3]", *i("ip", F8_MAGIC), "cmp r0, ip", "bne rf_gate", "movs r0, #1", "nop" if b == "link" else f"strb r0, [r3, #{O_STATE}]",
        "movs r0, #0", f"strb r0, [r3, #{O_RUN}]", f"str r0, [r3, #{O_ACC}]",
        "rf_gate:", "b.w #__RS_GATE__",
        # the evaluation: r1 (&pending) and r0 are live for stock's branches, so both are kept on the way back to stock
        "rf_eval:", "push {r0, r1, r4, r5, r6, r7, lr}",
        *i("r4", TIMER), f"ldr.w r5, [r4, #{CC5:#x}]", "ubfx r6, r5, #16, #6", "cmp r6, #0", "beq rf_ex", f"cmp r6, #{sm.FINE_SP_MAX}", "bhi rf_ex", "tst r5, #0xff00", "bne rf_ex",
        *i("ip", rs.RATE), "ldrb.w ip, [ip]", f"cmp.w ip, #{sm.FINE_RATES[0]:#x}", "beq rf_r4", f"cmp.w ip, #{sm.FINE_RATES[1]:#x}", "nop" if b == "rate" else "bne rf_ex", "rf_r4:",
        *i("r7", F8_BASE), "ldr r0, [r7]", *i("ip", F8_MAGIC), "cmp r0, ip", "nop" if b == "magic" else "bne rf_ex",
        *inc(O_BYPASS, "r0"),
        "movs r0, #1", f"str.w r0, [r4, #{TASK_CAPTURE0:#x}]", f"ldr.w r0, [r4, #{CC0:#x}]", "uxtb r0, r0", *i("ip", ARRIVAL), "strb.w r0, [ip]",
        f"ldr.w r1, [r4, #{CC1:#x}]", f"ldr.w r2, [r4, #{CC2:#x}]", "uxtb r1, r1", "uxtb r2, r2", *i("ip", CUR), "strb.w r1, [ip]", "strb r2, [ip, #-1]",
        "subs r2, r1, r2", "bpl rf8_g", "adds r2, #250", "rf8_g:",                                       # r2 = gap of the SOF pair
        "cmp r0, r1", "it lo", "sublo r0, r0, #6", "subs r0, r0, r1", "uxtb r0, r0",                      # r0 = d, stock's byte arithmetic
        # a computed stretch in flight: wait for the mouse's ack (stock's ack path clears the flag), then the grid moved by the byte
        f"ldrb r3, [r7, #{O_STATE}]", "cmp r3, #3", "bne rf8_nj", *i("ip", FLAG), "ldrb.w ip, [ip]", "cmp.w ip, #0", "bne rf8_out",
        f"ldrb r3, [r7, #{O_JUMP}]", f"ldrh r1, [r7, #{O_PHI}]", "add.w r1, r1, r3, lsl #8", *modp("r1"), f"strh r1, [r7, #{O_PHI}]",
        "movs r3, #2", f"strb r3, [r7, #{O_STATE}]", "movs r3, #0", f"strb r3, [r7, #{O_RUN}]", f"str r3, [r7, #{O_ACC}]",
        # usable sample: the SOF pair 120..130 apart, the newest SOF not still pending in the USB core, d <= 124
        "rf8_nj:", "subs r3, r2, #120", "cmp r3, #10", "bhi rf8_inv",
        *i("ip", NVIC_ISPR4), "ldr.w r3, [ip]", "ldr.w ip, [ip, #0x100]", "orr r3, r3, ip", f"tst r3, #{USB_IRQ_BIT:#x}", "beq rf8_np",
        *i("ip", GINTSTS), "ldr.w r3, [ip]", f"tst r3, #{GINTSTS_SOF:#x}", "nop" if b == "pending" else "bne rf8_inv", "rf8_np:",
        f"cmp r0, #{sm.D_MAX}", "bls rf8_val",
        "rf8_inv:", *([] if b == "nsof" else inc(O_SOF)), "b rf8_out",
        "rf8_val:", f"strb r0, [r7, #{O_LASTD}]", "lsls r5, r0, #8",
        f"ldrh r3, [r7, #{O_PHI}]", "subs r3, r5, r3", *wrap("r3"), f"strh r3, [r7, #{O_LASTE}]",            # r3 = e
        f"ldrb r2, [r7, #{O_STATE}]", "cmp r2, #1", "beq rf8_sh", *outside("r3", gate, "rf8_sh"), "b rf8_lk",
        # outside the estimate (or none yet): only the shadow learns; 16 in agreement move the estimate there
        "rf8_sh:", "cmp r2, #2", "bne rf8_s0", *inc(O_REJ, "r2"), "rf8_s0:",
        f"ldrh r1, [r7, #{O_SHADOW}]", "subs r1, r5, r1", *wrap("r1"), f"ldrb r2, [r7, #{O_RUN}]", "cmp r2, #0", "beq rf8_rs", *outside("r1", gate, "rf8_rs"),
        f"ldrh r3, [r7, #{O_SHADOW}]", "add.w r3, r3, r1, asr #3" if b == "shadow" else "add.w r3, r3, r1, asr #2", *modp("r3"), f"strh r3, [r7, #{O_SHADOW}]", "adds r2, #1", "b rf8_ck",
        "rf8_rs:", f"strh r5, [r7, #{O_SHADOW}]", "movs r2, #1",
        "rf8_ck:", f"strb r2, [r7, #{O_RUN}]", f"cmp r2, #{agree}", "blo rf8_out",
        f"ldrh r1, [r7, #{O_SHADOW}]", f"strh r1, [r7, #{O_PHI}]", "movs r3, #0", f"strb r3, [r7, #{O_RUN}]", f"str r3, [r7, #{O_ACC}]", "movs r3, #2", f"strb r3, [r7, #{O_STATE}]", *inc(O_MOVE),
        "lsls r2, r6, #8", "subs r2, r1, r2", *wrap("r2"), *outside("r2", jat, "rf8_jp"), "b rf8_out",
        # locked, inside the gate: move the estimate, then the law on sp - phi
        "rf8_lk:", "movs r2, #0", f"strb r2, [r7, #{O_RUN}]", f"ldrh r1, [r7, #{O_PHI}]", "add.w r1, r1, r3, asr #2" if b == "alpha" else "add.w r1, r1, r3, asr #3", *modp("r1"), f"strh r1, [r7, #{O_PHI}]",
        "lsls r2, r6, #8", "subs r2, r2, r1", *wrap("r2"), *outside("r2", jat, "rf8_jp"),
        f"cmn.w r2, #{win}", "bge rf8_ac", "movs r2, #0", f"str r2, [r7, #{O_ACC}]", "b rf8_out",
        "rf8_ac:", f"cmp.w r2, #{sm.F8_E_HI}", "ble rf8_c1", f"mov.w r2, #{sm.F8_E_HI}", "rf8_c1:", f"cmn.w r2, #{-sm.F8_E_LO}", "bge rf8_c2", *i("r2", sm.F8_E_LO & 0xFFFFFFFF), "rf8_c2:",
        f"ldr r1, [r7, #{O_ACC}]", "add r1, r2", f"cmn.w r1, #{sm.F8_T}", "bge rf8_c3", *i("r1", (-sm.F8_T) & 0xFFFFFFFF), "rf8_c3:",
        *([] if b == "bound" else [f"cmp.w r1, #{2 * sm.F8_T}", "ble rf8_c4", f"mov.w r1, #{2 * sm.F8_T}", "rf8_c4:"]),
        f"cmp.w r1, #{T}", "blt rf8_st", *i("ip", FLAG), "ldrb.w r3, [ip]", "cmp r3, #0", "nop" if b == "corrbusy" else "bne rf8_st",
        f"sub.w r1, r1, #{T}", f"movs r3, #{sm.FINE_BYTE}", "strb r3, [ip, #-1]", "movs r3, #1", "strb r3, [ip]", *inc(O_CORR),
        "rf8_st:", f"str r1, [r7, #{O_ACC}]", "b rf8_out",
        # one computed stretch onto the set point: (sp - phi) mod 125, rounded; only with the flag free
        "rf8_jp:", *i("ip", FLAG), "ldrb.w r3, [ip]", "cmp r3, #0", "nop" if b == "busy" else "bne rf8_out",
        f"ldrh r1, [r7, #{O_PHI}]", "lsls r2, r6, #8", "subs r2, r2, r1", "it mi", f"addmi.w r2, r2, #{P}", f"adds r2, #{0 if b == 'round' else Q // 2}", "lsrs r2, r2, #8",
        "cmp r2, #125", "it eq", "moveq r2, #0", "cmp r2, #0", "beq rf8_out",
        f"strb r2, [r7, #{O_JUMP}]", "movs r3, #3", f"strb r3, [r7, #{O_STATE}]", "strb r2, [ip, #-1]", "movs r3, #1", "strb r3, [ip]", *inc(O_NJUMP),
        "rf8_out:", "pop {r0, r1, r4, r5, r6, r7, lr}", *i("r2", CUR), *(["ldrb r3, [r2]", "bx lr"] if b == "bypass" else [*i("ip", SKIP_EXIT | 1), "bx ip"]),
        "rf_ex:", "pop {r0, r1, r4, r5, r6, r7, lr}", *i("r2", CUR), "ldrb r3, [r2]", "bx lr",
        # protocol thread, group 6
        "rf_cmd:", *i("r2", rs.REPLY), "ldrb r3, [r2, #5]", f"cmp r3, #{CMD_FINE:#x}", "beq rf_set", f"cmp r3, #{CMD_FINE_STATUS:#x}", "beq rf_stat", f"cmp r3, #{CMD_FINE_STATUS2:#x}", "beq rf_st2", "rf_rs:", "b.w #__RS_CMD__",
        "rf_set:", "ldrb r0, [r2, #6]", f"cmp r0, #{sm.FINE_SP_MAX}", "bhi rf_bad", *i("r3", TIMER), f"ldr.w r1, [r3, #{CC5:#x}]", "cmp r0, #0", "beq rf_ok", f"cmp r0, #{sm.FINE_SP_MIN}", "blo rf_bad",
        "tst r1, #0xff00", "bne rf_bad",
        *i("ip", F8_BASE), *i("r2", F8_MAGIC), "nop" if b == "setinit" else "str.w r2, [ip]", "movs r2, #0", *[f"str.w r2, [ip, #{o}]" for o in range(4, F8_LEN, 4)], "movs r2, #1", f"strb.w r2, [ip, #{O_STATE}]",
        *i("r2", sm.F9_P0), f"str.w r2, [ip, #{O9_PQ}]", *i("r2", sm.F9_C0), f"str.w r2, [ip, #{O9_CQ}]",
        *i("r2", rs.REPLY), "ldrb r2, [r2, #7]", "and r2, r2, #1", "nop" if b == "adinit" else f"strb.w r2, [ip, #{O9_AD}]",
        *i("r2", rs.REPLY), "ldrb r2, [r2, #8]", "and r2, r2, #1", "nop" if b == "meinit" else f"strb.w r2, [ip, #{O9_MEAS}]",
        "rf_ok:", "bfi r1, r0, #16, #6", "cmp r0, #0", "ite eq", f"orreq r1, r1, #{USER_OFF}" if b != "offbit" else "moveq r1, r1", f"bicne r1, r1, #{USER_OFF}", f"str.w r1, [r3, #{CC5:#x}]", "bx lr",
        "rf_bad:", "movs r3, #0xa3", "strb r3, [r2]", "bx lr",
        "rf_stat:", *i("r3", TIMER), f"ldr.w r1, [r3, #{CC5:#x}]", "ubfx r0, r1, #16, #6", "strb r0, [r2, #6]", "ubfx r0, r1, #22, #2", "strb r0, [r2, #40]", "ubfx r0, r1, #1, #1", "strb r0, [r2, #44]",
        *i("r1", F8_BASE), "ldr r0, [r1]", *i("ip", F8_MAGIC), "cmp r0, ip", "ite eq", "moveq r0, #1", "movne r0, #0", "strb r0, [r2, #7]",
        "movs r3, #0", "rf_sl:", "ldrb r0, [r1, r3]", "add.w ip, r2, r3", "nop" if b == "status" else "strb.w r0, [ip, #8]", "adds r3, #1", "cmp r3, #32", "blo rf_sl",           # block 0..31 only: the reply is 64 bytes (0x6C has the rest)
        *i("r1", RADIO_FREQUENCY), "ldr r0, [r1]", "strb r0, [r2, #41]", *i("r1", BYTE), "ldrb r0, [r1]", "strb r0, [r2, #42]", "ldrb r0, [r1, #1]", "strb r0, [r2, #43]", "bx lr",
        "rf_st2:", *i("r1", F8_BASE + 32), "movs r3, #0", "rf_sl2:", "ldrb r0, [r1, r3]", "add.w ip, r2, r3", "nop" if b == "status2" else "strb.w r0, [ip, #8]", "adds r3, #1", "cmp r3, #32", "blo rf_sl2", "bx lr",
        # v9, dwc2 thread: the endpoint is armed, the report can be collected from now. One processing sample P = now - the frame's evaluation capture (the mouse's endpoint only), its p99.9 tracked,
        # a histogram, and every F9_EVERY samples the set point stepped by 1 us toward 125 + poll - P(99.9 %) - margin, clamped per rate (adaptive mode, v8 on). Then the call it replaced.
        "rf_arm:", "push {r0, r1, r4, r5, r6, r7, lr}", *i("r7", F8_BASE), "ldr r2, [r7]", *i("ip", F8_MAGIC), "cmp r2, ip", "bne rf9_ax",
        f"ldrb r2, [r7, #{O9_AD}]", f"ldrb r3, [r7, #{O9_MEAS}]", "orrs r2, r3", "nop" if b == "gate9" else "beq rf9_ax",          # measurement is opt-in: nothing else runs on the report path without it
        f"ldrb r2, [r1, #{sm.F9_ADDR_OFF}]", f"cmp r2, #{sm.F9_EP:#x}", "nop" if b == "ep" else "bne rf9_ax",
        *i("r4", TIMER), "movs r2, #1", "cpsid i", f"str.w r2, [r4, #{TASK_CAPTURE4:#x}]", f"ldr.w r5, [r4, #{CC4:#x}]", "cpsie i",
        "uxtb r5, r5", *i("ip", ARRIVAL), "ldrb.w r6, [ip]", "subs r5, r5, r6", "it mi", "addmi r5, #250",
        "cmp r5, #125", "nop" if b == "big" else "blo rf9_ok", *inc(O9_BIG), "b rf9_ax",
        "rf9_ok:", *inc(O9_ARM), "movs r2, #0", *[x for e in sm.F9_BINS for x in (f"cmp r5, #{e}", "it hs", "addhs r2, #1")],
        "add.w r2, r7, r2, lsl #1", f"ldrh r3, [r2, #{O9_HIST}]", "adds r3, #1", f"strh r3, [r2, #{O9_HIST}]",
        f"ldr r2, [r7, #{O9_PQ}]", "lsls r3, r5, #16", "cmp r3, r2", "bls rf9_dn", f"add.w r2, r2, #{sm.F9_UP * (2 if b == 'up' else 1)}", f"mov.w r3, #{125 << 16}", "cmp r2, r3", "it hi", "movhi r2, r3", "b rf9_st",
        "rf9_dn:", f"subs r2, #{sm.F9_DOWN}", "it mi", "movmi r2, #0",
        "rf9_st:", f"str r2, [r7, #{O9_PQ}]",
        f"ldrh r3, [r7, #{O9_UPD}]", "adds r3, #1", f"cmp.w r3, #{sm.F9_EVERY - (1 if b == 'every' else 0)}", "bhs rf9_step", f"strh r3, [r7, #{O9_UPD}]", "b rf9_ax",
        "rf9_step:", "movs r3, #0", f"strh r3, [r7, #{O9_UPD}]",
        f"ldr r3, [r7, #{O9_CQ}]", "asrs r3, r3, #16", "adds r3, #125", "sub.w r3, r3, r2, lsr #16", f"subs r3, #{sm.F9_MARGIN + (1 if b == 'margin' else 0)}",
        *i("ip", rs.RATE), "ldrb.w ip, [ip]", f"movs r6, #{sm.FINE_SP_MIN}", "cmp.w ip, #0x40", "it eq", f"moveq r6, #{sm.F9_CEIL[0x40]}", "cmp.w ip, #0x80", "it eq", f"moveq r6, #{sm.F9_CEIL[0x40] if b == 'ceil' else sm.F9_CEIL[0x80]}",
        "cmp r3, r6", "it gt", "movgt r3, r6", f"cmp r3, #{sm.FINE_SP_MIN}", "it lt", f"movlt r3, #{sm.FINE_SP_MIN}", f"strb r3, [r7, #{O9_TGT}]",
        f"ldrb r2, [r7, #{O9_AD}]", "cmp r2, #0", "nop" if b == "adapt" else "beq rf9_ax", "cmp.w ip, #0x40", "beq rf9_ad", "cmp.w ip, #0x80", "bne rf9_ax",
        "rf9_ad:", "cpsid i", f"ldr.w r5, [r4, #{CC5:#x}]", "ubfx r2, r5, #16, #6", "cmp r2, #0", "beq rf9_ae", "sub.w ip, r3, r2", f"cmp.w ip, #{1 if b == 'dead' else sm.F9_DEAD}", "it ge", "addge r2, #1", f"cmn.w ip, #{sm.F9_DEAD}", "it le", "suble r2, #1",
        "bfi r5, r2, #16, #6", f"str.w r5, [r4, #{CC5:#x}]", "rf9_ae:", "cpsie i",
        "rf9_ax:", "pop {r0, r1, r4, r5, r6, r7, lr}", *i("ip", ARM_TARGET | 1), "bx ip",
        # v9, USB interrupt IN branch: the host took the mouse's report (IN endpoint 1 XferCompl): where in the microframe it polled, against the latest SOF capture; a median. Then the two displaced loads.
        "rf_coll:", "push {r0, r1, r2, r5, r6, ip, lr}", *i("r6", F8_BASE), "ldr r0, [r6]", *i("ip", F8_MAGIC), "cmp r0, ip", "bne rf9_cx",
        f"ldrb r0, [r6, #{O9_AD}]", f"ldrb r1, [r6, #{O9_MEAS}]", "orrs r0, r1", "beq rf9_cx",
        *i("ip", DIEPINT1), "ldr.w r0, [ip]", "tst r0, #1", "nop" if b == "xfer" else "beq rf9_cx",
        *i("r5", TIMER), "movs r0, #1", f"str.w r0, [r5, #{TASK_CAPTURE4:#x}]", f"ldr.w r0, [r5, #{CC4:#x}]", f"ldr.w r1, [r5, #{CC1:#x}]", "uxtb r0, r0", "uxtb r1, r1",      # low bytes, as v8: the upper bits are not the count on hardware
        "subs r0, r0, r1", "it mi", "addmi r0, #250", "cmp r0, #125", "it hs", "subhs r0, #125", "cmp r0, #62", *([] if b == "fold" else ["it gt", "subgt r0, #125"]),
        f"ldrh r1, [r6, #{O9_COLL}]", "adds r1, #1", f"strh r1, [r6, #{O9_COLL}]",
        f"ldr r1, [r6, #{O9_CQ}]", "lsls r0, r0, #16", "cmp r0, r1", "beq rf9_cs", "bgt rf9_cu" if b != "cq" else "blt rf9_cu", f"sub.w r1, r1, #{sm.F9_MED}", "b rf9_cs",
        "rf9_cu:", f"add.w r1, r1, #{sm.F9_MED}", "rf9_cs:", f"str r1, [r6, #{O9_CQ}]",
        "rf9_cx:", "pop {r0, r1, r2, r5, r6, ip, lr}", "ldr r3, [r4, #4]", "ldr r7, [r3, #0x10]", "bx lr",
    ]


def name(default_on):
    return PROFILE if default_on else PROFILE + "OFF"


def stored(default_on=True):
    p = os.path.join(HERE, f"patch_spec_{name(default_on)}_RAD.json")
    return json.load(open(p)) if os.path.exists(p) else None


def rs_parts(default_on):
    code, labels = rs.assemble(default_on=default_on)
    return rs.tail_addr() + len(code), labels


def b_w_bytes(src, dst):
    """Thumb-2 B.W (T4) from src to dst: BL's encoding with bit 14 of the second halfword clear."""
    b = ra.bl_bytes(src, dst)
    return b[:2] + struct.pack("<H", struct.unpack("<H", b[2:])[0] & ~0x4000)


def assemble(default_on=True, broken=None, fresh=False):
    spec = None if broken or fresh else stored(default_on)
    if spec and spec.get("version") == 8:
        return bytes.fromhex(spec["tail"]["bytes"]), {k: int(v, 16) for k, v in spec["labels"].items()}
    base, rl = rs_parts(default_on)
    lines = [x.replace("__RS_GATE__", hex(rl["rs_gate"])).replace("__RS_CMD__", hex(rl["rs_cmd"])) for x in tail_lines(broken)]
    code = ra.asm(lines, base)
    labels = {l[:-1]: base + rs.tl._prefix_len(code, base, sum(1 for x in lines[:k] if not x.endswith(":"))) for k, l in enumerate(lines) if l.endswith(":")}
    # the two exits into RXSERVO's tail: keystone encodes `b.w #absolute` 2 bytes off at some alignments, so they are encoded by hand at their labels; same size, same labels
    exits = {"rf_gate": rl["rs_gate"], "rf_rs": rl["rs_cmd"]}
    fixed = []
    for k, x in enumerate(lines):
        prev = lines[k - 1][:-1] if k and lines[k - 1].endswith(":") else None
        if x.startswith("b.w #") and prev in exits:
            hw = b_w_bytes(labels[prev], exits[prev])
            fixed += [f".short {int.from_bytes(hw[:2], 'little'):#x}", f".short {int.from_bytes(hw[2:], 'little'):#x}"]
        else:
            fixed.append(x)
    return ra.asm(fixed, base), labels


def build(stock, broken=None, fresh=False, default_on=True):
    img = bytearray(rs.build(stock, default_on=default_on)[0])
    b = ra.IMAGE_BASE
    code, labels = assemble(default_on, broken, fresh)
    rl = rs_parts(default_on)[1]
    base = rs_parts(default_on)[0]
    if base + len(code) > ra.CAVE_END:
        sys.exit("the tail overflows its page")
    edits = []

    def edit(addr, old, new, why):
        o = addr - b
        if bytes(img[o:o + len(old)]) != old:
            sys.exit(f"edit site {addr:#x} holds {bytes(img[o:o + len(old)]).hex()}, expected {old.hex()}")
        img[o:o + len(new)] = new
        edits.append({"address": f"0x{addr:08X}", "expected_old_bytes": old.hex(), "new_bytes": new.hex(), "reason": why})

    edit(SITE_EVAL, EVAL_OLD, ra.bl_bytes(SITE_EVAL + RAM_DELTA, VENEER), "evaluation entry: with v8 set rf_eval does the whole evaluation; otherwise the two instructions this replaces")
    edit(rs.SITE_START, struct.pack("<I", rl["rs_gate"] | 1), struct.pack("<I", labels["rf_entry"] | 1), "veneer literal: rf_entry, by lr the evaluation or link-up")
    edit(rs.SITE_CMD, ra.bl_bytes(rs.SITE_CMD, rl["rs_cmd"]), ra.bl_bytes(rs.SITE_CMD, labels["rf_cmd"]), "protocol thread, group 6: the v8 commands first")
    edit(SITE_ARM, ra.bl_bytes(SITE_ARM, ARM_TARGET), ra.bl_bytes(SITE_ARM, labels["rf_arm"]), "dwc2 thread, IN endpoint armed: the processing sample, then dwc2_xfer_next")
    edit(SITE_COLLECT, COLLECT_OLD, ra.bl_bytes(SITE_COLLECT, labels["rf_coll"]), "USB interrupt, IN branch: the poll position, then the two displaced loads")
    img += code
    return bytes(img), edits, code, labels


def spec_for(stock, default_on=True):
    img, edits, code, labels = build(stock, fresh=True, default_on=default_on)
    return {"profile": name(default_on) + "_RAD", "version": 8, "default_on": default_on, "fine_default": f"adaptive from set point {DEFAULT_SP} at the first link-up after power-up, until `fine off`", "image_base": f"0x{ra.IMAGE_BASE:08X}", "stock_sha256": ra.STOCK_SHA,
            "base": rs.name(default_on), "edits_over_base": edits, "ram": {"address": f"0x{F8_BASE:08X}", "length": F8_LEN, "magic": f"0x{F8_MAGIC:08X}"},
            "tail": {"address": f"0x{rs_parts(default_on)[0]:08X}", "bytes": code.hex(), "length": len(code)}, "image_sha256": hashlib.sha256(img).hexdigest(), "image_length": len(img),
            "labels": {k: hex(v) for k, v in labels.items()}}


def load(path):
    import ko1_flash
    return ko1_flash.load_hex(path)[1]


def setting(sp=0, shift=0, on=True, default_on=True, links=0):
    return (int(on) ^ int(default_on)) | shift << 8 | sp << 16 | links << 22


def pack(f, magic=F8_MAGIC, s9=None):
    s9 = s9 or sm.Stats9()
    return (struct.pack("<IHHiBBBBhHHHHHHH", magic, f.phi, f.shadow, f.acc, f.state, f.run, f.jump, f.last_d, f.last_e, f.n_rej, f.n_sof, f.n_corr, f.n_jump, f.n_move, f.n_bypass, 0)
            + pack9(s9))


def pack9(s9):
    return struct.pack("<IiBBHHHHBB6H", s9.pq, s9.cq, s9.adaptive, s9.target, s9.n_arm, s9.n_coll, s9.n_big, s9.upd, s9.measure, 0, *s9.hist)


def unpack9(raw):
    v = struct.unpack("<IiBBHHHHBB6H", raw)
    return sm.Stats9(pq=v[0], cq=v[1], adaptive=v[2], target=v[3], n_arm=v[4], n_coll=v[5], n_big=v[6], upd=v[7], measure=v[8], hist=tuple(v[10:16]))


def unpack(raw, sp, rate, shift=0):
    v = struct.unpack("<IHHiBBBBhHHHHHHH", raw[:32])
    return sm.Fine8(sp=sp, rate=rate, shift=shift, phi=v[1], shadow=v[2], acc=v[3], state=v[4], run=v[5], jump=v[6], last_d=v[7], last_e=v[8], n_rej=v[9], n_sof=v[10], n_corr=v[11],
                    n_jump=v[12], n_move=v[13], n_bypass=v[14]), v[0]


F8_FIELDS = ("phi", "shadow", "acc", "state", "run", "jump", "last_d", "last_e", "n_rej", "n_sof", "n_corr", "n_jump", "n_move", "n_bypass")


def f8_same(a, b):
    return all(getattr(a, k) == getattr(b, k) for k in F8_FIELDS)


def f8_diff(a, b):
    return {k: (getattr(a, k), getattr(b, k)) for k in F8_FIELDS if getattr(a, k) != getattr(b, k)}


class Rig:
    """The real image; each frame goes through the real radio interrupt from its entry."""

    def __init__(self, img, labels, default_on=True):
        self.e = rs.Emu(img, {**labels, "rs_cmd": labels["rf_cmd"]}, guard=False)       # commands enter where the patched bl goes
        self.d, self.uc, self.l = self.e.d, self.e.uc, labels
        self.default_on = default_on
        self.via_active = False                       # a pending SOF interrupt shown as active (preempted) instead of pending
        for page in (NVIC_ISPR4 & ~0xFFF, GINTSTS & ~0xFFF):
            try:
                self.uc.mem_map(page, 0x1000)
            except Exception:
                pass

    def ram(self, f=None, magic=F8_MAGIC, s9=None):
        if f is None:
            return bytes(self.uc.mem_read(F8_BASE, F8_LEN))
        self.uc.mem_write(F8_BASE, pack(f, magic, s9))

    def frame(self, g, f, magic=F8_MAGIC, links=0):
        """g carries the expected state before the frame (g.fine8 the estimator); returns (stock state after, Fine8 after, magic after, ACK bytes)."""
        c = g.fine8
        self.d.b(rs.RATE, c.rate)
        self.d.w(TIMER + CC5, setting(c.sp, c.shift, default_on=self.default_on, links=links))
        self.ram(c, magic)
        self.d.w(TIMER + CC1, g.sof.cur if f.cc1 is None else f.cc1)
        self.d.w(TIMER + CC2, g.sof.prev if f.cc2 is None else f.cc2)
        self.d.w(NVIC_ISPR4, USB_IRQ_BIT if f.usb_pending and not self.via_active else 0)
        self.d.w(NVIC_ISPR4 + 0x100, USB_IRQ_BIT if f.usb_pending and self.via_active else 0)
        self.d.w(GINTSTS, GINTSTS_SOF if f.usb_sof else 0)
        h = sm.Dongle(**{k: getattr(g, k) for k in ("arrival", "hits", "byte", "flag", "seq_down", "seq_up", "linked", "miss", "retry", "retry_max")}, sof=sm.replace(g.sof))
        buf = self.d.end(h, f)
        got, mg = unpack(self.ram(), c.sp, c.rate, c.shift)
        return h, got, mg, buf


def rand_f8(rng, sp, rate):
    st = rng.choice((sm.F8_ACQ, sm.F8_LOCK, sm.F8_LOCK, sm.F8_JUMP))
    return sm.Fine8(sp=sp, rate=rate, state=st, phi=rng.randrange(sm.F8_PER), shadow=rng.randrange(sm.F8_PER), acc=rng.randrange(-sm.F8_T, 2 * sm.F8_T + 1), run=rng.randrange(sm.F8_AGREE),
                    jump=rng.randrange(1, 125), last_d=rng.randrange(125), last_e=rng.randrange(-16000, 16000), n_rej=rng.choice((0, 0xFFFF, 7)), n_sof=rng.choice((0, 0xFFFF, 3)),
                    n_corr=rng.choice((0, 0xFFFF)), n_jump=rng.choice((0, 0xFFFF)), n_move=rng.choice((0, 0xFFFF)), n_bypass=rng.choice((0, 0xFFFF, 12)))


def near_phi(rng, f, d):
    """Put phi (and the shadow) where d lands inside, at, or just outside the gate and the jump band, so every branch is reached."""
    for k in ("phi", "shadow"):
        if rng.random() < 0.7:
            off = rng.choice((0, 1, -1, sm.F8_GATE, sm.F8_GATE + 1, -sm.F8_GATE, -sm.F8_GATE - 1, rng.randrange(-4000, 4000)))
            setattr(f, k, (d * sm.F8_Q - off) % sm.F8_PER)
    if rng.random() < 0.3:
        f.phi = (f.sp * sm.F8_Q + rng.choice((0, 1, -1, sm.F8_JUMP_AT * sm.F8_Q, sm.F8_JUMP_AT * sm.F8_Q + 1, -sm.F8_JUMP_AT * sm.F8_Q, -sm.F8_JUMP_AT * sm.F8_Q - 1,
                                              -sm.FINE_WINDOW * sm.F8_Q, -sm.FINE_WINDOW * sm.F8_Q - 1))) % sm.F8_PER
    if rng.random() < 0.3:
        f.run = rng.choice((0, sm.F8_AGREE - 1, sm.F8_AGREE - 2))
    if rng.random() < 0.3:
        f.acc = rng.choice((sm.F8_T - 1, sm.F8_T, sm.F8_T + 1, -sm.F8_T, 2 * sm.F8_T, 2 * sm.F8_T - 100))


def check(args, img, verbose=True):
    fails = []
    F = fails.append
    default_on = not getattr(args, "off", False)
    st_ = stored(default_on)
    code, labels = assemble(default_on, fresh=st_ is None or st_.get("version") != 8)
    labels = getattr(args, "labels", labels)
    n = 0
    # 0. RXSERVO everywhere outside the three sites; every tail branch lands on a label or on RXSERVO's two entries
    base = rs.build(load(args.stock), default_on=default_on)[0]
    sites = [(SITE_EVAL, 4), (rs.SITE_START, 4), (rs.SITE_CMD, 4), (SITE_ARM, 4), (SITE_COLLECT, 4)]
    for k in range(len(base)):
        if img[k] != base[k] and not any(a - ra.IMAGE_BASE <= k < a - ra.IMAGE_BASE + w for a, w in sites):
            F(f"differs from the base outside the sites at {ra.IMAGE_BASE + k:#x}")
            break
    rl = rs_parts(default_on)[1]
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
    tail = rs_parts(default_on)[0]
    for ins in Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS).disasm(img[tail - ra.IMAGE_BASE:], tail):
        if ins.mnemonic.rstrip(".w").startswith(("b", "cb")) and "#" in ins.op_str and not ins.mnemonic.startswith(("bic", "bfc", "bfi", "bx", "blx")):      # (bicne & co. are not branches)
            t = int(ins.op_str.split("#")[1], 16)
            if t not in labels.values() and t not in (rl["rs_gate"], rl["rs_cmd"]):          # (rf_arm's tail call and the SKIP exit go through bx ip)
                F(f"branch at {ins.address:#x} to {t:#x}")
    rig = Rig(img, labels, default_on)
    d = rig.d
    # 1. v8 off (set point 0): the whole d grid is stock's, and the RAM block is not touched
    d.w(TIMER + CC5, setting(0, default_on=default_on))
    junk = bytes(range(7, 7 + F8_LEN))
    rig.uc.mem_write(F8_BASE, junk)
    n += sm.check_grid_d(d, fails)
    if rig.ram() != junk:
        F("v8 off still wrote its RAM")
    # 2. the law, model against the real interrupt: random states with phi placed around every boundary, every usable/unusable sample class, both rates and the off rates, the ack path
    rng = random.Random(8)
    for it in range(getattr(args, "cases", 20000)):
        sp = rng.choice((15, 26, 30, 50))
        rate = rng.choice((0x40, 0x80, 0x80, 0x40, 0x20))
        cur = rng.randrange(250)
        prev = (cur - rng.choice((125, 125, 125, 120, 130, 119, 131, 0, 60))) % 250
        dd = rng.choice((rng.randrange(125), rng.randrange(250), 0, 124, 125, 249))
        f8 = rand_f8(rng, sp, rate)
        near_phi(rng, f8, dd if dd < 125 else 0)
        g = sm.Dongle(sof=sm.Sof(state=3, cur=rng.choice((cur, sm.SOF_INVALID)), prev=prev), hits=rng.randrange(3), flag=rng.randrange(2), seq_down=rng.randrange(2), byte=0x11, fine8=f8)
        g.arrival = rng.randrange(250)
        fr = sm.Frame(timer=(cur + dd) % 250, hdr=rng.randrange(4), cc5=rng.choice((25, 150)), cc1=cur, cc2=prev, usb_pending=rng.random() < 0.15, usb_sof=rng.random() < 0.5)
        rig.via_active = rng.random() < 0.5
        h0 = sm.replace(g, sof=sm.replace(g.sof), fine8=sm.replace(f8))
        sm.on_end(g, fr)
        h, got, mg, buf = rig.frame(h0, fr)
        n += 1
        if not sm.same(g, h) or not f8_same(g.fine8, got) or mg != F8_MAGIC:
            F(f"case {it}: sp {sp} rate {rate:#x} d {dd} state {f8.state}: stock {sm.diff(g, h)} fine8 {f8_diff(g.fine8, got)} magic {mg:#x}")
            if len(fails) > 20:
                break
        if g.flag and (buf[0], buf[2], buf[3]) != (3, 0xAA, g.byte):
            F(f"case {it}: ACK {buf.hex()} for byte {g.byte}")
    rig.via_active = False
    # 3. a wrong magic is v8 off: the evaluation is stock's, and the block is left alone
    for it in range(300):
        cur = rng.randrange(250)
        f8 = rand_f8(rng, 30, 0x40)
        g = sm.Dongle(sof=sm.Sof(state=3, cur=cur, prev=(cur - 125) % 250), hits=rng.randrange(3), flag=0, byte=0x11)
        fr = sm.Frame(timer=(cur + rng.randrange(125)) % 250, cc5=25, cc1=cur, cc2=(cur - 125) % 250)
        h0 = sm.replace(g, sof=sm.replace(g.sof), fine8=f8)
        sm.on_end(g, fr)                              # g has no fine8: stock
        h, got, mg, buf = rig.frame(h0, fr, magic=0x12345678)
        n += 1
        if not sm.same(g, h) or not f8_same(f8, got) or mg != 0x12345678:
            F(f"wrong magic {it}: {sm.diff(g, h)} {f8_diff(f8, got)}")
            break
    # 4. the computed stretch for every set point and phi (Q8 steps of 37): the byte lands within half a microsecond of the set point
    for sp in (15, 30, 50):
        for phi in range(0, sm.F8_PER, 37):
            f = sm.Fine8(sp=sp, phi=phi, state=sm.F8_LOCK)
            g = sm.Dongle()
            sm.f8_jump(f, g)
            b = g.byte if g.flag else 0
            land = ((phi / sm.F8_Q + b) - sp + 62.5) % 125 - 62.5
            n += 1
            if abs(land) > 0.5 + 1e-9 or not 0 <= b <= 124:
                F(f"jump sp {sp} phi {phi}: byte {b} lands {land:+.2f} us from the set point")
                break
    # 5. closed loop on the real interrupt beside the model, both rates, both drift signs, with grid steps: lockstep, then the hold
    for rate in sm.FINE_RATES:
        for drift, steps in ((-0.05, ()), (0.05, ()), (-0.05, ((400, 40.0), (900, -35.0)))):
            rc = Rig(img, labels, default_on)
            g = sm.Dongle(sof=sm.Sof(state=3), fine8=sm.Fine8(sp=30, rate=rate))
            h = sm.Dongle(sof=sm.Sof(state=3))
            rc.d.b(rs.RATE, rate)
            rc.d.w(TIMER + CC5, setting(30, default_on=default_on))
            rc.ram(g.fine8)
            m = sm.Mouse()
            ph, tim, seen = 70.0, 0, []
            for k in range(1500):
                for at, step in steps:
                    if k == at:
                        ph = (ph + step) % 125
                g.sof.prev, g.sof.cur = (tim - 125) % 250, sm.SOF_INVALID if k % 3 == 0 else tim
                h.sof.prev, h.sof.cur = g.sof.prev, g.sof.cur
                fr = sm.Frame(timer=(tim + int(ph)) % 250, hdr=m.seq << 1, cc5=25 if k % 10 == 0 else 150, cc1=tim, cc2=(tim - 125) % 250)
                sm.on_end(g, fr)
                rc.d.end(h, fr)
                n += 1
                got, _ = unpack(rc.ram(), 30, rate)
                if not sm.same(sm.replace(g, fine8=None), h) or not f8_same(g.fine8, got):
                    F(f"closed loop rate {rate:#x} drift {drift} step {k}: {sm.diff(g, h)} {f8_diff(g.fine8, got)}")
                    break
                step_us = 0
                if g.flag and sm.mouse_ack(m, sm.ack_header(g), sm.ack_payload(g)):
                    step_us = m.cc3 - m.period
                    sm.mouse_restore(m)
                ph = (ph + drift + step_us) % 125
                seen.append(ph)
            tailp = seen[-200:]
            lo, hi = (25, 32) if drift < 0 else (29, 46)        # fast grid: the law settles drift / gain below the set point, about 3.2 us at this 200x drift (0.3 us at the real 19 us/s); slow grid: it rises until the computed stretch (F8_JUMP_AT)
            if not all(lo <= x <= hi for x in tailp):
                F(f"closed loop rate {rate:#x} drift {drift} steps {steps}: held {min(tailp):.1f}..{max(tailp):.1f}")
    # 6. link-up: the count in CC5 22..23 (wraps); with v8 set, stock's servo state cleared and the estimator back to acquiring (magic intact only); with no set point, the power-up default
    #    (adaptive, DEFAULT_SP, the block initialised) unless `fine off` was given since power-up
    for c in sorted(sm.RATES):
        for sp, user_off in ((0, 0), (0, 1), (26, 0)):
            for magic in (F8_MAGIC, 0):
                r = Rig(img, labels, default_on)
                links = (c + sp) & 3
                r.d.w(TIMER + CC5, setting(sp, default_on=default_on, links=links) | (USER_OFF if user_off else 0))
                f8 = sm.Fine8(sp=sp, state=sm.F8_LOCK, run=5, acc=999, phi=1234)
                r.ram(f8, magic, sm.Stats9(pq=7, cq=-9, n_arm=3))
                r.d.w(TIMER + CC1, 60), r.d.w(TIMER + CC2, 185)
                r.d.b(rs.STATE, 3), r.d.b(rs.PENDING, 1), r.d.b(rs.HITS, 1)
                r.e.link_up(c)
                n += 1
                x = r.d.w(TIMER + CC5)
                default = sp == 0 and not user_off
                want_sp = DEFAULT_SP if default else sp
                if x >> 22 & 3 != (links + 1) & 3 or x >> 16 & 0x3F != want_sp or bool(x & USER_OFF) != bool(user_off):
                    F(f"link-up at {c:#x} sp {sp} off {user_off}: CC5 {x:#x}")
                got, mg = unpack(r.ram(), want_sp, 0x40)
                g9 = unpack9(r.ram()[32:])
                starts = c in (0x40, 0x80)                     # setting() puts the servo on in both variants (the CC5 bit is relative to the build's default)
                if default:
                    if mg != F8_MAGIC or g9 != sm.Stats9(adaptive=1) or (got.state, got.run, got.acc, got.phi) != (sm.F8_ACQ, 0, 0, 0) or r.d.b(rs.HITS) or r.d.b(rs.STATE) != (1 if starts else 0):
                        F(f"link-up default at {c:#x} magic {magic:#x}: magic {mg:#x} {g9} {(got.state, got.run, got.acc, got.phi)} stock state {r.d.b(rs.STATE)}")
                elif sp:
                    if r.d.b(rs.HITS) or r.d.b(rs.STATE) != (1 if starts else 0):
                        F(f"link-up at {c:#x}: stock state {r.d.b(rs.STATE)} hits {r.d.b(rs.HITS)}")
                    want = (sm.F8_ACQ, 0, 0) if magic == F8_MAGIC else (sm.F8_LOCK, 5, 999)
                    if (got.state, got.run, got.acc) != want:
                        F(f"link-up at {c:#x} magic {magic:#x}: estimator {(got.state, got.run, got.acc)} want {want}")
                elif (got.state, got.run, got.acc) != (sm.F8_LOCK, 5, 999) or g9 != sm.Stats9(pq=7, cq=-9, n_arm=3):
                    F(f"link-up at {c:#x} after fine off touched the block")          # (stock's own link-up resets its servo state; that is RXSERVO's behaviour)
    # 7. commands: set (limits, shift, the block initialised), status layout
    r = Rig(img, labels, default_on)
    for sp in (15, 26, sm.FINE_SP_MAX):
        r.d.w(TIMER + CC5, setting(0, default_on=default_on, links=2))
        r.uc.mem_write(F8_BASE, b"\xee" * F8_LEN)
        out = r.e.cmd(CMD_FINE, sp)
        got, mg = unpack(r.ram(), sp, 0x40)
        n += 1
        want = sm.Fine8(sp=sp, rate=0x40)
        if out[0] == 0xA3 or r.d.w(TIMER + CC5) != setting(sp, default_on=default_on, links=2) or mg != F8_MAGIC or not f8_same(got, want):
            F(f"set {sp}: CC5 {r.d.w(TIMER + CC5):#x} magic {mg:#x} block {f8_diff(want, got)}")
    r.uc.mem_write(F8_BASE, b"\xee" * F8_LEN)
    r.d.w(TIMER + CC5, setting(26, default_on=default_on))
    if r.e.cmd(CMD_FINE, 0)[0] == 0xA3 or r.d.w(TIMER + CC5) != setting(0, default_on=default_on) | USER_OFF or r.ram() != b"\xee" * F8_LEN:
        F("off: CC5 (with the user-off bit) or the block")
    r.e.cmd(CMD_FINE, 20)
    if r.d.w(TIMER + CC5) & USER_OFF:
        F("on did not clear the user-off bit")
    for a in ((1,), (14,), (51,), (75,), (255,)):
        r.d.w(TIMER + CC5, setting(0, default_on=default_on))
        n += 1
        if r.e.cmd(CMD_FINE, *a)[0] != 0xA3 or r.d.w(TIMER + CC5) & ~USER_OFF != setting(0, default_on=default_on):
            F(f"set point {a} accepted")
    r.d.w(TIMER + CC5, setting(0, shift=5, default_on=default_on))
    if r.e.cmd(CMD_FINE, 20)[0] != 0xA3:
        F("a set point with a shift accepted")
    f8 = sm.Fine8(sp=26, phi=0x1234, shadow=0x0567, acc=-77, state=2, run=3, jump=44, last_d=29, last_e=-300, n_rej=0x0102, n_sof=0x0304, n_corr=0x0506, n_jump=0x0708, n_move=0x090A, n_bypass=0x0B0C)
    r.ram(f8)
    r.d.w(TIMER + CC5, setting(26, default_on=default_on, links=3) | USER_OFF)
    r.d.w(RADIO_FREQUENCY, 0x14E), r.d.b(BYTE, 40), r.d.b(FLAG, 1)
    beyond = bytes(r.uc.mem_read(rs.REPLY + 64, 64))
    r.e.cmd(CMD_FINE_STATUS)
    if bytes(r.uc.mem_read(rs.REPLY + 64, 64)) != beyond:
        F("status writes past the 64-byte reply")
    st = bytes(r.uc.mem_read(rs.REPLY, 64))                                   # (the helper returns 16 bytes; the v8 status is 44)
    n += 1
    if (st[6], st[7], st[8:40], st[40], st[41], st[42], st[43], st[44]) != (26, 1, pack(f8)[:32], 3, 0x4E, 40, 1, 1):
        F(f"status {st[:ST_LEN].hex()}")
    r.ram(f8, 0)
    if r.e.cmd(CMD_FINE_STATUS)[7] != 0:                                      # [7] is inside the helper's 16
        F("status: a wrong magic reads as ok")
    # 8. the servo's own commands still reach rs_cmd, and `rxservo on` turns v8 off
    r.d.b(rs.RATE, 0x40), r.d.b(rs.STATE, 3), r.d.w(TIMER + CC5, setting(0, default_on=default_on))
    st = r.e.cmd(rs.CMD_STATUS)[6:11]
    if (st[0] & 1, st[2], st[3]) != (1, 3, 0x40):
        F(f"rxservo status {st.hex()}")
    r.d.w(TIMER + CC5, setting(26, default_on=default_on))
    r.e.cmd(rs.CMD_SET, 1, 0)
    if r.d.w(TIMER + CC5) >> 16 & 0x3F:
        F("rxservo on left v8 on")
    # 9. write guard of rf_eval (active and off): RAM only the block, arrival, cur, prev, byte, flag; TIMER131 only the capture task and CC0; the USB core and NVIC never; r0, r1, r4..r11 kept
    import unicorn.arm_const as C
    for sp, rate, flag, state in ((30, 0x40, 0, sm.F8_LOCK), (30, 0x80, 0, sm.F8_ACQ), (30, 0x40, 1, sm.F8_JUMP), (0, 0x40, 0, sm.F8_LOCK), (30, 0x20, 0, sm.F8_LOCK)):
        r = Rig(img, labels, default_on)
        r.d.b(rs.RATE, rate)
        r.d.w(TIMER + CC5, setting(sp, default_on=default_on))
        r.ram(sm.Fine8(sp=sp, state=state, phi=30 * 256 + 900, run=15, acc=sm.F8_T - 5))
        r.d.w(TIMER + CC1, 60), r.d.w(TIMER + CC2, 185), r.d.w(TIMER + CC0, 60 + 31)
        r.d.w(NVIC_ISPR4, USB_IRQ_BIT), r.d.w(GINTSTS, 0)
        r.d.b(FLAG, flag)
        regs = {"R0": 0x1010, "R1": 0x2020, "R4": 0x44, "R5": 0x55, "R6": 0x66, "R7": 0x77, "R8": 0x88, "R9": 0x99, "R10": 0xAA, "R11": 0xBB}
        for k, v in regs.items():
            r.uc.reg_write(getattr(C, "UC_ARM_REG_" + k), v)
        ram0, per0 = bytes(r.uc.mem_read(0x23000000, 0x3D000)), bytes(r.uc.mem_read(TIMER, 0x1000))
        usb0 = bytes(r.uc.mem_read(GINTSTS & ~0xFFF, 0x1000)) + bytes(r.uc.mem_read(NVIC_ISPR4 & ~0xFFF, 0x1000))
        r.uc.reg_write(C.UC_ARM_REG_SP, 0x2303E000)
        r.uc.reg_write(C.UC_ARM_REG_LR, SKIP_EXIT | 1)                            # both exits end at SKIP_EXIT for the guard: the active one jumps there, the off one returns there
        r.uc.emu_start(labels["rf_eval"] | 1, SKIP_EXIT, count=2000)
        n += 1
        ram1, per1 = bytes(r.uc.mem_read(0x23000000, 0x3D000)), bytes(r.uc.mem_read(TIMER, 0x1000))
        for k in range(len(ram0)):
            a = 0x23000000 + k
            if ram0[k] != ram1[k] and not (F8_BASE <= a < F8_BASE + 32 or a in (ARRIVAL, CUR, CUR - 1, BYTE, FLAG)):          # the radio interrupt owns 0..31 only
                F(f"write guard sp {sp} rate {rate:#x}: RAM {a:#x}")
                break
        for k in range(0, len(per0), 4):
            if per0[k:k + 4] != per1[k:k + 4] and k not in (TASK_CAPTURE0, CC0):
                F(f"write guard sp {sp} rate {rate:#x}: TIMER131+{k:#x}")
        if bytes(r.uc.mem_read(GINTSTS & ~0xFFF, 0x1000)) + bytes(r.uc.mem_read(NVIC_ISPR4 & ~0xFFF, 0x1000)) != usb0:
            F("write guard: rf_eval wrote the USB core or the NVIC")
        for k, v in regs.items():
            if r.uc.reg_read(getattr(C, "UC_ARM_REG_" + k)) != v:
                F(f"rf_eval sp {sp} rate {rate:#x} clobbered {k}")
        active = sp and rate in sm.FINE_RATES
        if r.uc.reg_read(C.UC_ARM_REG_R2) != CUR or (not active and r.uc.reg_read(C.UC_ARM_REG_R3) != r.d.b(CUR)):
            F(f"rf_eval sp {sp} rate {rate:#x}: r2/r3 at the exit")
    n += check9(img, labels, default_on, fails)
    # 10. the mouse keeps a stretch of every kind v8 sends (1 us and computed 1..124) for exactly one slot in both slot modes, at the 4 and 8 kHz slot period
    mc = sm.MouseCode()
    for mode in (1, 2):
        for byte in (1, 2, 60, 124):
            m = sm.Mouse(cc3=125, period=125)
            cc, sq, mv = mc.ack(sm.replace(m), 0, (0xAA, byte))
            back = mc.restore(sm.replace(m, cc3=125 + byte), mode=mode)
            n += 1
            if cc[0x54C] != 125 + byte or back[0] != 125:
                F(f"mouse mode {mode} byte {byte}: CC3 {cc[0x54C]} then {back[0]}")
    if verbose:
        print(f"{name(default_on)} v8: {n} cases; code {len(code)} bytes at {tail:#x}, {ra.CAVE_END - tail - len(code)} free behind it")
        for f in fails[:20]:
            print("FAIL:", f)
        print("RESULT:", "PASS" if not fails else f"FAIL ({len(fails)})")
    return fails


def rand9(rng):
    up = rng.choice((0, sm.F9_EVERY - 1, sm.F9_EVERY - 2, rng.randrange(sm.F9_EVERY)))
    pq = rng.choice((0, 10, sm.F9_DOWN - 1, 125 << 16, (125 << 16) - 5, rng.randrange(0, 126 << 16), sm.F9_P0))
    cq = rng.choice((0, sm.F9_MED - 1, -sm.F9_MED, rng.randrange(-62 << 16, 62 << 16), sm.F9_C0, (rng.randrange(-62, 63)) << 16))
    return sm.Stats9(pq=pq, cq=cq, adaptive=rng.randrange(2), measure=rng.choice((0, 1, 1)), target=rng.randrange(60), n_arm=rng.choice((0, 0xFFFF, 5)), n_coll=rng.choice((0, 0xFFFF, 9)), n_big=rng.choice((0, 0xFFFF)), upd=up,
                     hist=tuple(rng.choice((0, 0xFFFF, 3)) for _ in range(6)))


def check9(img, labels, default_on, fails):
    """v9: the ARM hook (dwc2 thread) and the COLLECT hook (USB interrupt) against sof_servo_model.f9_arm / f9_collect, their write guards, registers and the code they displace; set and status2."""
    import unicorn.arm_const as C
    F = fails.append
    n = 0
    rng = random.Random(9)
    CFG = 0x23030100                                  # a fake endpoint config (address byte at +0x18) and a fake device for the displaced loads
    regs = {"R4": 0x44, "R5": 0x55, "R6": 0x66, "R7": 0x77, "R8": 0x88, "R9": 0x99, "R10": 0xAA, "R11": 0xBB}
    r = Rig(img, labels, default_on)
    for it in range(6000):
        sp = rng.choice((0, 15, 30, 40, 50))
        rate = rng.choice((0x40, 0x80, 0x20))
        s9 = rand9(rng)
        addr = rng.choice((sm.F9_EP, sm.F9_EP, sm.F9_EP, 0x82, 0x01, 0x80))
        arrival = rng.randrange(250)
        t = rng.choice((rng.randrange(250), (arrival + rng.choice((0, 1, 124, 125, 126, 249))) % 250, (arrival + rng.randrange(20, 90)) % 250))
        magic = F8_MAGIC if rng.random() < 0.9 else 0x0BADF00D
        f8 = sm.Fine8(sp=sp, rate=rate, phi=rng.randrange(sm.F8_PER), state=2)
        r.ram(f8, magic, s9)
        r.d.b(rs.RATE, rate)
        links = rng.randrange(4)
        r.d.w(TIMER + CC5, setting(sp, default_on=default_on, links=links))
        r.d.b(ARRIVAL, arrival)
        r.d.w(TIMER + CC4, t | rng.choice((0, 0x1A00, 0xFFFF0000, 0x12345600)))           # upper bits that are not the count (as measured)
        r.d.b(CFG + sm.F9_ADDR_OFF, addr)
        want, wsp = sm.replace(s9), sp
        if magic == F8_MAGIC:
            res = sm.f9_arm(want, addr, t, arrival, sp, rate)
            if res is not None:
                wsp = res
        for k, v in regs.items():
            r.uc.reg_write(getattr(C, "UC_ARM_REG_" + k), v)
        r.uc.reg_write(C.UC_ARM_REG_R0, 0x1234), r.uc.reg_write(C.UC_ARM_REG_R1, CFG)
        r.uc.reg_write(C.UC_ARM_REG_SP, 0x2303E000), r.uc.reg_write(C.UC_ARM_REG_LR, 0x0E0C1687)
        ram0 = bytes(r.uc.mem_read(0x23000000, 0x3D000))
        r.uc.emu_start(labels["rf_arm"] | 1, ARM_TARGET, count=1000)
        n += 1
        got = unpack9(r.ram()[32:])
        ram1 = bytes(r.uc.mem_read(0x23000000, 0x3D000))
        cc5 = r.d.w(TIMER + CC5)
        bad = []
        if r.uc.reg_read(C.UC_ARM_REG_PC) != ARM_TARGET or r.uc.reg_read(C.UC_ARM_REG_R0) != 0x1234 or r.uc.reg_read(C.UC_ARM_REG_R1) != CFG or r.uc.reg_read(C.UC_ARM_REG_LR) != 0x0E0C1687:
            bad.append("the call it replaced was not made as before")
        if any(r.uc.reg_read(getattr(C, "UC_ARM_REG_" + k)) != v for k, v in regs.items()):
            bad.append("callee-saved register clobbered")
        if got != want or cc5 != setting(wsp, default_on=default_on, links=links) or r.ram()[:32] != pack(f8, magic)[:32]:
            bad.append(f"state {got} want {want}, CC5 sp {cc5 >> 16 & 0x3F} want {wsp}")
        for k in range(len(ram0)):
            a = 0x23000000 + k
            if ram0[k] != ram1[k] and not F8_BASE + 32 <= a < F8_BASE + F8_LEN:
                bad.append(f"write guard: RAM {a:#x}")
                break
        if bad:
            F(f"arm {it}: sp {sp} rate {rate:#x} addr {addr:#x} t {t} arrival {arrival}: " + "; ".join(bad))
            if len(fails) > 20:
                return n
    # the step itself, deterministic: every set point, the target 0, 1, 2, 3 us away either side, a step due (upd = F9_EVERY - 1), both rates (the deadband)
    for sp in range(sm.FINE_SP_MIN, sm.FINE_SP_MAX + 1):
        for off in (-3, -2, -1, 0, 1, 2, 3):
            for rate in (0x40, 0x80):
                tgt = sp + off
                pq = (125 + 0 - sm.F9_MARGIN - tgt) << 16                        # with cq = 0 and P below pq (a down move of 16), f9_target gives tgt, clamped
                s9 = sm.Stats9(pq=pq, cq=0, adaptive=1, upd=sm.F9_EVERY - 1)
                r.ram(sm.Fine8(sp=sp, rate=rate, state=2), F8_MAGIC, s9)
                r.d.b(rs.RATE, rate)
                r.d.w(TIMER + CC5, setting(sp, default_on=default_on))
                r.d.b(ARRIVAL, 10)
                r.d.w(TIMER + CC4, 10 + 20)
                r.d.b(CFG + sm.F9_ADDR_OFF, sm.F9_EP)
                want = sm.replace(s9)
                res = sm.f9_arm(want, sm.F9_EP, 30, 10, sp, rate)
                wsp = sp if res is None else res
                r.uc.reg_write(C.UC_ARM_REG_R0, 0x1234), r.uc.reg_write(C.UC_ARM_REG_R1, CFG)
                r.uc.reg_write(C.UC_ARM_REG_SP, 0x2303E000), r.uc.reg_write(C.UC_ARM_REG_LR, 0x0E0C1687)
                r.uc.emu_start(labels["rf_arm"] | 1, ARM_TARGET, count=1000)
                n += 1
                got = unpack9(r.ram()[32:])
                if got != want or r.d.w(TIMER + CC5) >> 16 & 0x3F != wsp:
                    F(f"step sp {sp} target {tgt} rate {rate:#x}: sp {r.d.w(TIMER + CC5) >> 16 & 0x3F} want {wsp}, {got} want {want}")
                    break
    for it in range(4000):
        s9 = rand9(rng)
        magic = F8_MAGIC if rng.random() < 0.9 else 0
        x = rng.choice((1, 1, 0, 3, 2))
        cc1 = rng.randrange(250)
        t = rng.choice(((cc1 + rng.randrange(0, 12)) % 250, rng.randrange(250), (cc1 + 125) % 250, (cc1 + 124) % 250, (cc1 + 249) % 250, (cc1 + 62) % 250, (cc1 + 63) % 250, (cc1 + 187) % 250))
        r.ram(sm.Fine8(), magic, s9)
        r.d.w(DIEPINT1, x)
        r.d.w(TIMER + CC4, t | rng.choice((0, 0x1A00, 0xFFFF0000))), r.d.w(TIMER + CC1, cc1 | rng.choice((0, 0x1900, 0xABCD0000)))
        want = sm.replace(s9)
        if magic == F8_MAGIC:
            sm.f9_collect(want, x & 1, t, cc1)
        r.uc.mem_write(0x23031000, struct.pack("<II", 0, 0x23031100)), r.uc.mem_write(0x23031110, struct.pack("<I", 0x5A5A1234))
        regs2 = {"R0": 0x10, "R1": 0x11, "R2": 0x12, "R4": 0x23031000, "R5": 0x15, "R6": 0x16, "R8": 0x18, "R12": 0x1C}
        for k, v in regs2.items():
            r.uc.reg_write(getattr(C, "UC_ARM_REG_" + k), v)
        r.uc.reg_write(C.UC_ARM_REG_SP, 0x2303E000), r.uc.reg_write(C.UC_ARM_REG_LR, sm.SENTINEL | 1)
        ram0 = bytes(r.uc.mem_read(0x23000000, 0x3D000))
        r.uc.emu_start(labels["rf_coll"] | 1, sm.SENTINEL, count=1000)
        n += 1
        got = unpack9(r.ram()[32:])
        ram1 = bytes(r.uc.mem_read(0x23000000, 0x3D000))
        bad = []
        if got != want:
            bad.append(f"state {got} want {want}")
        if (r.uc.reg_read(C.UC_ARM_REG_R3), r.uc.reg_read(C.UC_ARM_REG_R7)) != (0x23031100, 0x5A5A1234) or any(r.uc.reg_read(getattr(C, "UC_ARM_REG_" + k)) != v for k, v in regs2.items()):
            bad.append("the displaced loads or a kept register")
        for k in range(len(ram0)):
            a = 0x23000000 + k
            if ram0[k] != ram1[k] and not F8_BASE + 32 <= a < F8_BASE + F8_LEN:
                bad.append(f"write guard: RAM {a:#x}")
                break
        if bad:
            F(f"collect {it}: xfer {x} t {t} cc1 {cc1}: " + "; ".join(bad))
            if len(fails) > 20:
                return n
    # set with and without adaptive: the v9 half initialised; status2 returns it
    for ad, me in ((0, 0), (1, 0), (3, 1), (0, 1), (2, 3)):
        r.uc.mem_write(F8_BASE, b"\xee" * F8_LEN)
        r.d.w(TIMER + CC5, setting(0, default_on=default_on))
        r.uc.mem_write(rs.REPLY, bytes(64))
        r.uc.mem_write(rs.REPLY, bytes([0xA0, 0, 0, 2, 6, CMD_FINE, 30, ad, me]))
        r.d.call(labels["rf_cmd"])
        got = unpack9(r.ram()[32:])
        n += 1
        if got != sm.Stats9(adaptive=ad & 1, measure=me & 1):
            F(f"set adaptive {ad}: {got}")
    s9 = sm.Stats9(pq=0x01020304, cq=-0x05060708, adaptive=1, measure=1, target=44, n_arm=0x0A0B, n_coll=0x0C0D, n_big=0x0E0F, upd=0x1011, hist=(1, 2, 3, 4, 5, 6))
    r.ram(sm.Fine8(), F8_MAGIC, s9)
    r.uc.mem_write(rs.REPLY, bytes(64))
    r.uc.mem_write(rs.REPLY, bytes([0xA0, 0, 0, 2, 6, CMD_FINE_STATUS2]))
    r.d.call(labels["rf_cmd"])
    n += 1
    if bytes(r.uc.mem_read(rs.REPLY + 8, 32)) != pack9(s9):
        F("status2 layout")
    return n


def _one_mutation(job):
    import types
    stock, off, mut = job
    img, _, _, labels = build(load(stock), mut, default_on=not off)
    a = types.SimpleNamespace(stock=stock, off=off, labels=labels, cases=6000)
    try:
        fails = check(a, img, verbose=False)
    except Exception as e:
        fails = [repr(e)]
    return mut, len(fails)


def variant(img, labels, setpoint, adaptive):
    """The power-up default of a built RXFINE image changed in place: the set point immediate (mov.w ip, #N at rf_dsp, imm8 in byte 2) and the adaptive flag (movs r0, #1 at rf_dad, byte 0).
    No assembler needed. Returns the new image bytes."""
    if not sm.FINE_SP_MIN <= setpoint <= sm.FINE_SP_MAX:
        raise ValueError(f"set point {setpoint}: 15..50")
    out = bytearray(img)
    o_sp, o_ad = labels["rf_dsp"] - ra.IMAGE_BASE, labels["rf_dad"] - ra.IMAGE_BASE
    if out[o_sp:o_sp + 2] != bytes.fromhex("4ff0") or out[o_sp + 2] != DEFAULT_SP or out[o_sp + 3] != 0x0C:
        raise ValueError(f"rf_dsp holds {bytes(out[o_sp:o_sp + 4]).hex()}, not mov.w ip, #{DEFAULT_SP}")
    if out[o_ad:o_ad + 2] != bytes.fromhex("0120"):
        raise ValueError(f"rf_dad holds {bytes(out[o_ad:o_ad + 2]).hex()}, not movs r0, #1")
    out[o_sp + 2] = setpoint
    out[o_ad] = 1 if adaptive else 0
    return bytes(out)


def check_variant(base, img, labels, setpoint, adaptive, default_on=True):
    """A variant differs from its base in those two bytes only, and the first link-up after power-up applies its default in the real image."""
    fails = []
    diff = [k for k in range(len(base)) if base[k] != img[k]]
    allowed = {labels["rf_dsp"] - ra.IMAGE_BASE + 2, labels["rf_dad"] - ra.IMAGE_BASE}
    if len(base) != len(img) or not set(diff) <= allowed:
        fails.append(f"differs at {[hex(ra.IMAGE_BASE + k) for k in diff][:6]}")
    for c in (0x40, 0x80):
        r = Rig(img, labels, default_on)
        r.d.w(TIMER + CC5, setting(0, default_on=default_on))
        r.uc.mem_write(F8_BASE, b"\xee" * F8_LEN)
        r.d.w(TIMER + CC1, 60), r.d.w(TIMER + CC2, 185)
        r.e.link_up(c)
        x = r.d.w(TIMER + CC5)
        got, mg = unpack(r.ram(), setpoint, c)
        g9 = unpack9(r.ram()[32:])
        if x >> 16 & 0x3F != setpoint or mg != F8_MAGIC or g9 != sm.Stats9(adaptive=int(adaptive)) or got.state != sm.F8_ACQ:
            fails.append(f"link-up at {c:#x}: CC5 {x:#x} magic {mg:#x} {g9}")
    return fails


def mutations(args):
    """Every BROKEN build must fail the checker. In parallel worker processes: 30 mutations at full depth take over half an hour in one."""
    from concurrent.futures import ProcessPoolExecutor
    bad = 0
    with ProcessPoolExecutor(max_workers=max(1, min(len(BROKEN), (os.cpu_count() or 2) - 1))) as ex:
        for mut, nfail in ex.map(_one_mutation, [(args.stock, getattr(args, "off", False), m) for m in BROKEN]):
            print(f"mutation {mut:9s}: {nfail:5d} failures" + ("" if nfail else "   <- NOT CAUGHT"), flush=True)
            bad += not nfail
    return bad


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("spec")
    p.add_argument("stock")
    p.add_argument("--off", action="store_true")
    p.add_argument("-o", "--output")
    p = sub.add_parser("build")
    p.add_argument("stock")
    p.add_argument("--off", action="store_true")
    p.add_argument("-o", "--output")
    p.add_argument("--broken", choices=BROKEN)
    p = sub.add_parser("check")
    p.add_argument("stock")
    p.add_argument("patched")
    p.add_argument("--off", action="store_true")
    p.add_argument("--mutations", action="store_true")
    p.add_argument("--cases", type=int, default=20000)
    p = sub.add_parser("variant", help="change the power-up default of a built RXFINE image: a static set point (default) or --adaptive from it")
    p.add_argument("stock")
    p.add_argument("patched")
    p.add_argument("--setpoint", type=int, required=True)
    p.add_argument("--adaptive", action="store_true")
    p.add_argument("--off", action="store_true")
    p.add_argument("-o", "--output", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "variant":
        import ko1_flash
        base = load(a.patched)
        labels = assemble(not a.off)[1]
        img = variant(base, labels, a.setpoint, a.adaptive)
        fails = check_variant(base, img, labels, a.setpoint, a.adaptive, not a.off)
        for f in fails:
            print("FAIL:", f)
        if fails:
            return 1
        ko1_flash.write_hex(a.output, ra.IMAGE_BASE, img)
        print(f"wrote {a.output}: power-up default {'adaptive from' if a.adaptive else 'static'} set point {a.setpoint}  sha256 {hashlib.sha256(img).hexdigest()}")
        return 0
    if a.cmd == "spec":
        out = a.output or os.path.join(HERE, f"patch_spec_{name(not a.off)}_RAD.json")
        open(out, "w").write(json.dumps(spec_for(load(a.stock), not a.off), indent=1) + "\n")
        print("wrote", out)
        return 0
    if a.cmd == "build":
        import ko1_flash
        img = build(load(a.stock), a.broken, default_on=not a.off)[0]
        out = a.output or f"patched_{name(not a.off)}_RAD.hex"
        ko1_flash.write_hex(out, ra.IMAGE_BASE, img)
        print(f"wrote {out}  sha256 {hashlib.sha256(img).hexdigest()}  ({len(img)} bytes)")
        return 0
    fails = check(a, load(a.patched))
    if a.mutations and not fails:
        fails = mutations(a)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
