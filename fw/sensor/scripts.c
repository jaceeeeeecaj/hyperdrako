/* scripts.c -- the PAW3950's set-up scripts (stock 0x0E08335C .. 0x0E084CA3): register writes in order, as tables. The calls, their order and the written
   values are stock's; a module's value comes in through SV (src/sensor.py). */
#include <stdint.h>
typedef uint8_t u8;
typedef uint32_t u32;
struct op { u8 reg, val; };
#define W_END   0xFF
#define W_DELAY 0xFE                                       /* x 100 us */
#define W_READ  0xFD                                       /* read register val, kept */
#define W_BACK  0xFC                                       /* the kept byte & the next row's reg | its val -> register val */
#include "overrides.h"
#include "scripts.h"
extern void S_0x0E06BDB8(u32 reg, u32 val);                /* write */
extern void S_0x0E06BE28(u32 reg, u8 *val);                /* read */
extern void S_0x0E082800(u32 us);                          /* busy wait */

static void run(const struct op *p)
{
    u8 v = 0;
    for (; p->reg != W_END; p++) {
        if (p->reg < 0x80)
            S_0x0E06BDB8(p->reg, p->val);
        else if (p->reg == W_DELAY)
            S_0x0E082800(p->val * 100u);
        else if (p->reg == W_READ)
            S_0x0E06BE28(p->val, &v);
        else {
            u32 r = p->val;
            p++;
            S_0x0E06BDB8(r, (v & p->reg) | p->val);
        }
    }
}
#define SCRIPT(n) void sensor_##n(void) { run(script_##n); }
SCRIPT(startup) SCRIPT(mode_b) SCRIPT(mode_c) SCRIPT(mode_d) SCRIPT(copy1) SCRIPT(copy2) SCRIPT(copy3)
