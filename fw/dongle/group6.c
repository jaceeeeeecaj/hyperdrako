/* group6.c -- vendor command group 6 on the dongle (the protocol thread's `bl` at 0x0E0B2E2A): each module answers its commands, the rest go to stock. */
#include "dongle.h"
extern void S_0x0E0B29B0(u32, u32, u32, u32);            /* stock's group 6 */
int relay(void), cs_cmd(void), chanset_cmd(void), ls_cmd(void), servo_cmd(void);

void group6(u32 a, u32 b, u32 c, u32 d)
{
#ifdef MOD_DISPLAY
    if (relay()) return;
#endif
#ifdef MOD_CHAINSTAT
    if (cs_cmd()) return;
#endif
#ifdef MOD_CHANSET
    if (chanset_cmd()) return;
#endif
#ifdef MOD_LINKSTAT
    if (ls_cmd()) return;
#endif
#ifdef MOD_SERVO
    if (servo_cmd()) return;
#endif
    S_0x0E0B29B0(a, b, c, d);
}
