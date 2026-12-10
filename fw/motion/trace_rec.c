/* trace_rec.c -- the trace's one recording function (plan/27, fw/motion/trace.h): in the RAM code with the radio functions. */
#include "trace.h"
#ifdef MOD_TRACE
__attribute__((used, noinline)) void tr_rec(u32 id, u32 arg)
{
    u32 pm;
    __asm__ volatile("mrs %0, primask\n cpsid i" : "=r"(pm) : : "memory");
    R32(TR_TIMER + 0x40) = 1;                              /* TASKS_CAPTURE[0] */
    u32 t = R32(TR_TIMER + 0x540), h = tr_head;
    u32 s = tr_state;
#if ON_WRAP
    if (tr_mask >> (id & 31) & 1)                          /* (left out at arm: the radio's per-slot events, so a capture spans more reads) */
        s = 0;
#endif
    if (s == TR_ON && h < TR_N) {
        tr_ring[2 * h] = t;
        tr_ring[2 * h + 1] = id | arg << 8;
        tr_head = h + 1;
        if (h + 1 == TR_N)
            tr_state = TR_FULL;
    }
#if TR_SAMPLER
    else if (tr_state == TR_SAMP) {                        /* the sampler: sums per window, a record per TR_SW reads (tr_mask not applied: all the points it needs) */
        volatile struct tr_sacc *A = tr_sacc_p;
        if (id == TR_READ) {
            if (A->have_r) {                               /* (the read interval: its range in the window) */
                u32 iv = t - A->t_read;
                if (!A->iv_min || iv < A->iv_min) A->iv_min = iv;
                if (iv > A->iv_max) A->iv_max = iv;
            }
            A->t_read = t; A->have_r = 1;
            if (A->have_s && t - A->t_slot < 32u * 4000) { A->ph_sum += t - A->t_slot; A->ph_n++; }
            if (++A->reads >= TR_SW) {
                volatile struct tr_srec *r = (volatile struct tr_srec *)(uintptr_t)&tr_ring[2 * h];
                u32 g = A->gets ? A->gets : 1, pu = A->puts ? A->puts : 1, pn = A->ph_n ? A->ph_n : 1;
                u32 rg = A->iv_max > A->iv_min ? (A->iv_max - A->iv_min) / 8 : 0;
                r->per_range = (u16)(0x8000u | (rg > 0x7FFF ? 0x7FFF : rg)); r->puts = (u16)A->puts;
                r->wait_mean = (u16)(A->w_sum / g / 8); r->wait_max = (u16)(A->w_max / 8 > 0xFFFF ? 0xFFFF : A->w_max / 8);
                r->r2p_mean = (u16)(A->r2p_sum / pu / 8); r->ph_mean = (u16)(A->ph_sum / pn / 8);
                r->counts = (u16)(A->counts > 0xFFFF ? 0xFFFF : A->counts); r->t_ms = (u16)(t / 32000);
                A->reads = 0; A->puts = 0; A->gets = 0; A->w_sum = 0; A->w_max = 0; A->r2p_sum = 0; A->ph_sum = 0; A->ph_n = 0; A->counts = 0;
                A->iv_min = 0; A->iv_max = 0;
                tr_head = h + 2;
                if (h + 4 > TR_N)
                    tr_state = TR_FULL;
            }
        } else if (id == TR_SLOT && (arg & 1)) {
            A->t_slot = t; A->have_s = 1;
        } else if (id == TR_QPUT && arg == (0x10 | 2)) {   /* (a motion entry queued) */
            A->puts++;
            if (A->have_r) A->r2p_sum += t - A->t_read;
            if (A->fn == 4) { A->fh = (u8)((A->fh + 1) & 3); A->fn = 3; }   /* (never more than the queue holds; if a get was missed, the oldest goes) */
            A->fifo[(A->fh + A->fn) & 3] = t; A->fn = (u8)(A->fn + 1);
            {                                              /* (the queue's real occupancy: entries the link cleared without a take (a re-sync)
                                                              left stale times here, every later wait one period off for good (2026-11-30, the
                                                              "300 us boots"); the oldest go until the counts agree) */
                volatile u8 *q = (volatile u8 *)0x2300B73Du;   /* (radio queue 2: 0x2300B4E9 + 2 * 0x12A) */
                u32 cap = q[4], real = !cap ? A->fn : q[0] ? cap : q[1] ? 0 : (cap + q[2] - q[3]) % cap;   /* (full: cap entries; stock's count says cap - 1) */
                while (A->fn > real) { A->fh = (u8)((A->fh + 1) & 3); A->fn = (u8)(A->fn - 1); }
            }
        } else if (id == TR_QGET && arg == (0x10 | 2)) {   /* (the frame took one) */
            if (A->fn) {
                u32 w = t - A->fifo[A->fh]; A->fh = (u8)((A->fh + 1) & 3); A->fn = (u8)(A->fn - 1);
                A->gets++; A->w_sum += w; if (w > A->w_max) A->w_max = w;
            }
        } else if (id == TR_CNT) {
            A->counts += arg;
        }
    }
#endif
#if ON_WRAP                                                  /* (the onset trigger's mode: the mouse with its MOTION probe only) */
    else if (s == TR_WAIT) {                               /* (the ring wraps; the head counts every event) */
        u32 k = h & (TR_N - 1);
        tr_ring[2 * k] = t;
        tr_ring[2 * k + 1] = id | arg << 8;
        tr_head = h + 1;
#ifdef TR_RX
        if (tr_trig && id == TR_TX && (arg >> 16) == 2 && !tr_stop)   /* (arm mode 3, plan/38: the first resend stops it half a ring later) */
#else
        if (tr_trig == 1 && id == TR_TX && (arg >> 16) == 2 && !tr_stop)
#endif
            tr_stop = h + 1 + TR_N / 2;
#ifndef TR_RX                                              /* (the mouse's capture triggers; the receiver's trace as up to 0.5.2-alpha.5) */
        if (tr_trig == 2 && id == TR_READ) {               /* (arm mode 4, 2026-12-05: a read interval over 150 us and 1.5x the last normal one stops it half a ring
                                                              later: the read-cadence stalls jitter_ab sees at the host) */
            u32 dt = t - tr_rlast;
            if (tr_rlast && tr_rdt && dt > 4800u && 2u * dt > 3u * tr_rdt) {
                if (!tr_stop) tr_stop = h + 1 + TR_N / 2;
            } else if (tr_rlast) {
                tr_rdt = dt;
            }
            tr_rlast = t;
        }
        if (tr_trig == 4) {                                /* (arm mode 6, plan/57: a read whose SPI end comes over 24 us after it (768 ticks; 15.5 us is the normal) stops it half a
                                                              ring later: with irqscope v2 the ring shows every interrupt that ran in between) */
            if (id == TR_READ) tr_r6 = t;
            else if (id == TR_SPIEND && tr_r6 && t - tr_r6 > 768u && !tr_stop) tr_stop = h + 1 + TR_N / 2;
        }
        if (tr_trig == 3 && id == TR_TX) {                 /* (arm mode 5, plan/50: a link stall: the receiver heard nothing for ~1.6 ms (its trace, 2026-12-06): 4 resends
                                                              in a row (sent, never acknowledged), or no TR_TX for 1 ms (32000 ticks), stops it half a ring later. Every frame passes
                                                              a TR_TX point (one per FRAME in normal captures; an earlier note that most 8 kHz frames skip it was wrong)) */
            tr_rrun = (arg >> 16) == 2 ? tr_rrun + 1 : 0;
            if (!tr_stop && (tr_rrun >= 4 || (tr_tlast && t - tr_tlast > 32000u)))
                tr_stop = h + 1 + TR_N / 2;
            tr_tlast = t;
        }
#endif
        if (h + 1 == tr_stop)
            tr_state = TR_FULL;
    }
#endif
    __asm__ volatile("msr primask, %0" : : "r"(pm) : "memory");
}

#if ON_WRAP
u32 tr_mask;
u8 tr_after;
u8 tr_trig;
#ifndef TR_RX
u32 tr_rlast, tr_rdt;                                     /* (the late-read trigger: the last read's time, the last normal interval; zero-initialised) */
u32 tr_rrun, tr_tlast;                                   /* (the stall trigger, plan/50: resends in a row, the last frame's time) */
u32 tr_r6;                                                 /* (the SPI-end-late trigger: the last read's time) */
#endif

__attribute__((used, noinline)) u32 tr_now(void)
{
    u32 pm;
    __asm__ volatile("mrs %0, primask\n cpsid i" : "=r"(pm) : : "memory");
    R32(TR_TIMER + 0x40) = 1;
    u32 t = R32(TR_TIMER + 0x540);
    __asm__ volatile("msr primask, %0" : : "r"(pm) : "memory");
    return t;
}
#endif
#endif
