/* trace.c -- the trace's ring and its command (plan/27; the points: fw/motion/trace.h, fw/motion/trace_wrap.c). GET 0x96 request length 11, [7] 'T':
   [8] op: 0 status, 1 arm (TIMER022 free running, the ring cleared, recording), 2 page ([9..10] page, 14 bytes of the ring; reply [7] 0x80 | page & 0x7F), 3 stop.
   Arm also arms the onset probe: a GPIOTE130 channel (from stock's allocator, as eager-wake took one) on the sensor's MOTION pin, falling edge; its
   interrupt (vector 105, fw/motion/onset.c on_gpiote in front of stock's handler) records TR_ONSET and nothing else. Stop disarms it.
   Reply length 16: [6] 'T', [7] op, then for status / arm / stop: [8] state (0 off, 1 recording, 2 full), [9..10] head, [11..14] TIMER022 now, [15] TR_N / 64, [16] version 1. */
#include "../motion/trace.h"
#include "../motion/onset.h"
void iq_on(void);                                          /* (fw/mouse/irqscope.c) */
void iq_off(void);

static u32 now(void) { R32(TR_TIMER + 0x40) = 1; return R32(TR_TIMER + 0x540); }

void tr_cmd(volatile u8 *p)
{
    u32 op = p[8];
    if (op == 1) {
        tr_state = 0;
#ifdef MOD_BOOTREC
        if (br_live) br_h->state = BR_DONE;                /* (the arm restarts TIMER022: the boot recorder's times end here) */
#endif
        R32(TR_TIMER + 0x004) = 1;                         /* stop, clear; timer mode, 32 bit, no prescaler, no shortcuts */
        R32(TR_TIMER + 0x00C) = 1;
        R32(TR_TIMER + 0x504) = 0;
        R32(TR_TIMER + 0x508) = 3;
        R32(TR_TIMER + 0x510) = 0;
        R32(TR_TIMER + 0x200) = 0;
        R32(TR_TIMER + 0x304 + 4) = 0xFFFFFFFF;            /* INTENCLR: no interrupts */
        R32(TR_TIMER + 0x000) = 1;
        tr_head = 0;
        tr_stop = 0;
        tr_last = 0;
#if ON_WRAP
        tr_mask = p[10] & 8 ? (1u << TR_SLOT | 1u << TR_QGET | 1u << TR_FRAME) : 0;   /* [10] bit 3: the radio's per-slot events left out */
        tr_after = p[10] & 7;
        tr_trig = p[9] == 3 ? 1 : p[9] == 4 ? 2 : p[9] == 5 ? 3 : p[9] == 6 ? 4 : 0;   /* (6: the SPI end late, plan/57) */   /* ([9] 3: wait for a resend instead of an onset, plan/38; 4: for a late read, 2026-12-05;
                                                              5: for a link stall: 4 resends in a row or no frame sent for 1 ms, plan/50) */
        tr_rlast = 0;
        tr_rdt = 0;
        tr_rrun = 0;
        tr_tlast = 0;
        tr_r6 = 0;
#endif
#if TR_SAMPLER
        if (p[9] == 2) {                                   /* [9] 2: the sampler: a record per TR_SW reads until the ring is full (fw/motion/trace_rec.c) */
            volatile u8 *z = (volatile u8 *)tr_sacc_p;
            for (u32 k = 0; k < sizeof(struct tr_sacc); k++) z[k] = 0;
            tr_state = TR_SAMP;
        } else
#endif
        {                                                  /* [9] 1: wait for an onset (the ring wraps; the first MOTION edge after 3 ms without one stops it, by
                                                              default half a ring later; [10] bits 0..2: that share in eighths, 1..7). tr_last set on every arm (only the
                                                              wait mode reads it): one select, not a pair of IT blocks, which the emulator mis-runs (out/stockdiff.py
                                                              unicorn_fix: it drops the instructions behind such a pair) */
            tr_last = now();
            tr_state = p[9] == 1 || p[9] == 3 || p[9] == 4 || p[9] == 5 || p[9] == 6 ? TR_WAIT : TR_ON;   /* (4: the late-read trigger, 2026-12-05; 5: the stall trigger) */
        }
        if (p[10] & 0x10) iq_on(); else iq_off();          /* ([10] bit 4: irqscope v2, every interrupt's entry and exit in the ring; fw/mouse/irqscope.c) */
        for (u32 k = 0; k < 8; k++)                        /* calibration: back-to-back points, the trace's own cost per point (the reader subtracts it) */
            TR(TR_CAL, k);
#if ON_WRAP
        on_enable(1);
#endif
    } else if (op == 3) {
        tr_state = 0;
        iq_off();
#if ON_WRAP
        if (!on_armed) on_enable(0);
#endif
    } else if (op == 2) {
        u32 page = p[9] | (u32)p[10] << 8, off = 14 * page;
        for (u32 k = 0; k < 14; k++) {
            u32 o = off + k;
            p[8 + k] = o < 8 * TR_N ? (u8)(tr_ring[o / 4] >> 8 * (o % 4)) : 0;
        }
        p[6] = 0x54; p[7] = (u8)(0x80 | (page & 0x7F));      /* (the page's low bits: a late reply over the radio is told from this one) */
        return;
    }
    u32 t = now(), h = tr_head, st = tr_state == TR_ON ? 1 : tr_state == TR_FULL ? 2 : tr_state == TR_WAIT ? (tr_stop ? 4 : 3) : tr_state == TR_SAMP ? 5 : 0;   /* (5: sampling) */
    if (!st) h = 0;
    p[6] = 0x54; p[7] = (u8)op; p[8] = (u8)st; p[9] = (u8)h; p[10] = (u8)(h >> 8);
    p[11] = (u8)t; p[12] = (u8)(t >> 8); p[13] = (u8)(t >> 16); p[14] = (u8)(t >> 24); p[15] = TR_N / 64; p[16] = ON_WRAP ? 3 : 1;      /* (version 3: the onset probe and the onset trigger ([9] = 1 at arm) are in; [17] its channel + 1, [18] wrapped, [19] head >> 16) */
    p[17] = ON_WRAP ? on_ch : 0;
    p[18] = h > TR_N;                                      /* (the ring wrapped: the oldest event is at head % TR_N) */
    p[19] = (u8)(h >> 16);
}
