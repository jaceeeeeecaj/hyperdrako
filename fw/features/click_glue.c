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
#define R16(a) (*(volatile uint16_t *)(uintptr_t)(a))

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

static inline __attribute__((always_inline, unused)) void own_bit(uint32_t b, uint32_t prof, uint32_t *own, uint32_t *mine)
{
    uintptr_t e = CK_PROFTAB + 7 * prof + 16 * (b + 2);
    uint32_t fn = R8(e + 4);
    if (R8(e + 2) != 1 || fn == 0 || fn > 8)   /* not a mouse button (a key, DPI, ...): its reports are stock's */
        return;
    uint32_t bit = 1u << (fn - 1);
    *own |= bit;
#ifndef MUT_OWNMASK
    if (R8(CKB + 1 + b) == 1)                  /* pressed (2 = vetoed by anti-slam: not reported) */
        *mine |= bit;
#else
    *mine |= R32(CK_MASK_A) & bit;                 /* (mutation: stock's lagging pressed mask) */
#endif
}

static inline __attribute__((always_inline)) void report_retry(void)
{
    if (R8(CK_TRANSPORT) != 1)                 /* wireless only (wired: the USB path) */
        return;
#if CK_LINKUP
    if (!R8(CK_LINKUP))                        /* no link: nothing can be sent, and the refresh's forget (below) would stay: 2026-12-10, its ~0x00 = 0xFF
                                                  kept as "sent", the next mask built from it (0xFC: the bits we do not own all set) went out at the connect:
                                                  middle + both side buttons pressed on the host, re-sent every refresh (the side-button storm) */
        return;
#endif
    /* The mask the host should have. Stock's pressed mask (A) gets a release only when button_main runs; starved during fast flicks (2026-11-19:
       746 ms), a release waits there and every press after it finds its bit still set, so nothing is sent: five clicks reach the host as one
       long press. For the buttons click-core owns the bit comes from click-core's own state instead (the bit stock uses: 1 << (function - 1)
       for a profile entry of kind 1, a mouse button); every other button as stock has it. */
    uint32_t mine = 0, own = 0;
    uint32_t prof = R8(CK_PROFILE);
#if CK_OWN0
    own_bit(0, prof, &own, &mine);
#endif
#if CK_OWN1
    own_bit(1, prof, &own, &mine);
#endif
    /* Only the owned buttons' bits are ours to correct; every other bit stays as stock last sent it. (Stock ORs its macro engine's virtual
       buttons, 0x23009C70, into press reports but not into releases: composing the whole mask from stock's words re-sent macro bits the
       release had dropped, phantom side / middle / extra presses, 2026-11-19.) */
    uint8_t sent = R8(CK_SENT), real = sent;
    uint8_t want = (uint8_t)((sent & ~own) | mine);
#if CK_REFRESH
    /* The refresh: every CK_REFRESH ms the current mask goes out again even if nothing changed. The receiver keeps the last button message it
       got, and the mouse only sends on a change: a phantom or a lost release stayed on the host until the next click (2026-11-20: left +
       middle + side + extra held 16 s while the mouse's last mask sent was 0x00). The send skips a mask equal to the last one it took, so it
       is made to forget it first. */
    {
        uint32_t n = (uint32_t)R16(CK_RCNT) + 1;
        if (n >= (uint32_t)R8(CK_TPMS) * CK_REFRESH) {
            n = 0;
#ifndef MUT_NOREFRESH
            if (want == sent)
                R8(CK_SENT) = (uint8_t)~sent;  /* (forget: the send below goes out) */
            sent = R8(CK_SENT);
#endif
        }
        R16(CK_RCNT) = (uint16_t)n;
    }
#endif
    if (want == sent)
        return;
#ifndef MUT_NORETRY
    uint8_t m[4] = {0, 0, want, 0};
    uint32_t r = stock_send(7, m);
    if (r != 1 && R8(CK_SENT) != real && R8(CK_SENT) == (uint8_t)~real)
        R8(CK_SENT) = real;                    /* (a refresh's forget that did not lead to a send is undone: the complement never becomes "sent") */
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

/* ------------------------------------------------------------------ the send spy (eager-wake.stats=on: diagnostic) */
/* Every report that goes through stock's send veneer (0x0E084EA0: button_main's releases, the macro engine, the motion send, our delivery;
   the press path calls the send directly with its own mask): for a button report (type 7) the OR of every mask sent and the count of masks
   with bits beyond left / right; the OR of everything the macro mask held at those moments. A phantom press on the host (2026-11-20:
   left + middle + side + extra for 0.13 ms, during motion) whose bits never appear here was not sent by the mouse. */
#if CK_SPY
extern uint32_t stock_send_ram(uint32_t type, uint8_t *msg, uint32_t c, uint32_t d);

__attribute__((used)) uint32_t ck_send_spy(uint32_t type, uint8_t *msg, uint32_t c, uint32_t d)
{
    if (type == 7) {
        uint8_t m = msg[2];
        R8(CK_SPY) = (uint8_t)(R8(CK_SPY) | m);
        if ((m & ~3u) && R8(CK_SPY + 2) != 0xFF)
            R8(CK_SPY + 2) = (uint8_t)(R8(CK_SPY + 2) + 1);
        if (R8(CK_SPY + 3) != 0xFF)
            R8(CK_SPY + 3) = (uint8_t)(R8(CK_SPY + 3) + 1);
    }
    R8(CK_SPY + 1) = (uint8_t)(R8(CK_SPY + 1) | (uint8_t)R32(CK_MASK_B));
    [[clang::musttail]] return stock_send_ram(type, msg, c, d);
}
#endif

/* ------------------------------------------------------------------ the read tick */
static inline __attribute__((always_inline)) void ck_steps(void)
{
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
}

__attribute__((used)) void ck_tail(void) { ck_steps(); }   /* (plan/57: the read tail's call) */
__attribute__((used)) uint32_t ck_poll(uint32_t a, uint32_t b, uint32_t c, uint32_t d)   /* (the burst takes two; r2, r3 passed on too) */
{
#if CK_MARK && !defined(MUT_NOMARK)
    if (R8(CK_MARK)) {                 /* an eager read: no filter step (the filters count regular reads), the mark taken */
        R8(CK_MARK) = 0;
        goto burst;
    }
#endif
#if CK_BURST_FIRST                     /* plan/39: the sensor's burst started first (DMA), the click core while it runs: the motion reaches the queue
                                          that much sooner (the button work does not need the burst; the SPI end interrupt waits for this one) */
    {
        uint32_t r = stock_burst(a, b, c, d);
#ifdef MOD_RTAIL                       /* plan/57: in the read's tail (fw/motion/mouse_motion.c rt_isr, one level below), so the SPI end is not held behind it */
        extern volatile uint8_t rt_off, rt_ck;
        if (!rt_off) { rt_ck = 1; return r; }
#endif
        ck_steps();
        return r;
    }
#else
    ck_steps();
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
