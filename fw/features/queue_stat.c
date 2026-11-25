/* queue_stat.c -- module queuestat (diagnostic): the radio's motion queue at every sensor read, after the motion callback put its report (module path's
   per-read hook, SPI end interrupt). Counters (u16, wrapping; the host takes differences of two readings):
     QS + 0..17   reads that found k reports waiting, k = 0..8 (the one just put included)
     QS + 18      reads with motion whose motion is still in stock's accumulators afterwards (the queue refused it: it merges into the next)
     QS + 20      reads with motion
   Waiting reports are sent one a slot (125 us at 8 kHz), so k is the queue's share of the newest report's age.
   The slot interrupt (level 0) can take a report between the loads: one count off by one, nothing written back to the queue.
   Reader: GET 0x96, request length 15, [7] = page 0 / 1 -> length 16, [6] 'Q', [7] page, [8..19] = 12 bytes of the counters (page 1: 10, then the capacity, 0). */
#include <stdint.h>
#define R16(a) (*(volatile uint16_t *)(uintptr_t)(a))
#define R8(a)  (*(volatile uint8_t *)(uintptr_t)(a))

__attribute__((used)) void queue_stat(void)
{
    volatile uint8_t *q = (volatile uint8_t *)(uintptr_t)QS_Q;             /* +0 full, +1 empty, +2 head, +3 tail, +4 capacity */
    volatile uint16_t *c = (volatile uint16_t *)(uintptr_t)QS;
    __asm__("" : "+r"(q), "+r"(c));
    uint32_t n = q[4];
    if (!q[0]) {
        uint32_t h = q[2], t = q[3];
        n = q[1] ? 0 : h >= t ? h - t : h + n - t;
    }
#ifdef MUT_COUNT
    n += 1;
#endif
    if (n <= 8)
        c[n] = (uint16_t)(c[n] + 1);
    if (R8(QS_SAMPLE)) {
        c[10] = (uint16_t)(c[10] + 1);
#ifndef MUT_REFUSED
        if (R16(QS_ACC) | R16(QS_ACC + 2))
            c[9] = (uint16_t)(c[9] + 1);
#endif
    }
}

#ifdef QS_READER
__attribute__((used)) int queue_stat_get(uint8_t *pkt)
{
    if (pkt[3] != 15)
        return -1;
    uint32_t page = pkt[7];
    if (page > 1)
        return -1;
    pkt[6] = 'Q';
    for (uint32_t i = 0; i < 12; i++)
        pkt[8 + i] = page && i >= 10 ? (i == 10 ? R8(QS_Q + 4) : 0) : R8(QS + 12 * page + i);
    return 16;
}
#endif
