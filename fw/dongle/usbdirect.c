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
   Status: group 6 cmd 0x7C (fw/dongle/group6.c): [6] op 0 status / 1 set the offset ([7] us) -> counters; op 6 the HRT counters.

   MOD_HRT (plan/49): the report path in one context above Zephyr's interrupt lock. The radio interrupt puts a motion frame into the state
   (ud_hrt_frame, from fw/motion/dongle_motion.c rx_frame: no EGU, no stock queue, no kernel) and pends IRQ 41; IRQ 41 runs at 0x40 (above
   irq_lock's BASEPRI 0x60, below the radio's 0x20) through its own vector (no Zephyr ISR wrapper): it is the endpoint's only writer besides
   the arm's own interrupt-off sections, and calls no kernel code. In it: the arm on arrival, then the PLL's frame measure (pl_frame), then the
   timed arm and the set point's probe as before. A Zephyr TX start in progress (ud_txw: it writes an endpoint under irq_lock, which IRQ 41
   no longer respects) holds the arm back; ud_txw pends IRQ 41 again when it is done. */
#include "dongle.h"
#include "../motion/trace.h"
#ifdef MOD_USBDIRECT
#ifdef MOD_TRACE
void dtr_trigger(u32 why);
#endif
#ifdef MOD_PLL
void pl_sof(u32 c);
void pl_boot(void);
u32 pq_schedule(u32 en, u32 n_arm, u32 now, u32 *at);
u32 pq_probe_go(void);
u32 pq_busy(void);
void pq_probe_armed(u32 armed, u32 t, u32 n_arm);
void pq_r1(u32 r1, u32 t);
void pq_sof(u32 en, u32 armed, u32 now);
int pl_frame(u32 arg);
#endif
#define USB 0x2F700000u
#define IEP(n, o) R32(USB + 0x900 + 0x20u * (n) + (o))   /* +0 DIEPCTL, +8 DIEPINT, +0x10 DIEPTSIZ, +0x18 DTXFSTS */
#define FIFO(n) R32(USB + 0x1000u * ((n) + 1))
#define EPENA (1u << 31)
#define CNAK (1u << 26)
#define USBACTEP (1u << 15)
#define DAINTMSK R32(USB + 0x81C)                         /* IN endpoint n: bit n */
#define BUSYZ 0x23006D4Cu                                  /* the stock path's "a report is on the bus" (fw/motion/dongle_motion.c BUSY) */
#ifndef UD_FREE
#define UD_FREE 8                                          /* arms in a row without a SOF before the timer stops (1 ms) */
#endif
#ifndef UD_OFF
#define UD_OFF 118                                         /* us after the SOF: the arm, just before the next SOF (the host polls a few us after it); the next SOF reschedules it, so at most ~120 */
#endif

/* the state: above stock's RAM (as linkstat, chanset, chainstat: stock's own RAM layout stays as it is), cleared at boot (ud_boot) */
#define UD_BASE 0x23028600u                                /* (up to 0x23028700, pll's block: 256 bytes) */
struct ud {
    u32 magic;
    u8 ep, on, busy, qn, qh, off, init, btn, dirty, pad[3];
    u32 sofn, last, n_arm, n_done, n_merge, n_skip;
    s32 dx, dy, wh;
    u8 q[4][8];
    u32 n_lost, n_zref, n_free;                            /* (appended: the offsets above are the simulator's, out/chain2.py) */
    u8 nosof, noarr;                                       /* noarr: 1 = the arm only on the timer (no arm on arrival) */
    u8 probe, probe_k;                                     /* the poll probe (diagnostic, `ko1 cfg usbdirect --probe on`): on; arms since the last probe */
    u16 pr_pad;
    u32 pr_n, pr_sum;                                      /* polls seen, and their phases summed (ticks after our SOF capture) */
    u16 pr_min, pr_max;                                    /* (ticks; saturating) */
    u32 tk_arm;                                            /* the host's polls per microframe: n_arm at the last SOF */
    u8 tk_en, tk_run, tk_runmax, tk_runs2;                 /* EPENA at the last SOF; the current run of microframes without a poll, its longest, runs of 2 or more */
    u32 tk_valid, tk_miss;                                 /* microframes the endpoint was empty throughout (nothing armed); of them, without an IN token */
    u32 tk_cap;                                            /* the last SOF's capture (ticks) */
    u8 tk_ok, tk_pad[3];                                   /* that SOF was on time (within 3 us of a microframe after the one before) */
    u8 zw, defer, hrt, hrt_pad;                            /* (plan/49) a Zephyr TX start in progress; an arrival arm waiting for IRQ 41; IRQ 41 installed as HRT */
    u32 pl_hrt;                                            /* pl_frame's argument | 0x100, for IRQ 41 (set in the radio interrupt) */
    u32 n_hrt, n_defer, n_flush;                           /* frames taken the HRT way; arms held back by a Zephyr write; TX FIFO flushes before an arm */
    u8 armed8[8];                                          /* the report in the endpoint (its motion goes back into the state if the endpoint drops it unsent) */
    u8 stuck, stuck_pad[3];                                /* (plan/49) a SOF saw the endpoint armed a whole microframe and an IN token still found its FIFO empty */
    u32 n_unstuck, n_fwait, n_fskip;                       /* endpoints recovered so; arms that waited for a TX FIFO flush (Zephyr's) to end; arms left for later by one */
    u32 n_yield;                                           /* (plan/50) IRQ 41 found it had interrupted Zephyr (its lock held, its USB interrupt or the EGU running): ran after it */
    u32 n_top, n_tsof, n_bsof;                             /* (plan/50, MOD_USBTOP) the USB interrupt's top passes; SOFs stamped there; SOFs stamped in Zephyr's pass (later) */
    u8 top, top_pad[3];                                    /* the top pass stamped this interrupt's SOF (TIMER021 CC1) */
    u32 top_dsts;                                          /* DSTS (its frame number) read with that stamp: the PLL's host clock pairs the two */
    u8 wr, wr_max, na, na_max;                             /* (plan/50) microframes in a row a report waited uncollected (armed at both SOFs, no arm between); in a row
                                                              with no arm at all; the longest of each since op 5 */
    u16 wr8, na8;                                          /* runs of each that reached 8 microframes (1 ms) */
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

_Static_assert(sizeof(struct ud) <= 0x100, "usbdirect's state past its block");
__attribute__((used)) void ud_boot(void)                    /* start-up (fw/dongle/xtal.c xtal_start, or ud_start below) */
{
    volatile u8 *p = (volatile u8 *)U;
    for (u32 k = 0; k < sizeof(struct ud); k++) p[k] = 0;
    U->magic = 0x55440001u;
#ifdef MOD_PLL
    pl_boot();
#endif
}

__attribute__((used)) u32 ud_dsts(void)                    /* (pll.c pl_sof, in ud_sof) DSTS as at the SOF's stamp: the top pass's read when it stamped, else now */
{
#ifdef MOD_USBTOP
    if (U->top)
        return U->top_dsts;
#endif
    return R32(USB + 0x808);
}

__attribute__((used)) int ud_is_on(void) { return U->magic == 0x55440001u && U->on; }   /* (rx_dispatch, fw/motion/dongle_motion.c) */

#define HRT_IRQ 41u
static inline void hrt_pend(void) { R32(0xE000E200u + 4u * (HRT_IRQ / 32u)) = 1u << (HRT_IRQ % 32u); }   /* NVIC ISPR: IRQ 41 (the endpoint's owner) now */
#ifdef MOD_HRT
#define HRT_PRIO 0x40u                                     /* NVIC priority byte: above irq_lock (0x60), the EGU (0x60), the USB interrupt (0x80); below the radio (0x20) */
#endif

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
#ifdef MOD_PLL
static volatile u8 ud_probe;                               /* (plan/40: the arm in progress is the set point's probe: an empty report when nothing is pending) */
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
#ifdef MOD_HRT
    if (ud_on && ud_ep && !U->noarr && U->hrt) {           /* plan/49: the arrival arm in IRQ 41, right after this interrupt (or the EGU's) returns */
        U->defer = 1;
        hrt_pend();
        return;
    }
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
#ifdef MOD_PLL
    R32(T021 + 0x150) = 0;                                 /* (plan/40: COMPARE[4], the host-poll sample, fw/dongle/pll.c pq_*) */
    R32(T021 + 0x304) = 1u << 20;
#endif
    R32(T021 + 0x000) = 1;                                 /* START */
#ifdef MOD_HRT
    /* (IRQ 41's vector is hrt_entry in the image itself, src/dongle.py: stock copies the table to RAM at start-up, and the MPU makes that copy
       read-only afterwards: a write here faulted, 2026-12-06, the crash log's record: MemManage DACCVIOL at 0x230000E4) */
    R8(0xE000E400u + HRT_IRQ) = (u8)HRT_PRIO;              /* NVIC IPR */
    U->hrt = 1;
#else
    EXT(0x0E0B5B88, void (*)(u32, u32, u32))(41, 2, 0);   /* arm_irq_priority_set: below the radio, above the threads */
#endif
    EXT(0x0E0B5B44, void (*)(u32))(41);                    /* arm_irq_enable */
    extern void crash_arm(void);
    crash_arm();                                           /* (plan/50: the watchdog's record, fw/dongle/crashlog.c) */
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
#ifdef MOD_USBTOP
    if (U->top)                                            /* (the top pass captured CC1 at the interrupt's entry, above the lock: the SOF's own time) */
        U->n_tsof++;
    else {
        R32(T021 + 0x044) = 1;                             /* CAPTURE[1]: now (a SOF that came after the top pass: as before, late by the wait) */
        U->n_bsof++;
    }
#else
    R32(T021 + 0x044) = 1;                                 /* CAPTURE[1]: now */
#endif
    R32(T021 + 0x540) = R32(T021 + 0x544) + 16u * ud_off;
#ifdef MOD_USBTOP
    if (U->top) {                                          /* (the stamp is the SOF's own time now, not this pass's: after a wait past the arm's place the compare
                                                              would be behind the counter and fire only at its wrap; the arm then at once) */
        R32(T021 + 0x058) = 1;                             /* CAPTURE[6]: now */
        if ((s32)(R32(T021 + 0x540) - R32(T021 + 0x558)) < 16 * 2)
            R32(T021 + 0x540) = R32(T021 + 0x558) + 16u * 2;
    }
#endif
    U->nosof = 0;
    u32 trx;                                               /* (the trace's SOF argument, plan/39: bit 0 a report in the endpoint at this SOF, bit 1 one armed since the
                                                              last SOF: a report armed before a SOF and still there at the next one missed that microframe's poll) */
    {                                                      /* the host's polls, microframe by microframe: an IN token on the empty endpoint is NAKed and sets NAK (13) /
                                                              INTKNTXFEMP (4); counted only when the endpoint was empty at both SOFs and nothing was armed between
                                                              (a token taking a report sets neither). Cleared for the next microframe */
        u32 di = IEP(e, 8), en = IEP(e, 0) & EPENA ? 1u : 0u, cap = R32(T021 + 0x544);
        IEP(e, 8) = 1u << 4 | 1u << 13;
        if (en && (di & (1u << 4)) && U->tk_en && U->tk_arm == ud_n_arm && ud_busy) {   /* (plan/49) armed since before the last SOF, no arm since, and an IN
                                                              token in this microframe found the FIFO empty (the flag was cleared at the last SOF): the packet is not
                                                              in the FIFO. The owner (IRQ 41) takes the endpoint back */
            U->stuck = 1;
            hrt_pend();
        }
        u32 dt = cap - U->tk_cap, on_time = dt > 16u * 122 && dt < 16u * 128;   /* (this interrupt late, after the poll: the poll's flag would be cleared with the
                                                              last microframe's and the next one read as unpolled. Both ends on time, or not counted) */
        u32 ok = on_time && U->tk_ok;
        U->tk_cap = cap;
        U->tk_ok = (u8)on_time;
#ifdef MOD_PLL
        if (pq_busy()) ok = 0;                             /* (plan/40: the set point's probe in flight) */
#endif
        if (ok && !en && !U->tk_en && U->tk_arm == ud_n_arm) {
            U->tk_valid++;
            if (di & (1u << 4 | 1u << 13)) {
                if (U->tk_run >= 2 && U->tk_runs2 < 255) U->tk_runs2++;
                U->tk_run = 0;
            } else {
                U->tk_miss++;
                if (U->tk_run < 255) U->tk_run++;
                if (U->tk_run > U->tk_runmax) U->tk_runmax = U->tk_run;
            }
        }
        {                                                  /* (plan/50: which side a gap in the host's reports is on: the host not collecting, or nothing armed) */
            u32 same = U->tk_arm == ud_n_arm;
            u32 w = en && U->tk_en && same ? U->wr + 1u : 0u, a = same ? U->na + 1u : 0u;
            if (w > 255) w = 255;
            if (a > 255) a = 255;
            if (w == 8) U->wr8++;
            if (a == 8) U->na8++;
            U->wr = (u8)w; U->na = (u8)a;
            if (w > U->wr_max) U->wr_max = (u8)w;
            if (a > U->na_max) U->na_max = (u8)a;
        }
        trx = en | (U->tk_arm != ud_n_arm ? 2u : 0u);
        U->tk_en = (u8)en;
        U->tk_arm = ud_n_arm;
    }
#ifdef MOD_PLL
    pl_sof(R32(T021 + 0x544));                             /* (plan/31: the SOF grid, fw/dongle/pll.c) */
    {                                                      /* plan/40: misses in use; the set point's probe (CC4) */
        u32 at, now;
        R32(T021 + 0x058) = 1;                             /* CAPTURE[6]: now */
        now = R32(T021 + 0x558);
        pq_sof(trx & 1, trx >> 1 & 1, now);
        if (pq_schedule(trx & 1, ud_n_arm, now, &at)) {
            R32(T021 + 0x150) = 0;
            R32(T021 + 0x550) = at;
        }
    }
#endif
    TR(15, trx);
    (void)trx;
}

static void requeue_armed(void)                            /* the report the endpoint dropped unsent back at the head of the queue: it goes next, whole, its buttons with it,
                                                              before anything newer (a click in it is not lost). The queue full: its motion merged, counted */
{
    volatile u8 *a = U->armed8;
    if (ud_qn < 4) {
        ud_qh = (u8)((ud_qh + 3) & 3);
        for (u32 k = 0; k < 8; k++)
            ud_q[ud_qh][k] = a[k];
        ud_qn = (u8)(ud_qn + 1);
    } else {
        acc_wh += (s8)a[1];
        acc_dx += (s16)(a[2] | a[3] << 8);
        acc_dy += (s16)(a[4] | a[5] << 8);
        acc_dirty = 1;
        ud_n_merge++;
    }
}

static void flush_tx(u32 e)                                /* the endpoint's TX FIFO emptied (GRSTCTL TxFNum = e, TxFFlsh; the core clears it when done, ~a few AHB clocks) */
{
    for (u32 k = 0; k < 64 && (R32(USB + 0x010) & (1u << 5)); k++)
        ;                                                  /* (another flush still running: one at a time) */
    R32(USB + 0x010) = e << 6 | 1u << 5;
    for (u32 k = 0; k < 200 && (R32(USB + 0x010) & (1u << 5)); k++)
        ;
    IEP(e, 0x10) = 0;                                      /* (DIEPTSIZ: nothing left to send) */
    U->n_flush++;
}

#define SNAK (1u << 27)
#define EPDIS (1u << 30)
static void unstick_locked(u32 e)                          /* (plan/49, interrupts off) the endpoint armed with its FIFO empty (2026-12-06, SWD at the wedge: DIEPCTL EPENA,
                                                              DIEPTSIZ PKTCNT 1 XFERSIZE 8, DIEPINT INTKNTXFEMP | NAK, every token NAKed): the dwc2 way out, the IN endpoint
                                                              disabled (NAK first, then EPDIS, each with its event, bounded), its FIFO flushed, the report queued again */
{
    IEP(e, 0) = (IEP(e, 0) & ~EPENA) | SNAK;
    for (u32 k = 0; k < 64 && !(IEP(e, 8) & (1u << 6)); k++)
        ;
    IEP(e, 0) = (IEP(e, 0) & ~EPENA) | EPDIS | SNAK;
    for (u32 k = 0; k < 64 && !(IEP(e, 8) & (1u << 1)); k++)
        ;
    flush_tx(e);
    IEP(e, 8) = 1u | 1u << 1 | 1u << 4 | 1u << 6 | 1u << 13;
    requeue_armed();
    ud_busy = 0;
    U->n_unstuck++;
}

static void arm_locked(u32 e, u32 radio)                   /* the endpoint free -> the next report into it (radio: from ud_put, on the frame's arrival) */
{
    u32 ctl = IEP(e, 0);
    if (U->stuck) {
        U->stuck = 0;
        if ((ctl & (USBACTEP | EPENA)) == (USBACTEP | EPENA)) {
            unstick_locked(e);
            ctl = IEP(e, 0);
        }
    }
    if (!(ctl & USBACTEP)) {                               /* (a bus reset since the SOF: an inactive endpoint has no FIFO; Zephyr's warning: writing it can
                                                              corrupt another endpoint's) */
        ud_on = 0;
        ud_busy = 0;
        return;
    }
    if (ctl & EPENA) {                                     /* (the last one not collected yet: it goes when the host takes it) */
        if (!radio)
            ud_n_skip++;
#ifdef MOD_TRACE
        else {                                             /* (the slip trigger: a frame came and the host has not polled the last report. Recorded first: the
                                                              endpoint's DIEPCTL bits 17 NAKSTS (the core NAKs the host though it has data) and 31 EPENA, DIEPINT
                                                              bits 4 INTKNTXFEMP (an IN token found the FIFO empty), 6 INEPNAKEFF, and its TX FIFO's free words) */
            u32 di = IEP(e, 8), ts = IEP(e, 0x10);
            TR(20, (ctl >> 17 & 1) | (di >> 4 & 1) << 1 | (di >> 5 & 1) << 2 | (di >> 6 & 1) << 3 | (di >> 13 & 1) << 4 | (di & 1) << 5 | (ctl >> 31 & 1) << 6);
            TR(21, IEP(e, 0x18) & 0xFF);
            TR(22, (ts >> 19 & 0xF) << 4 | (ts & 0xF));    /* (DIEPTSIZ: PKTCNT, XFERSIZE low bits: what the core still has to send) */
            dtr_trigger(3);
        }
#endif
        return;
    }
    if (ud_busy) {                                         /* the last one gone: the endpoint disabled itself with no packet left. The completion read from the endpoint
                                                              here, not from its interrupt: the host polls just after the SOF, inside the USB interrupt's SOF pass, and
                                                              Zephyr's loop re-reads its status (2026-11-28: XFERCOMPL taken by Zephyr, one report per 8 ms) */
        ud_busy = 0;
        if (IEP(e, 0x10) & 0x1FF80000u) {                  /* (PKTCNT left: disabled without sending, Zephyr's NAK-effective path) */
            ud_n_lost++;
            flush_tx(e);                                   /* (its 8 bytes are still in the TX FIFO: the next report would go out behind them) */
            requeue_armed();                               /* (and the report itself back, at the head of the queue) */
        }
        else
            ud_n_done++;
        TR(14, 0);
    }
    u8 r[8] __attribute__((aligned(4)));
    int have = take(r), probe_r = 0;
#ifdef MOD_PLL
    if (!have && ud_probe && !ud_qn && !acc_dirty) {       /* plan/40: a probe: an empty report (the buttons as they are, no motion: nothing for the host to act on) */
        build(r, acc_btn, 0, 0, 0);
        have = 1;
        probe_r = 1;
    }
#endif                                    /* (interrupts off, arm below: the USB interrupt (above the timer's) */
    if (have && (R32(USB + 0x010) & (1u << 5))) {          /* (plan/49) a TX FIFO flush in progress (Zephyr's, another endpoint's: GRSTCTL TxFNum 3 at the wedge): the core takes
                                                              no FIFO writes meanwhile (the dwc2 rule); with interrupts off it ends by itself in a few AHB clocks */
        U->n_fwait++;
        for (u32 k = 0; k < 64 && (R32(USB + 0x010) & (1u << 5)); k++)
            ;
        if (R32(USB + 0x010) & (1u << 5)) {                /* (still: the report back where it came from, the timed arm or the next frame takes it) */
            U->n_fskip++;
            if (probe_r)
                return;                                    /* (the set point's empty probe: nothing to keep) */
            if (ud_qn < 4) {
                ud_qh = (u8)((ud_qh + 3) & 3);
                for (u32 k = 0; k < 8; k++)
                    ud_q[ud_qh][k] = r[k];
                ud_qn = (u8)(ud_qn + 1);
            } else {
                acc_wh += (s8)r[1]; acc_dx += (s16)(r[2] | r[3] << 8); acc_dy += (s16)(r[4] | r[5] << 8); acc_dirty = 1; ud_n_merge++;
            }
            return;
        }
    }
    if (have) {                                            /* sees the transfer only once it is whole and marked busy: the host collects it at once when */
        IEP(e, 8) = 1u | 1u << 4 | 1u << 5 | 1u << 13;    /* it polls right after the arm, its XFERCOMPL then the next USB interrupt's (2026-11-28: busy set;
                                                              also INTKNTXFEMP, INTKNEPMIS and NAK cleared: at a slip they say whether an IN token came at all */
        ud_busy = 1;                                       /* after the FIFO, that completion went to Zephyr, busy stayed: one report, then none) */
        for (u32 k = 0; k < 8; k++)
            U->armed8[k] = r[k];
        ud_last = ud_sofn;
        IEP(e, 0x10) = 1u << 29 | 1u << 19 | 8;           /* DIEPTSIZ: MC 1, PKTCNT 1, XFERSIZE 8 */
        IEP(e, 0) = IEP(e, 0) | EPENA | CNAK;
        FIFO(e) = r[0] | r[1] << 8 | r[2] << 16 | (u32)r[3] << 24;
        FIFO(e) = r[4] | r[5] << 8 | r[6] << 16 | (u32)r[7] << 24;
    }
    if (!have)
        return;
    ud_n_arm++;
#ifdef MOD_PLL
    if (radio) {                                           /* plan/40: R1, the frame's CRCOK (CC3, by DPPI) -> this arm (fw/dongle/pll.c pq_r1) */
        R32(T021 + 0x05C) = 1;                             /* CAPTURE[7]: now */
        u32 t = R32(T021 + 0x55C);
        pq_r1(t - R32(T021 + 0x54C), t);
    }
#endif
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

__attribute__((used)) void ud_arm_isr(const void *arg)      /* IRQ 41 (its software-ISR entry; with MOD_HRT its own vector, hrt_entry) */
{
    (void)arg;
#ifdef MOD_HRT
    {                                                      /* (plan/50) never inside Zephyr's irq_lock: BASEPRI is not changed by an exception, so it is the interrupted code's:
                                                              non-zero = a thread or the EGU's callback holds the lock; or the EGU (37) is part-way. Then this handler runs
                                                              at 0x60 instead, the EGU path's own level (masked by the lock, above Zephyr's USB interrupt, which the EGU
                                                              path always preempted, proven), right when the lock is released, and 0x40 again after. At 8 kHz with
                                                              config traffic, without this: EP0's status stage stuck NAKing, the host gave up (2026-12-06, SWD).
                                                              (A first version also stepped aside for Zephyr's USB interrupt, down to 0xA0: 4 kHz reports went irregular,
                                                              interval std 15 us against 5 on the EGU path: the arm waited out the SOF handler the EGU never waited for.) */
        u32 bp;
        __asm__ volatile("mrs %0, basepri" : "=r"(bp));
        u32 busy = bp || (R32(0xE000E300u + 4u * (37u / 32u)) >> (37u % 32u) & 1u);   /* (NVIC IABR: EGU020 active) */
        if (busy && R8(0xE000E400u + HRT_IRQ) == HRT_PRIO) {
            R8(0xE000E400u + HRT_IRQ) = 0x60u;
            __asm__ volatile("dsb sy\n isb sy" ::: "memory");
            U->n_yield++;
            hrt_pend();
            return;
        }
        if (R8(0xE000E400u + HRT_IRQ) != HRT_PRIO)
            R8(0xE000E400u + HRT_IRQ) = (u8)HRT_PRIO;
    }
#endif
    if (U->stuck) {                                        /* (plan/49: ud_sof found the endpoint stuck: out of it, and the report armed again) */
        u32 e = ud_ep;
        if (ud_on && e)
            arm(e, 0);
        else
            U->stuck = 0;
    }
#ifdef MOD_HRT
    if (U->defer) {                                        /* the arrival arm (ud_put) */
        if (U->zw) {
            U->n_defer++;                                  /* (Zephyr is writing an endpoint under its lock: after it; ud_txw pends this again) */
        } else {
            U->defer = 0;
            u32 e = ud_ep;
            if (ud_on && e)
                arm(e, 1);
        }
    }
#ifdef MOD_PLL
    {
        u32 a = U->pl_hrt;                                 /* (the radio interrupt's frame: its measure after the arm, as plan/38 put it after the dispatch) */
        if (a) {
            U->pl_hrt = 0;
            pl_frame(a & 0xFF);
        }
    }
#endif
    if (!R32(T021 + 0x150) && !R32(T021 + 0x140))
        return;                                            /* (pended by the radio interrupt or ud_txw: no compare of the timer's) */
#endif
#ifdef MOD_PLL
    if (R32(T021 + 0x150)) {                               /* plan/40: COMPARE[4], the host-poll sample: the endpoint now (fw/dongle/pll.c pq_sample) */
        R32(T021 + 0x150) = 0;
        (void)R32(T021 + 0x150);
        u32 e = ud_ep;
        if (ud_on && e && pq_probe_go()) {                 /* (an empty report armed now: does it go with the next poll? fw/dongle/pll.c) */
            ud_probe = 1;
            u32 a0 = ud_n_arm;
            arm(e, 0);
            ud_probe = 0;
            R32(T021 + 0x054) = 1;                         /* CAPTURE[5]: now (this interrupt's own channel, as the poll probe's) */
            pq_probe_armed(ud_n_arm != a0, R32(T021 + 0x554), ud_n_arm);
        }
        if (!R32(T021 + 0x140))
            return;
    }
#endif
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
    if (U->probe && (IEP(e, 0) & EPENA) && ++U->probe_k >= 16) {
        /* the poll probe: after the arm, a report in the endpoint (just armed, or waiting since its arrival) -> watch it until the host takes it (EPENA
           clears), at most 120 us, once per 16 arms: the next poll wherever it is in the microframe; the time against our SOF capture is where the host polls in the microframe (2026-11-29: assumed "just after the SOF", never measured;
           the timed arm at SOF + 118 slipped 8 % of the reports). CC5 is the probe's own (the radio interrupt captures into CC2 and can come between) */
        U->probe_k = 0;
        R32(T021 + 0x054) = 1;
        u32 t0 = R32(T021 + 0x554), t;
        do {
            R32(T021 + 0x054) = 1;
            t = R32(T021 + 0x554);
        } while ((IEP(e, 0) & EPENA) && t - t0 < 16u * 120);
        if (!(IEP(e, 0) & EPENA)) {
            u32 ph = t - R32(T021 + 0x544);                /* (after the latest SOF capture: one may have come during the watch) */
            if (ph < 16u * 250) {
                U->pr_n++;
                U->pr_sum += ph;
                if (!U->pr_min || ph < U->pr_min) U->pr_min = (u16)ph;
                if (ph > U->pr_max) U->pr_max = (u16)ph;
                TR(18, ph / 16 > 255 ? 255 : ph / 16);
            }
        }
    }
}

extern void orig_0e0b8034(const void *dev);
__attribute__((used)) void ud_usb_isr(const void *dev)    /* Zephyr's USB interrupt */
{
    if (U->magic == 0x55440001u) {
        if (R32(USB + 0x014) & R32(USB + 0x018) & (1u << 3))   /* GINTSTS & GINTMSK: SOF. Ours read first (Zephyr clears it in its own pass, it keeps its SOF handling) */
            ud_sof();
#ifdef MOD_USBTOP
        U->top = 0;                                        /* (the top pass's stamp is this pass's only: used or not) */
#endif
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
    U->zw = 1;                                             /* (plan/49: IRQ 41 holds the arm back meanwhile; this runs in a thread or the USB interrupt, never nested in itself) */
    u32 r = orig_0e0b768c(dev, cfg, buf, d);
    U->zw = 0;
#ifdef MOD_HRT
    if (U->defer)
        hrt_pend();
#endif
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
    if (p[6] == 4) {                                       /* op 4: the poll probe [7] 1 on (its figures cleared) / 0 off */
        U->probe = p[7] ? 1 : 0;
        U->pr_n = 0; U->pr_sum = 0; U->pr_min = 0; U->pr_max = 0;
    }
    if (p[6] == 5) {                                       /* op 5: the poll count's figures cleared */
        U->tk_valid = 0; U->tk_miss = 0; U->tk_run = 0; U->tk_runmax = 0; U->tk_runs2 = 0;
        U->wr_max = 0; U->na_max = 0; U->wr8 = 0; U->na8 = 0;
    }
    if (p[6] == 6) {                                       /* op 6 (plan/49): [7] 'H', [8] HRT installed, [9..32] frames the HRT way, arms held back by a Zephyr write, TX FIFO
                                                              flushes, stuck endpoints recovered, arms that waited for a flush, arms left for later by one */
        p[6] = 0x55; p[7] = 0x48; p[8] = U->hrt;
        u32 h[12] = { U->n_hrt, U->n_defer, U->n_flush, U->n_unstuck, U->n_fwait, U->n_fskip, U->n_yield, U->n_top, U->n_tsof, U->n_bsof,
                      (u32)U->wr_max | (u32)U->na_max << 8, (u32)U->wr8 | (u32)U->na8 << 16 };   /* (plan/50: + the USB top pass; the gap side runs) */
        for (u32 k = 0; k < 12; k++)
            for (u32 j = 0; j < 4; j++)
                p[9 + 4 * k + j] = (u8)(h[k] >> 8 * j);
        return 1;
    }
    p[6] = 0x55; p[7] = ud_ep; p[8] = ud_on; p[9] = ud_off; p[10] = (u8)(ud_busy | (U->noarr ? 0 : 2));
    u32 v[13] = { ud_sofn, ud_n_arm, ud_n_done, ud_n_skip, ud_n_merge, ud_n_lost, U->n_zref, U->n_free, U->pr_n, U->pr_sum,
                  (u32)U->pr_min | (u32)U->pr_max << 16, U->tk_valid, (U->tk_miss & 0xFFFFFFu) | (u32)U->tk_runs2 << 24 };   /* (11 + 52 = 63) */
    p[63] = U->tk_runmax;                                  /* (the reply's last byte) */
    for (u32 k = 0; k < 13; k++)
        for (u32 j = 0; j < 4; j++)
            p[11 + 4 * k + j] = (u8)(v[k] >> 8 * j);

    return 1;
}
#ifdef MOD_USBTOP
/* plan/50: the USB interrupt in two passes, so the SOF's time is taken above Zephyr's irq_lock (BASEPRI 0x60), as IRQ 41's arm is. IRQ 134's vector is
   this function (src/dongle.py). Top pass, at USB_TOP (0x40): a SOF pending -> TIMER021 CAPTURE[1] (the time ud_sof uses), then the interrupt's own
   priority down to Zephyr's level and return: its line is still asserted (nothing cleared), so it pends again at that level. Bottom pass (found at
   that level): Zephyr's own interrupt wrapper, called as a function (it finds IRQ 134 from IPSR, runs the handler, pends PendSV if a thread was woken,
   returns), then 0x40 again. Zephyr's code, its lock, its masks are unchanged; only the stamp moves. The first entry finds Zephyr's level and is a
   bottom pass. A SOF that arrives after a top pass (while the bottom one waits) is stamped in Zephyr's pass, late, as before (n_bsof). */
#define USB_IRQ 134u
#define USB_TOP 0x40u                                      /* (IRQ 41's level: neither preempts the other; the top pass is a few register accesses) */
#define USB_ZEPHYR 0x80u                                   /* (Zephyr's level for the USB interrupt, measured: plan/50) */
__attribute__((used)) void usb_top(void)
{
    volatile u8 *ip = (volatile u8 *)(0xE000E400u + USB_IRQ);   /* NVIC IPR */
    if (*ip == USB_TOP) {
        if (U->magic == 0x55440001u) {
            U->n_top++;
            if (ud_init && (R32(USB + 0x014) & R32(USB + 0x018) & (1u << 3))) {   /* (TIMER021 runs once ud_init; GINTSTS & GINTMSK: SOF) */
                R32(T021 + 0x044) = 1;                     /* CAPTURE[1] */
                U->top_dsts = R32(USB + 0x808);            /* (the frame number with it: the bottom pass may come after the next SOF) */
                U->top = 1;
            }
        }
        *ip = (u8)USB_ZEPHYR;
        __asm__ volatile("dsb sy\n isb sy" ::: "memory");
        return;
    }
    EXT(0x0E0B5CB8, void (*)(void))();                     /* _isr_wrapper: _sw_isr_table[IPSR - 16] (udc_dwc2_isr_handler, our ud_usb_isr), then z_arm_int_exit (bx lr) */
    *ip = (u8)USB_TOP;
}
#endif
#ifdef MOD_HRT
__attribute__((used)) void hrt_entry(void)                 /* IRQ 41's vector (an exception handler: no Zephyr wrapper, so no reschedule check: nothing here wakes a thread) */
{
    ud_arm_isr(0);
}

/* the radio interrupt, a fresh motion frame with the link up and the endpoint ours (fw/motion/dongle_motion.c rx_frame): the report into the
   state, the arm and the PLL's measure (plarg: pl_frame's, 0 none) in IRQ 41 */
__attribute__((used)) void ud_hrt_frame(const u8 *r, u32 plarg)
{
    U->n_hrt++;
#ifdef MOD_PLL
    if (plarg)
        U->pl_hrt = plarg;
#else
    (void)plarg;
#endif
    ud_put(r);                                             /* (pends IRQ 41 for the arm) */
    hrt_pend();                                            /* (and for pl_frame, also when nothing was armed) */
}
#endif
#endif
