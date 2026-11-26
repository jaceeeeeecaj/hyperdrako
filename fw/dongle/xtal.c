/* xtal.c -- module xtal of the dongle (was out/xtal_patch.py): after the start-up crystal request, FLL16M in bypass from the crystal. */
#include "dongle.h"
extern u32 S_0x0E0B1F74(void);                             /* the start-up HFXO request (spins until it runs) */
u32 xtal_start(void)
{
    u32 r = S_0x0E0B1F74();
    if (!r) {
        volatile u32 *l = (volatile u32 *)0x5301E000;
        l[0x490 / 4] |= 1;
        l[0x444 / 4] = (l[0x444 / 4] & ~3u) | 2;
        l[0] = 1;
    }
    return r;
}
