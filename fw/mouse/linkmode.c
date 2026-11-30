/* linkmode.c -- motion over the radio with the cable in (plan/34): the debug channel's 'L' sets a request in free RAM; this wrapper on
   0x0E06E4C0 (posts "USB present" = type 2 to the system mode thread's queue 0x23009C78, called by the USB stack's status callback,
   0x0E070D90, once USB is up) then reports "absent", so the thread keeps (or switches to) the radio. Not at start-up: the first post
   comes from the USB stack after enumeration. The request survives a soft reset (the thread's own wired -> wireless switch is one);
   at power-up the RAM is random and the magic does not match. */
#include "../motion/m33.h"
#define LM_BASE 0x2302FF00u                                /* free RAM: above the trace's ring and sampler, below 0x23030000 */
#define LM_MAGIC 0x4C4D4F44u                               /* 'LMOD' */
#define lm_magic (*(volatile u32 *)(uintptr_t)LM_BASE)
#define lm_mode  (*(volatile u32 *)(uintptr_t)(LM_BASE + 4))   /* 1: radio while plugged in */
#define lm_real  (*(volatile u32 *)(uintptr_t)(LM_BASE + 8))   /* the last real "USB present" the stack posted */
typedef u32 w;

int lm_wireless(void) { return lm_magic == LM_MAGIC && lm_mode == 1; }

extern void orig_0e06e4c0(w, w, w, w);
__attribute__((used)) void lm_post2(w usb, w b, w c, w d)
{
    lm_real = usb;
    orig_0e06e4c0(lm_wireless() ? 0 : usb, b, c, d);
}

/* the command: [8] 1 radio while plugged in, 0 auto (the cable decides again). Changes the mode at once by posting the real or the
   forced state (wired -> wireless: the thread resets the chip itself; wireless -> wired: it switches). Reply [6] 'L', [7] mode, [8] real USB */
void lm_cmd(volatile u8 *p)
{
    u32 m = p[8] == 1;
    lm_mode = m; lm_magic = LM_MAGIC;
    p[6] = 0x4C; p[7] = (u8)m; p[8] = (u8)lm_real;
    lm_post2(lm_real, 0, 0, 0);
}
