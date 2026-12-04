/* click_core.c -- the click core (module `click-core`, with `anti-slam`'s part of the change path and `click-irq`'s timed press), the C version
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

extern void stock_click_report(uint32_t code, uint32_t state, uint32_t button, uint32_t entry);


/* the fast press filter length in read ticks (r8 of the assembly) */
static inline uint32_t filt(int fus)
{
    if (fus == 0)                                       /* click-irq.fast-us 0: no filter, the first tick that sees NC open */
        return 1;
    if (fus > 0)                                        /* click-irq: at least fast-us of ticks, so the timed press decides */
#ifdef MUT_FFUS
        return ((TPMS * (uint32_t)fus) >> 10) + 1;
#else
        return ((TPMS * (uint32_t)fus) >> 10) + 2;
#endif
#ifdef MUT_FILTER
    return (TPMS >> 2) + 2;
#else
    return (TPMS >> 2) + 1;
#endif
}

#define INLINE static inline __attribute__((always_inline))

/* a change of the logical state of button b from s to v (v != s): anti-slam's decision, then the report */
/* the change path: fw/features/click_change.c (its own file, so that what anti-slam adds there cannot change how this one compiles: the
   unchanged tick is the same code with anti-slam in or out, its cost gate +0) */
void ck_change(uint32_t b, uint32_t v, uint32_t s, uint32_t x);

/* the veto countdown step of button b (the assembly's r8 or 1) */
#if ASLAM && AS_PAIR
#define CHG_X(b, w0, w1, r8) (vstep(b, r8) | ((((b) ? ((w0) >> CK_NC0) : ((w1) >> CK_NC1)) & 1) << 31))
#else
#define CHG_X(b, w0, w1, r8) 0
#endif
INLINE __attribute__((unused)) uint32_t vstep(uint32_t b, uint32_t r8)
{
    (void)b;
    (void)r8;
#if CK_ML == 1 && CK_MR == 1
    return r8;
#elif CK_ML == 1
    return b == 0 ? r8 : 1;
#elif CK_MR == 1
    return b == 1 ? r8 : 1;
#else
    return 1;
#endif
}

/* safe mode: a press needs NO, a release needs NC (the two contacts agree); release fallback relfb */
INLINE __attribute__((unused)) void safe(uint32_t nc, uint32_t no, uint32_t b, uint32_t w0, uint32_t w1, uint32_t r8)
{
    uint32_t s = CK(CK_S + b), v;
#if CK_RELFB
    if (no ^ nc) {
#ifndef MUT_RELKEEP
        RF(b) = 0;
#endif
        v = nc;
        goto chg;
    }
    if (nc != 1 || s != 1) {
        RF(b) = 0;
        v = s;
        goto chg;
    }
    if (CK(CK_EDGE) == 0) {
#ifdef MUT_RELTHR
        uint32_t thr = 1;
#else
        uint32_t thr = TPMS * CK_RELFB;
#endif
        uint32_t c = (uint32_t)RF(b) + 1;
        if (c >= thr) {
            RF(b) = 0;
            v = 0;
            goto chg;
        }
        RF(b) = (uint8_t)c;
    }
    v = s;
#else
    v = (no ^ nc) ? nc : s;
#endif
chg: __attribute__((unused));
    if (v != s)
        ck_change(b, v, s, CHG_X(b, w0, w1, r8));
}

/* fast mode: a contact level held for the filter length decides; from an edge, as safe; click-irq's timed press; fastguard; release fallback */
INLINE __attribute__((unused)) void fast(uint32_t nc, uint32_t no, uint32_t b, uint32_t w0, uint32_t w1, uint32_t r8)
{
    uint32_t s = CK(CK_S + b), e = CK(CK_EDGE), v;
#if CK_CTIMER
    if (e == 0)
        goto tick;
    if (e != 1 && e - 2 == b) {                         /* this button's timed press: NC held fast-us, follow NC now */
#if CK_RELFBF && !defined(MUT_FHOLD)
        if (RF(b) & HOLD)
            goto edge;
#endif
#if CK_FGUARD && !defined(MUT_GSTALE)
        if (s != 1)
            RF(b) &= HOLD;
#endif
        CK(CK_C + b) = 0;
        v = nc;
        goto chg;
    }
#else
    if (e != 1)
        goto tick;
#endif
edge: __attribute__((unused));
#if CK_FGUARD
    if (s == 1) {
        if (no == 0) {                                  /* NO reached during this press */
            RF(b) |= SEEN;
            v = s;
            goto chg;
        }
#ifndef MUT_GEDGE
        if (!(RF(b) & SEEN)) {                          /* a press that never reached NO is not released from an edge */
            v = s;
            goto chg;
        }
#endif
    } else {
#if !defined(MUT_GSTALE) && CK_CTIMER
        RF(b) &= HOLD;
#endif
    }
#endif
    v = (no ^ nc) ? nc : s;
    goto chg;

tick: __attribute__((unused));
#if CK_RELFBF || CK_FGUARD
    {
        uint32_t rf = RF(b);
#if CK_RELFBF
        if (rf & HOLD) {                                /* hold-off after a fallback release: no fast press until a contact closes */
            if (nc != 0 && no != 0) {
                CK(CK_C + b) = 0;
                v = s;
                goto chg;
            }
            rf = 0;
            RF(b) = 0;
        }
#endif
        if (s != 1)
            goto z;
        if (no == 0)
            goto seen;
        if (nc != 1)
            goto nc_back;
#if CK_RELFBF
#ifndef MUT_FSEEN
        if (!(rf & SEEN))
            goto filter;
#else
        goto filter;
#endif
        {
#ifdef MUT_FTHR
            uint32_t thr = 1;
#else
            uint32_t thr = TPMS * CK_RELFBF;
#endif
            rf += 1;
            if ((rf & 0x3F) >= thr) {                   /* both contacts open for relfbf ms after reaching NO: released */
#ifdef MUT_FNOHOLD
                RF(b) = 0;
#else
                RF(b) = HOLD;
#endif
                CK(CK_C + b) = 0;
                v = 0;
                goto chg;
            }
            RF(b) = (uint8_t)rf;
            goto filter;
        }
#else
        goto filter;
#endif
nc_back: __attribute__((unused));
#if CK_FGUARD
        if (rf & SEEN) {                                /* pressed, NC back, NO open: a press that reached NO is released now */
            RF(b) = 0;
            CK(CK_C + b) = 0;
            v = 0;
            goto chg;
        }
#endif
z: __attribute__((unused));
        RF(b) = 0;
        goto filter;
seen: __attribute__((unused));
        RF(b) = SEEN;
    }
filter: __attribute__((unused));
#endif
#if CK_FAST_NO
    if (s == 0 && no == 0 && nc == 1) {                 /* plan/42: the bottom contact closed is a press, whatever the top contact's filter
                                                           has counted (a press faster than the filter is not later than the latch) */
        CK(CK_C + b) = 0;
        v = 1;
        goto chg;
    }
#endif
    if (nc == s) {
        CK(CK_C + b) = 0;
        v = s;
        goto chg;
    }
    {
        uint32_t c = (uint32_t)CK(CK_C + b) + 1, lim = r8;
#if CK_FUS_ANY && !defined(MUT_SYMREL)
        if (s == 1)                                     /* the release: the tick filter (the timed press only shortens presses) */
            lim = (TPMS >> 2) + 1;
#endif
        if (c >= lim) {
            CK(CK_C + b) = 0;
            v = nc;
            goto chg;
        }
        CK(CK_C + b) = (uint8_t)c;
        v = s;
    }
chg: __attribute__((unused));
    if (v != s)
        ck_change(b, v, s, CHG_X(b, w0, w1, r8));
}

#if CK_CLOG
/* plan/42: the contact log (click-core.log=on, measurement builds). At every read tick the core already reads both buttons' contacts; a
   change of them, or of the core's decision, is one entry: GRTC us (24 bits) << 8 | pressed (left bit 4, right bit 5) | the contacts (bit 0
   left NC, 1 left NO, 2 right NC, 3 right NO; 1 = open). Read over the cable by GET 0x96 'C' (fw/mouse/settings_cmd.c, work/clicks/record.py). */
#define CL_N 64u
volatile uint32_t ck_log_ring[CL_N];
volatile uint8_t ck_log_w;
static uint8_t ck_log_last;                               /* the last entry's low bits + 1 (0: none yet). Zero-initialised on purpose: an initialised
                                                              variable in our C goes to .cdata, which the relinker places on top of stock's RAM (plan/42) */
#define GRTC_L 0x5F99C770u

static void clog(void)
{
    uint32_t a = R32(CK_PORT0 + 0xC), c = R32(CK_PORT1 + 0xC);
    uint32_t e = ((a >> CK_NC0) & 1) | (((a >> CK_NO0) & 1) << 1) | (((c >> CK_NC1) & 1) << 2) | (((c >> CK_NO1) & 1) << 3)
               | ((uint32_t)(CK(CK_S) == 1) << 4) | ((uint32_t)(CK(CK_S + 1) == 1) << 5);
    if (e + 1 == ck_log_last)
        return;
    ck_log_last = (uint8_t)(e + 1);
    uint8_t w = ck_log_w;
    ck_log_ring[w % CL_N] = (R32(GRTC_L) << 8) | e;
    ck_log_w = (uint8_t)(w + 1);
}
#endif

static void core(void)
{
    volatile uint8_t *busy = &CK(CK_BUSY);
    if (__builtin_arm_ldrex(busy) != 0)
        return;
    if (__builtin_arm_strex(1, busy) != 0)
        return;
    uint32_t w0 = 0, w1 = 0;
#if CK_ML
    w0 = R32(CK_PORT0 + 0xC);
#endif
#if CK_MR
    w1 = R32(CK_PORT1 + 0xC);
#endif
#if CK_ML == 1
    fast((w0 >> CK_NC0) & 1, (w0 >> CK_NO0) & 1, 0, w0, w1, filt(CK_FUS0));
#elif CK_ML == 2
    safe((w0 >> CK_NC0) & 1, (w0 >> CK_NO0) & 1, 0, w0, w1, filt(CK_FUS0));
#endif
#if CK_MR == 1
    fast((w1 >> CK_NC1) & 1, (w1 >> CK_NO1) & 1, 1, w0, w1, filt(CK_FUS1));
#elif CK_MR == 2
    safe((w1 >> CK_NC1) & 1, (w1 >> CK_NO1) & 1, 1, w0, w1, filt(CK_FUS1));
#endif
#if CK_CLOG
    clog();
#endif
    *busy = 0;
}

#if CK_WRAP
/* ck_wckr keeps every register but ip: only for callers in assembly (click-irq.impl=asm, clicklog, btn-resync), which rely on r0..r3 */
__attribute__((naked, used)) void ck_wckr(void)
{
    __asm__ volatile("push {r0, r1, r2, r3, r4, lr}\n\t"
                     "bl ck_core\n\t"
                     "pop {r0, r1, r2, r3, r4, pc}\n");
}
#endif

__attribute__((used, noinline)) void ck_core(void)
{
    core();
}

#if CK_OWN_PINS
/* the contacts' inputs stay connected, whatever Speed Click did: one PIN_CNF per tick, round robin (input buffer connected, pull-up) */
#if CK_WRAP
__attribute__((naked, used)) void ck_wpin(void)
{
    __asm__ volatile("push {r0, r1, r2, r3, ip, lr}\n\t"
                     "bl ck_pin\n\t"
                     "pop {r0, r1, r2, r3, ip, pc}\n");
}
#endif

static const uint32_t pincnf[] = {CK_PINCNF_LIST};

__attribute__((used, noinline)) void ck_pin(void)
{
    uint32_t n = sizeof pincnf / sizeof pincnf[0];
    uint32_t i = R8(CK_PIN_IDX);
    if (i >= n)
        i = 0;
#ifndef MUT_NORR
    R8(CK_PIN_IDX) = (uint8_t)(i + 1 < n ? i + 1 : 0);
#endif
    uint32_t v = R32(pincnf[i]);
#ifndef MUT_NOHEAL
    if ((v & 0xE) != 0xC)
        R32(pincnf[i]) = (v & ~0xEu) | 0xC;
#else
    (void)v;
#endif
}
#endif
