/* anti_slam.c -- the landing window and the real-lift test (module `anti-slam`, WLND / WLFT; its part of the click core's change path is in
   click_core.c). WLND ends the lift-off thread's landing branch: after a real lift it opens the window (AS_HOLD) and waits for it on the thread's
   own semaphore (a new lift wakes it early: the token goes back, the window closes, AS_REAL stays), then runs the profile loader as stock does.
   WLFT runs the lift branch's setter, then waits anti-slam.minlift: a timeout is a real lift (AS_REAL = 1). */
#include <stdint.h>
#include "stock.h"

#define R8(a) (*(volatile uint8_t *)(uintptr_t)(a))
extern int stock_sem_take(uintptr_t sem, int64_t ticks);
extern void stock_sem_give2(uintptr_t sem);
extern void stock_loader(void);
extern void stock_setter(uint32_t, uint32_t, uint32_t, uint32_t);

__attribute__((used)) void as_wlnd(void)
{
#ifndef MUT_REAL
    if (R8(AS_REAL) == 0)
        goto load;
#endif
    R8(AS_HOLD) = 1;
#ifdef AS_WCNT
    if (R8(AS_WCNT) != 0xFF)                            /* (stats, with buttons: windows opened) */
        R8(AS_WCNT) = (uint8_t)(R8(AS_WCNT) + 1);
#endif
    if (stock_sem_take(AS_SEM, AS_TICKS) == 0) {        /* a new lift during the window: the token back for the thread's loop */
        R8(AS_HOLD) = 0;
#ifndef MUT_REGIVE
        stock_sem_give2(AS_SEM);
#endif
        return;
    }
#ifndef MUT_CLEAR
    R8(AS_HOLD) = 0;
#endif
    R8(AS_REAL) = 0;
load: __attribute__((unused));
    [[clang::musttail]] return stock_loader();
}

__attribute__((used)) void as_wlft(uint32_t a, uint32_t b, uint32_t c, uint32_t d)
{
    stock_setter(a, b, c, d);
#if AS_MINLIFT
    if (stock_sem_take(AS_SEM, AS_MTICKS) == 0) {       /* landed again first: flutter, the token back */
#ifndef MUT_FLUTTER
        stock_sem_give2(AS_SEM);
        return;
#endif
    }
#endif
    R8(AS_REAL) = 1;
}
