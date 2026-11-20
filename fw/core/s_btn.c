/* s_btn.c -- the button service (module `buttons`, plan/23): left and right, SPDT switches, one owner from the contacts to the report.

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
   timers off them). The button queue full: the change waits a sample (stock would purge every pending event). Wireless, the bits of these
   buttons are kept true on the receiver: a mask the radio did not take is sent again at the next tick, and the unchanged mask every
   BT_REFRESH ms (the receiver keeps the last button message; the mouse otherwise sends only on a change).

   RAM (BT = its STATS address): +0/+1 state (0 up, 1 down), +2 lock, +3 flags (bit 0 armed), +4..+7 channel + 1 per contact (L NC, L NO,
   R NC, R NO; 0xFF none), +8 our report running, +9 report waits (u8), +10 pin heal index, +12 refresh count (u16);
   with eager-wake.stats=on: BT_STATS + 0/1/2/3 presses / releases L R, +4 invalid samples, +5 re-sends, +6 re-sends that failed (u8).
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
#define INJ 8
#define QWAIT 9
#define PIDX 10
#define RCNT 12

extern void bt_next(void);
extern uint32_t stock_gpiote_alloc(const void *inst, uint8_t *ch);
extern void stock_click_report(uint32_t code, uint32_t state, uint32_t button, uint32_t entry);
extern uint32_t stock_burst(uint32_t a, uint32_t b, uint32_t c, uint32_t d);
extern void stock_dispatch_t(uint32_t code, uint32_t state, uint32_t button, uint32_t entry);
extern uint32_t stock_tstart_t(uint32_t idx, uint32_t ms);
extern uint32_t stock_send(uint32_t type, uint8_t *msg);

static inline void cnt(uint32_t o)
{
#if BT_STATS
    R8(BT_STATS + o) = (uint8_t)(R8(BT_STATS + o) + 1);
#else
    (void)o;
#endif
}

/* ------------------------------------------------------------------ the report */
static inline uintptr_t entry(uint32_t b)
{
    return BT_PROFTAB + 7 * R8(BT_PROFILE) + 16 * (b + 2);
}

/* a change of button b to v: through the stock report function, unless the button queue is full (then the next sample retries) */
static __attribute__((noinline)) void report(uint32_t b, uint32_t v)
{
    uint32_t pm = irq_save();
    uint32_t mx = R32(BT_MSGQ + 0xC);
    (void)mx;
#ifndef MUT_NOQWAIT
    if (mx && R32(BT_MSGQ + 0x20) >= mx) {
        if (B(QWAIT) != 0xFF)
            B(QWAIT) = (uint8_t)(B(QWAIT) + 1);
        irq_restore(pm);
        return;
    }
#endif
    B(ST + b) = (uint8_t)v;
    cnt(2 * b + (v ? 0 : 1));
    B(INJ) = 1;
    uintptr_t e = entry(b);
    stock_click_report(R8(e + 2), v, b + 2, e + 4);
    B(INJ) = 0;
    irq_restore(pm);
}

/* ------------------------------------------------------------------ the decision: the SPDT latch */
static inline void latch(uint32_t b, uint32_t nc, uint32_t no)
{
    uint32_t s = B(ST + b), v;
    if (!nc && no)                      /* REST */
        v = 0;
    else if (!no && nc)                 /* PRESSED */
        v = 1;
    else {                              /* FLIGHT, INVALID */
        if (!nc && !no)
            cnt(4);
#ifdef MUT_PRESSONBREAK
        if (nc && s == 0)               /* (mutation: a press at the NC break, the old fast mode) */
            report(b, 1);
#endif
        return;
    }
    if (v != s)
        report(b, v);
}

static __attribute__((noinline)) void sample(void)
{
    volatile uint8_t *lk = &B(LOCK);
    if (__builtin_arm_ldrex(lk) != 0)
        return;
    if (__builtin_arm_strex(1, lk) != 0)
        return;
#if BT_OWN0
    {
        uint32_t p = R32(BT_PORT0 + 0xC);
        latch(0, (p >> BT_NC0) & 1, (p >> BT_NO0) & 1);
    }
#endif
#if BT_OWN1
    {
        uint32_t p = R32(BT_PORT1 + 0xC);
        latch(1, (p >> BT_NC1) & 1, (p >> BT_NO1) & 1);
    }
#endif
    *lk = 0;
}

/* ------------------------------------------------------------------ the receiver kept true (wireless) */
static inline void own_bit(uint32_t b, uint32_t *own, uint32_t *mine)
{
    uintptr_t e = entry(b);
    uint32_t fn = R8(e + 4);
    if (R8(e + 2) != 1 || fn == 0 || fn > 8)    /* not a mouse button: a key or a macro, stock's to report */
        return;
    *own |= 1u << (fn - 1);
    if (B(ST + b) == 1)
        *mine |= 1u << (fn - 1);
}

static inline void deliver(void)
{
    if (R8(BT_TRANSPORT) != 1)
        return;
    uint32_t own = 0, mine = 0;
#if BT_OWN0
    own_bit(0, &own, &mine);
#endif
#if BT_OWN1
    own_bit(1, &own, &mine);
#endif
    uint8_t sent = R8(BT_SENT);
    uint8_t want = (uint8_t)((sent & ~own) | mine);     /* only our bits; every other bit as stock last sent it */
#if BT_REFRESH
    uint32_t n = (uint32_t)R16(BT + RCNT) + 1;
    if (n >= (uint32_t)R8(BT_TPMS) * BT_REFRESH) {
        n = 0;
#ifndef MUT_NOREFRESH
        if (want == sent)
            R8(BT_SENT) = (uint8_t)~sent;               /* the send skips "unchanged": forget it, so the refresh goes out */
        sent = R8(BT_SENT);
#endif
    }
    R16(BT + RCNT) = (uint16_t)n;
#endif
    if (want == sent)
        return;
#ifndef MUT_NODELIVER
    uint8_t m[4] = {0, 0, want, 0};
    uint32_t r = stock_send(7, m);
    cnt(5);
    if (r == 6)
        cnt(6);
#else
    (void)want;
#endif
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
    B(FLAGS) = (uint8_t)(B(FLAGS) | 1);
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
    if (!(B(FLAGS) & 1))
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
        sample();
#else
    (void)any;
#endif
    [[clang::musttail]] return bt_next();
}

/* the read tick's sensor burst call: a sample (every read, eager ones too: the latch counts nothing), the receiver kept true, one pin
   healed; then the burst with its arguments */
__attribute__((used)) uint32_t bt_tick(uint32_t a, uint32_t b, uint32_t c, uint32_t d)
{
    if (!(B(FLAGS) & 1))
        arm();
    sample();
    deliver();
    heal();
    [[clang::musttail]] return stock_burst(a, b, c, d);
}

/* the stock report function's entry: the stock engine's reports for our buttons are dropped (ours carry the mark) */
__attribute__((used)) void bt_dispatch(uint32_t code, uint32_t state, uint32_t button, uint32_t entry_)
{
    if (((BT_OWN0 && button == 2) || (BT_OWN1 && button == 3)) && B(INJ) == 0) {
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
    if ((BT_OWN0 && k == 2) || (BT_OWN1 && k == 3)) {
        R8(BT_BSTATE + 0xA + 12 * k) = 0;
        return idx;
    }
    [[clang::musttail]] return stock_tstart_t(idx, ms);
}
