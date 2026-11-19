/* click_change.c -- the change path of the click core (see click_core.c), in its own file; the click core (module `click-core`, with `anti-slam`'s part of the change path and `click-irq`'s timed press), the C version
   of the assembly in out/modbuild.py _click_core_lines / _anti_slam_lines and own_pin_lines (plan/21 section 10).

   ck_wckr runs at every read tick (the poll, from the SPI burst hook), from the button edge hook (CK_EDGE 1) and from click-irq's timed press
   (CK_EDGE 2 + button). For each button in fast or safe mode it reads both contacts (NC, NO), runs that mode's filter and, on a change of the
   logical state, reports it through the stock click report function. A try-lock (CK_BUSY) keeps the poll and the interrupts from running the
   core at once. Modes, filters and every MUT_* come from the composer as -D (out/modbuild.py ck_c_defines).

   RAM (CKB = STATS + 96): +0 INJ (1 while our report runs), +1/+2 state per button (0 released, 1 pressed, 2 vetoed by anti-slam), +3/+4 filter
   count, +5 EDGE, +6 BUSY; CKB - 3 + b = the release-fallback byte (bit 7 NO reached in this press, bit 6 hold-off, bits 0..5 count); anti-slam:
   CKB + 8 hold, CKB + 10 + b the veto countdown. */
#include <stdint.h>
#include "stock.h"
#include "irq.h"

#define R32(a) (*(volatile uint32_t *)(uintptr_t)(a))
#define R8(a)  (*(volatile uint8_t *)(uintptr_t)(a))
#define CK(o)  R8(CKB + (o))
#define RF(b)  R8(CKB - 3 + (b))
#define VC(b)  R8(CKB + 10 + (b))
#define CK_INJ 0
#define CK_S 1
#define CK_C 3
#define CK_EDGE 5
#define CK_BUSY 6
#define SEEN 0x80
#define HOLD 0x40
#define TPMS ((uint32_t)R8(CK_TPMS))

/* eager-wake.stats=on: click counters (CK_STATS = their STATS address; u8, wrapping): +0/+1 left presses / releases reported, +2/+3 right,
   +4 presses held back by the landing window (each tick it holds one counts), +5 pair vetoes */
static inline __attribute__((unused)) void ck_cnt(uint32_t o)
{
#if CK_STATS && !defined(MUT_NOCKCNT)
    R8(CK_STATS + o) = (uint8_t)(R8(CK_STATS + o) + 1);
#else
    (void)o;
#endif
}

extern void stock_click_report(uint32_t code, uint32_t state, uint32_t button, uint32_t entry);

/* x (only with the pair veto): the veto countdown step | the other button's NC level << 31; computed by the caller on a change only, so the
   per-tick path carries none of anti-slam (its cost gate: +0 on an unchanged tick) */
__attribute__((noinline, cold, used)) void ck_change(uint32_t b, uint32_t v, uint32_t s, uint32_t x)
{
    (void)x;
#if ASLAM
#ifndef MUT_AS_RELEASE
    if (v == 0)
#if AS_PAIR
        goto rel;
#else
        goto pass;
#endif
#endif
    {
        uint32_t h = CK(8);
#if AS_LIFTED_ON && !defined(MUT_AS_LIFTED)
        h |= R32(AS_LIFTED);
#endif
#ifdef MUT_AS_DROP
        if (h) {
            CK(CK_S + b) = (uint8_t)v;
            return;
        }
#else
        if (h) {                                        /* the landing window: a press is not taken now */
            ck_cnt(4);
            return;
        }
#endif
    }
#if AS_PAIR
    if (s == 2)
        goto vc;
#ifndef MUT_AS_VETO
    if (!(x >> 31))                                     /* the other button's NC at rest: a press, at once */
        goto pass;
#ifndef MUT_AS_HELD
    if (CK(CK_S + (b ^ 1)) == 1)                        /* the other one is a reported press: a press */
        goto pass;
#endif
    CK(CK_S + b) = 2;                                   /* both at once: a slam, look again in AS_PAIR ms */
    ck_cnt(5);
    VC(b) = (uint8_t)(TPMS * AS_PAIR
#ifdef MUT_AS_VTICKS
                      + 1
#endif
                      );
    return;
#else
    goto pass;
#endif
vc: __attribute__((unused));
    if (CK(CK_EDGE) != 0)
        return;
    {
        int32_t c = (int32_t)VC(b) - (int32_t)(x & 0x7FFFFFFF);
        if (c > 0) {
            VC(b) = (uint8_t)c;
            return;
        }
        VC(b) = 0;
        goto pass;
    }
rel: __attribute__((unused));
    if (s != 2)
        goto pass;
#ifndef MUT_AS_SILENT
    CK(CK_S + b) = 0;
    VC(b) = 0;
    return;
#else
    goto pass;
#endif
#endif /* AS_PAIR */
pass: __attribute__((unused));
#endif /* ASLAM */
    {
#if CK_MSGQ
        /* The report goes into the button queue (k_msgq, CK_MSGQ: 7 entries, read by the button_main thread). Stock puts with no wait and, when the
           queue is full, PURGES it and puts again: every pending press / release is lost (a release lost = the button stays down on the host;
           2026-11-19: stuck buttons and missed clicks under heavy motion). So: check and report with interrupts masked; full = the change is not
           taken now (state unchanged: the next tick sees it again), counted. max_msgs 0 = not initialised yet: as stock. */
        uint32_t pm = irq_save();
        uint32_t mx = R32(CK_MSGQ + 0xC);
        (void)mx;
#ifndef MUT_NOQFULL
        if (mx && R32(CK_MSGQ + 0x20) >= mx) {
            if (R8(CK_QFULL) != 0xFF)
                R8(CK_QFULL) = (uint8_t)(R8(CK_QFULL) + 1);   /* (u8, saturating: how often a report had to wait) */
            irq_restore(pm);
            return;
        }
#endif
#endif
        CK(CK_S + b) = (uint8_t)v;
        ck_cnt(2 * b + (v ? 0 : 1));
        CK(CK_INJ) = 1;
        uint32_t prof = R8(CK_PROFILE);
        uintptr_t e = CK_PROFTAB + 7 * prof + 16 * (b + 2);
        stock_click_report(R8(e + 2), v, b + 2, e + 4);
        CK(CK_INJ) = 0;
#if CK_MSGQ
        irq_restore(pm);
#endif
    }
}

