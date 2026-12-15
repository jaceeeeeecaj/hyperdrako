/* pll.c -- plan/31: the mouse's radio slot phase-locked to the host's SOF (module pll, `ko1 install ... --pll`, with usbdirect; the mouse's half
   is in fw/motion/mouse_motion.c under MOD_PLL). Replaces stock's band servo (fw/motion/dongle_motion.c servo(): a kick only when the frame is
   out of a 75 us band) while the mouse announces it (its connect message, PL_CAP); otherwise stock's servo runs as before.

   The SOF grid (pl_sof, from usbdirect's SOF read): the SOF times on TIMER021 (16 MHz, the capture at our USB interrupt's entry) filtered to
     the host's grid: a predicted SOF a period after the last, the residual pulled in fast when early (-1/2) and slowly when late (+1/16; an
     interrupt can only be late), the period adapted by 1/256 of it. A residual outside -3..+5 us: not used (the prediction kept).
   The frame's time (pl_frame, from rx_frame for each frame received new): CRCOK -> DPPIC020 channel 10 -> TIMER021 CAPTURE[3], in hardware
     (plan/17 WP5's ruler: CRCOK fires for good received frames only, at a fixed point after the frame; stock's ADDRESS channel is not touched).
   The law: e = the frame's phase on the SOF grid - the target (mod the SOF period). Acquisition: steps of half of it, at most 8 us, until
     within 3 us. Locked: e filtered (a quarter a frame; a frame more than 16 us from the filter not used), a step of half the filtered error
     (at most 4 us) when it leaves +-1.5 us, the step then taken off the filter (the frames after it include it). A step is 0xAB + a signed
     byte in the ACK; the mouse applies it at its next slot boundary with the slot's own layout. One step in flight at a time (the payload
     toggle). A new lock-in after a pause of PL_PAUSE without motion frames, or after PL_LOST_N frames in a row far from the filter (a jump). */
#include "dongle.h"
#include "../motion/trace.h"
#ifdef MOD_PLL
#ifdef MOD_TRACE
void dtr_trigger(u32 why);
#define TRIG(w) dtr_trigger(w)
#else
#define TRIG(w) ((void)0)
#endif
#define T021 0x53029000u
#define RADIO 0x5302C000u
#define DPPIC 0x53022000u
#define CH 10u
#define PL_BASE 0x23028700u                                /* above stock's RAM, as usbdirect's block (0x23028600) */
#define PL_MAGIC 0x504C4C31u                               /* "PLL1" */
#define PL_CAP 0xC5                                        /* the mouse's connect message: the spare byte (short m[3], full m[10]) */
#define PL_CAP16R 0xC7                                     /* (plan/40 A: --slot16 and the slot clock's trim 0xAD) */
#define PL_CAP16 0xC6                                      /* (plan/38, --slot16: a mouse whose slot timer runs at 16 MHz: the step 0xAC + signed ticks (1/16 us), not 0xAB + us) */
#ifndef PL_DB16
#define PL_DB16 8                                          /* ticks (0.5 us) of the filtered error: the fine mode's dead band */
#endif
#ifndef PL_TARGET
#define PL_TARGET 100                                      /* us after the SOF: the frame's CRCOK. 2026-12-03 (plan/39): the report is armed ~20 us after
                                                              the CRCOK and must be in the endpoint ~11..14 us before the host's poll (SOF + ~9): 105 the edge, 108+
                                                              a microframe late (115: most reports, steadily); 100 leaves 5 us. The figures below assumed the poll
                                                              (e2e_age), they could not see a missed one. Was 115 (plan/37: the sensor -> host age measured against it, 2026-12-02:
                                                              96 -> 137 us, 110 -> 120, 115 -> 116 us with 4 us of spread, 120 -> a report missed its poll). Was 96: us after the SOF: the frame's CRCOK. Arm on arrival follows within ~3 us; the host's poll is just after the next
                                                              SOF (~128..133 on this scale). The report is in the endpoint ~21 us after the frame's end (hardware 2026-11-28:
                                                              END -> dispatch 17, -> armed 21): 96 puts it at ~117 */
#endif
#ifndef PL_DB
#define PL_DB 24                                           /* ticks (1.5 us) of the filtered error: no step inside it (the mouse's grid moves in 1 us; a frame's own error spreads +-1..2 us) */
#endif
#define PL_GAP 4                                           /* frames between steps at least: the ACK payload stays free for messages (4 frames, up to 4 us: ~4000 ppm of slot clock offset followed) */
#define PL_OUT (16 * 16)                                   /* ticks: a frame this far from the filtered error, once locked, is not used (counted) */
#ifndef PL_ISO
#define PL_ISO (16u * 1100)                                /* ticks (1.1 ms) since the last motion frame: more, an isolated frame (1 kHz reads are 1 ms apart) */
#endif
#define PL_LOST_N 16                                       /* frames in a row far from the filter: a jump, not a stray frame -> a new lock-in */
#define PL_PAUSE (16u * 20000)                             /* ticks (20 ms) without a motion frame: no measurement, no step in it; the mouse's slot drifts against the host's
                                                              SOF (~18 ppm measured: 180 us in 10 s), so the next frames are anywhere: a new lock-in (2026-11-29: after a pause
                                                              64 frames read far off, and the loop gave up for the link) */

struct pl {
    u32 magic;
    u8 cap, on, valid, code, tgt, locked, ab_cap, ab_want;  /* (ab_*: --abs, the mouse decodes totals (its capability's 0x08); 0xAE to send) */
    u32 g, p;                                              /* the SOF grid: the last grid point (ticks), the period (ticks, Q8) */
    s32 ef;                                                /* the filtered error (ticks): a quarter of each frame's error a frame */
    u32 n_sof, n_rej, n_frame, n_step, n_off, n_far;
    s32 e_last, e_min, e_max;                              /* ticks: the last error, and the extremes since the last status read */
    u32 lost, n_out;
    u8 since;                                              /* frames since the last step (at least PL_GAP between steps) */
    u8 ck_have, ck_skip;                                   /* the clock measure: a previous CRCOK kept; the next interval spans an applied step */
    u32 ck_last;                                           /* the previous frame's CRCOK (ticks) */
    s32 ck_sum;                                            /* sum of (interval - k slots of 2000 ticks) over intervals without a step: the mouse's slot clock against ours */
    u32 ck_n;                                              /* sum of k (slots) */
    u32 gf;                                                /* the SOF grid point's fraction (Q8: 0..255; without it a period anywhere within 1 tick fitted, 0..500 ppm, 2026-11-29) */
    u32 hs_c, hs_fn;                                       /* the host clock measure: a SOF's capture and its microframe number (the controller's DSTS.SOFFN), the base */
    u8 hs_have, hs_pad[3];
    s32 hs_sum;                                            /* sum of (ticks between two bases - 2000 per microframe) */
    u32 hs_n;                                              /* sum of microframes */
    u32 t_mot;                                             /* the last motion frame's CRCOK (ticks) */
    u8 have_mot, rpad[3];
    u32 n_reacq;                                           /* lock-ins started again: after a pause (no motion frame for PL_PAUSE) or a jump that persists */
    u8 want_have;                                          /* (plan/38) a step decided by pl_frame, which now runs after the frame's dispatch: the next frame's */
    s8 want_d;                                             /*  radio interrupt puts it in stock's correction byte before that frame's ACK (pl_apply) */
    u8 wpad[2];
};
#define P ((volatile struct pl *)(uintptr_t)PL_BASE)
_Static_assert(sizeof(struct pl) <= 0x100, "pll's state past its block");
static int ok(void) { return P->magic == PL_MAGIC; }

/* plan/40: the set point from the host, not a constant. Whether a report goes with the host's next poll depends on when it is armed in the
   microframe: armed before the host's token less the USB core's need (a report some us in the endpoint before it), it goes in that microframe;
   after it, a microframe later. Measured directly, on any host: while the mouse is idle the receiver arms empty reports (no motion, the
   buttons as they are: nothing for the host to act on) at chosen phases over the whole microframe, and the SOF records say in how many
   microframes each went (0, 1, 2 or more). Per 2 us bin of arm phase the counts of each; the take delay steps up by a microframe where the
   arm passes the host's poll less the core's need. The best arm phase is the last clean bin (its probes all agree) before a step: the one
   minimizing 125 * delay - phase. The target: that edge - safety - R1 (the frame's CRCOK -> its arm, a high quantile) - a penalty, which a
   sustained miss rate in use raises and a sustained clean run lowers again; changed only past 2 us; `ko1 cfg pll --target` overrides it. A host that
   polls late in the microframe gets the edge in the poll's own microframe: a lower age than any constant. */
#define PQ_BASE (PL_BASE + 0x100u)                          /* (0x23028800: free up to the trace's ring at 0x23029000) */
#define PQ_MAGIC 0x50513033u                               /* "PQ03" */
#define PQ_NB 63                                           /* bins of 2 us over the microframe */
#define PQ_LAST 61                                         /* bins the edge is chosen from: up to 122 us after the SOF */
#ifndef PQ_S
#define PQ_S (16 * 5)                                      /* ticks of safety between the arm and the edge */
#endif
#define PQ_CAL 12                                          /* probes per bin for the first calibration */
#define PQ_DOWN 1024                                       /* Q8 ticks: the R1 quantile tracker's step above its estimate; below it DOWN / 15: the 15/16 quantile (the rarer
                                                              tail, a dispatch held by another interrupt up to ~50 us, would cost every report age to save rare misses; the
                                                              penalty answers if they are not rare) */
#define PQ_UP (PQ_DOWN / 15)
#define PQ_NR1 256                                         /* R1 samples before it is trusted */
#define PQ_HYST 32                                         /* ticks: a new target only past 2 us of difference */
#ifndef PL_HS_BASE
#define PL_HS_BASE 8000                                    /* microframes between the host clock measure's bases (~1 s) */
#endif
#ifndef PQ_RATE_N0
#define PQ_RATE_N0 8000                                    /* plan/40 A: slots of the mouse's frames before the first trim (1 s), then PQ_RATE_N (4 s); microframes of the host's */
#define PQ_RATE_N 32000
#define PQ_RATE_H 8000
#endif
#ifndef PQ_RATE_LIM0
#define PQ_RATE_LIM0 40                                    /* 1/4 ppm: the most the first update changes the trim (10 ppm), then PQ_RATE_LIM (2 ppm) each */
#define PQ_RATE_LIM 8
#endif
#define PQ_IDLE (16u * 30000)                              /* ticks without an arm on arrival: idle (30 ms) */
struct pq {
    u32 magic;
    u8 d0[PQ_NB], d1[PQ_NB], d2[PQ_NB];                    /* per bin: probes taken in their own microframe, the next, later (halved together at 255) */
    u8 cal_done, pad1[2];                                  /* the first calibration done (every bin PQ_CAL probes) */
    u32 c, k;                                              /* SOFs seen; probes scheduled */
    u32 p_t, p_arm;                                        /* the probe in flight: its scheduled time, then its arm (ticks); n_arm after it */
    s32 lat;                                               /* ticks: the compare -> the probe's arm (IRQ 41's latency), averaged: the schedule takes it off */
    u8 p_state, p_bin, p_age, p_recent;                    /* 0 none, 1 scheduled (CC4), 2 armed; its bin; SOFs since its arm; SOFs left in which usbdirect's poll count skips (a probe near) */
    u32 n_probe, n_drop;                                   /* probes judged; dropped (an arm of the mouse's between, the compare late) */
    u32 t_act;                                             /* the last arm on a frame's arrival (ticks): idle when long ago */
    s32 edge;                                              /* ticks after the grid's SOF: the best arm phase (0: not measured yet) */
    s32 r1_est;                                            /* Q8 ticks: R1's 15/16 quantile */
    u32 r1_n, r1_sum;
    u16 r1_min, r1_max;
    u32 n_judged, n_miss, w_n, w_miss;                     /* reports in use judged at a SOF, of them through a whole microframe; the current window */
    u16 pen;                                               /* ticks: the penalty (misses in use) */
    u8 manual_auto, pend;                                  /* 1: the derived target off (`ko1 cfg pll --auto off`); a report in the endpoint at the last SOF */
    s32 tgt;                                               /* ticks: the derived target in use (0: none yet, PL_TARGET) */
    s32 rk_sum, rk_n, rh_sum, rh_n;                        /* plan/40 A: the clock measures over long baselines (not reset by a status read): the mouse's slots, the host's microframes */
    s32 rate_v;                                            /* the slot clock's trim sent to the mouse (0xAD), 1/4 ppm of the slot */
    u8 rate_want, rate_n, pen_ok, rpad1;                   /* a trim to send; trims sent; clean windows in a row (the penalty's way down) */
};
#define Q ((volatile struct pq *)(uintptr_t)PQ_BASE)
_Static_assert(sizeof(struct pq) <= 0x200, "pq's state past its block");

static void pq_boot(void)
{
    volatile u32 *b = (volatile u32 *)Q;                   /* (by words: this can run in the USB interrupt's SOF pass, the first time) */
    for (u32 k = 0; k < (sizeof(struct pq) + 3) / 4; k++) b[k] = 0;
    Q->magic = PQ_MAGIC;
#ifdef PL_STATIC
    Q->manual_auto = 1;                                    /* (`ko1 install dongle --pll-target N`: the target fixed at PL_TARGET from boot, the derived one off;
                                                              `ko1 cfg pll --auto on` brings it back until the next restart) */
#endif
    Q->r1_est = (16 * 16) << 8;                            /* (a start: 16 us) */
    Q->r1_min = 0xFFFF;
}

static s32 pq_target(void)                                 /* ticks: the target the loop holds the CRCOK at */
{
    if (P->tgt)
        return 16 * (s32)P->tgt;
    if (Q->magic == PQ_MAGIC && Q->tgt)
        return Q->tgt;
    return 16 * PL_TARGET;
}

static void pq_derive(u32 force)                           /* force: the penalty moved (applied at once) */
{
    if (Q->manual_auto || !Q->edge)
        return;
    s32 per = (s32)(P->p >> 8);
    s32 r1 = Q->r1_est >> 8;
    if (Q->r1_n < PQ_NR1 && r1 < 16 * 16) r1 = 16 * 16;     /* (R1 not measured yet: 16 us, above what the hardware shows; the target is right before the first motion) */
    s32 t = Q->edge - PQ_S - r1 - (s32)Q->pen;
    while (t < 0) t += per;                                /* (a phase: the frame in the microframe before the arm's) */
    while (t >= per) t -= per;
    if (!t) t = 1;
    s32 d = t - Q->tgt;
    if (d > per / 2) d -= per;
    if (d < -per / 2) d += per;
    if (!Q->tgt || force || d > PQ_HYST || d < -PQ_HYST)    /* (a move only past 2 us either way: noise in the estimates does not move the frames) */
        Q->tgt = t;
}

static void pq_edge(void)                                  /* the best arm phase: over bins with enough probes that all (but 1 in 16) agree, the least 125 * delay - phase */
{
    s32 best = 0x7FFFFFFF, bb = -1;
    for (u32 b = 0; b < PQ_LAST; b++) {                    /* (not the last 3 us before the next SOF: a probe there races the SOF's interrupt, its delay misread) */
        u32 n0 = Q->d0[b], n1 = Q->d1[b], n2 = Q->d2[b], n = n0 + n1 + n2;
        if (n < PQ_CAL / 2)
            continue;
        u32 mode = n0 >= n1 && n0 >= n2 ? 0 : n1 >= n2 ? 1 : 2, nm = mode == 0 ? n0 : mode == 1 ? n1 : n2;
        if ((n - nm) * 16 > n || mode == 2)                /* (not clean, or a miss bin) */
            continue;
        s32 cost = 2000 * (s32)mode - 32 * (s32)b;         /* (ticks: a microframe per delay, less the phase) */
        if (cost < best) { best = cost; bb = (s32)b; }
    }
    if (bb < 0)
        return;
    u32 nb = (u32)bb + 1;                                  /* (the next bin must be known: the edge is real only with the step seen after it, or the microframe's end) */
    if (nb < PQ_LAST && Q->d0[nb] + Q->d1[nb] + Q->d2[nb] < PQ_CAL / 2)
        return;
    Q->edge = 32 * bb + 16;                                /* (the bin's middle) */
    pq_derive(0);
}

static u32 pq_least(void)                                  /* the fewest probes in a bin */
{
    u32 mn = 0xFFFF;
    for (u32 b = 0; b < PQ_NB; b++) { u32 n = Q->d0[b] + Q->d1[b] + Q->d2[b]; if (n < mn) mn = n; }
    return mn;
}

static void pq_count(u32 b, u32 d)                         /* (the USB interrupt: the bin scans only every 8th probe) */
{
    volatile u8 *a = d == 0 ? Q->d0 : d == 1 ? Q->d1 : Q->d2;
    if (a[b] == 255)
        for (u32 j = 0; j < PQ_NB; j++) { Q->d0[j] >>= 1; Q->d1[j] >>= 1; Q->d2[j] >>= 1; }
    a[b]++;
    if ((++Q->n_probe & 7) == 0) {
        if (!Q->cal_done && pq_least() >= PQ_CAL) Q->cal_done = 1;
        pq_edge();
    }
}

/* usbdirect's SOF (the USB interrupt, after pl_sof): judge the probe in flight; schedule one (CC4) -> 1 and *at */
__attribute__((used)) u32 pq_schedule(u32 en, u32 n_arm, u32 now, u32 *at)
{
    if (!ok() || Q->magic != PQ_MAGIC || !P->valid)
        return 0;
    Q->c++;
    if (Q->p_recent) Q->p_recent--;
    u32 st = Q->p_state;
    if (st) Q->p_recent = 3;
    if (st == 1) {                                         /* (scheduled, not armed yet: its time may be in this microframe; dropped after two SOFs) */
        if (++Q->p_age > 2) { Q->p_state = 0; Q->n_drop++; }
        return 0;
    }
    if (st == 2) {                                         /* (armed: the SOFs after it count the microframes until it went) */
        if (n_arm != Q->p_arm) { Q->p_state = 0; Q->n_drop++; }
        else {
            u32 a = Q->p_age++;
            if (!en) { pq_count(Q->p_bin, a); Q->p_state = 0; }
            else if (a >= 2) { pq_count(Q->p_bin, 2); Q->p_state = 0; }
        }
        return 0;
    }
    if (en || Q->manual_auto)                              /* (the endpoint holding a report; or `--auto off`: no probes either) */
        return 0;
    if (Q->t_act && now - Q->t_act < PQ_IDLE)              /* (the mouse moving: no probes; its reports are judged by pq_sof) */
        return 0;
    u32 every = Q->cal_done ? 256 : 3;                     /* (calibrating: every 3rd microframe; then a slow refresh, 1 in 256: a probe holds the endpoint up to a
                                                              microframe, a first frame then waits one: ~0.2 % of movement starts) */
    if (Q->c % every)
        return 0;
    u32 k = ++Q->k, b = (k * 29) % PQ_NB;                  /* (a stride over the bins) */
    s32 per = (s32)(P->p >> 8);
    u32 t = P->g + 32 * b + ((k * 11) & 31) - (u32)Q->lat; /* (in the bin, dithered, less the arm's latency) */
    if ((s32)(t - now) < 16 * 3) t += (u32)per;            /* (passed in this microframe: the next one's) */
    Q->p_state = 1; Q->p_t = t; Q->p_age = 0;
    *at = t;
    return 1;
}

/* usbdirect's per-microframe poll count: a probe in flight (its arms and tokens are not the host's normal polling) */
__attribute__((used)) u32 pq_busy(void)
{
    return Q->magic == PQ_MAGIC && (Q->p_state != 0 || Q->p_recent);
}

/* usbdirect's CC4 (IRQ 41): arm the probe now? (1: usbdirect arms an empty report and calls pq_probe_armed) */
__attribute__((used)) u32 pq_probe_go(void)
{
    return Q->magic == PQ_MAGIC && Q->p_state == 1;
}

/* usbdirect armed the probe at t (ticks), n_arm after it; armed = 0: it could not (the endpoint busy) */
__attribute__((used)) void pq_probe_armed(u32 armed, u32 t, u32 n_arm)
{
    if (!armed || !P->valid) { Q->p_state = 0; Q->n_drop++; return; }
    s32 l = (s32)(t - Q->p_t);
    if (l >= 0 && l < 16 * 20) Q->lat += (l - Q->lat) / 8;
    s32 ph = (s32)(t - P->g), per = (s32)(P->p >> 8);      /* (P->g: the grid point of this microframe's SOF) */
    while (ph >= per) ph -= per;
    while (ph < 0) ph += per;
    u32 b = (u32)ph / 32;
    if (b >= PQ_NB) b = PQ_NB - 1;
    Q->p_bin = (u8)b; Q->p_t = t; Q->p_arm = n_arm; Q->p_state = 2; Q->p_age = 0;
}

/* plan/40 A: the slot clock's trim from the long baselines: the host's microframe against the mouse's slot, both in this timer's ticks; the mouse
   applies it as single ticks spread by an accumulator (fw/motion/mouse_motion.c slot_boundary), so its grid holds the phase through pauses.
   The trim measured includes the one applied (the frames' intervals carry it): each update adds the remainder. 1 s for the first, then 4 s */
static void pq_rate(void)
{
    if (P->cap != 3 || Q->rk_n < (Q->rate_n ? PQ_RATE_N : PQ_RATE_N0) || Q->rh_n < PQ_RATE_H)
        return;
    s32 hs, hn, ks, kn;                                    /* (2026-12-15 audit: pl_sof (the USB interrupt) adds to rh_* and may preempt this: the four read and
                                                              zeroed as one, so a SOF's sample is neither lost nor paired with the wrong count) */
    {
        u32 pm;
        __asm__ volatile("mrs %0, primask\n cpsid i" : "=r"(pm) : : "memory");
        hs = Q->rh_sum; hn = Q->rh_n; ks = Q->rk_sum; kn = Q->rk_n;
        Q->rk_sum = Q->rk_n = Q->rh_sum = Q->rh_n = 0;
        __asm__ volatile("msr primask, %0" : : "r"(pm) : "memory");
    }
    s32 dq = (hs << 12) / hn - (ks << 12) / kn;            /* (ticks a slot, Q12: the host's longer than the mouse's -> a longer slot) */
    s32 dv = (dq * 2000 + (dq >= 0 ? 2048 : -2048)) / 4096;   /* (1/4 ppm of a 2000-tick slot = 1/2000 tick a slot) */
    s32 lim = Q->rate_n ? PQ_RATE_LIM : PQ_RATE_LIM0;                          /* (a change of at most 10 ppm on the first update, 2 ppm after: a baseline spoiled by a link-up or a jump
                                                              cannot throw the trim far; the next updates walk the rest) */
    if (dv > lim) dv = lim;
    if (dv < -lim) dv = -lim;
    s32 v = Q->rate_v + dv;
    if (v > 127) v = 127;
    if (v < -127) v = -127;
    if (Q->rate_n < 255) Q->rate_n++;
    if (v != Q->rate_v) { Q->rate_v = v; Q->rate_want = 1; }
}

/* usbdirect's arm on a frame's arrival: r1 = ticks from the frame's CRCOK capture to the arm, t = the arm */
__attribute__((used)) void pq_r1(u32 r1, u32 t)
{
    if (Q->magic != PQ_MAGIC)
        return;
    Q->t_act = t | 1;
    if (r1 > 16 * 100)
        return;
    s32 x = (s32)r1 << 8;
    Q->r1_est += x > Q->r1_est ? PQ_UP : -PQ_UP / 15;      /* (the 15/16 quantile: up by UP above it, down by UP / 15 below) */
    Q->r1_n++; Q->r1_sum += r1;
    if (r1 < Q->r1_min) Q->r1_min = (u16)r1;
    if (r1 > Q->r1_max) Q->r1_max = (u16)r1;
    if (Q->r1_n == PQ_NR1) pq_derive(0);
}

/* usbdirect's SOF: en = a report in the endpoint now, armed = one armed since the last SOF */
__attribute__((used)) void pq_sof(u32 en, u32 armed, u32 now)
{
    if (Q->magic != PQ_MAGIC)                              /* (its own start: a state block left by something else, or a loop booted before this one) */
        pq_boot();
    if (Q->pend && !armed && Q->p_state != 2 && Q->t_act && now - Q->t_act < 16u * 2000) {   /* (a report in use, the mouse moving (an arm on arrival
                                                              in the last 2 ms), in the endpoint at the last SOF, nothing armed since; not a probe) */
        Q->n_judged++;
        if (en) Q->n_miss++;                               /* (still there: the whole microframe's poll missed it, or the host did not poll) */
        if (!Q->manual_auto) {                             /* (2026-12-10, plan/57: the penalty is the derived target's: misses under a static target (`ko1 cfg pll
                                                              --target`, a sweep past the edge) drove it to its 16 us cap, and the derived target, once back on, started
                                                              ~16 us early and took minutes of motion to recover: the e2e age 104.5 -> 123.6 us between two sessions) */
        Q->w_n++;
        if (en) Q->w_miss++;
        if (Q->w_n >= 2048) {
            if (Q->w_miss * 256 > Q->w_n) {                /* (above 1/256: a miss is +125 us, so the band sits below the p99; 1/64 before held ~1.2 %
                                                              of reports a poll late on the hardware, every one in the p99, 2026-12-04) */
                Q->pen_ok = 0;
                if (Q->pen < 16 * 16) {
                    Q->pen = (u16)(Q->pen + 16);
                    pq_derive(1);
                }
            } else if (Q->w_miss * 1024 <= Q->w_n) {       /* the way down (2026-12-04): at most 1/1024, four windows in a row (~2 s of motion at
                                                              4 kHz) -> 1 us back. Before, nothing lowered it: one transient (a re-link, a re-lock,
                                                              a target set by hand) held the target up to 16 us early for good (the hardware: the
                                                              penalty at its cap, the target 82..96 us; the sweep: 96 no miss in 480 reports, 100
                                                              0.4 %, 104 1.7 %). Between the two rates it holds. */
                if (++Q->pen_ok >= 4) {
                    Q->pen_ok = 0;
                    if (Q->pen >= 16) {
                        Q->pen = (u16)(Q->pen - 16);
                        pq_derive(1);
                    }
                }
            } else {
                Q->pen_ok = 0;
            }
            Q->w_n = Q->w_miss = 0;
        }
        }
    }
    Q->pend = (u8)en;                                      /* (in the endpoint at this SOF: the next SOF judges it) */
}

/* plan/54: the target's mode and value kept in the store (fw/common/store_keys.h SK_PLL_AUTO / SK_PLL_TARGET; set by `ko1 cfg pll --auto` /
   `--target`, through pl_cmd below, the keys' only setter). Applied when the loop boots and once the store has loaded (fw/dongle/store_rx.c);
   nothing stored: the build's (PL_TARGET, and PL_STATIC's mode). auto: the derived target, no manual one; static: the stored target (0: the
   build's PL_TARGET), no derived one. */
#ifdef MOD_STORE
int st_get(u16 key, void *buf, u32 n);
int st_set(u16 key, const void *buf, u32 len);
#include "../common/store_keys.h"
static void pl_mode(u32 automatic, u32 target)             /* (interrupts off: the radio and USB interrupts read this state) */
{
    u32 pm;
    __asm__ volatile("mrs %0, primask\n cpsid i" : "=r"(pm) : : "memory");
    if (Q->magic != PQ_MAGIC) pq_boot();
    Q->manual_auto = !automatic;
    Q->w_n = Q->w_miss = 0;                                /* (the window starts over at a mode change: nothing judged under the other mode counts) */
    P->tgt = automatic ? 0 : (u8)target;
    __asm__ volatile("msr primask, %0" : : "r"(pm) : "memory");
    if (automatic) pq_derive(1);
}
#endif
__attribute__((used)) void pl_store_apply(void)
{
#ifdef MOD_STORE
    if (!ok())
        return;
    u8 a = 0xFF, t = 0;
    int ha = st_get(SK_PLL_AUTO, &a, 1), ht = st_get(SK_PLL_TARGET, &t, 1);
    if (ha < 1 && ht < 1)
        return;                                            /* (nothing stored: the build's) */
    pl_mode(ha >= 1 ? a : 0, ht >= 1 ? t : 0);
#endif
}

__attribute__((used)) void pl_boot(void)
{
    volatile u8 *b = (volatile u8 *)P;
    for (u32 k = 0; k < sizeof(struct pl); k++) b[k] = 0;
    P->magic = PL_MAGIC;
    pq_boot();
    pl_store_apply();
}


__attribute__((used)) int pl_on(void) { return ok() && P->on; }

static void hand_back(void)                                /* the loop off: a step of ours still pending in stock's correction byte would go out as stock's 0xAA, a big
                                                              stretch (2026-11-29: after `pll --on` gave up, no servo held the link: reports slipped 8 %) */
{
    if (P->code == 0xAB || P->code == 0xAC || P->code == 0xAD) {
        R8(0x2300841C) = 0;
        R8(0x2300841A) = 0;
        R8(0x2300841B) = 0;
    }
    P->code = 0;
    P->want_have = 0;                                      /* (a parked step goes with it) */
}

static void restart(void)                                  /* the loop on again: acquisition from the frames' phase as it is now */
{
    P->locked = 0;
    P->lost = 0;
    P->ef = 0;
    P->want_have = 0;
    P->since = 255;
}

__attribute__((used)) void pl_cap(u32 v)                     /* the connect message's spare byte (rx_search) */
{
    if (!ok())
        pl_boot();
    hand_back();
    P->ab_cap = (v & 0xF8) == 0xC8;                        /* (--abs mice: the capability | 0x08; stripped for the PLL's own, in every build) */
    if ((v & 0xF0) == 0xC0) v &= ~0x08u;
#ifdef MOD_ABS
    P->ab_want = P->ab_cap;                                /* (each connect: the mouse is relative again until it takes 0xAE) */
#else
    P->ab_want = 0;
#endif
    P->cap = v == PL_CAP ? 1 : v == PL_CAP16 ? 2 : v == PL_CAP16R ? 3 : 0;
    if (P->cap == 3 && Q->magic == PQ_MAGIC && Q->rate_v) Q->rate_want = 1;   /* (a mouse that may have rebooted: the trim again) */
    P->on = P->cap;
    restart();
}

__attribute__((used)) void pl_sof(u32 c)                     /* a SOF's capture (ticks), from usbdirect's SOF read */
{
    if (!ok())
        return;
    P->n_sof++;
    if (!P->valid) {
        P->g = c;
        P->p = 2000u << 8;
        P->valid = 1;
        return;
    }
    u32 per = P->p >> 8;
    u32 d = c - P->g;
    u32 n = (d + per / 2) / per;                           /* (SOFs since the last grid point: 1, more when one was not seen) */
    if (!n || n > 64) {                                    /* (a gap: a reset, a suspend) */
        P->g = c;
        P->gf = 0;
        P->valid = 1;
        P->hs_have = 0;
        return;
    }
    u32 t = P->gf + n * P->p;                              /* the prediction, Q8 from the grid point (n <= 64: fits) */
    u32 pred = P->g + (t >> 8), pf = t & 0xFF;
    s32 r = (s32)((c - pred) << 8) - (s32)pf;              /* the residual, Q8 ticks */
    if (r < -48 * 256 || r > 80 * 256) {                   /* (-3..+5 us: an interrupt late, or a SOF missed and another taken) */
        P->g = pred;
        P->gf = pf;
        P->n_rej++;
        return;
    }
    if (r <= 16 * 256) {                                   /* the host clock measure: SOFs whose capture was not late (within 1 us of the grid) as bases, about 1 s apart;
                                                              the microframes between them counted by the controller, so a SOF not seen costs nothing */
        u32 fn = (R32(0x2F700808u) >> 8) & 0x3FFF;
        if (!P->hs_have) {
            P->hs_c = c; P->hs_fn = fn; P->hs_have = 1;
        } else {
            u32 m = (fn - P->hs_fn) & 0x3FFF;
            if (m >= PL_HS_BASE) {
                s32 x = (s32)(c - P->hs_c - 2000u * m);
                if (x > -16 * 200 && x < 16 * 200) {      /* (within 200 us: else a reset or a wrap missed) */
                    P->hs_sum += x;
                    P->hs_n += m;
                    if (Q->magic == PQ_MAGIC) { Q->rh_sum += x; Q->rh_n += (s32)m; }
                }
                P->hs_c = c; P->hs_fn = fn;
            }
        }
    }
    s32 u = r < 0 ? r / 2 : r / 16;                        /* (pulled in fast when early, slowly when late: an interrupt can only be late) */
    s32 q = (s32)pf + u;                                   /* the new grid point = the prediction + u, kept as ticks + fraction */
    s32 w = q >> 8;                                        /* (arithmetic shift: floor) */
    P->g = pred + (u32)w;
    P->gf = (u32)(q - (w << 8));
    if (n == 1)
        P->p = (u32)((s32)P->p + r / 256);
}

static void arm_capture(void)                              /* CRCOK -> channel 10 -> TIMER021 CAPTURE[3] (re-armed when a link start rewrote it) */
{
    if (R32(RADIO + 0x32C) != (0x80000000u | CH)) {
        R32(RADIO + 0x32C) = 0x80000000u | CH;
        R32(T021 + 0x0CC) = 0x80000000u | CH;
        R32(DPPIC + 0x504) = 1u << CH;
    }
}

/* -> 1: the loop handled this frame (stock's servo not called), 0: stock's servo. arg bit 0: no step now (a step in flight, or a message for the
   mouse queued); bit 1: a motion frame. Only motion frames are measured: they have one length, so their CRCOK is a fixed time after their start
   (2026-11-29: the mouse's longer message frames read 5 us early, each a false step and a false trigger) */
__attribute__((used)) int pl_frame(u32 arg)
{
    u32 pend = arg & 1;
    if (!ok() || !P->on)
        return 0;
    arm_capture();
    if (!P->valid)
        return 1;
    if (!(arg & 2)) {
        P->ck_have = 0;                                    /* (the clock measure: the next interval starts at the next motion frame) */
        return 1;
    }
    P->n_frame++;
    R32(T021 + 0x048) = 1;                                 /* CAPTURE[2]: now */
    u32 now = R32(T021 + 0x548), a = R32(T021 + 0x54C);
    if (now - a > 16u * 100) {                             /* (no fresh CRCOK: the capture not armed yet, or stale) */
        P->n_far++;
        return 1;
    }
    if (P->have_mot && a - P->t_mot > PL_PAUSE && P->locked) {
        restart();                                         /* (after a pause: lock in again from where the frames are now) */
        P->n_reacq++;
    }
    u32 gap = P->have_mot ? a - P->t_mot : 0xFFFFFFFFu;     /* (plan/38: since the last motion frame) */
    P->t_mot = a;
    P->have_mot = 1;
    {                                                      /* the clock measure: consecutive frames' CRCOKs, k nominal 125 us slots apart; intervals with a step in them
                                                              left out. (interval - k * 2000) / (k * 2000) = the mouse's slot clock against this timer's */
        u32 dt = a - P->ck_last, k = (dt + 1000) / 2000;
        if (P->ck_have && !P->ck_skip && k >= 1 && k <= 16) {
            s32 r = (s32)(dt - 2000 * k);
            if (r > -64 && r < 64) {                       /* (within 4 us of k slots: a plain interval) */
                P->ck_sum += r;
                P->ck_n += k;
                if (Q->magic == PQ_MAGIC) { Q->rk_sum += r; Q->rk_n += (s32)k; pq_rate(); }
            } else if (P->locked) {
                TRIG(2);                                   /* (the slip trigger: an interval off the slot grid) */
            }
        }
        P->ck_last = a;
        P->ck_have = 1;
        P->ck_skip = 0;
    }
    if (gap > PL_ISO)                                      /* an isolated frame (the first after a gap): the mouse sends it at once, from its read, not on the slot
                                                              boundary as a stream's (2026-12-03, --slot16: such frames read ~3.6 us early, each a false 1.8 us step):
                                                              not measured; the stream behind it is */
        return 1;
    u32 pm, gp, gg;
    __asm__ volatile("mrs %0, primask\n cpsid i" : "=r"(pm) : : "memory");   /* (the SOF grid as one pair: pl_sof, in the USB interrupt, may preempt this now) */
    gp = P->p; gg = P->g;
    __asm__ volatile("msr primask, %0" : : "r"(pm) : "memory");
    u32 per = gp >> 8;
    s32 ph = (s32)(a - gg);
    while (ph < 0) ph += (s32)per;
    while (ph >= (s32)per) ph -= (s32)per;
    s32 e = ph - pq_target();
    if (e > (s32)per / 2) e -= (s32)per;
    if (e < -(s32)per / 2) e += (s32)per;
    P->e_last = e;
    if (P->locked && (e > 16 * 3 || e < -16 * 3))
        TRIG(1);                                           /* (the slip trigger: a frame off the target by more than 3 us) */
    if (e < P->e_min) P->e_min = e;
    if (e > P->e_max) P->e_max = e;
    {
        s32 q = e / 4;                                     /* (the trace's argument is a byte: the error in quarter us, saturated at +-31.75) */
        TR(16, (u32)(q > 127 ? 127 : q < -127 ? -127 : q) & 0xFF);
        (void)q;
    }
    if (P->locked && (e - P->ef > PL_OUT || P->ef - e > PL_OUT)) {   /* (one frame far from the rest: not used; if it persists, the frames have jumped: a new lock-in) */
        P->n_out++;
        if (++P->lost >= PL_LOST_N) {
            restart();
            P->n_reacq++;
        }
        return 1;
    }
    P->lost = 0;
    if (!P->locked) {                                      /* acquisition: the frame's own error, steps of up to 8 us */
        P->ef = e;
        if (e >= -16 * 3 && e <= 16 * 3)
            P->locked = 1;
    } else {
        P->ef += (e - P->ef) / 4;
    }
    if (P->since < 255)
        P->since++;
    if (pend || P->want_have || (P->locked && P->since < PL_GAP))
        return 1;
    s32 f = P->ef;
    if (P->cap >= 2) {                                     /* fine (--slot16): half the filtered error in ticks, at most 1 us a step locked (8 unlocked) */
        if (f >= -PL_DB16 && f <= PL_DB16)
            return 1;
        s32 d = -f / 2;
        if (!d) d = f < 0 ? 1 : -1;
        s32 lim = P->locked ? 16 : 127;
        if (d > lim) d = lim;
        if (d < -lim) d = -lim;
        P->ef += d;
        P->want_d = (s8)d;
        P->want_have = 1;
        P->n_step++;
        P->since = 0;
        return 1;
    }
    if (f >= -PL_DB && f <= PL_DB)
        return 1;
    s32 d = -f / 32;                                       /* half the filtered error, in us */
    if (!d) d = f < 0 ? 1 : -1;
    s32 lim = P->locked ? 4 : 8;
    if (d > lim) d = lim;
    if (d < -lim) d = -lim;
    P->ef += 16 * d;                                       /* (the step already counted: the next frames' errors include it, the filter must not act on it again) */
    P->want_d = (s8)d;                                     /* (parked: pl_apply puts it out with the next frame's ACK; the ACK of this frame is built already) */
    P->want_have = 1;
    P->n_step++;
    P->since = 0;
    return 1;
}

__attribute__((used)) void pl_apply(void)                  /* rx_frame, before ack_payload: a parked step into stock's correction byte and its pending flag (ack_payload
                                                              sends it until the mouse takes it), as pl_frame wrote it itself before plan/38 */
{
    if (!ok())
        return;
    u32 ab_pend = P->code == 0xAE && R8(0x2300841C);       /* (--abs: 0xAE not taken yet: nothing overwrites it) */
    if (!P->want_have) {                                   /* plan/40 A: no step parked: a trim to send goes out the same way (code 0xAD) */
#ifdef MOD_ABS
        if (P->ab_want && !R8(0x2300841C)) {               /* --abs: "totals decoded here", once per connect */
            P->ab_want = 0;
            P->code = 0xAE;
            R8(0x2300841B) = 1;
            R8(0x2300841C) = 1;
            R8(0x2300841A) = 0;
            TR(17, 0x200u);
            return;
        }
#endif
        if (!ab_pend && Q->magic == PQ_MAGIC && Q->rate_want && P->on && P->cap == 3) {
            Q->rate_want = 0;
            P->code = 0xAD;
            R8(0x2300841B) = (u8)(s8)Q->rate_v;
            R8(0x2300841C) = 1;
            R8(0x2300841A) = 0;
            TR(17, 0x100u | ((u32)Q->rate_v & 0xFF));
        }
        return;
    }
    if (ab_pend)                                           /* (the step waits for 0xAE to be taken: want_have stays) */
        return;
    P->want_have = 0;
    if (!P->on)
        return;
    s32 d = P->want_d;
    P->code = P->cap >= 2 ? 0xAC : 0xAB;
    R8(0x2300841B) = (u8)(s8)d;
    R8(0x2300841C) = 1;
    R8(0x2300841A) = 0;
    TR(17, (u32)(d & 0xFF));
}

__attribute__((used)) u32 pl_code(void)                    /* ack_payload: the correction's code */
{
    if (ok() && (P->code == 0xAB || P->code == 0xAC || P->code == 0xAD) && P->on) return P->code;
    if (ok() && P->code == 0xAE) return 0xAE;
    return 0xAA;
}

__attribute__((used)) void pl_taken(void)                  /* the mouse took the correction */
{
    if (ok()) {
        P->code = 0;
        P->ck_skip = 1;                                    /* (the frame that acknowledged it was sent after the step: its interval is not the clock's) */
    }
}

int pl_cmd(void)                                           /* group 6 cmd 0x7D: [6] op 0 status / 1 target ([7] us, 0 = the default) / 2 on ([7] 1) or off */
{
    volatile u8 *q = REPLY;
    if (q[5] != 0x7D)
        return 0;
    if (!ok())
        pl_boot();
    if (q[6] == 1) {
#ifdef MOD_STORE                                           /* (plan/54: the target kept, the mode static; a later --auto on keeps it for a later --auto off) */
        u8 t = q[7], a = 0;
        st_set(SK_PLL_TARGET, &t, 1);
        st_set(SK_PLL_AUTO, &a, 1);
        pl_mode(0, t);
#else
        P->tgt = q[7];
#endif
    }
    if (q[6] == 2) {                                       /* (a thread: the radio interrupt uses the same state, so with interrupts off) */
        u32 on = q[7] && P->cap, pm;
        __asm__ volatile("mrs %0, primask\n cpsid i" : "=r"(pm) : : "memory");
        if (on && !P->on)
            restart();
        if (!on && P->on)
            hand_back();
        P->on = on;
        __asm__ volatile("msr primask, %0" : : "r"(pm) : "memory");
    }
    if (q[6] == 3 || q[6] == 4 || q[6] == 5) {               /* plan/40: 3 the set point's measures, 4 the probe bins, 5 the derived target on ([7] 1) / off */
        if (Q->magic != PQ_MAGIC) pq_boot();
#ifdef MOD_STORE
        if (q[6] == 5) {                                   /* (plan/54: kept; static goes back to the stored target, or the build's) */
            u8 a = q[7] ? 1 : 0, t = 0;
            st_set(SK_PLL_AUTO, &a, 1);
            st_get(SK_PLL_TARGET, &t, 1);
            pl_mode(a, t);
        }
#else
        if (q[6] == 5) { Q->manual_auto = !q[7]; if (!Q->manual_auto) pq_derive(1); }
#endif
        if (q[6] == 4) {                                   /* ([7] = 2 * delay (0, 1, 2) + half: 32 bins' counts from [8]) */
            u32 d = (q[7] >> 1) > 2 ? 2 : q[7] >> 1, h = q[7] & 1;
            volatile u8 *a = d == 0 ? Q->d0 : d == 1 ? Q->d1 : Q->d2;
            q[6] = 0x52;
            for (u32 j = 0; j < 32; j++) q[8 + j] = 32 * h + j < PQ_NB ? a[32 * h + j] : 0;
            return 1;
        }
        q[6] = 0x51;
        s32 w[13] = { Q->edge, (s32)Q->n_probe, (s32)Q->n_drop, (s32)Q->k, Q->r1_est, (s32)Q->r1_n, (s32)Q->r1_sum,
                      (s32)(Q->r1_min | (u32)Q->r1_max << 16), (s32)Q->n_judged, (s32)Q->n_miss, (s32)Q->pen, Q->tgt, pq_target() };
        q[7] = Q->manual_auto;
        for (u32 k = 0; k < 13; k++)
            for (u32 j = 0; j < 4; j++)
                q[8 + 4 * k + j] = (u8)((u32)w[k] >> 8 * j);
        q[60] = (u8)Q->rate_v; q[61] = Q->rate_n; q[62] = P->cap; q[63] = Q->rate_want;   /* (plan/40 A: the slot clock's trim, 1/4 ppm; updates; the mouse's capability) */
        return 1;
    }
    q[6] = 0x50;
    q[7] = P->cap; q[8] = P->on; q[9] = (u8)((pq_target() + 8) / 16); q[10] = (u8)(P->locked | P->valid << 1);
    s32 v[13] = { (s32)P->n_sof, (s32)P->n_rej, (s32)P->n_frame, (s32)P->n_step, (s32)P->n_reacq, (s32)P->n_out, P->e_last, P->e_min, P->e_max,
                  P->hs_sum, P->ck_sum, (s32)P->ck_n, (s32)P->hs_n };   /* (11 + 52 = 63: the reply's 64 bytes) */
    for (u32 k = 0; k < 13; k++)
        for (u32 j = 0; j < 4; j++)
            q[11 + 4 * k + j] = (u8)((u32)v[k] >> 8 * j);
    P->e_min = 0x7FFFFFFF;
    P->e_max = -0x7FFFFFFF;
    P->ck_sum = 0;                                         /* (the clock measures: since the last status read) */
    P->ck_n = 0;
    P->hs_sum = 0;
    P->hs_n = 0;
    return 1;
}
#endif
