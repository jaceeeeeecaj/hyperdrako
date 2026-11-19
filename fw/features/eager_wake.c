/* eager_wake.c -- eager motion wake (module `eager-wake`, out/modbuild.py), the C version of its production modes (plan/21 section 10).

   After EW_IDLE_* empty reads the sensor's MOTION pin (P0.09) gets a GPIOTE channel armed for its falling edge; the edge asks the read's owner for
   a read now instead of at the next read tick, one shot per pause:
     retime   the read timer's next compare moves to now (+EW_LEAD); vector 418 (ew_wert) puts the period back      (EW_MODE_RETIME)
     request  a request flag + the read interrupt pended in software; the read interrupt does one extra read      (EW_MODE_REQUEST)
              on the stock layout (TIMER130 CC0 = period), on plock's (CC0 = the read, CC1 = the period; EW_LAYOUT_CC01) or on rlock's
              timer (TIMER021, its interrupt 41 in front of rlock's handler: EW_RQ41)
   Every address, offset and mode comes from the composer as -D (out/modbuild.py ew_c_defines); every MUT_* is one mutation of the module.

   Entry points and their callers (the register contract is the caller's):
     ew_wewi  per read, from the direct path after the motion callback (wireless): plain call, scratch registers only
     ew_wewa  arms the channel; tail-called from ew_wewi
     ew_wewv  software ISR entry 105 (GPIOTE130): our edge's work, then always the next GPIOTE client (ew_next), registers and lr as entered
     ew_wert  vector 418 (the read timer's direct ISR) in retime / request: our part, else the stock ISR (stock_isr418), lr as entered
     ew_werq  vector 41 with rlock: the extra read, else rlock's handler (rlock_wriq) */
#include <stdint.h>
#include "stock.h"

#define R32(a) (*(volatile uint32_t *)(uintptr_t)(a))
#define R16(a) (*(volatile uint16_t *)(uintptr_t)(a))
#define R8(a)  (*(volatile uint8_t *)(uintptr_t)(a))
#define S8(o)  R8(EW_STATS + (o))
#define S16(o) R16(EW_STATS + (o))

typedef void (*fn_t)(void);
extern void ew_next(void);             /* the next GPIOTE client, or the stock shim */
extern uint32_t stock_gpiote_alloc(const void *inst, uint8_t *ch);   /* nrfx: 0x0BAD0000 = success (low half 0) */
extern void stock_isr418(void);
extern void stock_isr_pm(void);
extern void stock_isr_exit(void);
#if EW_RQ41
extern void rlock_wriq(void);
#endif

void ew_wewa(void);

static inline uint32_t irq_save(void)
{
    uint32_t p;
    __asm__ volatile("mrs %0, primask\n\tcpsid i" : "=r"(p) : : "memory");
    return p;
}

static inline void irq_restore(uint32_t p)
{
    __asm__ volatile("msr primask, %0" : : "r"(p) : "memory");
}

static inline void count(uint32_t off)
{
#if EW_STAT && !defined(MUT_NOCNT)
    S16(off) = (uint16_t)(S16(off) + 1);
#else
    (void)off;
#endif
}

/* eager-wake.stats=on (EW_SC = the STATS offset of the per-stage counters, u16, wrapping; read by ew_stats.c): */
#define SC_TICK 0      /* eager reads run: request, the tick op called; retime, a moved read put back by the read ISR */
#define SC_BURST 2     /* request with click-core: the tick op started an SPI burst (click-core's poll hook took the mark inside it) */
#define SC_EDEC 4      /* decodes that were an eager read's (WEWI with the in-flight flag set) */
#define SC_EMOT 6      /*   of those, with motion */
#define SC_REG 8       /* every other decode (regular reads) */
#define SC_MERGE 10    /* request: the read interrupt found a regular read due as well (the request merged into it) */
#define SC_FLIGHT 12   /* u8: 1 from an eager read's start to its decode */
static inline __attribute__((unused)) void sc(uint32_t off)
{
#if EW_SC && !defined(MUT_NOSC)
    S16(EW_SC + off) = (uint16_t)(S16(EW_SC + off) + 1);
#else
    (void)off;
#endif
}

static inline __attribute__((unused)) void sc_flight(void)
{
#if EW_SC
    S8(EW_SC + SC_FLIGHT) = 1;
#endif
}

/* the sensor driver's tick op ([ops] + 0x40), when the driver is up */
static inline __attribute__((unused)) fn_t tick_op(void)
{
    uintptr_t ops = R32(EW_API);
    return ops ? (fn_t)(uintptr_t)R32(ops + 0x40) : 0;
}

/* ------------------------------------------------------------------ per read: the idle count, arming at the threshold */
__attribute__((used)) void ew_wewi(void)
{
    uintptr_t st = EW_STATS;                /* one base register for both (the empty asm keeps the compiler from loading two 32-bit constants:
                                               the per-read path is held to the assembly's cost) */
    __asm__("" : "+r"(st));
#if EW_SC
    if (S8(EW_SC + SC_FLIGHT)) {
#ifndef MUT_NOFLIGHT
        S8(EW_SC + SC_FLIGHT) = 0;
#endif
        sc(SC_EDEC);
        if (*(volatile uint32_t *)(st - (EW_STATS - EW_SAMPLE)) != 0)
            sc(SC_EMOT);
    } else {
        sc(SC_REG);
    }
#endif
    if (*(volatile uint32_t *)(st - (EW_STATS - EW_SAMPLE)) != 0) {     /* this read had motion */
#ifndef MUT_NOZERO
        *(volatile uint8_t *)(st + EW_IDLE) = 0;
#endif
        return;
    }
    uint8_t n = S8(EW_IDLE);
    if (n == 0xFF)
        return;
    n = (uint8_t)(n + 1);
    S8(EW_IDLE) = n;
#if EW_IDLE_READS
    if (n == EW_IDLE_READS)
        ew_wewa();
#else
    uint32_t thr = (uint32_t)R8(EW_TPMS) * EW_IDLE_MS;  /* ms x read ticks per ms at the current rate, at most 254 */
    if (thr > 254)
        thr = 254;
#ifdef MUT_IDLEMS
    thr = 8;
#endif
    if (n == thr)
        ew_wewa();
#endif
}

/* ------------------------------------------------------------------ arm the MOTION channel (allocated once, from the stock allocator) */
__attribute__((used)) void ew_wewa(void)
{
    uint8_t c = S8(EW_CH);
    uint32_t ch;
    if (c == 0xFF)                          /* none free */
        return;
    if (c == 0) {
#ifndef MUT_NOALLOC
        uint8_t got[8];
        if (stock_gpiote_alloc((const void *)EW_INST, got) & 0xFFFF) {
            S8(EW_CH) = 0xFF;
            return;
        }
        ch = got[0];
#else
        ch = 0;
#endif
        S8(EW_CH) = (uint8_t)(ch + 1);
        R32(EW_GPIOTE + EW_CFG + 4 * ch) = EW_CONFIG;
    } else {
        ch = (uint32_t)c - 1;
    }
    R32(EW_GPIOTE + EW_EVT + 4 * ch) = 0;
    (void)R32(EW_GPIOTE + EW_EVT + 4 * ch);
    R32(EW_GPIOTE + EW_INTENSET) = 1u << ch;
}

/* ------------------------------------------------------------------ the edge: ask the read's owner */
static inline void edge_action(void)
{
    uint32_t p = irq_save();
#if EW_MODE_RETIME
    if (S16(EW_SAVED) == 0) {
        R32(EW_RT + 0x4C) = 1;              /* capture the count into CC3 */
        uint32_t cnt = R32(EW_RT + 0x54C), per = R32(EW_RT + 0x540);
        if (cnt >= EW_GUARD && cnt + EW_GUARD < per) {
            uint32_t at = cnt + EW_LEAD;
#ifndef MUT_NORT
            R32(EW_RT + 0x540) = at;
#endif
#ifndef MUT_NOVERIFY
            R32(EW_RT + 0x4C) = 1;          /* already at or past the new compare: the period goes straight back, nothing saved */
            if (R32(EW_RT + 0x54C) >= at) {
                R32(EW_RT + 0x540) = per;
                irq_restore(p);
                return;
            }
#endif
            S16(EW_SAVED) = (uint16_t)per;
            count(EW_NREAD);
        }
    }
#elif EW_LAYOUT_CC01 || EW_RQ41
    /* CC0 = the read inside the period, CC1 = the period: not within EW_SPACE after the read, not within EW_GUARD before the next */
    if (S8(EW_SAVED) == 0
#if EW_RQ41 && !defined(MUT_NOLOCK)
        && S8(EW_RL_ST) != 0                /* only while rlock holds the read */
#endif
    ) {
        R32(EW_T + EW_CAP_TASK) = 1;
        int32_t d = (int32_t)(R32(EW_T + EW_CAP_CC) - R32(EW_T + 0x540));
        int32_t per = (int32_t)R32(EW_T + 0x544);
        int ok = d >= 0 ? (d >= EW_SPACE && per - d > EW_GUARD) : ((uint32_t)(-d) > EW_GUARD && d + per >= EW_SPACE);
        if (ok) {
            S8(EW_SAVED) = 1;
#ifndef MUT_NOPEND
            R32(EW_ISPR) = EW_ISPR_BIT;
#endif
            count(EW_NREAD);
        }
    }
#else /* request, stock layout: CC0 = the period */
    if (S8(EW_SAVED) == 0) {
        R32(EW_RT + 0x4C) = 1;
        uint32_t cnt = R32(EW_RT + 0x54C), per = R32(EW_RT + 0x540);
        if (cnt >= EW_SPACE && cnt + EW_GUARD < per) {
            S8(EW_SAVED) = 1;
#ifndef MUT_NOPEND
            R32(EW_ISPR) = EW_ISPR_BIT;
#endif
            count(EW_NREAD);
        }
    }
#endif
    irq_restore(p);
}

__attribute__((used)) void ew_wewv(void)
{
    uint32_t ch = (uint32_t)S8(EW_CH) - 1;
    if (ch < 8 && ((R32(EW_GPIOTE + EW_INTENSET) >> ch) & 1)) {
        volatile uint32_t *ev = (volatile uint32_t *)(uintptr_t)(EW_GPIOTE + EW_EVT + 4 * ch);
        if (*ev) {
            *ev = 0;
            (void)*ev;
#ifndef MUT_NOCLR
            R32(EW_GPIOTE + EW_INTENCLR) = 1u << ch;   /* one shot: re-armed by the idle count */
#endif
            count(EW_NEDGE);
            S8(EW_IDLE) = 0;
            edge_action();
        }
    }
    [[clang::musttail]] return ew_next();
}

/* ------------------------------------------------------------------ vector 418, the read timer's direct ISR */
#if EW_MODE_RETIME
__attribute__((used)) void ew_wert(void)
{
    uint16_t s = S16(EW_SAVED);
    if (s) {                                /* a re-timed period: back to normal before the stock ISR */
#ifndef MUT_NORESTORE
        R32(EW_RT + 0x540) = s;
#endif
        S16(EW_SAVED) = 0;
        sc(SC_TICK);
        sc_flight();
#if EW_MARK
        S8(EW_EAGER_OFF) = 1;                       /* the moved read: click-core's poll skips it and takes the mark */
#endif
    }
    [[clang::musttail]] return stock_isr418();
}
#elif !EW_RQ41
__attribute__((used)) void ew_wert(void)
{
    if (S8(EW_SAVED)) {
        S8(EW_SAVED) = 0;
#ifndef MUT_NOEVT
        if (R32(EW_RT + 0x140)) {           /* a regular read is due anyway: the stock ISR does it */
            sc(SC_MERGE);
            goto stock;
        }
#endif
        fn_t t = tick_op();
        if (t) {
#if EW_MARK
            S8(EW_EAGER_OFF) = 1;                   /* an eager read: click-core's poll skips it (its filters count regular reads) */
#endif
#ifndef MUT_NOTICK
            t();
#endif
            sc(SC_TICK);
#if EW_MARK
#if EW_SC
            if (S8(EW_EAGER_OFF) == 0) {    /* the poll hook took the mark: a burst started */
                sc(SC_BURST);
                sc_flight();
            }
#endif
            S8(EW_EAGER_OFF) = 0;
#else
            sc_flight();
#endif
#if EW_SKIP && !defined(MUT_NOSKIP)
            if (R8(EW_DIV) == 1)            /* without live-delta: the next regular read once skipped (no backlog in the radio queue) */
                S8(EW_SKIP_OFF) = 1;
#endif
        }
        stock_isr_pm();
        stock_isr_exit();
        return;
    }
#if EW_SKIP
    if (S8(EW_SKIP_OFF) && R32(EW_RT + 0x140)) {
        S8(EW_SKIP_OFF) = 0;
#ifndef MUT_NOSKIPCLR
        R32(EW_RT + 0x140) = 0;
        (void)R32(EW_RT + 0x140);
#endif
        stock_isr_pm();
        stock_isr_exit();
        return;
    }
#endif
stock: __attribute__((unused));
    [[clang::musttail]] return stock_isr418();
}
#endif

/* ------------------------------------------------------------------ vector 41 with rlock */
#if EW_RQ41
__attribute__((used)) void ew_werq(void)
{
    if (S8(EW_SAVED) == 0)
        goto wriq;
    S8(EW_SAVED) = 0;
#ifndef MUT_NOEVT
    if (R32(EW_T + 0x140))
        goto wriq;
#endif
#ifndef MUT_NOLOCK
    if (S8(EW_RL_ST))
#endif
    {
        fn_t t = tick_op();
        if (t) {
#if EW_MARK
            S8(EW_EAGER_OFF) = 1;
#endif
#ifndef MUT_NOTICK
            t();
#endif
#if EW_MARK
            S8(EW_EAGER_OFF) = 0;
#endif
        }
    }
    stock_isr_pm();
    stock_isr_exit();
    return;
wriq: __attribute__((unused));
    [[clang::musttail]] return rlock_wriq();
}
#endif
