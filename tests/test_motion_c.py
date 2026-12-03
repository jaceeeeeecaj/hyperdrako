"""plan/24 step 0: the motion path in C (fw/motion) against the stock functions (out/stockdiff.py). Skipped without the C toolchain."""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "out"), ROOT]
import cbuild  # noqa: E402

try:
    cbuild.gcc()
    cbuild.zig()                                           # (the linker, and the second compiler)
except cbuild.CBuildError as e:
    pytest.skip(str(e), allow_module_level=True)
import stockdiff as sd  # noqa: E402


@pytest.mark.parametrize("dev,fn", [(d, f.name) for d in sd.FNS for f in sd.FNS[d]])
def test_equal_to_stock(dev, fn):
    bad, table = sd.check(dev, 1500 if fn in ('radio_irq', 'btn_main', 'wheel') else 400, only=fn, verbose=False)
    assert not bad, bad[0]
    assert table[0][3] > 0.97, table[0][9]                 # the trials reach the stock code


@pytest.mark.parametrize("dev", list(sd.FNS))
def test_equal_to_stock_with_clang(dev):
    bad, _ = sd.check(dev, 150, verbose=False, cc="clang")
    assert not bad, bad[0]


# one wrong line each: the comparison must see it
MUT = [("mouse", "spi_end_isr", "R32(0x5F938404) = 0x80", "R32(0x5F938404) = 0x40"),
       ("mouse", "spi_end_isr", "R32(spim + 0x108) = 0;", ""), ("mouse", "paw_decode", "s[1] = (u8)(b[0] >> 3 & 1)", "s[1] = (u8)(b[0] >> 2 & 1)"),
       ("mouse", "radio_send", "q_put(2, m + 4, 4)", "q_put(2, m + 4, 3)"), ("mouse", "motion_cb", "f_and(EV2, ~0x20u);", ""),
       ("mouse", "frame_build", "R8(0x2300B20B) = 0;", ""), ("mouse", "frame_build", "out[0] = 7;", "out[0] = 6;"),
       ("mouse", "slot_timer", "T(0x148) = 0;", ""), ("mouse", "q_count", "% c);", "% c - 1);"), ("mouse", "q_put", "q_adv(q, 2, 3, 0, 1);", "q_adv(q, 2, 3, 0, 0);"),
       ("mouse", "slot_start", "R8(0x2300B39F) = 1;", ""), ("mouse", "slot_start", "% 5;", "% 4;"), ("mouse", "slot_start", "v - SU(0x3F)", "v - SU(0x3E)"),
       ("mouse", "slot_start", "DPPI_SET = 0x10;\n    RADIO(0xED0) = TXB", "RADIO(0xED0) = TXB"),
       ("mouse", "slot_boundary", "(int)c[7] - 1", "(int)c[7]"), ("mouse", "slot_boundary", "d > 0x19", "d > 0x18"), ("mouse", "slot_boundary", "a_set(0x23009E08, 1);\n            a_set(0x23009E1C, 0);", "a_set(0x23009E08, 1);"),
       ("mouse", "radio_irq", "R16(0x2300A962) + R8(0x2300B357)", "R16(0x2300A962) - R8(0x2300B357)"), ("mouse", "radio_irq", "if (k > 2)", "if (k > 1)"),
       ("mouse", "radio_irq", "r[0x400 / 4] &= ~0x20000u;", ""), ("mouse", "radio_irq", "R8(0x23009E2B) = p;", ""), ("mouse", "radio_irq", "h[4];", "h[3];"),
       ("mouse", "btn_tstart", "ms * 31250u + 999u", "ms * 31250u + 1000u"), ("mouse", "btn_tstart", "return ts_sched(0x23006AE0, ms);", "return ts_sched(0x23006B10, ms);"),
       ("mouse", "btn_tstart", "f = R32(0x230083CC)", "f = R32(0x230083D0)"),
       ("mouse", "btn_edge", "s[1] = 1; s[0xA] = 1;", "s[1] = 1;"), ("mouse", "btn_edge", "tstart(a, EXT(0x230036B8, u32 (*)(void))());\n        return 5;", "tstart(a, EXT(0x230036B8, u32 (*)(void))());\n        return 4;"),
       ("mouse", "btn_edge", "disp(t[7 * k + 16 * b + 2], 0,", "disp(t[7 * k + 16 * b + 1], 0,"),
       ("mouse", "btn_send", "press << (v - 1)", "press << v"), ("mouse", "btn_send", "EXT(0x0E06C2F8, void (*)(u32, u8 *, u32))(2, &m, press)", "EXT(0x0E06C2F8, void (*)(u32, u8 *, u32))(3, &m, press)"),
       ("mouse", "btn_send", "u8 e[12] = { (u8)press, (u8)code, 0, 0, bind[0]", "u8 e[12] = { (u8)press, (u8)code, 1, 0, bind[0]"),
       ("mouse", "btn_liftoff", "EXT(0x23000C60, void (*)(u32, u32))(b, 0x1C);", "EXT(0x23000C60, void (*)(u32, u32))(b, 0x1D);"),
       ("mouse", "btn_liftoff", "if (R32(0x23008390) == rec) return aget(0x230083C4) == 1;", "if (R32(0x23008390) == rec) return aget(0x230083C8) == 1;"),
       ("mouse", "btn_liftoff", "R32(0x230083D4 + 4 * (1 - x))", "R32(0x230083D4 + 4 * x)"),
       ("mouse", "btn_main", "if (n == 1)\n                    EXT(0x0E07C580", "if (n == 2)\n                    EXT(0x0E07C580"), ("mouse", "btn_main", "buf[0] = 8;", "buf[0] = 9;"),
       ("mouse", "btn_main", "RODATA(0x0E0864A4u) - 5)", "RODATA(0x0E0864A4u) - 4)"), ("mouse", "btn_main", "buf[3] = press == 1 ? b[0] : 0; buf[0] = 2; }", "buf[3] = press == 1 ? b[0] : 0; buf[0] = 3; }"),
       ("mouse", "btn_main", "if (cur != n - 1)", "if (cur != n)"), ("mouse", "btn_main", "w += 6;", "w += 5;"),
       ("mouse", "status_msg", "e[1] = SM_PROF()[0x59];", "e[1] = SM_PROF()[0x5A];"), ("mouse", "status_msg", "if (*H > 7) *H = 0;", "if (*H > 8) *H = 0;"),
       ("mouse", "status_msg", "b[0] = (u8)st;", "b[0] = (u8)(st + 1);"), ("mouse", "status_msg", "(u32)pr[0x54] << 1", "(u32)pr[0x54] << 2"),
       ("mouse", "status_msg", "e[2] = (u8)x; e[1] = (u8)(x >> 8);", "e[2] = (u8)(x + 1); e[1] = (u8)(x >> 8);"),
       ("mouse", "btn_sample2", "0x20003u | (u32)(c[3] | c[4] << 8) << 4", "0x20002u | (u32)(c[3] | c[4] << 8) << 4"), ("mouse", "btn_sample2", "R32(0x5F9B2148) = 0;", ""),
       ("mouse", "btn_sample2", "R8(0x2300452B) = 1;", "R8(0x2300452B) = 2;"), ("mouse", "btn_sample2", "u32 sh = (x - 1) & 0xFF;", "u32 sh = x & 0xFF;"),
       ("mouse", "macro_step", "mc_wr(S + 6, R8(0x23005E70 + 0x18));", "mc_wr(S + 6, R8(0x23005E70 + 0x19));"), ("mouse", "macro_step", "case 7:\n            R8(0x23009C60) = 1;", "case 7:\n            R8(0x23009C60) = 2;"),
       ("mouse", "macro_step", "volatile u8 *cnt = (volatile u8 *)(0x2300AB7F + i);", "volatile u8 *cnt = (volatile u8 *)(0x2300AB09 + i);"), ("mouse", "macro_step", "rep[0] = 8;", "rep[0] = 7;"),
       ("mouse", "macro_step", "(u32)buf[1] * 257u << 16", "(u32)buf[1] * 256u << 16"), ("mouse", "macro_step", "if (r) { r = (r - 1) & 0xFF; S[3] = (u8)r; if (r) goto restart; }", "if (r) { r = (r - 1) & 0xFF; S[3] = (u8)r; goto restart; }"),
       ("mouse", "proto_cmd", "P[10] = 0x00; P[11] = 0x6A;", "P[10] = 0x00; P[11] = 0x6B;"), ("mouse", "proto_cmd", "pr[0x15] = P[9]; pr[0x16] = P[8];", "pr[0x15] = P[8]; pr[0x16] = P[9];"),
       ("mouse", "proto_cmd", "if (v >= 3) v = 3;\n        ((volatile u8 *)0x230064F0)[5]", "if (v >= 4) v = 4;\n        ((volatile u8 *)0x230064F0)[5]"), ("mouse", "proto_cmd", "P[3] = (u8)(P[7] + 2);", "P[3] = (u8)(P[7] + 1);"),
       ("mouse", "proto_cmd", "{ on(0, 2); off(1, 2); } else { off(0, 2); on(1, 2); }", "{ on(0, 2); off(1, 2); } else { off(0, 1); on(1, 2); }"), ("mouse", "proto_cmd", "EXT(0x0E082800, void (*)(u32))(100);", "EXT(0x0E082800, void (*)(u32))(101);"),
       ("mouse", "rate_apply", "R8(0x2300AE8A) = (u8)(c == 0x10 ? 1 : c);", "R8(0x2300AE8A) = (u8)c;"), ("mouse", "rate_apply", "(c == 0x20 ? 500 : c == 0x40 ? 250 : 125)", "(c == 0x20 ? 500 : c == 0x40 ? 250 : 120)"),
       ("mouse", "rate_apply", "sig(c == 0x20 ? 2 : 3);", "sig(c == 0x40 ? 2 : 3);"), ("mouse", "rate_apply", "(slow ? 2 : 4);", "(slow ? 4 : 2);"),
       ("mouse", "rate_apply", "() == 5) return;", "() == 4) return;"), ("mouse", "rate_apply", "    } else if (R8(0x2300AE83) == 1) {", "    } else if (R8(0x2300AE83) == 2) {"),
       ("mouse", "gpio_dispatch", "(aget(0x2300836C) != 3 || aget(TF[k]) == 1)) return;", "(aget(0x2300836C) != 3 || aget(TF[k]) != 1)) return;"),
       ("mouse", "gpio_dispatch", "if (aget(0x2300836C) != 3 || aget(TF[k]) != 1) return;\n        rise(", "if (aget(0x2300836C) != 3 || aget(TF[k]) == 1) return;\n        rise("),
       ("mouse", "gpio_dispatch", "MA[2] = { 0x2300838C, 0x23008388 };", "MA[2] = { 0x23008388, 0x2300838C };"), ("mouse", "gpio_dispatch", "two(R32(TA[k]), R32(TP[k]));", "two(R32(TP[k]), R32(TA[k]));"),
       ("mouse", "gpio_dispatch", "if (GD_KEY(R32(0x2300837C)) == key) sense(R32(0x2300837C));", ""), ("mouse", "gpio_dispatch", "if (!r || GD_KEY(r) != key) continue;\n        if (aget(0x2300836C) != 1", "if (!r) continue;\n        if (aget(0x2300836C) != 1"),
       ("mouse", "btn_sense", "static const u8 FLIP[10] = { 1, 1, 1, 0, 0, 0, 1, 1, 0, 1 };", "static const u8 FLIP[10] = { 1, 1, 1, 0, 0, 0, 1, 0, 0, 1 };"),
       ("mouse", "btn_sense", "*cnf ^= 0x10000;", "*cnf ^= 0x20000;"), ("mouse", "btn_sense", "} else if (sense == 2) {", "} else if (sense == 1) {"),
       ("mouse", "btn_sense", "if (kr[2] == 1 && EXT(0x23003748", "if (kr[2] == 2 && EXT(0x23003748"), ("mouse", "btn_sense", "edge(rec[6], 0);", "edge(rec[6], 1);"),
       ("mouse", "btn_sense", "st0[12 * rec[6] + 0xA] = R32(0x230083D4 + 4 * x) != 0;", "st0[12 * rec[6] + 0xA] = R32(0x230083D4 + 4 * x) == 0;"),
       ("mouse", "btn_sense", "u32 sh = (u32)(kr2[4] - 1) & 0xFF", "u32 sh = (u32)(kr2[4]) & 0xFF"),
       ("mouse", "spi_init", "cfg(2, 1, 1, 5);", "cfg(2, 1, 0, 5);"), ("mouse", "spi_init", "S[0x604 / 4] = 10; S[0x600 / 4] = 2;", "S[0x600 / 4] = 2; S[0x604 / 4] = 10;"),
       ("mouse", "spi_init", "EXT(0x0E073814, void (*)(u32, u32, u32))(0x1A5, 4, 0);", "EXT(0x0E073814, void (*)(u32, u32, u32))(0x1A5, 3, 0);"),
       ("mouse", "spi_init", "if (!a_load(0x230084C0)) {", "if (a_load(0x230084C0)) {"), ("mouse", "spi_init", "R8(0x2300AAC8) = 1;", "R8(0x2300AAC8) = 0;"),
       ("mouse", "spi_init", "EXT(0x0E07D86A, void (*)(u32, u32))(10, 1);", "EXT(0x0E07D86A, void (*)(u32, u32))(10, 0);"),
       ("mouse", "sensor_init", "on(0x48); wait(1500); off(0x48); wait(1500); on(0x48);", "on(0x48); wait(1500); off(0x48); wait(1499); on(0x48);"),
       ("mouse", "sensor_init", "if (type == 2) { R8(0x2300AE70) = 2; return 1; }", "if (type == 2) { R8(0x2300AE70) = 2; return 0; }"),
       ("mouse", "sensor_init", "ctx[3] = (u32)(uintptr_t)EXT(0x0E06CC88,", "ctx[3] = (u32)(uintptr_t)EXT(0x0E06CC8A,"), ("mouse", "sensor_init", "R8(0x23009D24) = 3;", "R8(0x23009D24) = 2;"),
       ("mouse", "sensor_init", "if (f) ((void (*)(u32))(uintptr_t)f)(0);", "if (f) ((void (*)(u32))(uintptr_t)f)(1);"), ("mouse", "sensor_init", "R8(0x2300AE8A) = 0; R8(0x2300AE8B) = 0;", "R8(0x2300AE8A) = 0;"),
       ("mouse", "radio_init", "R[0x208 / 4] = 0; (void)R[0x208 / 4];\n    R[0x204 / 4] = 0;", "R[0x204 / 4] = 0; (void)R[0x208 / 4];\n    R[0x208 / 4] = 0;"),
       ("mouse", "radio_init", "R[0xE20 / 4] = (((u32)((s32)~0x610 >> m) & 1) ^ 1) << 24 | 6;", "R[0xE20 / 4] = (((u32)((s32)~0x610 >> m) & 1)) << 24 | 6;"),
       ("mouse", "radio_init", "EXT(0x0E073814, void (*)(u32, u32, u32))(0x2C, 1, 1);", "EXT(0x0E073814, void (*)(u32, u32, u32))(0x2C, 2, 1);"),
       ("mouse", "radio_init", "R[0xE48 / 4] = 0x11021;", "R[0xE48 / 4] = 0x11023;"), ("mouse", "radio_init", "R8(0x2300B207) = 2;", "R8(0x2300B207) = 3;"),
       ("mouse", "radio_init", "    R[0x220 / 4] = 0; (void)R[0x220 / 4];\n", "    R[0x220 / 4] = 0;\n"),
       ("mouse", "usb_status_cb", "if (r != -116) {", "if (r != -117) {"), ("mouse", "usb_status_cb", "if (m == 1) return;", "if (m == 2) return;"),
       ("mouse", "usb_status_cb", "R8(0x2300AE71) = (u8)m;\n        if (m == 3) return;", "if (m == 3) return;\n        R8(0x2300AE71) = (u8)m;"),
       ("mouse", "usb_status_cb", "nm = m != 0;\n        if (m == nm) return;", "nm = m != 0;\n        if (m == nm && m) return;"),
       ("mouse", "usb_status_cb", "a_set(0x23009D2C, 0);", "a_set(0x23009D2C, 1);"), ("mouse", "usb_status_cb", "if (US_BUSY()) { EXT(0x0E06BA20", "if (!US_BUSY()) { EXT(0x0E06BA20"),
       ("mouse", "usb_status_cb", "        if (nm == 3) return;\n        goto check;", "        goto check;"), ("mouse", "usb_status_cb", "        if (m == 2) return;\n        nm = 2;", "        nm = 2;"),
       ("mouse", "prof_apply_work", "for (u32 k = 0; k < 32; k++) D[k] = pr[0x3D + k];", "for (u32 k = 0; k < 31; k++) D[k] = pr[0x3D + k];"),
       ("mouse", "prof_apply_work", "pa_hook(0x20, 0x56); pa_hook(0x24, 0x5A);", "pa_hook(0x20, 0x5A); pa_hook(0x24, 0x56);"), ("mouse", "prof_apply_work", "if (pr[0x5C]) ((void", "if (!pr[0x5C]) ((void"),
       ("mouse", "prof_apply_work", "EXT(0x0E06E410, void (*)(u32))(3);", "EXT(0x0E06E410, void (*)(u32))(2);"), ("mouse", "prof_apply_work", "for (u32 k = 0; k < 3; k++)\n        R8(0x2300AE74", "for (u32 k = 0; k < 2; k++)\n        R8(0x2300AE74"),
       ("mouse", "prof_apply_work", "copy_cold((volatile u8 *)0x2300AA21, PA_PR() + 0x6C, 0x70);", "copy_cold((volatile u8 *)0x2300AA21, PA_PR() + 0x6C, 0x6F);"),
       ("mouse", "key_action_work", "idx = sn == 2 ? 3 : sn == 3 ? 0 : 2;", "idx = sn == 2 ? 2 : sn == 3 ? 0 : 2;"), ("mouse", "key_action_work", "u32 v = *ri > 5 ? 0 : (u8)(*ri + 1);", "u32 v = *ri > 6 ? 0 : (u8)(*ri + 1);"),
       ("mouse", "key_action_work", "st = (int)st >= (int)D[0] ? 0 : (u8)st;", "st = (int)st > (int)D[0] ? 0 : (u8)st;"), ("mouse", "key_action_work", "A[1] = 0; A[3] = 0; A[4] = 0;", "A[1] = 0; A[3] = 0;"),
       ("mouse", "key_action_work", "EXT(0x0E06E608, void (*)(u32))(7);", "EXT(0x0E06E608, void (*)(u32))(1);"), ("mouse", "key_action_work", "if (!R8(0x2300AE84) && BM_LINK() != 1) return;", "if (BM_LINK() != 1) return;"),
       ("mouse", "key_action_work", "(uintptr_t)f)(code, pp);", "(uintptr_t)f)(code + 1, pp);"), ("mouse", "key_action_work", "idx = sn == 2 ? 0 : sn == 3 ? 2 : 1;", "idx = sn == 2 ? 0 : sn == 3 ? 1 : 1;"),
       ("mouse", "key_cmd", "copy_cold(P + 9, e, e[1] + 2u);", "copy_cold(P + 9, e, e[1] + 1u);"), ("mouse", "key_cmd", "volatile u8 *e = rec + 1 + 7 * P[8];", "volatile u8 *e = rec + 1 + 6 * P[8];"),
       ("mouse", "key_cmd", "if (pn - 1u == R8(0x230064F4))", "if (pn == R8(0x230064F4))"), ("mouse", "key_cmd", "else { P[7] = pr[0x0F]; P[3] = 2; }", "else { P[7] = pr[0x0F]; P[3] = 3; }"),
       ("mouse", "key_cmd", "if (!pn) { P[0] = 0xA2; return; }", "if (!pn) { P[0] = 0xA3; return; }"), ("mouse", "key_cmd", "pr[0x12] = P[7] != 0; pr[0x13]", "pr[0x12] = P[8] != 0; pr[0x13]"),   # (not the != 0 itself: stock's two IT blocks, which the emulator mis-runs)
       ("mouse", "macro_store_cmd", "P[6] = 0x00; P[7] = 0x03; P[8] = 0x20;", "P[6] = 0x03; P[7] = 0x00; P[8] = 0x20;"), ("mouse", "macro_store_cmd", "(id, v + 6, P + 13, P[12]) != 0;", "(id, v + 5, P + 13, P[12]) != 0;"),
       ("mouse", "macro_store_cmd", "P[3] = (u8)((u8)n + 7);", "P[3] = (u8)((u8)n + 6);"), ("mouse", "macro_store_cmd", "P[3] = (u8)((r + 2) << 1);", "P[3] = (u8)((r + 1) << 1);"),
       ("mouse", "macro_store_cmd", "u32 id = MS_ID(), v = MS_V();\n        if (BM_LINK() == 1) BM_POST();", "u32 id = MS_ID(), v = MS_V();"), ("mouse", "macro_store_cmd", "P[3] = (u8)(P[7] + 1);", "P[3] = (u8)P[7];"),
       ("mouse", "led_cmd", "(sl == 0xFF ? 0 : 0x1A * sl)", "(0x1A * sl)"), ("mouse", "led_cmd", "lc_copy(e + 0x20, P + 0x0B, 21);", "lc_copy(e + 0x20, P + 0x0B, 20);"),
       ("mouse", "led_cmd", "e[0x1E] = 0;", ""), ("mouse", "led_cmd", "R8(0x2300AAB1) = P[7]; R8(0x2300AAB0) = P[6];", "R8(0x2300AAB1) = P[6]; R8(0x2300AAB0) = P[7];"),
       ("mouse", "led_cmd", "P[8] = pr[0x0D]; P[3] = 3;", "P[8] = pr[0x0D];"), ("mouse", "led_cmd", "if (!P[6]) { P[0] = 0xA2; return; }", "if (!P[6]) { P[0] = 0xA3; return; }"),
       ("mouse", "led_cmd", "        pr[0x0D] = P[8];\n        lc_wake();", "        pr[0x0D] = P[8];"), ("mouse", "led_cmd", "EXT(0x0E0711A4, void (*)(u32, u32))(8, 0);\n}", "EXT(0x0E0711A4, void (*)(u32, u32))(8, 1);\n}"),
       ("mouse", "batt_thread", "R8(0x23004520) = (u8)((nw >> 1) + (nw << 1) + (nw >> 4));", "R8(0x23004520) = (u8)((nw >> 1) + (nw << 1));"),
       ("mouse", "batt_thread", "else if (nw - 2 > 0xD)", "else if (nw - 2 > 0xE)"), ("mouse", "batt_thread", "if (nw == 100) R8(0x2300A971) = 1;", ""),
       ("mouse", "batt_thread", "(R8(0x2300A972) ? 0x7A12 : 0x61B)", "(R8(0x2300A972) ? 0x7A12 : 0x61C)"), ("mouse", "batt_thread", "if (t != 0xFF && R8(0x2300AE81) != x)", "if (t != 0xFE && R8(0x2300AE81) != x)"),
       ("mouse", "batt_thread", "R32(0x23003AA8 + 8) = 0x2300A8FE + 2 * R8(0x2300A973);", "R32(0x23003AA8 + 8) = 0x2300A8FE + R8(0x2300A973);"),
       ("mouse", "batt_thread", "if (R8(0x2300A974) == 1) {", "if (R8(0x2300A974)) {"), ("mouse", "batt_thread", "if (sb || R8(0x2300473D)) goto settle;", "if (sb) goto settle;"),
       ("mouse", "btn_init", "void (*)(void)), 0, 0, 0, 5, 0, 0);", "void (*)(void)), 0, 0, 0, 4, 0, 0);"), ("mouse", "btn_init", "void (*)(void)), 0, 0, 0, 5, 0, 0);", "void (*)(void)), 0, 0, 0, 5, 0, 1);"),
       ("mouse", "btn_init", "if (k == 5) aset", "if (k == 4) aset"), ("mouse", "btn_init", "if (rec[6] == 0xFE) c |= 0x80;", ""), ("mouse", "btn_init", "r[9] = 1; r[10] = 0; r[0] = 1;", "r[9] = 1; r[10] = 0; r[0] = 0;"),
       ("mouse", "btn_init", "0x2300837C, 0x23008378 },", "0x23008378, 0x2300837C },"), ("mouse", "btn_init", "if (t > 2) { aset(0x2300836C, 3); v = 3; }", "if (t > 2) { aset(0x2300836C, 3); v = 2; }"),
       ("mouse", "btn_init", "if (row[0x6D] != b) continue;", "if (row[0x6D] != b + 1) continue;"),
       ("mouse", "pkt_send", "case 9: ch = 8; ty = 6; break;", "case 9: ch = 8; ty = 7; break;"), ("mouse", "pkt_send", "buf[0] = (u8)(ty | 0x80);", "buf[0] = (u8)ty;"),
       ("mouse", "pkt_send", "buf[14] = (u8)(k + 2);", "buf[14] = (u8)(k + 1);"), ("mouse", "pkt_send", "if (Q[0x284] <= h) h = 0;", "if (Q[0x284] < h) h = 0;"),
       ("mouse", "pkt_send", "y = y < -0x8000 ? -0x8000 : y > 0x7FFF ? 0x7FFF : y;", ""), ("mouse", "pkt_send", "if ((f[0] & 0x3F) != 3)", "if ((f[0] & 0x7F) != 3)"),
       ("mouse", "pkt_send", "            return 1;\n        copy_set(buf + 1, 15);\n        buf[0] = 3; buf[2]", "            return 0;\n        copy_set(buf + 1, 15);\n        buf[0] = 3; buf[2]"),
       ("mouse", "pkt_send", "if (Q[0x283] == h) Q[0x280] = 1;", ""),
       ("mouse", "rf_test", "0x844, 0x848, 0x84C };", "0x844, 0x84C, 0x848 };"), ("mouse", "rf_test", "R[0x8A0 / 4] = 0x58090E;", "R[0x8A0 / 4] = 0x58090F;"),
       ("mouse", "rf_test", "else if (v == 0xFF) P[4] = 0xFF;", "else if (v == 0xFF) P[4] = 1;"), ("mouse", "rf_test", "P[7] = (u8)v9;", "P[7] = (u8)v8;"),
       ("mouse", "rf_test", "if (!v11) { P[0] = 1; RT_GO(P); R8(0x2300AE66) = 1; }", "if (!v11) { P[0] = 1; }"), ("mouse", "rf_test", "if (t > 4) continue;", "if (t > 5) continue;"),
       ("mouse", "rf_test", "else if (v == 2) *d = 1;", "else if (v == 2) *d = 2;"), ("mouse", "rf_test", "| 0x12C000u;", "| 0x12D000u;"),
       ("mouse", "led_thread", "dst[1] = (u8)(g * 80 / 100);", "dst[1] = (u8)(g * 81 / 100);"), ("mouse", "led_thread", "if (s <= 1 || first)", "if (s <= 2 || first)"),
       ("mouse", "led_thread", "R16(0x2300450A) = 0; R16(0x23004508) = 1;", "R16(0x2300450A) = 0; R16(0x23004508) = 0;"), ("mouse", "led_thread", "(R8(0x2300AE7D) ? 0x63u : 0x3E7u)", "(R8(0x2300AE7D) ? 0x64u : 0x3E7u)"),
       ("mouse", "led_thread", "if (c > 0xA6)", "if (c >= 0xA6)"), ("mouse", "led_thread", "v = (v + 1) * 255;", "v = v * 255;"), ("mouse", "led_thread", "C[0] = (u8)(t - 1);", "C[0] = (u8)t;"),
       ("mouse", "led_thread", "if (n <= 0x27)", "if (n <= 0x28)"),
       ("mouse", "btn_dispatch", "code << (v - 1)", "code << v"), ("mouse", "btn_dispatch", "u8 rep[8] = { m, 0", "u8 rep[8] = { m, 1"),
       ("mouse", "btn_dispatch", "bind[4], 0, 0, 0 }", "bind[3], 0, 0, 0 }"), ("mouse", "btn_dispatch", "(u16)(R16(0x2300A91E) | 1u << btn)", "(u16)(R16(0x2300A91E) | 2u << btn)"),
       ("dongle", "radio_irq", "x -= 6;", "x -= 5;"), ("dongle", "radio_irq", "(u8)(0xC8 - f)", "(u8)(0xC7 - f)"), ("dongle", "radio_irq", "(n + 20) % 39", "(n + 21) % 39"),
       ("dongle", "radio_irq", "R8(0x23008419) = 1;", "R8(0x23008419) = 0;"), ("dongle", "radio_irq", "h[0x189] = 4;", ""), ("dongle", "radio_irq", "a - 0x11 > 4", "a - 0x11 > 3"),
       ("dongle", "slot_miss", "SLOTCNT + 2", "SLOTCNT + 1"), ("dongle", "slot_miss", "c <= 1", "c < 1"), ("dongle", "slot_next", "WINDOW - 0xAu", "WINDOW - 0xBu"),
       ("dongle", "slot_irq", "t[0x540 / 4] = 0;", ""),
       ("dongle", "rx_dispatch", "dir ? 1 : 0xFF", "dir ? 0xFF : 1"),
       ("dongle", "report_build", "id | 0x80", "id"), ("dongle", "report_submit", "a_set(BUSY, 1);", ""), ("dongle", "hid_in_complete", "ring_pop(2);", ""),
       ("dongle", "hid_sof", "> 0x7A", ">= 0x7A"), ("dongle", "ack_payload", "o[3] = R8(0x2300841B);", ""), ("dongle", "push_msg", "n >= 16 ? 16 : n", "n"),
       ("dongle", "ring_take", "copy(d, s + 1, s[0]);", "copy(d, s + 2, s[0]);")]


def test_dispatch_with_the_click_module():
    """btn_dispatch built with MOD_CLICK equals stock with click-core's value edit (a full queue drops the new event: 0x230017CE b -> the exit);
    without MOD_CLICK it differs from that (the comparison sees the edit). src/mouse_build.py leaves the edit out when our C is in."""
    patch = [(0x0E08762A - 0x0E086AB4 + 0x23000C58, b"\xc8\xe7")]
    bad, table = sd.check("mouse", 1500, only="btn_dispatch", patches=patch, defines=["MOD_CLICK=1"], verbose=False)
    assert not bad, bad[0]
    assert table[0][3] > 0.97
    bad, _ = sd.check("mouse", 800, only="btn_dispatch", patches=patch, verbose=False)
    assert bad


def test_send_with_the_click_module():
    """btn_send built with MOD_CLICK equals stock with click-core's value edit at 0x0E06A6CA (a full queue drops the new event)."""
    patch = [(0x0E06A6CA, b"\xe8\xe7")]
    bad, table = sd.check("mouse", 1500, only="btn_send", patches=patch, defines=["MOD_CLICK=1"], verbose=False)
    assert not bad, bad[0]
    assert table[0][3] > 0.95
    bad, _ = sd.check("mouse", 800, only="btn_send", patches=patch, verbose=False)
    assert bad


def test_liftoff_with_anti_slam(monkeypatch):
    """btn_liftoff built with MOD_ANTISLAM calls anti-slam's handlers where stock's sites call the stock ones (stock's two call sites pointed at
    the same stubs): equal; without the define it differs (the stock functions called instead)."""
    f = next(x for x in sd.FNS["mouse"] if x.name == "btn_liftoff")
    monkeypatch.setattr(f, "stubs", {**f.stubs, sd.AS_STUBS[0]: (["r0"], None), sd.AS_STUBS[1]: ([], None)})
    patch = [(0x0E068A30, sd.thumb_bl(0x0E068A30, sd.AS_STUBS[0])), (0x0E068AD2, sd.thumb_bl(0x0E068AD2, sd.AS_STUBS[1]))]
    bad, table = sd.check("mouse", 1500, only="btn_liftoff", patches=patch, defines=["MOD_ANTISLAM=1"], verbose=False)
    assert not bad, bad[0]
    assert table[0][3] > 0.97
    bad, _ = sd.check("mouse", 600, only="btn_liftoff", patches=patch, verbose=False)
    assert bad


@pytest.mark.parametrize("dev,fn,old,new", MUT)
def test_mutation_is_caught(dev, fn, old, new):
    bad, _ = sd.check(dev, 2500 if fn == 'radio_irq' else 3000 if fn in ('slot_boundary', 'btn_main') else 600, only=fn, mut=(old, new), verbose=False)
    assert bad


def test_ring_put_unlocks():
    """Stock's ring_put returns with basepri raised when the entry does not fit its slot; ours does not (a deliberate deviation)."""
    blob, at, _ = sd.build("dongle")
    m = sd.Machine("dongle", blob)
    mem = [(0x23005DDC, bytes([0, 1, 0, 0, 4, 8])), (sd.OUTB, bytes(32))]
    stock, ours = m.run(0x23000B74, 0, [0, sd.OUTB, 16], mem), m.run(at["ring_put"], 0, [0, sd.OUTB, 16], mem)
    assert stock["r0"] == ours["r0"] == 0 and stock["regs"][-1] == 0x60 and ours["regs"][-1] == 0


# ---- the images with the C linked over the stock functions (out/motion_patch.py)
import motion_patch as mp  # noqa: E402
import motion_rows  # noqa: E402


@pytest.mark.parametrize("dev", list(sd.FNS))
def test_image_equals_stock(dev):
    new, place, tramp, refs, sec, _ = mp.build(dev)
    assert not refs
    img = mp.Img(dev)
    new.codebytes = {new.run(new.base + k) for k in range(len(img.buf)) if new.buf[k] != img.buf[k]}
    assert not mp.check(dev, new, 300)
    if dev == "mouse":
        out = mp.build(dev, mut=("out[0] = 7;", "out[0] = 6;"))[0]      # the image check sees a wrong line
        out.codebytes = {out.run(out.base + k) for k in range(len(img.buf)) if out.buf[k] != img.buf[k]}
        assert mp.check(dev, out, 100, only=["frame_build"])


@pytest.mark.parametrize("dev", list(sd.FNS))
def test_usual_paths_cost(dev):
    """The usual states: at most a few instructions over stock on any (the rule is plan/22 section 3; these are the known exceptions' bounds)."""
    for name, a, b, _ in motion_rows.rows(dev):
        assert b <= a + 4, (name, a, b)


@pytest.mark.parametrize("dev", list(sd.FNS))
def test_hex_is_the_checked_image(dev, tmp_path):
    import ko1_flash
    new = mp.build(dev)[0]
    p = str(tmp_path / "x.hex")
    mp.write_hex(dev, new, p)
    base, buf = ko1_flash.load_hex(p)[:2]
    assert base == new.base and bytes(buf) == bytes(new.buf)


def test_no_raw_stock_flash_address():
    """In a source build stock's code and constants move (EXT: S_ symbols, RODATA: d_rodata); a raw 0x0E06....-0x0E08.... in our C points at
    whatever is there then (proto_cmd's factory copy and btn_init's thread entry did, 2026-12-02)."""
    import re
    text = re.sub(r"/\*.*?\*/", "", open(os.path.join(sd.ROOT, "fw", "motion", "mouse_motion.c")).read(), flags=re.S)
    bad = [l.strip() for l in text.split("\n") for m in re.finditer(r"0x0E0[6-8][0-9A-Fa-f]{4}", l) if not re.search(r"(EXT|RODATA)\($", l[:m.start()])]
    assert not bad, bad


def test_ram_addresses_are_whole():
    """A source build moves stock's RAM by rewriting each 0x23xxxxxx literal in our C (work/relink.py ram_text); an address put together from a
    base and an offset is not rewritten and lands in the old RAM (btn_init's binding pointers did: a BusFault at boot, 2026-12-02)."""
    import re
    text = re.sub(r"/\*.*?\*/", "", open(os.path.join(sd.ROOT, "fw", "motion", "mouse_motion.c")).read(), flags=re.S)
    assert not re.findall(r"0x2300+u?\s*[+|]", text)


def test_status_yield():
    """MOD_YIELD (plan/38): a pending status chunk (queue 4) waits while motion is queued, at most SY_MAX (16) slots in a row; with nothing else
    queued it goes at once. Stock (no define) sends the chunk first."""
    def q(i, entries, cap=24):                             # (queue i of 0x2300B4E9: head at len(entries), tail 0; full at cap)
        n = len(entries); hdr = bytes([1 if n == cap else 0, 0 if n else 1, n % cap, 0, cap, 12])
        return [(0x2300B4E9 + 0x12A * i, hdr + bytes(4) + b"".join(e.ljust(12, b"\0") for e in entries))]
    def run(defines, motion, slots, cap=24):
        blob, at, _ = sd.build("mouse", defines=defines); m = sd.Machine("mouse", blob)
        mem = q(0, []) + q(1, []) + q(2, [b"\x05\x00\x07\x00"] * (20 if cap > 1 else 1) if motion else [], cap) + q(4, [b"\x06\x14\x19\x62\0\0\0", b"\x04\x2c\0\0\0"])
        mem += [(0x2300B1F4, bytes(0x20)), (0x2300B1F8, b"\x04"), (0x2300B20B, b"\0\0\0")]
        kinds = []
        for k in range(slots):
            r = m.run(at["frame_build"], k, [sd.OUTB], mem)
            ram = r["ram"]; kinds.append(ram[sd.OUTB - 0x23000000 + 2])
            mem = [(0x23000000, ram[:0x40000])]           # (the next slot starts from this one's RAM)
            mem += [(0x2300B1FA, b"\0")]                   # (the slot sent the frame: stock clears B1FA at the send)
        return kinds
    assert run([], True, 1) == [0x14]                      # (stock: the chunk first; its header byte at out[2])
    y = run(["MOD_YIELD=1"], True, 18)
    assert y[:16] == [2] * 16 and y[16] == 0x14, y         # (16 motion frames, then the chunk anyway)
    assert run(["MOD_YIELD=1"], False, 1) == [0x14]        # (nothing else queued: at once)
    assert run(["MOD_YIELD=1"], True, 2, cap=1) == [2, 0x14]   # (queue depth 1, its one entry: full, which q_count reads as 0; the motion first)


def test_sensor_init_without_a_driver_init():
    """sensor_init's branch for a driver with no init (stock's ROM table has one: the check zeroes it, 0x0E086454 + 4): the driver cleared, 0."""
    bad, table = sd.check("mouse", 600, only="sensor_init", patches=[(0x0E086458, bytes(4))], verbose=False)
    assert not bad, bad[0]
    assert "0xe070862" not in table[0][9]                  # (the branch reached)
