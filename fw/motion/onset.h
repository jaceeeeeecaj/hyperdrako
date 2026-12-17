/* onset.h -- the sensor's MOTION pin (P0.09, active low) on a GPIOTE130 channel (plan/29): the trace's onset probe (MOD_TRACE: every falling edge
   recorded while the trace records) and the onset read (MOD_ONSET: after ON_IDLE reads without motion the next falling edge asks for one extra
   read now instead of at the next read tick; one shot per pause). One channel and one handler for both (fw/motion/onset.c, vector 105 in front of
   stock's handler, src/mouse_build.py wraps). */
#ifndef ONSET_H
#define ONSET_H
#include "m33.h"
#define ON_GPIOTE 0x5F934000u                              /* GPIOTE130: CONFIG +0x510, EVENTS_IN +0x100, INTENSET / INTENCLR of this core's group +0x354 / +0x358 */
#define ON_CONFIG 0x00020091u                              /* event mode, P0.09, HiToLo */
#define ON_RT 0x5F9A2000u                                  /* TIMER130, the read timer: CC0 the period (cleared at it), CC3 free (our captures) */
#define ON_ISPR (0xE000E200u + 4 * (418 / 32))             /* NVIC ISPR: pends vector 418, the read timer's interrupt */
#define ON_ISPR_BIT (1u << (418 % 32))
#ifndef ON_IDLE
#define ON_IDLE 4                                          /* reads without motion before the edge is armed */
#endif
#ifndef ON_BUSY_MAX
#define ON_BUSY_MAX 200                                    /* us: a read still busy this long after its start is taken as done (a decode that never called motion_cb) */
#endif
#ifndef ON_GUARD
#define ON_GUARD 30                                        /* us before the next regular read, at least (closer: that read takes the motion) */
#endif
#define ON_MARK 0x2300B803u                                /* STATS + 91: 1 around an extra read's tick op, click-core's poll skips it (click-core.mark) */
extern u8 on_ch;                                           /* the channel + 1; 0 none yet, 0xFF none free */
extern volatile u8 on_req, on_armed, on_idle, on_defer, on_busy;   /* on_busy: a read's tick op called, its motion_cb not yet */
extern volatile u8 on_xr, on_off;                          /* (plan/76) on_xr: the extra read's burst in flight (its SPI end skips the frame lock's write; one writer
                                                              each side, all at one level); on_off: the run-time switch (debug channel; 1 = never armed) */
extern volatile u32 on_xn, on_why[5];                      /* extra reads started; the edge actions by why (0 unused) */
void on_enable(u32 on);                                    /* the channel's interrupt on (allocated at the first use, its event cleared) or off */
#ifdef MOD_ONSET
void on_arm(void);
INL void on_count(u32 motion)                              /* per read, from motion_cb: the idle count, the arming at ON_IDLE */
{
    on_busy = 0;
    if (on_defer) {                                        /* an edge came while this read was in flight (why 3): its burst is done now; without motion in it, */
        on_defer = 0;                                      /* the extra read from here instead of at the next tick */
        {
            extern volatile u32 on_lg[16][3], on_li;      /* (plan/76 diagnosis: the deferred edge's outcome on its record) */
            on_lg[(on_li - 1u) & 15u][1] |= motion ? 1u << 30 : 1u << 31;
        }
        if (!motion) {
            on_req = 1;
            R32(ON_ISPR) = ON_ISPR_BIT;
        }
    }
    if (motion) {
        on_idle = 0;
        return;
    }
    u32 n = on_idle;
    if (n == 0xFF)
        return;
    on_idle = (u8)++n;
    if (n == ON_IDLE && !on_off)
        on_arm();
}
#endif
#endif
