/* path.c -- the direct motion path (module `path`; assembly: out/plock_patch.wpth / modbuild Path.functions).
   In place of the decode op's `b.w k_sem_give` (r0 = the semaphore): wireless with a motion callback registered, the callback runs here on the
   sample (from the SPI end interrupt, no thread hop), then the per-read hook of the selected module (eager-wake, eager-busy, pin-poll); returns
   the semaphore pointer, as the assembly did. Otherwise the stock path: k_sem_give(sem). */
#include <stdint.h>
#include "stock.h"

#define R32(a) (*(volatile uint32_t *)(uintptr_t)(a))
typedef void (*cb_t)(void *);
extern uintptr_t stock_sem_give(void *sem);
extern int stock_transport(void);
#if PATH_HOOK
extern void path_hook(void);
#endif

__attribute__((used)) uintptr_t path_wpth(void *sem)
{
    cb_t cb = (cb_t)(uintptr_t)R32(PATH_CBPTR);
    if (cb) {
#ifndef MUT_WIRED
        if (stock_transport() == 1)
#endif
        {
#if !PATH_HOOK
            cb = (cb_t)(uintptr_t)R32(PATH_CBPTR);     /* (the assembly loads it again after the transport call) */
#endif
            cb((void *)PATH_SAMPLE);
#if PATH_HOOK
            path_hook();
#endif
            return (uintptr_t)sem;
        }
    }
    [[clang::musttail]] return stock_sem_give(sem);
}
