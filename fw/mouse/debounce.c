/* debounce.c -- 0x0E06A86C: the active profile's button timing into the button engine (0x2300AA96 + 1..6), run when a profile loads and when the mouse lands.
   A fixed value (module debounce-fixed) replaces the profile's. */
#include "../motion/m33.h"
#ifdef DB_PRE
#define PRE DB_PRE
#else
#define PRE p[7]
#endif
#ifdef DB_POST
#define POST DB_POST
#else
#define POST p[8]
#endif
#ifdef DB_PLOCK
#define PLOCK DB_PLOCK
#else
#define PLOCK p[9]
#endif
#ifdef DB_RELOCK
#define RELOCK DB_RELOCK
#else
#define RELOCK p[10]
#endif
__attribute__((used)) void button_timing_load(void)
{
    volatile u8 *b = (volatile u8 *)0x230064F0, *t = (volatile u8 *)0x2300AA96;
    volatile u8 *p = b + 0xD6u * b[4];
    t[1] = PRE;
    t[2] = POST;
    t[3] = PLOCK;
    t[4] = RELOCK;
    t[5] = p[11];
    t[6] = p[12];
}
