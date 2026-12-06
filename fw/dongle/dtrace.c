/* dtrace.c -- the dongle's hot-path trace (plan/27): fw/motion/trace.h's ring (TR_BASE 0x23029000, TIMER022) read through group 6 cmd 0x7B.
   [6] op: 0 status, 1 arm, 2 page ([7..8] page: 32 bytes of the ring at [8..40), [6] 0x80 | page & 0x7F), 3 stop.
   Status / arm / stop: [6] 'D', [7] op, [8] state (0 off, 1 recording, 2 full), [9..10] head, [11..14] TIMER022 now, [15] TR_N / 64, [16] version 1. */
#include "dongle.h"
#include "../motion/trace.h"
#ifdef MOD_TRACE
static u32 now(void) { R32(TR_TIMER + 0x40) = 1; return R32(TR_TIMER + 0x540); }

/* the IN endpoint armed (2026-11-28, chain sync): Zephyr's dwc2 TX start (0x0E0B768C: DIEPTSIZ, then DIEPCTL |= EPENA | CNAK), wrapped:
   10 at its entry, 11 at its return (the report collectable from the arm inside it) */
extern u32 orig_0e0b768c(u32, u32, u32, u32);
__attribute__((used)) u32 dtr_arm(u32 a, u32 b, u32 c, u32 d)
{
    TR(10, 0);
    u32 r = orig_0e0b768c(a, b, c, d);
    TR(11, 0);
    return r;
}

/* the slip trigger (op 4): the ring wraps until one of these, then stops half a ring later, so a capture holds ~10 ms before and after the event.
   Called from pll.c (1: a frame off the loop's target by more than 3 us while locked; 2: a frame interval not a whole number of slots within 4 us)
   and usbdirect.c (3: a frame came and the last report is still in the endpoint: the host did not poll it), dongle_motion.c (4: a late dispatch),
   pll.c (5: a link stall, no measured frame for over 1 ms). The reason is in the ring (19); op 4's [7] limits which reasons stop it. */
static u32 dtr_why;                                        /* (op 4 [7]: the reasons that may stop the ring, bit per reason; 0 any) */
__attribute__((used)) void dtr_trigger(u32 why)
{
    if (dtr_why && !(dtr_why >> why & 1))
        return;
    if (tr_state == TR_WAIT && !tr_stop) {
        u32 s = tr_head + TR_N / 2;
        tr_stop = s ? s : 1;
        TR(19, why);
    }
}

int dtrace_cmd(void)
{
    volatile u8 *p = REPLY;
    if (p[5] != 0x7B)
        return 0;
    u32 op = p[6];
    if (op == 1) {
        tr_state = 0;
        R32(TR_TIMER + 0x004) = 1; R32(TR_TIMER + 0x00C) = 1; R32(TR_TIMER + 0x504) = 0; R32(TR_TIMER + 0x508) = 3;
        R32(TR_TIMER + 0x510) = 0; R32(TR_TIMER + 0x200) = 0; R32(TR_TIMER + 0x308) = 0xFFFFFFFF; R32(TR_TIMER + 0x000) = 1;
        tr_head = 0;
        tr_state = TR_ON;
        for (u32 k = 0; k < 8; k++)
            TR(13, k);                                     /* (calibration: back-to-back points) */
    } else if (op == 4) {                                  /* the slip trigger's arm: the ring wraps until dtr_trigger */
        tr_state = 0;
        R32(TR_TIMER + 0x004) = 1; R32(TR_TIMER + 0x00C) = 1; R32(TR_TIMER + 0x504) = 0; R32(TR_TIMER + 0x508) = 3;
        R32(TR_TIMER + 0x510) = 0; R32(TR_TIMER + 0x200) = 0; R32(TR_TIMER + 0x308) = 0xFFFFFFFF; R32(TR_TIMER + 0x000) = 1;
        tr_head = 0;
        tr_stop = 0;
        tr_mask = 0;
        dtr_why = p[7];                                    /* (plan/50: e.g. 1 << 5 for link stalls only) */
        tr_state = TR_WAIT;
        for (u32 k = 0; k < 8; k++)
            TR(13, k);
    } else if (op == 3) {
        tr_state = 0;
    } else if (op == 2) {
        u32 page = p[7] | (u32)p[8] << 8, off = 32 * page;
        for (u32 k = 0; k < 32; k++) {
            u32 o = off + k;
            p[8 + k] = o < 8 * TR_N ? (u8)(tr_ring[o / 4] >> 8 * (o % 4)) : 0;
        }
        p[6] = (u8)(0x80 | (page & 0x7F));
        return 1;
    }
    u32 t = now(), h = tr_head, st = tr_state == TR_ON ? 1 : tr_state == TR_FULL ? 2 : tr_state == TR_WAIT ? 3 : 0;   /* (3: waiting for the trigger; 2 after a
                                                              wrapped capture: the head counts every event, the ring holds the last TR_N) */
    if (!st) h = 0;
    p[6] = 0x44; p[7] = (u8)op; p[8] = (u8)st; p[9] = (u8)h; p[10] = (u8)(h >> 8);
    p[11] = (u8)t; p[12] = (u8)(t >> 8); p[13] = (u8)(t >> 16); p[14] = (u8)(t >> 24); p[15] = TR_N / 64; p[16] = 1;
    p[17] = (u8)(h >> 16); p[18] = (u8)(h >> 24);              /* (the head's upper bytes: a wrapped capture counts past 65535) */
    return 1;
}
#endif
