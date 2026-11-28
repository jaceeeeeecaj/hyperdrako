/* trace_rec.c -- the trace's one recording function (plan/27, fw/motion/trace.h): in the RAM code with the radio functions. */
#include "trace.h"
#ifdef MOD_TRACE
__attribute__((used, noinline)) void tr_rec(u32 id, u32 arg)
{
    u32 pm;
    __asm__ volatile("mrs %0, primask\n cpsid i" : "=r"(pm) : : "memory");
    R32(TR_TIMER + 0x40) = 1;                              /* TASKS_CAPTURE[0] */
    u32 t = R32(TR_TIMER + 0x540), h = tr_head;
    u32 s = tr_state;
#if ON_WRAP
    if (tr_mask >> (id & 31) & 1)                          /* (left out at arm: the radio's per-slot events, so a capture spans more reads) */
        s = 0;
#endif
    if (s == TR_ON && h < TR_N) {
        tr_ring[2 * h] = t;
        tr_ring[2 * h + 1] = id | arg << 8;
        tr_head = h + 1;
        if (h + 1 == TR_N)
            tr_state = TR_FULL;
    }
#if ON_WRAP                                                  /* (the onset trigger's mode: the mouse with its MOTION probe only) */
    else if (s == TR_WAIT) {                               /* (the ring wraps; the head counts every event) */
        u32 k = h & (TR_N - 1);
        tr_ring[2 * k] = t;
        tr_ring[2 * k + 1] = id | arg << 8;
        tr_head = h + 1;
        if (h + 1 == tr_stop)
            tr_state = TR_FULL;
    }
#endif
    __asm__ volatile("msr primask, %0" : : "r"(pm) : "memory");
}

#if ON_WRAP
u32 tr_mask;
u8 tr_after;

__attribute__((used, noinline)) u32 tr_now(void)
{
    u32 pm;
    __asm__ volatile("mrs %0, primask\n cpsid i" : "=r"(pm) : : "memory");
    R32(TR_TIMER + 0x40) = 1;
    u32 t = R32(TR_TIMER + 0x540);
    __asm__ volatile("msr primask, %0" : : "r"(pm) : "memory");
    return t;
}
#endif
#endif
