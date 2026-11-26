/* servo.c -- modules sof and servo (were out/rx_abs_patch.py sofonly, out/rx_servo_patch.py).
   sof: the SOF interrupt keeps the previous capture in CC2 and captures the timer into CC1; hid_sof (fw/motion) then takes prev = CC2, cur = CC1.
   servo: stock's SOF servo also at 4 kHz, a live setting in TIMER131 CC5 ((on != default) | shift << 8): the SOF capture moved by `shift` mod 250,
   the servo started at link-up for rate code 0x40 too, group 6 cmd 0x68 (set [6] on, [7] shift) / 0x69 (status). */
#include "dongle.h"
#ifndef SERVO_DEFAULT_ON
#define SERVO_DEFAULT_ON 1
#endif
#define CC(n) R32(T131 + 0x540 + 4 * (n))
#define STATE   0x230083C2u
#define PENDING 0x2300841Cu
#define HITS    0x2300841Au
#define LINKED  0x23006E1Cu
extern void S_0x0E0B4A74(void);                            /* start the SOF state machine */
extern void S_0x0E0B4ACC(void);                            /* stop it */

void sof_capture(void)                                     /* USB interrupt, SOF branch */
{
    CC(2) = CC(1);
    R32(T131 + 0x44) = 1;
#ifdef MOD_SERVO
    u32 s = CC(5) >> 8;
    if (s) {
        u32 c = CC(1) + s;
        if (c >= 250)
            c -= 250;
        CC(1) = c;
    }
#endif
}

#ifdef MOD_SERVO
void servo_gate(void)                                      /* link-up (radio interrupt) */
{
    u32 r = R8(RATE);
    if (r != 0x80) {
        if (r != 0x40 || (CC(5) & 1) == SERVO_DEFAULT_ON)
            return;
    }
    S_0x0E0B4A74();
}

int servo_cmd(void)
{
    volatile u8 *q = REPLY;
    if (q[5] == 0x69) {
        u32 c = CC(5);
        q[6] = (u8)(c ^ SERVO_DEFAULT_ON);
        q[7] = (u8)(c >> 8);
        q[8] = R8(STATE);
        q[9] = R8(RATE);
        q[10] = R8(PENDING);
        return 1;
    }
    if (q[5] != 0x68)
        return 0;
    u32 v = q[7], on = q[6];
    if (v >= 250 || on > 1) {
        q[0] = 0xA3;
        return 1;
    }
    CC(5) = (v << 8 | on) ^ SERVO_DEFAULT_ON;
    if (R8(RATE) != 0x40)
        return 1;
    if (!on) {
        R8(STATE) = 0;
        R8(PENDING) = 0;
        R8(HITS) = 0;
        S_0x0E0B4ACC();
        return 1;
    }
    u32 st = R8(STATE);
    if (st == 1 || st == 2 || st == 3 || !R8(LINKED))
        return 1;
    S_0x0E0B4A74();
    return 1;
}
#endif
