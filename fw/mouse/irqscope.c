/* irqscope.c -- plan/56 irqscope v2 (trace builds only): every external interrupt's entry and exit in the trace's ring, while armed.

   Arm (fw/mouse/trace.c, [10] bit 4) copies the vector table to RAM, points every external interrupt's entry (exception 16 and up) at iq_wrap,
   and moves VTOR there; stop (op 3) or an arm without the bit moves VTOR back. Nothing at start-up: the table in MRAM is never changed and is the
   lookup of the real handlers. The system exceptions (0..15: faults, SVC, PendSV, SysTick) stay direct: PendSV switches threads through its
   EXC_RETURN in LR, which a wrapping call would replace.

   iq_wrap runs in the interrupted handler's own exception (IPSR unchanged, so Zephyr's _isr_wrapper still finds its IRQ), records TR_IRQIN,
   calls the real handler as a function (a Cortex-M handler is one; its LR is then ours, so `bx lr` comes back here), records TR_IRQOUT and
   returns with the EXC_RETURN it saved. Cost per interrupt: two trace points (~0.7 us each, measured by the trace's calibration) and ~10
   instructions; zero-latency interrupts (the slot timer, the radio) are wrapped too, so their timing moves by that much while it records. */
#include "../motion/trace.h"
#ifdef MOD_TRACE
#define IQ_N 512u                                          /* (entries copied: the table has 16 + 471; 512 = 2 KB, VTOR's alignment) */
static u32 iq_vt[IQ_N] __attribute__((aligned(2048)));
__attribute__((used)) volatile u32 iq_orig;                /* (the table in MRAM, set once at the first arm and kept: a wrapper in flight reads it) */
static volatile u8 iq_live;

__attribute__((naked, used)) void iq_wrap(void)
{
    __asm__ volatile(
        "push {r4, lr}\n\t"
        "mrs r4, ipsr\n\t"
        "movs r0, #27\n\t" "mov r1, r4\n\t" "ldr r3, =tr_rec\n\t" "blx r3\n\t"          /* TR_IRQIN */
        "ldr r0, =iq_orig\n\t" "ldr r0, [r0]\n\t" "ldr r0, [r0, r4, lsl #2]\n\t" "blx r0\n\t"   /* the real handler */
        "movs r0, #28\n\t" "mov r1, r4\n\t" "ldr r3, =tr_rec\n\t" "blx r3\n\t"          /* TR_IRQOUT */
        "pop {r4, pc}\n\t"
        ".ltorg");
}

void iq_on(void)
{
    if (iq_live) return;
    u32 o = iq_orig ? iq_orig : R32(0xE000ED08u);          /* (VTOR: the image's table) */
    for (u32 k = 0; k < IQ_N; k++)
        iq_vt[k] = k < 16 ? R32(o + 4 * k) : (u32)(uintptr_t)iq_wrap;
    u32 pm;
    __asm__ volatile("mrs %0, primask\n cpsid i" : "=r"(pm) : : "memory");
    iq_orig = o;
    __asm__ volatile("dsb" : : : "memory");
    R32(0xE000ED08u) = (u32)(uintptr_t)iq_vt;
    __asm__ volatile("dsb\n isb" : : : "memory");
    iq_live = 1;
    __asm__ volatile("msr primask, %0" : : "r"(pm) : "memory");
}

void iq_off(void)
{
    if (!iq_live) return;
    u32 pm;
    __asm__ volatile("mrs %0, primask\n cpsid i" : "=r"(pm) : : "memory");
    R32(0xE000ED08u) = iq_orig;
    __asm__ volatile("dsb\n isb" : : : "memory");
    iq_live = 0;
    __asm__ volatile("msr primask, %0" : : "r"(pm) : "memory");
}
#endif
