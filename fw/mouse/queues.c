/* queues.c -- 0x0E0725C0: set up radio queue i (head block: +0 full, +1 empty, +2 head, +3 tail, +4 entries, +5 entry size, +6 data). Motion is queue 2. */
#include "../motion/m33.h"
#ifndef MOTION_QUEUE_DEPTH
#define MOTION_QUEUE_DEPTH 8                               /* stock; module motion-queue: 1..8 */
#endif
__attribute__((used)) void radio_queue_init(u32 i)
{
    volatile u8 *q = (volatile u8 *)(uintptr_t)(0x2300B4E9 + 0x12Au * i);
    q[1] = 1;
    q[3] = 0;
    q[2] = 0;
    q[0] = 0;
    q[4] = i == 2 ? MOTION_QUEUE_DEPTH : 24;
    q[5] = 12;
    ((struct un32 *)(uintptr_t)(q + 6))->v = (u32)(uintptr_t)(q + 10);
}
