/* chanset.c -- module chanset (was out/rx_chanset_patch.py): the link's 5 channels by setting. The stock generator 0x23000E90 runs first, then its table is
   replaced by the run-time override (OVR, magic "CHAN", group 6 cmd 0x78) or the built-in set (CHANSET_CONF), if valid. Auto: one scan at boot picks the quietest
   channel. Single mode (all five the same and the radio on it): the slot-timer interrupt's hop step is skipped (fw/motion slot_miss, chanset_single). */
#include "dongle.h"
#define OVR    0x23028180u
#define MAGIC  0x4E414843u                                 /* "CHAN" */
#define SCAN   0x23028200u
#define SMAGIC 0x4E414353u                                 /* "SCAN" */
#define SEARCH 0x23002EA7u
#define SMODE  0x23006DE6u
#define RAD(o) R32(RADIO_ + (o))
#ifndef CHANSET_CONF                                       /* flag (0 stock, 1 static, 2 auto), 5 channels (2400 + n MHz) */
#define CHANSET_CONF 0, 0, 0, 0, 0, 0
#endif
__attribute__((used)) const u8 chanset_conf[8] = { CHANSET_CONF };
extern void orig_23000e90(void);                           /* the stock generator */

static u32 apart(u32 a, u32 b) { return a > b ? a - b : b - a; }

static int guarded(u32 ch)                                 /* more than 2 away from the search pair (as stock's own rule) */
{
    u32 m = R8(SMODE);
    if (m > 1)
        return 1;
    const volatile u8 *s = (const volatile u8 *)(uintptr_t)(SEARCH + 2 * m);
    return apart(ch, s[0]) > 2 && apart(ch, s[1]) > 2;
}

void chanset_gen(void)
{
    orig_23000e90();
    R8(OVR + 13) = (u8)(R8(OVR + 13) + 1);
    const volatile u8 *src;
    u32 st;
    if (R32(OVR) == MAGIC) {
        src = (const volatile u8 *)(OVR + 4);
        st = 2;
    } else if (chanset_conf[0] == 1) {
        src = chanset_conf + 1;
        st = 1;
    } else if (chanset_conf[0] == 2 && R32(SCAN) == SMAGIC && R8(SCAN + 9) == 0) {
        src = (const volatile u8 *)(SCAN + 4);
        st = 4;
    } else {
        R8(OVR + 12) = 0;
        return;
    }
    for (u32 k = 0; k < 5; k++)
        if (src[k] < 2 || src[k] > 80 || !guarded(src[k])) {
            R8(OVR + 12) = 3;
            return;
        }
    for (u32 k = 0; k < 5; k++)
        R8(HOP_TAB + k) = src[k];
    R8(OVR + 12) = (u8)st;
}

int chanset_single(void)                                   /* one channel, and the radio there: no hop step */
{
    u32 c = R8(HOP_TAB);
    for (u32 k = 1; k < 5; k++)
        if (R8(HOP_TAB + k) != c)
            return 0;
    return R8(CUR_CH) == c && (RAD(0x708) & 0x7F) == c && (int)RAD(0x70C) >= 0;
}

static int disable(void)                                   /* 0: the radio is off */
{
    RAD(0x10) = 1;
    for (u32 n = 60000; n; n--)
        if (RAD(0x520) == 0)
            return 0;
    return 1;
}

static int wait_state(u32 s)
{
    for (u32 n = 60000; n; n--)
        if (RAD(0x520) == s)
            return 1;
    return 0;
}

static void spin(u32 n)
{
    while (n--)
        __asm__ volatile("");
}

void chanset_scan(void)                                    /* the link start's call of the generator (once, at boot) */
{
    R32(OVR) = 0;                                          /* a boot: the run-time override is forgotten */
    if (chanset_conf[0] == 2) {
        for (u32 k = 0; k < 136; k += 4)
            R32(SCAN + k) = 0;
        for (u32 k = 0; k < 40; k++)
            R8(SCAN + 12 + k) = 0xFF;
        R8(SCAN + 11) = 40;
        u32 en = R32(0xE000E104) & 0x1100;                 /* IRQ 40 / 44 held off */
        R32(0xE000E184) = 0x1100;
        __asm__ volatile("dsb\n isb" ::: "memory");
        u32 sh = RAD(0x400), fr = RAD(0x708), mo = RAD(0x500), res = 1;
        RAD(0x400) = 0;
        RAD(0x500) = 9;
        if (!disable()) {
            for (u32 pass = 0; pass < 4; pass++) {
                for (u32 c = 0; c < 40; c++) {
                    RAD(0x708) = 2 * c + 2;
                    RAD(4) = 1;
                    if (!wait_state(2)) goto fail;
                    RAD(8) = 1;
                    if (!wait_state(3)) goto fail;
                    for (u32 k = 0; k < 8; k++) {
                        spin(400);
                        RAD(0x14) = 1;
                        spin(64);
                        u32 r = RAD(0x718) & 0x7F;
                        if (r < R8(SCAN + 12 + c))
                            R8(SCAN + 12 + c) = (u8)r;
                        R16(SCAN + 52 + 2 * c) = (u16)(R16(SCAN + 52 + 2 * c) + r);
                    }
                    if (disable()) goto failed;
                }
                R8(SCAN + 10) = (u8)(pass + 1);
            }
            int best = -1;
            u32 bp = 0, bs = 0;
            for (u32 c = 0; c < 40; c++) {
                if (!guarded(2 * c + 2))
                    continue;
                u32 p = R8(SCAN + 12 + c), s = R16(SCAN + 52 + 2 * c);
                if (best < 0 || p > bp || (p == bp && s > bs)) {      /* the quietest: the weakest strongest sample (-dBm), then the weakest sum */
                    bp = p;
                    bs = s;
                    best = (int)c;
                }
            }
            if (best < 0)
                res = 2;
            else {
                for (u32 k = 0; k < 5; k++)
                    R8(SCAN + 4 + k) = (u8)(2 * best + 2);
                res = 0;
            }
            goto done;
fail:
            disable();
        }
failed:
done:
        R8(SCAN + 9) = (u8)res;
        RAD(0x400) = sh;
        RAD(0x708) = fr;
        RAD(0x500) = mo;
        static const u16 ev[] = { 0x200, 0x204, 0x208, 0x20C, 0x214, 0x218, 0x21C, 0x220, 0x22C, 0x230 };
        for (u32 k = 0; k < 10; k++)
            RAD(ev[k]) = 0;
        R32(0xE000E284) = 0x1000;
        R32(0xE000E104) = en;
        R32(SCAN) = SMAGIC;
    }
    chanset_gen();
}

int chanset_cmd(void)
{
    volatile u8 *q = REPLY;
    if (q[5] != 0x78)
        return 0;
    u32 op = q[6], st = 0;
    switch (op) {
    case 0: break;
    case 1:
        for (u32 k = 0; k < 5; k++)
            R8(OVR + 4 + k) = q[7 + k];
        R32(OVR) = MAGIC;
        break;
    case 2: R32(OVR) = 0; break;
    case 3:
        if (R32(OVR) != MAGIC) { st = 0xEE; break; }
        for (u32 k = 0; k < 5; k++)
            R8(HOP_TAB + k) = R8(OVR + 4 + k);
        R8(OVR + 14) = (u8)(R8(OVR + 14) + 1);
        break;
    case 5: {
        u32 page = q[7];
        q[6] = 0x43;
        if (page >= 5) { q[7] = 0xEE; return 1; }
        for (u32 k = 0; k < 32; k++)
            q[8 + k] = R8(SCAN + 32 * page + k);
        return 1;
    }
    default: st = 0xEE;
    }
    q[6] = 0x43;
    q[7] = (u8)st;
    for (u32 k = 0; k < 6; k++)
        q[8 + k] = chanset_conf[k];
    for (u32 k = 0; k < 16; k++)
        q[14 + k] = R8(OVR + k);
    for (u32 k = 0; k < 5; k++)
        q[30 + k] = R8(HOP_TAB + k);
    for (u32 k = 0; k < 4; k++)
        q[35 + k] = R8(SEARCH + k);
    q[39] = R8(SMODE);
    return 1;
}
