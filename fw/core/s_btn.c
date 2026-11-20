/* s_btn.c -- the button service (module `buttons`, plan/23): every mouse button, one owner from the contacts to the report.
   Left and right (indices 2, 3) are SPDT switches: the latch below. Middle and the two side buttons (indices 4, 5, 6: P2.05, P1.07, P1.09)
   have one contact each: a level counts once it has held BT_SPST_MS at the read ticks (bounce, slam chatter and a bad read all last far
   less); their pins are sampled at every read tick. The stock debounce engine reports none of them any more (its reports and timers are
   dropped for indices 2..6).

   Design (plan/23 section 1, the reference SPDT debounce): the blade breaks one contact before it makes the other, and bounce stays on the
   contact being made or broken. So each sample of the two contacts is one of
       REST     NC closed, NO open      -> up
       PRESSED  NO closed, NC open      -> down
       FLIGHT   both open               -> keep the state (the blade between the contacts, or bouncing off one of them)
       INVALID  both closed             -> keep the state (impossible on a break-before-make switch: a bad read)
   which is the SR latch: zero added latency on the make of either contact, no timer, immune to bounce on both contacts, and a slam (an NC
   leaf lifting) cannot press because it never closes NO. Contacts are active low (closed = 0, pulled up).

   Inputs: four GPIOTE channels of its own (both edges on NC and NO of each button; from the stock allocator) -> bt_isr in front of the
   GPIOTE interrupt's other clients; and a sample at every read tick (bt_tick, the sensor burst's call site) as the safety net for an edge
   lost to a channel stock took back. Both run bt_sample under a try-lock.
   Report: a change goes through the stock report function (the profile's mapping: a mouse button, a key, a macro; wired and wireless) with
   our mark set (bt_dispatch passes ours and drops the stock engine's reports for these two buttons; bt_tstart keeps the stock engine's
   timers off them). The button queue full: the change waits a sample (stock would purge every pending event). The radio gets exactly the
   button messages stock sends for those reports: nothing of the service's own (2026-11-20: extra button messages made the receiver put
   out phantom button reports).

   RAM (BT = its STATS address): +0/+1 state (0 up, 1 down), +2 lock, +3 flags (bit 0 armed), +4..+7 channel + 1 per contact (L NC, L NO,
   R NC, R NO; 0xFF none), +8 pin heal index; flags: bit 0 armed, bit 1 our report running;
   with eager-wake.stats=on: BT_STATS + 0/1/2/3 presses / releases L R, +4 invalid samples, +7 reports that waited for the button queue (u8).
   BT2 (single-contact buttons, indices 4..6): +0..+2 state, +3..+5 the count of ticks the other level has held.
   Everything else from the composer (-D). */
#include <stdint.h>
#include "irq.h"

#define R32(a) (*(volatile uint32_t *)(uintptr_t)(a))
#define R16(a) (*(volatile uint16_t *)(uintptr_t)(a))
#define R8(a)  (*(volatile uint8_t *)(uintptr_t)(a))
#define B(o)   R8(BT + (o))
#define G(o)   R32(BT_GPIOTE + (o))
#define ST 0
#define LOCK 2
#define FLAGS 3
#define CH 4
#define PIDX 8
#define F_ARMED 1
#define F_INJ 2                         /* our report is running (bt_dispatch lets it through) */
#define F_NC0 4                         /* left / right NC open at the last sample (its break was stamped) */
#define F_VETO 0x10                     /* the pair veto is running */
#define TB(b) R16(BT3 + 2 * (b))        /* the time (us, 16 bit) each NC last broke; BT3 + 4 = when the veto began */
#define VD R16(BT3 + 4)

extern void bt_next(void);
extern uint32_t stock_gpiote_alloc(const void *inst, uint8_t *ch);
extern void stock_click_report(uint32_t code, uint32_t state, uint32_t button, uint32_t entry);
extern uint32_t stock_burst(uint32_t a, uint32_t b, uint32_t c, uint32_t d);
extern void stock_dispatch_t(uint32_t code, uint32_t state, uint32_t button, uint32_t entry);
extern uint32_t stock_tstart_t(uint32_t idx, uint32_t ms);

static inline void cnt(uint32_t o)
{
#if BT_STATS
    R8(BT_STATS + o) = (uint8_t)(R8(BT_STATS + o) + 1);
#else
    (void)o;
#endif
}

/* ------------------------------------------------------------------ the report */
static inline uintptr_t entry(uint32_t idx)          /* idx = the button index (2 left, 3 right, 4..6) */
{
    return BT_PROFTAB + 7 * R8(BT_PROFILE) + 16 * idx;
}

static inline volatile uint8_t *state(uint32_t idx)
{
    return idx < 4 ? &B(ST + idx - 2) : &R8(BT2 + idx - 4);
}

/* a change of button idx to v: through the stock report function, unless the button queue is full (then the next sample retries) */
static __attribute__((noinline)) void report(uint32_t idx, uint32_t v)
{
    uint32_t pm = irq_save();
    uint32_t mx = R32(BT_MSGQ + 0xC);
    (void)mx;
#ifndef MUT_NOQWAIT
    if (mx && R32(BT_MSGQ + 0x20) >= mx) {
        cnt(7);
        irq_restore(pm);
        return;
    }
#endif
    *state(idx) = (uint8_t)v;
    if (idx < 4)
        cnt(2 * (idx - 2) + (v ? 0 : 1));
    B(FLAGS) = (uint8_t)(B(FLAGS) | F_INJ);
    uintptr_t e = entry(idx);
    stock_click_report(R8(e + 2), v, idx, e + 4);
    B(FLAGS) = (uint8_t)(B(FLAGS) & ~F_INJ);
    irq_restore(pm);
}

/* ------------------------------------------------------------------ the decision: the SPDT latch */
/* the landing window (module anti-slam: its lift-off thread hooks raise BT_HOLD for anti-slam.window ms after a real landing; with
   anti-slam.lifted also while lifted): a slam drives resting fingers into the buttons, and those are real presses, so no contact logic can
   tell them from a click. A press is not taken while the window is open; the next sample after it sees the button again (and reports it
   only if it is still down). Releases are never held. */
static inline int held(void)
{
#if BT_HOLD
#ifndef MUT_NOHOLD
#if BT_LIFTED
    return R8(BT_HOLD) || R32(BT_LIFTED);
#else
    return R8(BT_HOLD);
#endif
#endif
#endif
    return 0;
}

/* the pair veto (anti-slam.pair, with anti-slam): a slam throws both plungers at once (2026-11-04 pin log: 34 of 40 slam throws had the
   other button's NC break within 0.5 ms; 1 of 22 real clicks). A press commits only when its NO makes, at least ~0.84 ms after its NC
   broke, so by then the other button's NC is known: both broke within BT_PAIR_WIN us of each other and the other was not already down ->
   no press on either for BT_PAIR_US; one still down after that is reported then. A real click (the other button untouched) or a chord
   (the other already held) commits at once. */
#define FASTB(b) ((b) ? BT_FAST1 : BT_FAST0)

#if BT_CLOCK
static inline uint32_t now_us(void)
{
    R32(BT_T + 0x40) = 1;               /* capture the free-running 1 MHz count into CC0 */
    return R32(BT_T + 0x540);
}

#endif

#if BT_PAIR_US
static inline int vetoed(uint32_t b)
{
    uint32_t f = B(FLAGS), o = b ^ 1;
    (void)o;
    if (f & F_VETO) {
        if ((uint16_t)(now_us() - VD) < BT_PAIR_US)
            return 1;
        B(FLAGS) = (uint8_t)(f & ~F_VETO);
        return 0;
    }
#ifndef MUT_NOPAIR
    if ((f & (F_NC0 << o)) && B(ST + o) == 0) {
        int32_t d = (int16_t)(TB(b) - TB(o));
        if (d <= BT_PAIR_WIN && d >= -BT_PAIR_WIN) {
            VD = (uint16_t)now_us();
            B(FLAGS) = (uint8_t)(f | F_VETO);
            return 1;
        }
    }
#endif
    return 0;
}
#endif

/* fast (buttons.left / .right = fast): the press once NC has been open BT_FAST_US (a TIMER compare at the break + BT_FAST_US runs a sample
   then: bt_timer); NO making presses at once in either mode; the release is the latch's (NC closes). An NC open for less than that (bounce,
   a slam pulse) presses nothing: its next break is stamped afresh. */
#if BT_CLOCK
static inline void stamp(uint32_t b, uint32_t nc)
{
    uint32_t f = B(FLAGS), bit = F_NC0 << b;
    if (nc && !(f & bit)) {             /* NC just broke */
        uint32_t t = now_us();
        TB(b) = (uint16_t)t;
        B(FLAGS) = (uint8_t)(f | bit);
#if BT_FAST0 || BT_FAST1
        if (FASTB(b)) {
            R32(BT_T + 0x544 + 4 * b) = t + BT_FAST_US;     /* CC[1 + b] */
            R32(BT_T + 0x144 + 4 * b) = 0;                  /* EVENTS_COMPARE[1 + b] */
            R32(BT_T + 0x304) = 1u << (17 + b);             /* INTENSET */
        }
#endif
    } else if (!nc && (f & bit)) {      /* NC made again */
#if BT_FAST0 || BT_FAST1
        if (FASTB(b))
            R32(BT_T + 0x308) = 1u << (17 + b);             /* INTENCLR: the press it was timing is off */
#endif
        f &= ~bit;
        if (!(f & (F_NC0 << (b ^ 1))))  /* both at rest: a slam is over (no stale veto into a later press) */
            f &= ~F_VETO;
        B(FLAGS) = (uint8_t)f;
    }
}
#endif

static inline void latch(uint32_t b, uint32_t nc, uint32_t no)
{
    uint32_t s = B(ST + b), v, bi = b;
#if BT_CLOCK
    stamp(b, nc);
#endif
    b += 2;                             /* (the button index) */
    if (!nc && no)                      /* REST */
        v = 0;
    else if (!no && nc)                 /* PRESSED */
        v = 1;
    else {                              /* FLIGHT, INVALID */
        if (!nc && !no) {
            cnt(4);
            return;
        }
#ifdef MUT_PRESSONBREAK
        if (nc && s == 0)               /* (mutation: a press at the NC break, unfiltered) */
            report(b, 1);
#endif
#if BT_FAST0 || BT_FAST1
#ifndef MUT_FASTEARLY
        if (FASTB(bi) && s == 0 && (uint16_t)(now_us() - TB(bi)) >= BT_FAST_US)
#else
        if (FASTB(bi) && s == 0)
#endif
            v = 1;                      /* fast: NC open long enough */
        else
#endif
            return;
    }
    if (v == s)
        return;
    if (v && held())
        return;
#if BT_PAIR_US
    if (v && vetoed(bi))
        return;
#else
    (void)bi;
#endif
    report(b, v);
}

/* a single-contact button (index idx, its pin level: 0 = closed = pressed) at a read tick: a level held BT_SPST_MS counts */
static inline void single(uint32_t idx, uint32_t level)
{
    uint32_t v = !level, s = *state(idx);
    volatile uint8_t *c = &R8(BT2 + 3 + idx - 4);
    if (v == s) {
        *c = 0;
        return;
    }
    uint32_t n = (uint32_t)*c + 1;
#ifdef MUT_SPSTNOW
    n = 0xFF;
#endif
    if (n >= (uint32_t)R8(BT_TPMS) * BT_SPST_MS) {
        if (v && held()) {              /* (the landing window: not now; the count stays at the threshold) */
            *c = (uint8_t)(n > 255 ? 255 : n);
            return;
        }
        *c = 0;
        report(idx, v);
        return;
    }
    *c = (uint8_t)n;
}

/* each GPIO port is read once per sample (each read is a slow global-domain access): the value of the port at `port` */
#define PORTV(port) ((port) == BT_PORT0 ? p0 : (port) == BT_PORT1 ? p1 : p2)

static __attribute__((noinline)) void sample(uint32_t tick)
{
    volatile uint8_t *lk = &B(LOCK);
    if (__builtin_arm_ldrex(lk) != 0)
        return;
    if (__builtin_arm_strex(1, lk) != 0)
        return;
    uint32_t p0 = R32(BT_PORT0 + 0xC), p1 = R32(BT_PORT1 + 0xC), p2 = 0;
    latch(0, (p0 >> BT_NC0) & 1, (p0 >> BT_NO0) & 1);
    latch(1, (p1 >> BT_NC1) & 1, (p1 >> BT_NO1) & 1);
    if (tick) {
        p2 = R32(BT_PORTX + 0xC);                       /* the port that only single-contact buttons use (P1) */
        single(4, (PORTV(BT_PORT4) >> BT_PIN4) & 1);
        single(5, (PORTV(BT_PORT5) >> BT_PIN5) & 1);
        single(6, (PORTV(BT_PORT6) >> BT_PIN6) & 1);
    }
    *lk = 0;
}

/* ------------------------------------------------------------------ the contacts' pins stay inputs with their pull-ups */
static const uint32_t pincnf[] = {BT_PINCNF_LIST};

static inline void heal(void)
{
    uint32_t n = sizeof pincnf / sizeof pincnf[0];
    uint32_t i = B(PIDX);
    if (i >= n)
        i = 0;
    B(PIDX) = (uint8_t)(i + 1 < n ? i + 1 : 0);
    uint32_t v = R32(pincnf[i]);
    if ((v & 0xE) != 0xC)                               /* input buffer connected, pull-up (bits 1..3 only) */
        R32(pincnf[i]) = (v & ~0xEu) | 0xC;
}

/* ------------------------------------------------------------------ arming: four channels, both edges */
static const uint32_t cfg[4] = {BT_CFG_LIST};           /* event mode, the pin, polarity toggle; L NC, L NO, R NC, R NO */

static __attribute__((noinline)) void arm(void)
{
    uint32_t pm = irq_save();
    B(FLAGS) = (uint8_t)(B(FLAGS) | F_ARMED);
    irq_restore(pm);
#if BT_CLOCK
    R32(BT_T + 4) = 1;                  /* the clock: stop, clear, timer mode, 32 bit, 1 MHz, start (free-running) */
    R32(BT_T + 0xC) = 1;
    R32(BT_T + 0x504) = 0;
    R32(BT_T + 0x508) = 3;
    R32(BT_T + 0x510) = 5;
#if BT_FAST0 || BT_FAST1
    R32(BT_T + 0x308) = 0xFFFFFFFF;     /* no compare interrupt until a fast button's NC breaks */
    R8(0xE000E400 + BT_IRQ) = R8(0xE000E400 + 105);     /* the timer's interrupt at the GPIOTE interrupt's level */
    R32(0xE000E104) = 1u << (BT_IRQ - 32);
#endif
    R32(BT_T) = 1;
#endif
    for (uint32_t k = 0; k < 4; k++) {
        if (!cfg[k] || ((k < 2) ? !BT_OWN0 : !BT_OWN1)) {
            B(CH + k) = 0xFF;
            continue;
        }
        uint8_t got[8];
        if ((stock_gpiote_alloc((const void *)BT_INST, got) & 0xFFFF) == 0 && got[0] < 8) {
            uint32_t ch = got[0];
            G(BT_G_CFG + 4 * ch) = cfg[k];
            G(BT_G_EVT + 4 * ch) = 0;
            (void)G(BT_G_EVT + 4 * ch);
            G(BT_G_INTENSET) = 1u << ch;
            B(CH + k) = (uint8_t)(ch + 1);
        } else {
            B(CH + k) = 0xFF;                           /* none free: the read tick's sample alone */
        }
    }
}

/* ------------------------------------------------------------------ entries */
/* software ISR entry 105 (GPIOTE130), first client: our channels' events -> a sample; then the next client, registers and lr as entered */
__attribute__((used)) void bt_isr(void)
{
    if (!(B(FLAGS) & F_ARMED))
        arm();
    uint32_t any = 0;
    for (uint32_t k = 0; k < 4; k++) {
        uint32_t ch = (uint32_t)B(CH + k) - 1;
        if (ch >= 8)
            continue;
        if (G(BT_G_CFG + 4 * ch) != cfg[k]) {           /* stock took the channel back (sleep / wake): the tick's sample covers it */
            B(CH + k) = 0xFF;
            continue;
        }
        volatile uint32_t *ev = (volatile uint32_t *)(uintptr_t)(BT_GPIOTE + BT_G_EVT + 4 * ch);
        if (*ev) {
            *ev = 0;
            (void)*ev;
            any = 1;
        }
    }
#ifndef MUT_NOEDGE
    if (any)
        sample(0);
#else
    (void)any;
#endif
    [[clang::musttail]] return bt_next();
}

#if BT_FAST0 || BT_FAST1
/* the clock's interrupt (software ISR entry BT_IRQ, r0 = the timer): a fast button's NC has been open BT_FAST_US -> a sample */
__attribute__((used)) void bt_timer(void *arg)
{
    (void)arg;
    uint32_t any = 0;
    for (uint32_t b = 0; b < 2; b++) {
        volatile uint32_t *ev = (volatile uint32_t *)(uintptr_t)(BT_T + 0x144 + 4 * b);
        if (FASTB(b) && *ev) {
            *ev = 0;
            (void)*ev;
            R32(BT_T + 0x308) = 1u << (17 + b);
            any = 1;
        }
    }
    if (any)
        sample(0);
}
#endif

/* the read tick's sensor burst call: a sample (every read, eager ones too: the latch counts nothing), the receiver kept true, one pin
   healed; then the burst with its arguments */
__attribute__((used)) uint32_t bt_tick(uint32_t a, uint32_t b, uint32_t c, uint32_t d)
{
    if (!(B(FLAGS) & F_ARMED))
        arm();
    sample(1);
    heal();
    [[clang::musttail]] return stock_burst(a, b, c, d);
}

/* the stock report function's entry: the stock engine's reports for our buttons are dropped (ours carry the mark) */
__attribute__((used)) void bt_dispatch(uint32_t code, uint32_t state, uint32_t button, uint32_t entry_)
{
    if (button >= 2 && button <= 6 && !(B(FLAGS) & F_INJ)) {   /* the stock engine's report for any of our buttons */
#ifndef MUT_DROP
        return;
#endif
    }
    [[clang::musttail]] return stock_dispatch_t(code, state, button, entry_);
}

/* the stock engine's timer start: none for our buttons (their lockout flag cleared) */
__attribute__((used)) uint32_t bt_tstart(uint32_t idx, uint32_t ms)
{
    uint32_t k = idx & 0x7F;
    if (k >= 2 && k <= 6) {
        R8(BT_BSTATE + 0xA + 12 * k) = 0;
        return idx;
    }
    [[clang::musttail]] return stock_tstart_t(idx, ms);
}
