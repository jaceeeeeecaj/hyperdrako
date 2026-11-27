/* s_read.c -- S-READ, the owner of the sensor read (plan/21 section 4, plan/22 section 6 step 2): vector 418, the read timer's interrupt, in C.

   Stock's handler (0x0E06C0A8, read 2026-11-19) does, on TIMER130 EVENTS_COMPARE[0]:
     1. clear the event;
     2. the tick dispatcher (0x0E0709B4): a divider (count SR_TCNT against SR_TDIV, 0 = never), then the sensor driver's tick op ([SR_API] + 0x40),
        or, with no driver, its own fallback path;
     3. the scroll wheel: its own divider (SR_WCNT against SR_WLIM, then the profile's sub-divider [SR_PROF + 0xD6 x profile + 0x17] counted in
        SR_WCNT2), then the quadrature decoder (0x0E06A9C4, r0 = 0);
     4. always: ISR_DIRECT_PM (0x0E073844), then the reschedule check (0x0E073384).
   This handler does the same itself, calling stock only for the tick op (or the whole dispatcher when no driver is up), the decoder and step 4,
   so the read is ours to schedule: an eager read (eager-wake request) is a direct tick-op call with the wheel and the grid untouched; the read
   after an eager one with motion is skipped by not ticking, not by leaving the handler (the wheel still runs); a re-timed period goes back here.
   Equivalence with stock for regular ticks: the S-READ check (out/modbuild.py sread_check) runs both on random states.

   Compiled with eager_wake.c's -D (EW_*: its RAM, modes, mutations) and SR_* (stock addresses, out/modbuild.py sread_defines). */
#include <stdint.h>

#define R32(a) (*(volatile uint32_t *)(uintptr_t)(a))
#define R16(a) (*(volatile uint16_t *)(uintptr_t)(a))
#define R8(a)  (*(volatile uint8_t *)(uintptr_t)(a))
#define S8(o)  R8(EW_STATS + (o))
#define S16(o) R16(EW_STATS + (o))

typedef void (*fn_t)(void);
extern void stock_tick_dispatch(void);          /* 0x0E0709B4: divider + tick op, or the no-driver path */
extern void stock_wheel(uint32_t zero);         /* 0x0E06A9C4: the scroll wheel's quadrature decoder */
extern void stock_isr_pm(void);
extern void stock_isr_exit(void);

#define SR_EVT (EW_RT + 0x140)                  /* EVENTS_COMPARE[0] */

#if EW_SC
#define SC_TICK 0
#define SC_BURST 2
#define SC_MERGE 10
#define SC_FLIGHT 12
static inline void sc(uint32_t off)
{
#ifndef MUT_NOSC
    S16(EW_SC + off) = (uint16_t)(S16(EW_SC + off) + 1);
#else
    (void)off;
#endif
}
#endif

static inline fn_t tick_op(void)
{
    uintptr_t ops = R32(EW_API);
    return ops ? (fn_t)(uintptr_t)R32(ops + 0x40) : 0;
}

/* step 2: the tick dispatcher's divider, then the tick op (stock's own dispatcher when no driver is up: its fallback path) */
static inline void tick(void)
{
    if (!tick_op()) {
        stock_tick_dispatch();
        return;
    }
    uint8_t c = (uint8_t)(R8(SR_TCNT) + 1);
    uint8_t d = R8(SR_TDIV);
    R8(SR_TCNT) = c;
    if (c < d || d == 0)
        return;
    R8(SR_TCNT) = 0;
    tick_op()();
}

/* step 3: the scroll wheel's dividers, then the decoder */
static inline void wheel(void)
{
    uint8_t c = (uint8_t)(R8(SR_WCNT) + 1);
    R8(SR_WCNT) = c;
    volatile uint8_t *prof = (volatile uint8_t *)(uintptr_t)(SR_PROF + 0xD6u * R8(SR_PROF + 4));
    if (R8(SR_WLIM) > c) {
        if (prof[0x17] == 0)
            stock_wheel(0);
        return;
    }
    R8(SR_WCNT) = 0;
    uint8_t d = prof[0x17];
    if (d) {
        uint8_t e = (uint8_t)(R8(SR_WCNT2) + 1);
        if (e < d) {
            R8(SR_WCNT2) = e;
            return;
        }
        R8(SR_WCNT2) = 0;
    }
    stock_wheel(0);
}

/* an eager read: the tick op now (click-core's poll skips it: the mark), the grid and the wheel untouched */
static inline __attribute__((unused)) void eager_read(void)
{
    fn_t t = tick_op();
    if (!t)
        return;
#if EW_MARK
    S8(EW_EAGER_OFF) = 1;
#endif
#ifndef MUT_NOTICK
    t();
#endif
#if EW_SC
    sc(SC_TICK);
#endif
#if EW_MARK
#if EW_SC
    if (S8(EW_EAGER_OFF) == 0) {               /* the poll hook took the mark: a burst started */
        sc(SC_BURST);
        S8(EW_SC + SC_FLIGHT) = 1;
    }
#endif
    S8(EW_EAGER_OFF) = 0;
#elif EW_SC
    S8(EW_SC + SC_FLIGHT) = 1;
#endif
#if EW_SKIP && !defined(MUT_NOSKIP)
    if (R8(SR_TDIV) == 1)                      /* without live-delta: the next regular read is skipped once if this one's decode carries motion */
#ifndef MUT_SKIPMOT
        S8(EW_SKIP_OFF) = 2;                   /* (2 = undecided: WEWI decides at the decode) */
#else
        S8(EW_SKIP_OFF) = 1;
#endif
#endif
}

__attribute__((used)) void s_read_isr(void)
{
#if MOD_PHASELOCK
    { extern void pl_capture(void); pl_capture(); }        /* (the slot timer's count at the read's start, for the phase lock at the end) */
#endif
#if EW_MODE_RETIME
    uint16_t s = S16(EW_SAVED);
    if (s) {                                   /* a re-timed period: back to normal; this compare is the moved read */
#ifndef MUT_NORESTORE
        R32(EW_RT + 0x540) = s;
#endif
        S16(EW_SAVED) = 0;
#if EW_SC
        sc(SC_TICK);
        S8(EW_SC + SC_FLIGHT) = 1;
#endif
#if EW_MARK
        S8(EW_EAGER_OFF) = 1;                  /* the moved read: click-core's poll skips it and takes the mark */
#endif
    }
#endif
    int regular = R32(SR_EVT) == 1;
#if !EW_MODE_RETIME
    if (S8(EW_SAVED)) {                        /* an eager request (eager-wake's edge) */
        S8(EW_SAVED) = 0;
#ifndef MUT_NOEVT
        if (regular) {                         /* a regular read is due anyway: that one serves it */
#if EW_SC
            sc(SC_MERGE);
#endif
        } else
#endif
            eager_read();
    }
#endif
    if (regular) {
        R32(SR_EVT) = 0;

#if EW_SKIP
        uint8_t k = S8(EW_SKIP_OFF);
        if (k) {
            S8(EW_SKIP_OFF) = 0;
#ifndef MUT_NOSKIPCLR
            if (k == 1)                        /* after an eager read with motion: no tick this time (no backlog in the radio queue); the wheel runs */
                goto wheel;
#endif
        }
#endif
        tick();
wheel: __attribute__((unused));
        wheel();
#if MOD_PHASELOCK
        {
            extern void pl_step_ext(void);              /* (the phase lock, fw/motion/mouse_motion.c, after the read is started: regular reads only, not the one eager-wake moved) */
#if EW_MODE_RETIME
            if (!s)
#endif
                pl_step_ext();
        }
#endif
    }
    stock_isr_pm();
    stock_isr_exit();
}
