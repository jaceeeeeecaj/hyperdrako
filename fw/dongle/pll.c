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
    u8 cap, on, valid, code, tgt, locked, pad[2];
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

__attribute__((used)) void pl_boot(void)
{
    volatile u8 *b = (volatile u8 *)P;
    for (u32 k = 0; k < sizeof(struct pl); k++) b[k] = 0;
    P->magic = PL_MAGIC;
}

static int ok(void) { return P->magic == PL_MAGIC; }

__attribute__((used)) int pl_on(void) { return ok() && P->on; }

static void hand_back(void)                                /* the loop off: a step of ours still pending in stock's correction byte would go out as stock's 0xAA, a big
                                                              stretch (2026-11-29: after `pll --on` gave up, no servo held the link: reports slipped 8 %) */
{
    if (P->code == 0xAB || P->code == 0xAC) {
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
    P->cap = v == PL_CAP ? 1 : v == PL_CAP16 ? 2 : 0;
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
            if (m >= 8000) {
                s32 x = (s32)(c - P->hs_c - 2000u * m);
                if (x > -16 * 200 && x < 16 * 200) {      /* (within 200 us: else a reset or a wrap missed) */
                    P->hs_sum += x;
                    P->hs_n += m;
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
    u32 tgt = P->tgt ? P->tgt : PL_TARGET;
    s32 e = ph - (s32)(16u * tgt);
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
    if (P->cap == 2) {                                     /* fine (--slot16): half the filtered error in ticks, at most 1 us a step locked (8 unlocked) */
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
    if (!ok() || !P->want_have)
        return;
    P->want_have = 0;
    if (!P->on)
        return;
    s32 d = P->want_d;
    P->code = P->cap == 2 ? 0xAC : 0xAB;
    R8(0x2300841B) = (u8)(s8)d;
    R8(0x2300841C) = 1;
    R8(0x2300841A) = 0;
    TR(17, (u32)(d & 0xFF));
}

__attribute__((used)) u32 pl_code(void)                    /* ack_payload: the correction's code */
{
    if (ok() && (P->code == 0xAB || P->code == 0xAC) && P->on) return P->code;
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
    if (q[6] == 1)
        P->tgt = q[7];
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
    q[6] = 0x50;
    q[7] = P->cap; q[8] = P->on; q[9] = P->tgt ? P->tgt : PL_TARGET; q[10] = (u8)(P->locked | P->valid << 1);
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
