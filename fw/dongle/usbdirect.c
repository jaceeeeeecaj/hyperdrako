/* usbdirect.c -- plan/30: the mouse's HID IN endpoint armed on the USB clock, motion as state (module usbdirect, `ko1 install dongle --usb-direct`).

   Zephyr keeps the USB device: enumeration, EP0, configuration, the other interfaces, reset, suspend, hibernation. The mouse interface's IN
   endpoint is taken over once its index is known:
     ud_txw     Zephyr's TX start (dwc2_tx_fifo_write, 0x0E0B768C) wrapped: the first IN interrupt endpoint with an 8-byte packet it starts is the
                mouse's (the boot-mouse interface); its index learned
     ud_put     the radio interrupt's report (fw/motion/dongle_motion.c rx_dispatch: [buttons, wheel, dx16, dy16, 0, 0]) into the state: dx, dy and
                the wheel summed; a change of the buttons closes the pending state into a short queue first (no click is merged away)
     ud_sof     the SOF branch of the USB interrupt (fw/dongle/hooks.S usb_sof_hook): the microframe count; the arm scheduled on TIMER021 (16 MHz)
                at SOF + ud_off us. Only from a SOF: no SOF (suspend, hibernation) = no register access
     ud_arm_isr TIMER021 COMPARE[0], IRQ 41 (its software-ISR entry ours): the endpoint active and idle, a report pending (no rate gate:
                the mouse sends a frame per report interval itself; a gate counted from the last arm locks into a late phase) -> DIEPTSIZ, DIEPCTL |= EPENA | CNAK, the report into the endpoint's FIFO (the controller runs in completer mode)
     ud_usb_isr Zephyr's USB interrupt (udc_dwc2_isr_handler, 0x0E0B8034) wrapped: our endpoint's XFERCOMPL taken and cleared first (Zephyr never
                sees it: it has no transfer there), then Zephyr's handler
   Status: group 6 cmd 0x7C (fw/dongle/group6.c): [6] op 0 status / 1 set the offset ([7] us) -> counters. */
#include "dongle.h"
#include "../motion/trace.h"
#ifdef MOD_USBDIRECT
#define USB 0x2F700000u
#define IEP(n, o) R32(USB + 0x900 + 0x20u * (n) + (o))   /* +0 DIEPCTL, +8 DIEPINT, +0x10 DIEPTSIZ, +0x18 DTXFSTS */
#define FIFO(n) R32(USB + 0x1000u * ((n) + 1))
#define EPENA (1u << 31)
#define CNAK (1u << 26)
#define USBACTEP (1u << 15)
#define DAINTMSK R32(USB + 0x81C)                         /* IN endpoint n: bit n */
#define BUSYZ 0x23006D4Cu                                  /* the stock path's "a report is on the bus" (fw/motion/dongle_motion.c BUSY) */
#ifndef UD_PHASE
#define UD_PHASE 112                                       /* us after our SOF capture: where the frames are held. The host polls just after the next SOF (~128..133 in
                                                              this measure); the frames' spread is about +-10 (4 kHz trace 2026-11-28): 112 keeps the poll ~15 us clear */
#endif
#ifndef UD_PH_DB
#define UD_PH_DB 3                                         /* us: no step inside it (a 32-frame mean of a +-10 us spread is good to ~+-2) */
#endif
#ifndef UD_PH_SETTLE
#define UD_PH_SETTLE 2                                     /* blocks skipped after a step: stock's servo moves the mouse's slot through the ACKs, not at once */
#endif
#ifndef UD_PH_N
#define UD_PH_N 32                                         /* frames per step of the loop */
#endif
#ifndef UD_FREE
#define UD_FREE 8                                          /* arms in a row without a SOF before the timer stops (1 ms) */
#endif
#ifndef UD_OFF
#define UD_OFF 118                                         /* us after the SOF: the arm, just before the next SOF (the host polls a few us after it); the next SOF reschedules it, so at most ~120 */
#endif

/* the state: above stock's RAM (as linkstat, chanset, chainstat: stock's own RAM layout stays as it is), cleared at boot (ud_boot) */
#define UD_BASE 0x23028600u
struct ud {
    u32 magic;
    u8 ep, on, busy, qn, qh, off, init, btn, dirty, pad[3];
    u32 sofn, last, n_arm, n_done, n_merge, n_skip;
    s32 dx, dy, wh;
    u8 q[4][8];
    u32 n_lost, n_zref, n_free;                            /* (appended: the offsets above are the simulator's, out/chain2.py) */
    u8 nosof, noarr;                                       /* noarr: 1 = the arm only on the timer (no arm on arrival) */
    u8 ph_tgt, ph_n;                                       /* the phase loop: its target (us after our SOF capture; 0 = the default, 0xFF = off), frames in the sum */
    s16 ph_sum;                                            /* the frames' phase errors summed */
    u8 ph_mean, ph_settle;                                 /* the last block's mean phase (us); blocks still to skip after a step */
    u32 ph_steps;
};
#define U ((volatile struct ud *)(uintptr_t)UD_BASE)
#define ud_ep    (U->ep)
#define ud_on    (U->on)
#define ud_busy  (U->busy)
#define ud_qn    (U->qn)
#define ud_qh    (U->qh)
#define ud_init  (U->init)
#define ud_sofn  (U->sofn)
#define ud_last  (U->last)
#define ud_n_arm (U->n_arm)
#define ud_n_done (U->n_done)
#define ud_n_merge (U->n_merge)
#define ud_n_skip (U->n_skip)
#define ud_n_lost (U->n_lost)
#define acc_dx   (U->dx)
#define acc_dy   (U->dy)
#define acc_wh   (U->wh)
#define acc_btn  (U->btn)
#define acc_dirty (U->dirty)
#define ud_q     (U->q)
#define ud_off   (U->off ? U->off : UD_OFF)

__attribute__((used)) void ud_boot(void)                    /* start-up (fw/dongle/xtal.c xtal_start, or ud_start below) */
{
    volatile u8 *p = (volatile u8 *)U;
    for (u32 k = 0; k < sizeof(struct ud); k++) p[k] = 0;
    U->magic = 0x55440001u;
}

__attribute__((used)) int ud_is_on(void) { return U->magic == 0x55440001u && U->on; }   /* (rx_dispatch, fw/motion/dongle_motion.c) */

static s32 clamp16(s32 v) { return v > 32767 ? 32767 : v < -32767 ? -32767 : v; }
static s32 clamp8(s32 v) { return v > 127 ? 127 : v < -127 ? -127 : v; }

static void build(u8 *r, u32 btn, s32 dx, s32 dy, s32 wh)
{
    r[0] = (u8)btn;
    r[1] = (u8)wh;
    r[2] = (u8)dx; r[3] = (u8)(dx >> 8);
    r[4] = (u8)dy; r[5] = (u8)(dy >> 8);
    r[6] = 0; r[7] = 0;
}

static void arm(u32 e, u32 radio);
#ifdef MOD_SERVO
/* plan/30 step 5, the phase loop: the frames' arrival held at UD_PHASE us after the SOF, where the host's poll is a fixed margin away. Stock's SOF
   servo (fw/dongle/servo.c) steers the mouse's slot to the SOF capture moved by `shift`; it holds the frames anywhere in a band, a different place
   each lock (4 kHz, shift -50: 112 one run, 91 the next). This loop measures each frame against our own SOF capture (TIMER021, the same clock as the
   arm) and moves the shift 1 us per UD_PH_N frames toward the target (shift +1 = the frames 1 us later), only while stock's servo is running (state 3). */
#define T131CC5 R32(0x5F9A3000u + 0x540 + 4 * 5)
static void phase_loop(void)
{
    u32 tgt = U->ph_tgt;
    if (!tgt || tgt == 0xFF || R8(0x230083C2u) != 3)     /* (off unless a target is set: an outer loop on stock's band servo, an experiment; plan/31 replaces it) */
        return;
    R32(T021 + 0x048) = 1;                                 /* CAPTURE[2]: now (CC1 = our last SOF) */
    u32 d = (R32(T021 + 0x548) - R32(T021 + 0x544)) >> 4;  /* us after the SOF */
    if (d >= 125 || U->nosof)                              /* (a SOF missed: no reference) */
        return;
    s32 e = (s32)d - (s32)tgt;
    if (e < -62) e += 125;                                 /* (the error mod 125: the host polls every 125 us) */
    if (e > 62) e -= 125;
    U->ph_sum = (s16)(U->ph_sum + e);
    U->ph_n = (u8)(U->ph_n + 1);
    if (U->ph_n < UD_PH_N)
        return;
    s32 m = U->ph_sum / UD_PH_N;
    U->ph_sum = 0;
    U->ph_n = 0;
    if (U->ph_settle) {                                    /* (the last step still taking effect: this block not used) */
        U->ph_settle = (u8)(U->ph_settle - 1);
        return;
    }
    U->ph_mean = (u8)(tgt + m);
    TR(16, U->ph_mean);
    if (m >= -UD_PH_DB && m <= UD_PH_DB)
        return;
    s32 k = m / 2;                                         /* half the error, 1..4 us a step: a few steps from far, 1 us near, no overshoot from the lag (settle) */
    if (k > 4) k = 4;
    if (k < -4) k = -4;
    if (!k) k = m < 0 ? -1 : 1;
    u32 c = T131CC5;
    s32 sh = (s32)(c >> 8 & 0xFF) - k;                     /* (m < 0, frames early: the shift up = the frames later) */
    if (sh < 0) sh += 250;                                 /* (mod 250, stock's slot) */
    if (sh >= 250) sh -= 250;
    T131CC5 = (c & ~0xFF00u) | (u32)sh << 8;
    U->ph_settle = UD_PH_SETTLE;
    U->ph_steps++;
    TR(17, (u32)sh);
}
#endif
__attribute__((used)) void ud_put(const u8 *r)               /* the radio interrupt (the highest priority here: nothing preempts it) */
{
    u32 b = r[0];
    if (acc_dirty && b != acc_btn) {                       /* the buttons change: the pending state closed first */
        if (ud_qn < 4) {
            u32 k = (ud_qh + ud_qn) & 3;
            s32 dx = clamp16(acc_dx), dy = clamp16(acc_dy), wh = clamp8(acc_wh);
            u8 b8[8];
            build(b8, acc_btn, dx, dy, wh);
            for (u32 j = 0; j < 8; j++) ud_q[k][j] = b8[j];
            acc_dx -= dx; acc_dy -= dy; acc_wh -= wh;
            ud_qn = (u8)(ud_qn + 1);
        } else {
            ud_n_merge++;                                  /* (the queue full: merged; the old buttons lost) */
        }
    }
    acc_btn = (u8)b;
    acc_wh += (s8)r[1];
    acc_dx += (s16)(r[2] | r[3] << 8);
    acc_dy += (s16)(r[4] | r[5] << 8);
    acc_dirty = 1;
#ifdef MOD_SERVO
    if (ud_on)
        phase_loop();
#endif
    if (ud_on && ud_ep && !U->noarr)                       /* arm on arrival: the endpoint free -> the report in it now, not at SOF + ud_off. The host's next poll (just after
                                                              the next SOF) is then the only edge a frame can miss, not the timed arm before it (2026-11-28, 4 kHz shift -50:
                                                              frames at SOF + 99..125, the arm at ~120: 1-2 % a microframe late). The timed arm stays: leftovers, queued buttons */
        arm(ud_ep, 1);
}

static int take(u8 *r)                                     /* interrupts off around it: the radio interrupt writes the state */
{
    if (ud_qn) {
        const volatile u8 *q = ud_q[ud_qh];
        for (u32 k = 0; k < 8; k++) r[k] = q[k];
        ud_qh = (u8)((ud_qh + 1) & 3);
        ud_qn = (u8)(ud_qn - 1);
        return 1;
    }
    if (!acc_dirty)
        return 0;
    s32 dx = clamp16(acc_dx), dy = clamp16(acc_dy), wh = clamp8(acc_wh);
    build(r, acc_btn, dx, dy, wh);
    acc_dx -= dx; acc_dy -= dy; acc_wh -= wh;
    acc_dirty = acc_dx || acc_dy || acc_wh;                /* (a remainder past the clamp: the next report) */
    return 1;
}

static void t021_init(void)
{
    R32(T021 + 0x004) = 1;                                 /* STOP */
    R32(T021 + 0x00C) = 1;                                 /* CLEAR */
    R32(T021 + 0x504) = 0;                                 /* MODE timer */
    R32(T021 + 0x508) = 3;                                 /* BITMODE 32 */
    R32(T021 + 0x510) = 1;                                 /* PRESCALER 1: 16 MHz (the timer's clock is 32 MHz: prescaler 0 put the arm at SOF + 59, hardware 2026-11-28; chainstat's the same) */
    R32(T021 + 0x200) = 0;                                 /* no shortcuts */
    R32(T021 + 0x140) = 0;                                 /* EVENTS_COMPARE[0] */
    R32(T021 + 0x304) = 1u << 16;                          /* INTENSET COMPARE[0] */
    R32(T021 + 0x000) = 1;                                 /* START */
    EXT(0x0E0B5B88, void (*)(u32, u32, u32))(41, 2, 0);   /* arm_irq_priority_set: below the radio, above the threads */
    EXT(0x0E0B5B44, void (*)(u32))(41);                    /* arm_irq_enable */
}

static void ud_sof(void)                                   /* a SOF: read by our wrapper of the USB interrupt, before any of Zephyr's code runs */
{
    if (U->magic != 0x55440001u)                           /* (not booted with us: nothing touched) */
        return;
    ud_sofn++;
    u32 e = ud_ep;
    if (!e)
        return;
    if (!(IEP(e, 0) & USBACTEP)) {                         /* not configured (reset, a new configuration): off, Zephyr's path back */
        ud_on = 0;
        ud_busy = 0;
        return;
    }
    if (!ud_on) {
        if (a_load(BUSYZ) || (IEP(e, 0) & EPENA))          /* (a report of the stock path still on the bus) */
            return;
        if (!ud_init) {
            t021_init();
            ud_init = 1;
        }
        ud_on = 1;
    }
    if (DAINTMSK & (1u << e))                              /* our endpoint's interrupt kept from Zephyr (it would take our completion: no buffer, an error event to the
                                                              stack); Zephyr sets it again at a new configuration, so each SOF */
        DAINTMSK = DAINTMSK & ~(1u << e);
    R32(T021 + 0x044) = 1;                                 /* CAPTURE[1]: now */
    R32(T021 + 0x540) = R32(T021 + 0x544) + 16u * ud_off;
    U->nosof = 0;
    TR(15, 0);
}

static void arm_locked(u32 e, u32 radio)                   /* the endpoint free -> the next report into it (radio: from ud_put, on the frame's arrival) */
{
    u32 ctl = IEP(e, 0);
    if (!(ctl & USBACTEP)) {                               /* (a bus reset since the SOF: an inactive endpoint has no FIFO; Zephyr's warning: writing it can
                                                              corrupt another endpoint's) */
        ud_on = 0;
        ud_busy = 0;
        return;
    }
    if (ctl & EPENA) {                                     /* (the last one not collected yet: it goes when the host takes it) */
        if (!radio)
            ud_n_skip++;
        return;
    }
    if (ud_busy) {                                         /* the last one gone: the endpoint disabled itself with no packet left. The completion read from the endpoint
                                                              here, not from its interrupt: the host polls just after the SOF, inside the USB interrupt's SOF pass, and
                                                              Zephyr's loop re-reads its status (2026-11-28: XFERCOMPL taken by Zephyr, one report per 8 ms) */
        ud_busy = 0;
        if (IEP(e, 0x10) & 0x1FF80000u)                    /* (PKTCNT left: disabled without sending, Zephyr's NAK-effective path) */
            ud_n_lost++;
        else
            ud_n_done++;
        TR(14, 0);
    }
    u8 r[8] __attribute__((aligned(4)));
    int have = take(r);                                    /* (interrupts off, arm below: the USB interrupt (above the timer's) */
    if (have) {                                            /* sees the transfer only once it is whole and marked busy: the host collects it at once when */
        IEP(e, 8) = 1;                                     /* it polls right after the arm, its XFERCOMPL then the next USB interrupt's (2026-11-28: busy set */
        ud_busy = 1;                                       /* after the FIFO, that completion went to Zephyr, busy stayed: one report, then none) */
        ud_last = ud_sofn;
        IEP(e, 0x10) = 1u << 29 | 1u << 19 | 8;           /* DIEPTSIZ: MC 1, PKTCNT 1, XFERSIZE 8 */
        IEP(e, 0) = IEP(e, 0) | EPENA | CNAK;
        FIFO(e) = r[0] | r[1] << 8 | r[2] << 16 | (u32)r[3] << 24;
        FIFO(e) = r[4] | r[5] << 8 | r[6] << 16 | (u32)r[7] << 24;
    }
    if (!have)
        return;
    ud_n_arm++;
    TR(12, radio ? 0x80u | r[0] : r[0]);                   /* (bit 7: armed on arrival, from the radio interrupt) */
}

static void arm(u32 e, u32 radio)                          /* the whole arm with interrupts off: the radio interrupt arms too (on arrival) and the USB interrupt reads the
                                                              endpoint; between the read of DIEPCTL and the last FIFO word neither may run (one transfer, whole, marked busy) */
{
    u32 pm;
    __asm__ volatile("mrs %0, primask\n cpsid i" : "=r"(pm) : : "memory");
    arm_locked(e, radio);
    __asm__ volatile("msr primask, %0" : : "r"(pm) : "memory");
}

__attribute__((used)) void ud_arm_isr(const void *arg)      /* IRQ 41 (its software-ISR entry) */
{
    (void)arg;
    R32(T021 + 0x140) = 0;
    (void)R32(T021 + 0x140);
    u32 e = ud_ep;
    if (!ud_on || !e)
        return;
    if (U->nosof < UD_FREE) {                              /* the next arm a microframe on, in case its SOF is not seen (it came while Zephyr's loop was running for
                                                              something else, and that loop cleared it); a SOF puts it back on the SOF. Without SOFs (suspend) it stops */
        U->nosof = (u8)(U->nosof + 1);
        R32(T021 + 0x540) = R32(T021 + 0x540) + 16u * 125;
        if (U->nosof > 1)
            U->n_free++;
    }
    arm(e, 0);
}

extern void orig_0e0b8034(const void *dev);
__attribute__((used)) void ud_usb_isr(const void *dev)    /* Zephyr's USB interrupt */
{
    if (U->magic == 0x55440001u) {
        if (R32(USB + 0x014) & R32(USB + 0x018) & (1u << 3))   /* GINTSTS & GINTMSK: SOF. Ours read first (Zephyr clears it in its own pass, it keeps its SOF handling) */
            ud_sof();
        u32 e = ud_ep;
        if (ud_on && e && (IEP(e, 8) & 1))                 /* our endpoint's latched XFERCOMPL cleared before Zephyr's handler (its interrupt masked: another endpoint's
                                                              interrupt would make Zephyr's loop see it); the completion itself is read at the arm */
            IEP(e, 8) = 1;
    }
    orig_0e0b8034(dev);
}

extern u32 orig_0e0b768c(u32, u32, u32, u32);
__attribute__((used)) u32 ud_txw(u32 dev, u32 cfg, u32 buf, u32 d)   /* Zephyr's TX start: the mouse endpoint learned */
{
    if (U->magic == 0x55440001u && !ud_ep && cfg) {
        u32 addr = R8(cfg + 0x18), att = R8(cfg + 0x19), mps = R16(cfg + 0x1A) & 0x7FF;
        if ((addr & 0x80) && (att & 3) == 3 && mps == 8 && (addr & 0xF))
            ud_ep = (u8)(addr & 0xF);
    }
    if (ud_on && cfg && (R8(cfg + 0x18) & 0x8F) == (0x80 | ud_ep)) {   /* a Zephyr write to the endpoint we own: refused (Zephyr returns the buffer with an error, the
                                                              endpoint not marked busy: dwc2_handle_xfer_next) */
        U->n_zref++;
        TR(10, 0x80 | ud_ep);
        return (u32)-16;
    }
#ifdef MOD_TRACE
    TR(10, cfg ? R8(cfg + 0x18) : 0);
#endif
    u32 r = orig_0e0b768c(dev, cfg, buf, d);
#ifdef MOD_TRACE
    TR(11, 0);
#endif
    return r;
}

extern u32 S_0x0E0B1F74(void);
__attribute__((used)) u32 ud_start(void)                   /* the start-up call site's own (without the xtal module) */
{
    ud_boot();
    return S_0x0E0B1F74();
}

int ud_cmd(void)                                           /* group 6 cmd 0x7C */
{
    volatile u8 *p = REPLY;
    if (p[5] != 0x7C)
        return 0;
    if (p[6] == 1 && p[7] >= 20 && p[7] <= 122)
        U->off = p[7];
    if (p[6] == 2)
        U->noarr = !p[7];                                  /* op 2: arm on arrival [7] 1 on / 0 off */
    if (p[6] == 3)
        U->ph_tgt = p[7];                                  /* op 3: the phase loop's target [7] us (0 the default, 0xFF off) */
    p[6] = 0x55; p[7] = ud_ep; p[8] = ud_on; p[9] = ud_off; p[10] = (u8)(ud_busy | (U->noarr ? 0 : 2));
    u32 v[9] = { ud_sofn, ud_n_arm, ud_n_done, ud_n_skip, ud_n_merge, ud_n_lost, U->n_zref, U->n_free, U->ph_steps };
    for (u32 k = 0; k < 9; k++)
        for (u32 j = 0; j < 4; j++)
            p[11 + 4 * k + j] = (u8)(v[k] >> 8 * j);
#ifdef MOD_SERVO
    p[47] = U->ph_tgt ? U->ph_tgt : 0xFF; p[48] = U->ph_mean; p[49] = (u8)(T131CC5 >> 8);
#else
    p[47] = 0xFF;
#endif
    return 1;
}
#endif
