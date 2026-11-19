/* click_glue.c -- where click-core meets the stock button engine and the read tick, in C (plan/22: no assembly left in the click path).

   Each function is entered from a stock site (the composer's hooks, out/modbuild.py ClickCore.hooks):
     ck_poll      the read tick's call of the sensor burst (bl replaced): the click core once per regular read (an eager read is skipped: the mark),
                  the contacts' pin config, btn-resync / clicklog; then the burst itself with its arguments, its result returned
     ck_edge      the stock button edge handler's entry (RAM code): the click core with the edge flag; for a button click-core owns, entered from
                  its set-C channel, the channel re-armed from the pin's level and level + 1 returned (the dispatch's "do not re-arm" code): the
                  stock engine never sees that button; anything else goes on into the stock handler (its entry thunk)
     ck_dispatch  the stock click report function's entry (RAM code): a report from the stock engine for a button click-core owns is dropped (ours
                  are marked by INJ and pass); anything else: the stock function
     ck_tstart    the engine's timer start (RAM code): no timer for a button click-core owns (its lockout flag cleared); else the stock function
   The stock functions whose first instructions a hook displaced are reached through generated entry thunks (out/thunk.py: stock's own displaced
   instructions, then a jump behind them): stock_edge_t, stock_dispatch_t, stock_tstart_t. All addresses and modes come from the composer (-D). */
#include <stdint.h>

#define R32(a) (*(volatile uint32_t *)(uintptr_t)(a))
#define R8(a)  (*(volatile uint8_t *)(uintptr_t)(a))

extern void ck_core(void);
extern uint32_t stock_burst(uint32_t a, uint32_t b, uint32_t c, uint32_t d);
extern uint32_t stock_edge_t(uint32_t idx, uint32_t level, uint32_t c, uint32_t d);
extern void stock_dispatch_t(uint32_t code, uint32_t state, uint32_t button, uint32_t entry);
extern uint32_t stock_tstart_t(uint32_t idx, uint32_t ms);
#if CK_OWN_PINS
extern void ck_pin(void);
#endif
#if CK_RSY
extern void ck_rsy(void);              /* btn-resync's per-tick check */
#endif
#if CK_CLG
extern void ck_clg(void);              /* clicklog's per-tick sample */
#endif

/* ------------------------------------------------------------------ the button report, delivered */
/* Wireless, stock sends the button report (send type 7, 0x0E088718: the button mask, msg[2]) from the click report function for a press and from
   button_main for a release, and neither looks at the result. When the radio's transmit queue is full (fast flicks: motion frames) the send
   returns 6 and the report is gone: a lost release = the button stays down on the host, a lost press = a missed click (2026-11-19: left stuck
   with click-core's 54 presses / 54 releases reported and the button queue never full). The send remembers the last mask it got through
   (CK_SENT); every regular read tick, a mask that differs from it is sent again until it goes. The send checks the link itself. */
#if CK_RETRY
extern uint32_t stock_send(uint32_t type, uint8_t *msg);

static inline __attribute__((always_inline)) void report_retry(void)
{
    if (R8(CK_TRANSPORT) != 1)                 /* wireless only (wired: the USB path) */
        return;
    uint8_t want = (uint8_t)(R32(CK_MASK_A) | R32(CK_MASK_B));   /* the pressed buttons, as the press path composes them */
    if (want == R8(CK_SENT))
        return;
#ifndef MUT_NORETRY
    uint8_t m[4] = {0, 0, want, 0};
    uint32_t r = stock_send(7, m);
#if CK_STATS
    R8(CK_STATS + 6) = (uint8_t)(R8(CK_STATS + 6) + 1);                /* re-sends tried */
    if (r == 6)
        R8(CK_STATS + 7) = (uint8_t)(R8(CK_STATS + 7) + 1);            /* of those, the radio queue still full */
#else
    (void)r;
#endif
#endif
}
#endif

/* ------------------------------------------------------------------ the read tick */
__attribute__((used)) uint32_t ck_poll(uint32_t a, uint32_t b, uint32_t c, uint32_t d)   /* (the burst takes two; r2, r3 passed on too) */
{
#if CK_MARK && !defined(MUT_NOMARK)
    if (R8(CK_MARK)) {                 /* an eager read: no filter step (the filters count regular reads), the mark taken */
        R8(CK_MARK) = 0;
        goto burst;
    }
#endif
    ck_core();
#if CK_RETRY
    report_retry();
#endif
#if CK_OWN_PINS
    ck_pin();
#endif
#if CK_RSY
    ck_rsy();
#endif
#if CK_CLG
    ck_clg();
#endif
burst: __attribute__((unused));
    [[clang::musttail]] return stock_burst(a, b, c, d);
}

/* ------------------------------------------------------------------ the button edge */
/* button k (0 left, 1 right) entered from its set-C channel: re-arm it from the NC contact's level; 0 = not ours after all (the stock code) */
static inline __attribute__((always_inline, unused)) uint32_t own_edge(uint32_t rec, uint32_t absn, uint32_t port, uint32_t ncp, uint32_t level)
{
    uint32_t ch = R8(CK_BREC + 7 * rec + 5);
    if (ch >= 8)
        return 0;
    volatile uint32_t *cfg = (volatile uint32_t *)(uintptr_t)(CK_GPIOTE + CK_G_CFG + 4 * ch);
    uint32_t c = *cfg;
    if (((c >> 4) & 0x1FF) != absn)    /* the channel no longer names the record's pin: the stock code */
        return 0;
    c &= ~0x30000u;
#ifdef MUT_POL
    c |= 0x10000;
#else
    c |= ((R32(port + 0xC) >> ncp) & 1) ? 0x20000 : 0x10000;   /* high: the falling edge next; low: the rising edge */
#endif
    *cfg = c;
    R32(CK_GPIOTE + CK_G_INTENSET5) = 1u << ch;
    return level + 1;
}

__attribute__((used)) uint32_t ck_edge(uint32_t idx, uint32_t level, uint32_t c, uint32_t d)
{
    R8(CKB + CK_EDGE_OFF) = 1;
#ifndef MUT_EDGE
    ck_core();
#endif
    R8(CKB + CK_EDGE_OFF) = 0;
#ifndef MUT_NOOWN
#if CK_OWN0
    if (idx == 2) {
        uint32_t r = own_edge(CK_REC0, CK_ABS0, CK_PORT0, CK_NC0, level);
        if (r)
            return r;
    }
#endif
#if CK_OWN1
    if (idx == 3) {
        uint32_t r = own_edge(CK_REC1, CK_ABS1, CK_PORT1, CK_NC1, level);
        if (r)
            return r;
    }
#endif
#endif
    [[clang::musttail]] return stock_edge_t(idx, level, c, d);
}

/* ------------------------------------------------------------------ the click report */
__attribute__((used)) void ck_dispatch(uint32_t code, uint32_t state, uint32_t button, uint32_t entry)
{
    uint32_t m = button == 2 ? CK_ML : button == 3 ? CK_MR : 0;
    if (m - 1 <= 1 && R8(CKB + CK_INJ_OFF) == 0) {   /* the stock engine's report for a button click-core owns (fast / safe) */
#ifndef MUT_DROP
        return;
#endif
    }
    [[clang::musttail]] return stock_dispatch_t(code, state, button, entry);
}

/* ------------------------------------------------------------------ the engine's timer start */
__attribute__((used)) uint32_t ck_tstart(uint32_t idx, uint32_t ms)
{
    uint32_t k = idx & 0x7F;
    (void)k;
#ifndef MUT_NOTSK
    if ((CK_OWN0 && k == 2) || (CK_OWN1 && k == 3)) {
#ifndef MUT_NOLOCK
        R8(CK_BSTATE + 0xA + 12 * k) = 0;          /* the lockout flag the caller may just have set */
#endif
        return idx;
    }
#endif
    [[clang::musttail]] return stock_tstart_t(idx, ms);
}
