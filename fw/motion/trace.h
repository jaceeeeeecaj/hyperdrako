/* trace.h -- the mouse's hot-path timestamp trace (plan/27): TR(id, arg) records TIMER022's count with an event id into a RAM ring, one shot, at TR_BASE (armed by
   GET 0x96 'T', fw/mouse/trace.c; read back the same way, work/mouse_trace.py). TIMER022 runs through sleep (the core's cycle counter does not).
   Off (MOD_TRACE undefined): nothing. Not recording, a point costs a load, a compare and a branch; recording, a call of ~15 instructions with interrupts off. */
#ifndef TRACE_H
#define TRACE_H
#include "m33.h"
#ifdef MOD_TRACE
#define TR_TIMER 0x5302A000u                               /* TIMER022: free in the selections traced (crashlog's hang catcher uses it) */
#define TR_N 1024                                          /* events: {count, id | arg << 8} */
#ifndef TR_BASE
#define TR_BASE 0x2302A000u                                /* above everything stock uses (its RAM ends at 0x230239A8, + what RAM moves by): high, so RAM may move */
#endif
#define tr_state (*(volatile u32 *)(uintptr_t)TR_BASE)    /* TR_ON recording, TR_FULL full, anything else off (the RAM is not cleared at start-up) */
#define tr_head  (*(volatile u32 *)(uintptr_t)(TR_BASE + 4))
#define tr_ring  ((volatile u32 *)(uintptr_t)(TR_BASE + 16))
#define TR_ON   0x54520001u
#define TR_FULL 0x54520002u
enum { TR_READ = 1, TR_BURST, TR_SPIEND, TR_DECODE, TR_MCB_IN, TR_MCB_OUT, TR_QPUT, TR_QGET, TR_SLOT, TR_FRAME, TR_RADIO, TR_PLOCK, TR_CAL, TR_PLWHY, TR_PLPH, TR_PLP, TR_PLFB, TR_PLCC, TR_ONSET };
#define TR_GPIOTE 0x5F934000u                              /* GPIOTE130: the onset probe's channel (fw/mouse/trace.c), P0.09 = the sensor's MOTION, falling edge */
extern u8 tr_ch;
#ifndef TRW_gpiote
#define TRW_gpiote 0                                       /* (src/mouse_build.py: 1 when no module holds vector 105) */
#endif                                           /* its channel + 1; 0 none yet, 0xFF none free */
void tr_rec(u32 id, u32 arg);                              /* (fw/motion/trace_rec.c, in the RAM code: one copy, so the points stay small) */
#define TR(id, arg) do { if (tr_state == TR_ON) tr_rec((id), (arg)); } while (0)
#define TRX(id, expr) TR((id), (expr))                     /* (the argument is only evaluated while recording) */
#else
#define TR(id, arg) ((void)0)
#define TRX(id, expr) ((void)0)
#endif
#endif
