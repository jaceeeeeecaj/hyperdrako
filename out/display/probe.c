/* Dock display engine, hardware probe build (AGENT_TASK_dongle_display.md, gates A1 / A2 / C1). Same hooks and entry table as engine.c.
 *
 * One flash answers three questions, shown live on the dock screen:
 *   A  arena: the libc malloc arena that nothing allocates from (R3/R4). At the first frame ARENA_LO..ARENA_HI is filled with an address pattern; every frame
 *      re-checks SCAN_WORDS of it (a full pass about every 5 s) and counts words that changed (then restores them, so each later change counts again).
 *   M  mailbox candidate: the rad->app icbmsg blocks 20..31, MBOX..MBOX+512 (the region the host API would use, same direction as the vendor's status block).
 *      Snapshot at the first frame; every frame compares (after the stock cache invalidate) and counts changed words (snapshot updated, so each change counts once).
 *   P  completed arena passes; F frames / 20 (a heartbeat, ~1 per second).
 * A and M must stay 0 over a day of normal use (links, sleeps, dock buttons, mouse off/on). A1 is answered by the flash itself: display_patch.py puts an inert
 * 32 KiB tail behind this image's page, and `ko1 fw verify` reads it back.
 * RAM: the probe's state and snapshot at PS / SNAP, just above the tested range (also arena).
 */
#include <stdint.h>
#include "draw.h"

#define SCREEN_OFF  (*(volatile uint8_t *)0x2F003D05)
#define FRAME_CALLS 50u
#define ARENA_LO    0x2F010000u
#define ARENA_HI    0x2F06F000u
#define SNAP        ((volatile uint32_t *)0x2F06F000)  /* 512 B */
#define PS          ((volatile uint32_t *)0x2F06F800)  /* [0] magic [1] calls [2] arena changes [3] mailbox changes [4] scan word index [5] passes */
#define MBOX        ((volatile uint32_t *)0x2F0BFE00)
#define MBOX_WORDS  128u
#define SCAN_WORDS  1024u
#define MAGIC       0x50524F42u

extern int32_t stock_k_sleep(uint32_t lo, uint32_t hi);
extern void stock_blit(uint32_t x, uint32_t y, const uint8_t *bm, uint32_t w, uint32_t h, uint32_t color);
extern void stock_dcache_invalidate(volatile void *p, uint32_t n);

static const uint8_t LETTERS[4][3] = {{0x1e, 0x05, 0x1e}, {0x1f, 0x02, 0x1f}, {0x1f, 0x05, 0x07}, {0x1f, 0x05, 0x01}};   /* A M P F */

static uint32_t pattern(uint32_t addr) { return addr ^ 0xA5C3965Au; }

static void start(void)
{
    for (uint32_t a = ARENA_LO; a < ARENA_HI; a += 4)
        *(volatile uint32_t *)a = pattern(a);
    stock_dcache_invalidate(MBOX, MBOX_WORDS * 4);
    for (uint32_t i = 0; i < MBOX_WORDS; i++)
        SNAP[i] = MBOX[i];
    PS[1] = PS[2] = PS[3] = PS[4] = PS[5] = 0;        /* PS[1] too: the arena is not cleared at boot (the first probe on the dongle showed F from garbage) */
    PS[0] = MAGIC;
}

static void step(void)
{
    uint32_t idx = PS[4], n = (ARENA_HI - ARENA_LO) / 4;
    for (uint32_t k = 0; k < SCAN_WORDS; k++, idx++) {
        if (idx == n) {
            idx = 0;
            PS[5]++;
        }
        uint32_t a = ARENA_LO + idx * 4;
        if (*(volatile uint32_t *)a != pattern(a)) {
            PS[2]++;
            *(volatile uint32_t *)a = pattern(a);
        }
    }
    PS[4] = idx;
    stock_dcache_invalidate(MBOX, MBOX_WORDS * 4);
    for (uint32_t i = 0; i < MBOX_WORDS; i++) {
        uint32_t v = MBOX[i];
        if (v != SNAP[i]) {
            PS[3]++;
            SNAP[i] = v;
        }
    }
}

static void render(uint32_t frame)
{
    for (int i = 0; i < 1024; i++)
        FB[i] = 0;
    uint32_t v[4] = {PS[2], PS[3], PS[5], frame / 20};
    for (int r = 0; r < 4; r++) {
        glyph(LETTERS[r], X0, 2 + r * 16, 2);
        number(v[r], 126, 2 + r * 16, 2);
    }
}

int32_t engine_idle(uint32_t lo, uint32_t hi)
{
    uint32_t n = PS[1] + 1;
    PS[1] = n;
    if (n % FRAME_CALLS == 0) {
        if (PS[0] != MAGIC)
            start();
        step();
        if (!SCREEN_OFF) {
            render(n / FRAME_CALLS);
            stock_blit(0, 0, FB, 0, 0, 0);
        }
    }
    return stock_k_sleep(lo, hi);
}

void engine_redraw(uint32_t mode, uint32_t a, uint32_t b, uint32_t c)
{
    (void)mode; (void)a; (void)b; (void)c;
}

__attribute__((section(".entries"), used)) void *const engine_entries[2] = {(void *)engine_idle, (void *)engine_redraw};
