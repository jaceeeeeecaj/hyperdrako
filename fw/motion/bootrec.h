/* bootrec.h -- the boot recorder (plan/32): from reset to a few ms after the first motion, every decision that can set the cursor's phase, timed on
   TIMER022 (the trace's timer, started here at reset). In the mouse's trace builds (MOD_TRACE): fw/mouse/bootrec.c; read back with work/boot_rec.py
   (GET 0x96 request length 11, [7] 'B').
   Record: two words. Events: {time, id | arg << 8} (arg 24 bits). Register values (BR_REG): {value, BR_REG | key << 8}, key = the register's index
   in the snapshot's list; the snapshot's header (BR_SNAP) carries the time. A snapshot after the first lists only the registers that changed.
   RAM: 0x2302C800..0x2302FA80, behind the trace's ring and sampler (fw/motion/trace.h), below 0x23030000 (the MPU's covered RAM). Not cleared at
   start-up: br_init (the first hook after reset) starts it. */
#ifndef BOOTREC_H
#define BOOTREC_H
#include "m33.h"
#if defined(MOD_TRACE) && defined(MOD_BOOTREC)
#define BR_BASE 0x2302C800u
#define BR_N 1536                                          /* records */
#define BR_ON    0x42520001u                               /* recording: before the first motion, each kind capped (BR_CAP); after it, everything */
#define BR_DONE  0x42520002u                               /* the window after the first motion is over, or the ring is full */
#define BR_CAP 16                                          /* before the first motion: records per kind (a trace point id, an interrupt) */
#define BR_WIN (32000u * 5)                                /* the window after the first motion: 5 ms of TIMER022 */
#define BR_NSNAP 96                                        /* registers per snapshot, at most */
struct br_hdr {
    u32 state, head, t_motion, n_drop;                     /* t_motion: the first motion's time (0: not yet); n_drop: records the full ring lost */
    u32 boot_t, n_snap, flags, version;
    u8 cap[64];                                            /* per kind: records so far before the first motion */
    u32 prev[BR_NSNAP];                                    /* the last snapshot's values */
};
#define br_h ((volatile struct br_hdr *)(uintptr_t)BR_BASE)
#define br_ring ((volatile u32 *)(uintptr_t)(BR_BASE + 0x280))
#define br_live (br_h->state == BR_ON)
enum {                                                     /* ids 0x40..0x7F (the trace's are 1..21; a trace point is recorded with its own id) */
    BR_BOOT = 0x40,                                        /* arg: RESETINFO's reason (low 24 bits) */
    BR_PRIO, BR_EN, BR_DIS,                                /* arg: irq | prio << 9 (signed, 8 bits) | flags << 17; followed by BR_LR */
    BR_LR,                                                 /* arg: the caller's return address, low 24 bits (0x0Exxxxx flash, 0x00xxxxx RAM code) */
    BR_TNEW, BR_TPRIO, BR_TRUN, BR_TSUSP, BR_TRES,         /* thread: created (entry), its priority | delay ticks << 8, first run (entry), suspended / resumed (k_thread low 24 bits) */
    BR_STEP,                                               /* arg: step | 0x80 on its return (the milestones, bootrec.c) */
    BR_ISR,                                                /* arg: which (a Zephyr-table interrupt at level 4: 1 kernel tick, 2 USB, 3 IPC, 4 SAADC, 5 PWM) */
    BR_SNAP,                                               /* arg: the moment (BR_S_*) | registers in it << 8 */
    BR_REG,                                                /* (the value in the time word; arg: the register's key) */
    BR_MOTION,                                             /* the first motion (arg: its counts) */
    BR_END,                                                /* the window is over (arg: records) */
};
enum { BR_S_BOOT, BR_S_MAIN, BR_S_LINK, BR_S_MOTION, BR_S_END, BR_S_ASK };
void br_tr(u32 id, u32 arg);                               /* a trace point while the boot recorder runs (fw/motion/trace.h TR) */
#endif
#endif
