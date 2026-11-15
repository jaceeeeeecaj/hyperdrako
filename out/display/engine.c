/* Dock display engine, first build: one baked watch face (AGENT_TASK_dongle_display.md, stage A).
 *
 * Runs only in the Cpuapp's lcd_app thread. Two hooks (out/display_patch.py):
 *   engine_idle   replaces lcd_app's `bl k_sleep(1 ms)` (0x0E03BFAA): every FRAME_CALLS passes it renders a frame, then sleeps as stock did.
 *   engine_redraw replaces lcd_app's three `bl redraw` (0x0E03BF9E / C6 / DC): the face owns the screen, so the stock layout is not drawn.
 * Values come from the stock screen state struct 0x2F001BB2, which the stock unpack (0x0E03C26C) fills from the radio core's status block; nothing new is
 * sent or received. Not the block itself: the unpack clears its tag byte after reading it (0x0E03C3F6), so a second reader almost never sees it valid.
 * RAM: the framebuffer (stock) and one word at ST_CALLS in the unused libc malloc arena (R3/R4).
 * No interrupts, no locks, no waits beyond the stock k_sleep.
 */
#include <stdint.h>

#define SCREEN_OFF  (*(volatile uint8_t *)0x2F003D05)  /* set by the stock enter_sleep, cleared by display_on */
#define ST_CALLS    (*(volatile uint32_t *)0x2F040000) /* pass counter; any start value is fine */
#define FRAME_CALLS 50u                                /* ~1 ms per lcd_app pass -> about 20 frames per second */

extern int32_t stock_k_sleep(uint32_t lo, uint32_t hi);
extern void stock_blit(uint32_t x, uint32_t y, const uint8_t *bm, uint32_t w, uint32_t h, uint32_t color);

#include "face.h"

int32_t engine_idle(uint32_t lo, uint32_t hi)
{
    uint32_t n = ST_CALLS + 1;
    ST_CALLS = n;
    if (n % FRAME_CALLS == 0 && !SCREEN_OFF) {
        render_face(n / FRAME_CALLS);
        stock_blit(0, 0, FB, 0, 0, 0);       /* height 0: only the stock flush of all 8 pages runs */
    }
    return stock_k_sleep(lo, hi);
}

void engine_redraw(uint32_t mode, uint32_t a, uint32_t b, uint32_t c)
{
    (void)mode; (void)a; (void)b; (void)c;   /* the face owns the screen */
}

/* entry table at the start of the blob: the patch tool reads the hook targets from here */
__attribute__((section(".entries"), used)) void *const engine_entries[2] = {(void *)engine_idle, (void *)engine_redraw};
