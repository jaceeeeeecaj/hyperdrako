/* group6.c -- vendor command group 6 on the dongle (the protocol thread's `bl` at 0x0E0B2E2A): each module answers its commands, the rest go to stock. */
#include "dongle.h"
extern void S_0x0E0B29B0(u32, u32, u32, u32);            /* stock's group 6 */
int relay(void), cs_cmd(void), chanset_cmd(void), ls_cmd(void), servo_cmd(void);

#ifdef MOD_MANIFEST
extern const u8 manifest[];
extern const u32 manifest_len;
static int manifest_cmd(void)                              /* cmd 0x79: [6] page -> [6] 'M', [7] page, 32 bytes of the build manifest (fw/manifest.c) */
{
    volatile u8 *q = REPLY;
    if (q[5] != 0x79)
        return 0;
    u32 page = q[6];
    q[6] = 0x4D;
    if (page >= (manifest_len + 31) / 32) {
        q[7] = 0xEE;
        return 1;
    }
    q[7] = (u8)page;
    for (u32 k = 0; k < 32; k++)
        q[8 + k] = manifest[32 * page + k];
    return 1;
}
#endif

#ifdef MOD_TRACE
int dtrace_cmd(void);                                      /* (cmd 0x7B: the trace, fw/dongle/dtrace.c) */
#endif
int ud_cmd(void);                                          /* (cmd 0x7C: usbdirect, fw/dongle/usbdirect.c) */
int pl_cmd(void);                                          /* (cmd 0x7D: pll, fw/dongle/pll.c) */
int st_cmd(void);                                          /* (cmd 0x7A: the store, fw/dongle/store_rx.c) */
int bk_cmd(void);                                          /* (cmd 0x7F: plan/47's bulk mode, fw/dongle/bulk.c) */
int crash_cmd(void);                                       /* (cmd 0x7E: the crash log, fw/dongle/crashlog.c: in every build) */
void group6(u32 a, u32 b, u32 c, u32 d)
{
    if (crash_cmd()) return;
    if (bk_cmd()) return;                                  /* (always called: without --ota a stub that answers 0, linked last (fw/dongle/bulk.c), so
                                                              this dispatcher is the same code in both builds and nothing after it moves) */
#ifdef MOD_STORE
    if (st_cmd()) return;
#endif
#ifdef MOD_TRACE
    if (dtrace_cmd()) return;
#endif
#ifdef MOD_PLL
    if (pl_cmd()) return;
#endif
#ifdef MOD_USBDIRECT
    if (ud_cmd()) return;
#endif
#ifdef MOD_MANIFEST
    if (manifest_cmd()) return;
#endif
#ifdef MOD_DISPLAY
    if (relay()) return;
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
