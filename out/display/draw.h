/* Drawing helpers shared by the display engine builds (engine.c: the face, probe.c: the hardware probe). Header-only: each build is one translation unit. */
#ifndef DRAW_H
#define DRAW_H
#include <stdint.h>

#define FB ((uint8_t *)0x2F001BE2)                     /* stock framebuffer: 8 pages x 128 columns, LSB = top row of the page */
#define X0 8                                           /* left margin: the dock's window hides the first few columns (seen on the dongle, 2026-11-14);
                                                          the stock layout never draws left of x = 8 either (geometry table 0x0E044D48) */

/* 3x5 digits, one byte per column, bit 0 = top */
static const uint8_t DIGITS[10][3] = {
    {0x1f, 0x11, 0x1f}, {0x12, 0x1f, 0x10}, {0x1d, 0x15, 0x17}, {0x11, 0x15, 0x1f}, {0x07, 0x04, 0x1f},
    {0x17, 0x15, 0x1d}, {0x1f, 0x15, 0x1d}, {0x01, 0x01, 0x1f}, {0x1f, 0x15, 0x1f}, {0x17, 0x15, 0x1f},
};
__attribute__((unused)) static const uint8_t PERCENT[3] = {0x19, 0x04, 0x13};

static void fill(int x, int y, int w, int h)
{
    for (int yy = y; yy < y + h; yy++)
        for (int xx = x; xx < x + w; xx++)
            if ((unsigned)xx < 128 && (unsigned)yy < 64)
                FB[(yy >> 3) * 128 + xx] |= (uint8_t)(1u << (yy & 7));
}

static void glyph(const uint8_t *g, int x, int y, int s)
{
    for (int c = 0; c < 3; c++)
        for (int r = 0; r < 5; r++)
            if (g[c] >> r & 1)
                fill(x + c * s, y + r * s, s, s);
}

/* draws v right-aligned so that its last digit ends at x_end; returns the left edge */
__attribute__((unused)) static int number(uint32_t v, int x_end, int y, int s)
{
    int x = x_end;
    do {
        x -= 4 * s;
        glyph(DIGITS[v % 10], x + s, y, s);
        v /= 10;
    } while (v);
    return x;
}

#endif
