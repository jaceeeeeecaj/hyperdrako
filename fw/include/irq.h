/* irq.h -- interrupt masking, as CMSIS's __disable_irq / __set_PRIMASK: the one thing C cannot say (cpsid i has no builtin). Two intrinsics, no
   logic. (clang's __builtin_arm_wsr("primask", 1) compiles to `msr primask, rN` instead of `cpsid i`, which the emulator the checks run on
   resumes 4 bytes off after a later msr primask + pop.w: 2026-11-19, the GPIOTE vector check; on the chip both are equivalent.) */
#pragma once
#include <stdint.h>

static inline uint32_t irq_save(void)
{
    uint32_t p;
    __asm__ volatile("mrs %0, primask\n\tcpsid i" : "=r"(p) : : "memory");
    return p;
}

static inline void irq_restore(uint32_t p)
{
    __asm__ volatile("msr primask, %0" : : "r"(p) : "memory");
}
