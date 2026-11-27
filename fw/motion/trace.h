/* trace.h -- the mouse's hot-path timestamp trace (plan/27): TR(id, arg) records TIMER022's count with an event id into a RAM ring, one shot, at TR_BASE (armed by
   GET 0x96 'T', fw/mouse/trace.c; read back the same way, work/mouse_trace.py). TIMER022 runs through sleep (the core's cycle counter does not).
   Off (MOD_TRACE undefined): nothing. Armed or not, a point costs a load and a branch; recording ~15 instructions with interrupts off. */
#ifndef TRACE_H
#define TRACE_H
#include "m33.h"
#ifdef MOD_TRACE
#define TR_TIMER 0x5302A000u                               /* TIMER022: free in the selections traced (crashlog's hang catcher uses it) */
#define TR_N 1024                                          /* events: {count, id | arg << 8} */
#ifndef TR_BASE
#define TR_BASE 0x23024000u                                /* above everything stock uses (its RAM ends at 0x230239A8): nothing of stock's moves */
#endif
#define tr_state (*(volatile u32 *)(uintptr_t)TR_BASE)    /* TR_ON recording, TR_FULL full, anything else off (the RAM is not cleared at start-up) */
#define tr_head  (*(volatile u32 *)(uintptr_t)(TR_BASE + 4))
#define tr_ring  ((volatile u32 *)(uintptr_t)(TR_BASE + 16))
#define TR_ON   0x54520001u
#define TR_FULL 0x54520002u
enum { TR_READ = 1, TR_BURST, TR_SPIEND, TR_DECODE, TR_MCB_IN, TR_MCB_OUT, TR_QPUT, TR_QGET, TR_SLOT, TR_FRAME, TR_RADIO };
static inline __attribute__((always_inline)) void TR(u32 id, u32 arg)
{
    if (tr_state != TR_ON)
        return;
    u32 pm;
    __asm__ volatile("mrs %0, primask\n cpsid i" : "=r"(pm) : : "memory");
    R32(TR_TIMER + 0x40) = 1;                              /* TASKS_CAPTURE[0] */
    u32 t = R32(TR_TIMER + 0x540), h = tr_head;
    if (tr_state == TR_ON && h < TR_N) {
        tr_ring[2 * h] = t;
        tr_ring[2 * h + 1] = id | arg << 8;
        tr_head = h + 1;
        if (h + 1 == TR_N)
            tr_state = TR_FULL;
    }
    __asm__ volatile("msr primask, %0" : : "r"(pm) : "memory");
}
#define TRX(id, expr) do { if (tr_state == TR_ON) TR((id), (expr)); } while (0)   /* (an argument that costs: only evaluated while recording) */
#else
#define TR(id, arg) ((void)0)
#define TRX(id, expr) ((void)0)
#endif
#endif
