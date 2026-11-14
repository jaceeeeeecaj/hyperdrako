/* The baked watch face (battery % large, battery bar, DPI; the scrolling zigzag of the first build was removed at the user's request, 2026-11-14), shared by the engine builds that draw it (engine.c: `face`, host.c: the
 * `display` engine when the host is not driving the screen). Header-only: each build is one translation unit.
 * Values: the stock screen state struct 0x2F001BB2, which the stock unpack (0x0E03C26C) fills from the radio core's status block. Not the block itself:
 * the unpack clears its tag byte after reading it (0x0E03C3F6). */
#ifndef FACE_H
#define FACE_H
#include "draw.h"

#define STATE       0x2F001BB2u                        /* stock screen state (.bss, zero at boot): +6 battery %, +0xA DPI (halfword) */
#define BATTERY     (*(volatile uint8_t *)(STATE + 6))
#define DPI         (*(volatile uint16_t *)(STATE + 0xA))

static void render_face(uint32_t frame)
{
    (void)frame;
    for (int i = 0; i < 1024; i++)
        FB[i] = 0;

    uint32_t battery = BATTERY;
    uint32_t dpi = DPI;
    if (dpi == 0) {                          /* no status unpacked since boot (a real mouse never reports DPI 0): dashes */
        fill(34, 32, 20, 4);
        fill(70, 32, 20, 4);
        return;
    }
    if (battery > 100)
        battery = 100;

    /* big battery number + percent sign, centred together above the bar (a digit is 20 x 25 px, the sign 6 px after a 4 px gap, bottoms aligned) */
    int width = (battery >= 100 ? 60 : battery >= 10 ? 40 : 20) + 10;
    int end = (128 - width) / 2 + width - 10;
    number(battery, end, 12, 5);
    glyph(PERCENT, end + 4, 27, 2);

    /* battery bar with outline (inside the left margin), and the DPI */
    fill(X0, 52, 82, 1);
    fill(X0, 61, 82, 1);
    fill(X0, 52, 1, 10);
    fill(X0 + 81, 52, 1, 10);
    fill(X0 + 2, 54, (int)(battery * 78 / 100), 6);
    number(dpi, 128, 52, 2);
}

#endif
