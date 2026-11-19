/* xtal.c -- FLL16M in bypass from the crystal while the read timer runs (module `xtal`; assembly: out/plock_patch.wxco / xtal_patch).
   xt_wxco(1) requests the 16 MHz clock through the clock driver's onoff API with our client at STATS + 112 and the spec at STATS + 128
   (state byte STATS + 92: 1 requested, 0 not, a negative error), xt_wxco(0) releases it; xt_wxon / xt_wxof sit on the read timer's start /
   stop calls. */
#include <stdint.h>
#include "stock.h"

#define R32(a) (*(volatile uint32_t *)(uintptr_t)(a))
#define R8(a)  (*(volatile uint8_t *)(uintptr_t)(a))
#define S8(o)  R8(XT_STATS + (o))
typedef int (*onoff_t)(uintptr_t dev, uintptr_t spec, uintptr_t cli);
extern uint32_t stock_rt_start(uint32_t, uint32_t, uint32_t, uint32_t);
extern void stock_rt_stop(void);

__attribute__((used)) void xt_wxco(uint32_t req)
{
    uintptr_t cli = XT_STATS + 112, spec = XT_STATS + 128;
    if (req == 1) {
        if (S8(92) == 1)
            return;
        R32(cli) = 0;
        R32(cli + 4) = 0;
        R32(cli + 12) = 0;
        R32(spec) = 0;
        R32(cli + 8) = 1;
        R32(spec + 4) = XT_ACC;
        int r = ((onoff_t)(uintptr_t)R32(R32(XT_DEV + 8) + XT_API_REQ))(XT_DEV, spec, cli);
        S8(92) = (uint8_t)(r < 0 ? r : 1);
    } else if (req == 0) {
        if (S8(92) != 1)
            return;
        ((onoff_t)(uintptr_t)R32(R32(XT_DEV + 8) + XT_API_REL))(XT_DEV, spec, cli);
        S8(92) = 0;
    }
}

__attribute__((used)) uint32_t xt_wxon(uint32_t a, uint32_t b, uint32_t c, uint32_t d)
{
    uint32_t r = stock_rt_start(a, b, c, d);
#ifdef MUT_XAUTO
    xt_wxco(2);
#else
    xt_wxco(1);
#endif
    return r;
}

__attribute__((used)) void xt_wxof(void)
{
    xt_wxco(0);
    [[clang::musttail]] return stock_rt_stop();
}
