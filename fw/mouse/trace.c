/* trace.c -- the trace's ring and its command (plan/27; the points: fw/motion/trace.h, fw/motion/trace_wrap.c). GET 0x96 request length 11, [7] 'T':
   [8] op: 0 status, 1 arm (TIMER022 free running, the ring cleared, recording), 2 page ([9..10] page, 14 bytes of the ring; reply [7] 0x80 | page & 0x7F), 3 stop.
   Arm also arms the onset probe: a GPIOTE130 channel (from stock's allocator, as eager-wake took one) on the sensor's MOTION pin, falling edge; its
   interrupt (vector 105, fw/mouse/trace_wrap.c trw_gpiote in front of stock's handler) records TR_ONSET and nothing else. Stop disarms it.
   Reply length 16: [6] 'T', [7] op, then for status / arm / stop: [8] state (0 off, 1 recording, 2 full), [9..10] head, [11..14] TIMER022 now, [15] TR_N / 64, [16] version 1. */
#include "../motion/trace.h"

u8 tr_ch;                                                 /* (.bss: the trace RAM survives a reset, the allocator's state does not) */

static void onset(int on)
{
    u32 c = tr_ch;
    if (!on) {
        if (c && c != 0xFF) R32(TR_GPIOTE + 0x358) = 1u << (c - 1);        /* INTENCLR */
        return;
    }
    if (c == 0xFF) return;
    if (!c) {
        u8 got[8];
        if (EXT(0x0E078B30, u32 (*)(const void *, u8 *))((const void *)0x23003B44, got) & 0xFFFF) {   /* nrfx: the GPIOTE130 instance; 0x0BAD0000 = ok */
            tr_ch = 0xFF;
            return;
        }
        c = (u32)got[0] + 1; tr_ch = (u8)c;
        R32(TR_GPIOTE + 0x510 + 4 * (c - 1)) = 0x00020091;  /* CONFIG: event, P0.09, HiToLo */
    }
    R32(TR_GPIOTE + 0x100 + 4 * (c - 1)) = 0;
    (void)R32(TR_GPIOTE + 0x100 + 4 * (c - 1));
    R32(TR_GPIOTE + 0x354) = 1u << (c - 1);                 /* INTENSET (this core's group) */
}

static u32 now(void) { R32(TR_TIMER + 0x40) = 1; return R32(TR_TIMER + 0x540); }

void tr_cmd(volatile u8 *p)
{
    u32 op = p[8];
    if (op == 1) {
        tr_state = 0;
        R32(TR_TIMER + 0x004) = 1;                         /* stop, clear; timer mode, 32 bit, no prescaler, no shortcuts */
        R32(TR_TIMER + 0x00C) = 1;
        R32(TR_TIMER + 0x504) = 0;
        R32(TR_TIMER + 0x508) = 3;
        R32(TR_TIMER + 0x510) = 0;
        R32(TR_TIMER + 0x200) = 0;
        R32(TR_TIMER + 0x304 + 4) = 0xFFFFFFFF;            /* INTENCLR: no interrupts */
        R32(TR_TIMER + 0x000) = 1;
        tr_head = 0;
        tr_state = TR_ON;
        for (u32 k = 0; k < 8; k++)                        /* calibration: back-to-back points, the trace's own cost per point (the reader subtracts it) */
            TR(TR_CAL, k);
#if TRW_gpiote
        onset(1);
#endif
    } else if (op == 3) {
        tr_state = 0;
#if TRW_gpiote
        onset(0);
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
    u32 t = now(), h = tr_head, st = tr_state == TR_ON ? 1 : tr_state == TR_FULL ? 2 : 0;
    if (!st) h = 0;
    p[6] = 0x54; p[7] = (u8)op; p[8] = (u8)st; p[9] = (u8)h; p[10] = (u8)(h >> 8);
    p[11] = (u8)t; p[12] = (u8)(t >> 8); p[13] = (u8)(t >> 16); p[14] = (u8)(t >> 24); p[15] = TR_N / 64; p[16] = TRW_gpiote ? 2 : 1;      /* (version 2: the onset probe is in, [17] its channel + 1) */
    p[17] = TRW_gpiote ? tr_ch : 0;
}
