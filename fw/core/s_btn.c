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
   R NC, R NO; 0xFF none), +8 pin heal index, +9/+10 fast qualified L / R; flags: bit 0 armed, bit 1 our report running;
   with eager-wake.stats=on: BT_STATS + 0/1/2/3 presses / releases L R, +4 invalid samples, +5 presses the slam window deferred, +6 slam windows
   opened (anti_slam.c), +7 reports that waited for the button queue (u8).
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
#define F_NC0 4                         /* left / right NC open at the last sample (its break was seen) */
#define F_DEF 0x10                      /* left / right (<< b): a press is being deferred by the slam window (counted once) */
#define F_LOST 0x40                     /* a contact has no edge channel (stock's sleep / wake took it back): the read tick re-links it */
#define CFG_KEY 0x1FF3                  /* CONFIG: mode + pin select (the polarity is ours to set) */
#define FQ 9                            /* +9 / +10: fast left / right qualified (NC open fast-us since its break; the clock's interrupt sets it) */
#define TM(b) R16(BT_SET + 2 * (b))     /* fast: when NC last made (us, 16 bit) while settling after a release */
#define SETL(b) R8(BT_SET + 4 + (b))    /* fast: bit 0 settling after a release, bit 1 NO seen since the press (latch() below) */

extern void bt_next(void);
extern uint32_t stock_gpiote_alloc(const void *inst, uint8_t *ch);
extern void stock_click_report(uint32_t code, uint32_t state, uint32_t button, uint32_t entry);
extern void stock_isr_pm(void);         /* 0x0E073844: the read interrupt's exit step (ISR_DIRECT_PM) */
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

static inline void diag(uint32_t o)    /* buttons.stats=on: the hang readout's counters (u8, saturating; bt_stats.c clears them) */
{
#if BT_DIAG
    uint32_t v = R8(BT_DIAG + o);
    if (v != 0xFF)
        R8(BT_DIAG + o) = (uint8_t)(v + 1);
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
/* anti-slam (module anti-slam, plan/23 section 5): the slam window, from the sensor's lift state, the same for every mode. Lift-off and
   landing are the evidence that comes before the plungers are thrown (the references: a lift-off-activated slam filter, a click filtering
   window at landing; a vendor's slam filter is a setting of its own, apart from the switch mode). It is open from a real lift (one that
   lasted anti-slam.minlift: BT_REAL, set by the lift-off thread's lift hook) through the landing to anti-slam.window ms after it (BT_HOLD,
   the landing hook; that hook clears both when the window runs out). While it is open a press is not committed: the next sample after it
   sees the button again and reports it only if it is still down by its own mode's rule. Releases are never held. */
static inline int held(void)
{
#if BT_HOLD
#ifndef MUT_NOHOLD
#ifndef MUT_NOREAL
    return R8(BT_HOLD) | R8(BT_REAL);
#else
    return R8(BT_HOLD);
#endif
#endif
#endif
    return 0;
}

#define FASTB(b) ((b) ? BT_FAST1 : BT_FAST0)
#define FUS(b) ((b) ? BT_FAST_US1 : BT_FAST_US0)   /* buttons.fast-us (.left / .right) */

#if BT_CLOCK
static inline uint32_t now_us(void)
{
    R32(BT_T + 0x40) = 1;               /* capture the free-running 1 MHz count into CC0 */
    return R32(BT_T + 0x540);
}
#endif

/* fast (buttons.left / .right = fast), the SPDT reference for a press at the top contact (Endgame's Speed Mode, Finalmouse's 0 ms press,
   QMK's eager press / deferred release):
     press:   NC open FUS(b) (0: at the break itself, from the edge interrupt; else a TIMER compare at the break + FUS(b) runs a sample, bt_timer);
              NO's make presses in either mode. An NC open for less than FUS(b) presses nothing (its next break is timed afresh).
     release: once NO has been seen since the press, NC's make (the latch). Before that (a fast press the blade has not carried to NO yet),
              NC must stay closed BT_REL_US: the break bounces (NC re-closes for a moment, then opens again) must not release a press, or a
              single press becomes press, release, press (the settle below then lets only NO press again). A top-contact break with no real
              press (a finger resting at the break point, a knock) is a click of at least BT_REL_US: that is fast's trade-off.
     settle:  after a release the blade lands on NC and bounces (1.6 ms mean, 6.2 max); a fast press from such a gap is a phantom click
              (seen 2026-11-20 at fast-us 100). Until NC has stayed closed BT_SETTLE_US (each make restarts the wait) only NO presses.
   SETL(b): bit 0 settling, bit 1 NO seen since the press. TM(b): when NC last made (settling, or a fast press waiting for its release). */
#define S_SET 1
#define S_NOS 2
#if BT_CLOCK
static inline void arm_cc(uint32_t b, uint32_t t)
{
    R32(BT_T + 0x544 + 4 * b) = t;                      /* CC[1 + b] */
    R32(BT_T + 0x144 + 4 * b) = 0;                      /* EVENTS_COMPARE[1 + b] */
    R32(BT_T + 0x304) = 1u << (17 + b);                 /* INTENSET */
}

static inline void stamp(uint32_t b, uint32_t nc, uint32_t s)
{
    uint32_t f = B(FLAGS), bit = F_NC0 << b;
    if (nc && !(f & bit)) {             /* NC just broke */
        B(FQ + b) = 0;
        B(FLAGS) = (uint8_t)(f | bit);
        R32(BT_T + 0x308) = 1u << (17 + b);             /* (a pending release check is off: NC is open again) */
        if (s)
            return;                     /* pressed: a break bounce, nothing to time */
#ifndef MUT_NOSETTLE
        if (SETL(b) & S_SET) {
            if ((uint16_t)(now_us() - TM(b)) < BT_SETTLE_US)
                return;                 /* a release bounce: no fast press from it */
            SETL(b) = 0;
        }
#endif
        if (FUS(b) == 0)
            B(FQ + b) = 1;              /* fast-us 0: qualified at the break */
        else
            arm_cc(b, now_us() + FUS(b));
    } else if (!nc && (f & bit)) {      /* NC made again: the press it was timing is off */
        R32(BT_T + 0x308) = 1u << (17 + b);             /* INTENCLR (first: no qualification after this) */
        B(FQ + b) = 0;
        B(FLAGS) = (uint8_t)(f & ~bit);
        uint32_t t = now_us();
        TM(b) = (uint16_t)t;            /* (settling: the wait starts again; pressed: the release check starts) */
        if (s && !(SETL(b) & S_NOS))
            arm_cc(b, t + BT_REL_US);   /* a fast press not yet at NO: look again when NC has stayed closed BT_REL_US */
    } else if (!nc && (SETL(b) & S_SET) && (uint16_t)(now_us() - TM(b)) >= BT_SETTLE_US) {
        SETL(b) = 0;                    /* settled at a sample (every read tick: the 16-bit time never wraps unseen) */
    }
}
#endif

static inline void latch(uint32_t b, uint32_t nc, uint32_t no)
{
    uint32_t s = B(ST + b), v, bi = b, nos = 0;
    (void)bi;
    (void)nos;
#if BT_CLOCK
    if (FASTB(bi))
        stamp(bi, nc, s);
#endif
    b += 2;                             /* (the button index) */
    if (!nc && no) {                    /* REST */
        v = 0;
#if BT_CLOCK && !defined(MUT_NODEFREL)
        if (s && FASTB(bi) && !(SETL(bi) & S_NOS) && (uint16_t)(now_us() - TM(bi)) < BT_REL_US)
            return;                     /* a fast press not yet at NO: NC has not stayed closed long enough to release it */
#endif
    } else if (!no && nc) {             /* PRESSED */
        v = 1;
        nos = 1;
    } else {                            /* FLIGHT, INVALID */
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
        if (FASTB(bi) && s == 0 && B(FQ + bi))
#else
        if (FASTB(bi) && s == 0)
#endif
            v = 1;                      /* fast: NC open long enough */
        else
#endif
            return;
    }
    if (v == s) {
        B(FLAGS) = (uint8_t)(B(FLAGS) & ~(F_DEF << bi));
#if BT_CLOCK
        if (nos && FASTB(bi))
            SETL(bi) = (uint8_t)(SETL(bi) | S_NOS);
#endif
        return;
    }
    if (v && held()) {
        if (!(B(FLAGS) & (F_DEF << bi))) {             /* (stats: presses the slam window deferred, once each) */
            B(FLAGS) = (uint8_t)(B(FLAGS) | (F_DEF << bi));
            cnt(5);
        }
        return;
    }
    B(FLAGS) = (uint8_t)(B(FLAGS) & ~(F_DEF << bi));
#if BT_CLOCK
    if (FASTB(bi)) {                    /* a release: settle; a press: done settling, NO seen if it was NO that pressed */
        SETL(bi) = (uint8_t)(v ? (nos ? S_NOS : 0) : S_SET);
        TM(bi) = (uint16_t)now_us();
    }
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

/* ------------------------------------------------------------------ stock's edge paths stay shut, the pins stay inputs with pull-ups */
/* Stock's own edge handlers on the button pins (the port SENSE handler for middle / side, the channel handlers for left / right) do not
   go through the report function: on a press edge the SENSE handler writes the radio's one-shot button byte (0x2300B20B, ORed into the
   next frame) itself. Their only gate is the engine's per-button lockout byte, so it is held at 1 for every button the service owns, and
   the service's pins have SENSE off (it samples them itself). 2026-11-20: with the lockout cleared, every SENSE detection (bounce, an
   all-low port read at a power transition) sent a one-frame press of that button: phantom side clicks and storms over all buttons. */
#ifndef MUT_NOSENSEOFF
#define PIN_MASK 0x3000Eu
#else
#define PIN_MASK 0xEu
#endif

static inline void lockout(uint32_t k)                  /* k = button index 2..6 */
{
#ifndef MUT_NOLOCK
    R8(BT_BSTATE + 0xA + 12 * k) = 1;
#else
    (void)k;
#endif
}

static const uint32_t pincnf[] = {BT_PINCNF_LIST};

static inline void heal(void)
{
    uint32_t n = sizeof pincnf / sizeof pincnf[0];
    uint32_t x = B(PIDX), i = x & 7;    /* (bits 0..2: the pin; bits 3..7: the re-link pace, link()) */
    if (i >= n)
        i = 0;
    B(PIDX) = (uint8_t)((x & ~7u) | (i + 1 < n ? i + 1 : 0));
    uint32_t v = R32(pincnf[i]);
    if ((v & PIN_MASK) != 0xC)                          /* input buffer connected, pull-up, SENSE off (bits 1..3, 16..17) */
        R32(pincnf[i]) = (v & ~PIN_MASK) | 0xC;
    lockout(2 + (i < 5 ? i : i - 5));                   /* (stock's sleep / wake path rewrites the lockouts: held again within 5 ticks) */
}

/* ------------------------------------------------------------------ the edge channels: stock's own on our contacts, both edges */
/* The stock init takes a GPIOTE channel for each of its button records, and those include all four of our contacts (P0.05 / P2.09 NO,
   P0.08 / P2.10 NC; out/analysis/button_path.md). Stock's engine no longer acts on them, so the service adopts them: the channel whose
   CONFIG selects the contact's pin in event mode gets our CONFIG (both edges) and its interrupt on this core's group. The allocator is
   asked only for a contact that has no such channel, so the free channels stay free (eager-wake needs one). Stock's sleep / wake path
   frees and re-takes its channels: a channel whose CONFIG is no longer ours is dropped (bt_isr), and the read tick links it again. */
static const uint32_t cfg[4] = {BT_CFG_LIST};           /* event mode, the pin, polarity toggle; L NC, L NO, R NC, R NO */

static inline void take(uint32_t k, uint32_t ch)
{
    G(BT_G_CFG + 4 * ch) = cfg[k];
    G(BT_G_EVT + 4 * ch) = 0;
    (void)G(BT_G_EVT + 4 * ch);
    G(BT_G_INTENSET) = 1u << ch;
    B(CH + k) = (uint8_t)(ch + 1);
}

static inline uint32_t mine(uint32_t k)
{
    return cfg[k] && (k < 2 ? BT_OWN0 : BT_OWN1);
}

/* every contact of ours without a channel: adopt the channel on its pin (one pass over the 8 CONFIGs); with alloc, the rest from the
   allocator. Interrupts off. -> F_LOST if one is still without */
static __attribute__((noinline)) void link(uint32_t alloc)
{
    for (uint32_t ch = 0; ch < 8; ch++) {
        uint32_t c = G(BT_G_CFG + 4 * ch) & CFG_KEY;
#ifndef MUT_NOADOPT
        for (uint32_t k = 0; k < 4; k++)
            if (mine(k) && B(CH + k) == 0xFF && c == (cfg[k] & CFG_KEY))
                take(k, ch);
#else
        (void)c;
#endif
    }
    uint32_t lost = 0;
    for (uint32_t k = 0; k < 4; k++) {
        if (!mine(k) || B(CH + k) != 0xFF)
            continue;
        uint8_t got[8];
        if (alloc && (stock_gpiote_alloc((const void *)BT_INST, got) & 0xFFFF) == 0 && got[0] < 8)
            take(k, got[0]);
        else
            lost = 1;
    }
    B(FLAGS) = (uint8_t)(lost ? B(FLAGS) | F_LOST : B(FLAGS) & ~F_LOST);
}

/* the read tick: one contact's channel checked (still ours?); while one is lost, every 32nd tick it is adopted again (no allocation:
   what stock took back is stock's channel, and the free ones are not ours to take later) */
static inline void watch(void)
{
    uint32_t x = B(PIDX), k = x & 3;
    uint32_t ch = (uint32_t)B(CH + k) - 1;
    if (ch < 8 && G(BT_G_CFG + 4 * ch) != cfg[k]) {
        B(CH + k) = 0xFF;
        B(FLAGS) = (uint8_t)(B(FLAGS) | F_LOST);
    }
    if (!(B(FLAGS) & F_LOST))
        return;
    x += 8;
    B(PIDX) = (uint8_t)x;
    if (x & 0xF8)
        return;
    uint32_t pm = irq_save();
    link(0);
    irq_restore(pm);
}

static __attribute__((noinline)) void arm(void)
{
    uint32_t pm = irq_save();
    B(FLAGS) = (uint8_t)(B(FLAGS) | F_ARMED);
    irq_restore(pm);
#if BT_CLOCK
    B(FQ) = 0;
    B(FQ + 1) = 0;
    SETL(0) = 0;
    SETL(1) = 0;
    R32(BT_T + 4) = 1;                  /* the clock: stop, clear, timer mode, 32 bit, 1 MHz, start (free-running) */
    R32(BT_T + 0xC) = 1;
    R32(BT_T + 0x504) = 0;
    R32(BT_T + 0x508) = 3;
    R32(BT_T + 0x510) = 5;
    R32(BT_T + 0x308) = 0xFFFFFFFF;     /* no compare interrupt until a fast button's NC breaks */
    R8(0xE000E400 + BT_IRQ) = R8(0xE000E400 + 105);     /* the timer's interrupt at the GPIOTE interrupt's level */
    R32(0xE000E104) = 1u << (BT_IRQ - 32);
    R32(BT_T) = 1;
#endif
    pm = irq_save();
    for (uint32_t k = 2; k <= 6; k++)
        lockout(k);
    for (uint32_t i = 0; i < sizeof pincnf / sizeof pincnf[0]; i++)
        R32(pincnf[i]) = (R32(pincnf[i]) & ~PIN_MASK) | 0xC;
    for (uint32_t k = 0; k < 4; k++)
        B(CH + k) = 0xFF;
    link(1);
    irq_restore(pm);
}

/* ------------------------------------------------------------------ entries */
/* software ISR entry 105 (GPIOTE130), first client: our channels' events -> a sample; then the next client, registers and lr as entered */
__attribute__((used)) void bt_isr(void)
{
    diag(1);
    if (!(B(FLAGS) & F_ARMED))
        arm();
    uint32_t any = 0;
    for (uint32_t k = 0; k < 4; k++) {
        uint32_t ch = (uint32_t)B(CH + k) - 1;
        if (ch >= 8)
            continue;
        if (G(BT_G_CFG + 4 * ch) != cfg[k]) {           /* stock took the channel back (sleep / wake): the read tick links it again */
            B(CH + k) = 0xFF;
            B(FLAGS) = (uint8_t)(B(FLAGS) | F_LOST);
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

#if BT_CLOCK
/* the clock's interrupt (software ISR entry BT_IRQ, r0 = the timer): a fast button's NC has been open FUS(b) -> qualified, a sample.
   (At the GPIOTE interrupt's level: no edge sample runs between the check and the mark; a read tick's sample that holds the lock sees the
   mark at its next look.) */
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
            B(FQ + b) = (uint8_t)((B(FLAGS) >> (2 + b)) & 1);   /* qualified if still open since that break (F_NC0 << b; branch-free) */
            any = 1;
        }
    }
    if (any)
        sample(0);
}
#endif

/* the SPI-end interrupt's exit (IRQ 421, its call of ISR_DIRECT_PM at 0x0E06BAD6): a sample, one pin healed, one channel checked, after
   the read's DMA has completed and its decode, motion callback and radio send (path) have run. Every read owner (stock, S-READ, rlock,
   eager reads) ends there, and nothing of the read's way to the radio waits for it. (2026-11-20/21: at the burst call it put +188
   instructions and 6 slow accesses in front of every read; at the read interrupt's exit it still held off the SPI-end handler, which shares
   its level with --irq-level 4: reads near the frame build left in the other slot, 3 % of reports off the 4 kHz grid.) */
__attribute__((used)) void bt_tick(void)
{
    diag(0);
#ifndef MUT_NOREADY
    if (!R8(BT_READS_ON))               /* the SPI bus also runs the sensor's start-up / recovery scripts: nothing until the driver reads */
        [[clang::musttail]] return stock_isr_pm();
#endif
    if (!(B(FLAGS) & F_ARMED))
        arm();
#if BT_DIAG
    R16(BT_DIAG2) = (uint16_t)(R16(BT_DIAG2) + 1);                  /* (hang readout page 9: reads, reads with motion; the decode has run) */
    if (R8(BT_SAMPLE) & 0x80)
        R16(BT_DIAG2 + 2) = (uint16_t)(R16(BT_DIAG2 + 2) + 1);
#endif
    sample(1);
    heal();
    watch();
    [[clang::musttail]] return stock_isr_pm();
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

/* the stock engine's timer start: none for our buttons (their lockout held) */
__attribute__((used)) uint32_t bt_tstart(uint32_t idx, uint32_t ms)
{
    uint32_t k = idx & 0x7F;
    if (k >= 2 && k <= 6) {
        lockout(k);                     /* (and its lockout stays held: stock's edge paths shut) */
        return idx;
    }
    [[clang::musttail]] return stock_tstart_t(idx, ms);
}
