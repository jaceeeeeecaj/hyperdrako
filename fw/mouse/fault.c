/* fault.c -- the global crash log (plan/34 step 2): every fault leaves a record in retained RAM and resets the mouse; two faults in a row
   each within FL_EARLY of boot (a boot loop) send it to the vendor bootloader instead, where `ko1` can flash it without SWD or the button combo.

   Entry points (nothing of this runs at start-up or in normal operation; only when something has already gone fatally wrong):
     fl_vec    vectors 3..7 (HardFault, MemManage, BusFault, UsageFault, SecureFault): in place of Zephyr's z_arm_fault (0x0E073629),
               whose end was the halt for ever
     fl_fatal  the call in k_sys_fatal_error_handler (0x0E08288C, stock: arch_system_halt): Zephyr's software fatal errors
               (k_oops / k_panic / asserts through SVC), r0 = reason, r1 = the exception frame
   Both leave the faulting stack at once (a fault can be a stack overflow): MSPLIM off, MSP = a private stack below the link mode's
   words, the MPU off (privileged default map: retained RAM and the private stack writable whatever the MPU had), interrupts off.
   Every read of the faulting context is range-checked (a wild SP must not fault in here: a fault in a fault handler locks the core up,
   and a lockup reset is not a software reset, which the boot selector needs for the bootloader magic).

   Record (retained RAM 0x2FC0FE00, 32 words; the previous one is moved to 0x2FC0FE80 first, so a boot loop keeps its first crash too):
     0 magic 'KFL1'   1 count (all faults since the record was cleared)   2 streak (early faults in a row: each less than FL_EARLY after boot; 0 = a later one)
     3 cause: the exception number (3..7) | 0x100 + Zephyr's reason for a software fatal error; bit 31: this one went to the bootloader
     4 PC  5 LR  6 xPSR  7 r0  8 r1  9 r2  10 r3  11 r12   (the stacked frame: 0 if it was not readable)
     12 the frame's address  13 EXC_RETURN (0 for a software fatal error)  14 CFSR  15 HFSR  16 MMFAR  17 BFAR  18 SFSR  19 SFAR
     20..27 r4..r11 at the fault   28, 29 the GRTC (1 us; restarts at every reset of the core, so: the uptime) low, high   30 MSP at entry
     31 checksum (sum of words 0..30 + FL_SUMK)
   Retained RAM survives every reset of the radio core and the bootloader (the selector uses only 0x2FC0FFF0..FFFF), not a power cut.
   Read with `work/ko1_dbg.py crash` (the debug peek); cleared / tested with the debug channel's 'F' (fw/mouse/settings_cmd.c). */
#include "../motion/m33.h"

#if !defined(FL_PRE_RESET) && defined(MOD_RESETINFO)
#define FL_PRE_RESET() (*(volatile unsigned int *)0x53013328u = 1u)   /* (2026-12-09, the mouse's watchdog NMI: cleared before every reset of ours, fw/motion rl_*) */
#endif
#ifdef MOD_RESETINFO
#define FL_STK_REC 0x2FC0FD00u                             /* (2026-12-09) the stack above the fault's frame: [0] 'KSW1' [1] its address [2..25] 24 words [26] checksum */
#endif
#define FL_REC    0x2FC0FE00u
#define FL_PREV   0x2FC0FE80u
#define FL_MAGIC  0x314C464Bu                              /* 'KFL1' */
#define FL_SUMK   0x5A5A5A5Au
#ifndef FL_STACK                                          /* (a build may move it: the receiver's is in retained RAM, fw/dongle/crashlog.c) */
#define FL_STACK  0x2302FF00u                              /* top of the private stack (0x2302FE00..0x2302FEFF; link mode's words above it) */
#define FL_STACK_S "0x2302FF00"                            /* (the same, for the entry's assembly) */
#endif
#define FL_EARLY  5000000u                                 /* us of uptime: a fault this soon after boot counts towards a loop */
#define FL_BOOTLD 2u                                       /* faults in a row -> the bootloader */
#define GRTC_CNT  0x5F99C770u                              /* GRTC SYSCOUNTER[5]: L, H (stock's own read: 0x0E078CE0) */
#define BL_MAGIC  0xA55AA55Au                              /* the boot selector's: 0x2FC0FFFC + a software reset -> the bootloader (plan/33) */
#define BL_WORD   0x2FC0FFFCu

static int ram_ok(u32 p, u32 n)                            /* [p, p + n) word-aligned in the radio core's RAM */
{
    return !(p & 3) && p >= 0x23000000u && p + n <= 0x23040000u && p + n > p;
}

static u32 rec_sum(volatile u32 *r)
{
    u32 s = FL_SUMK;
    for (int k = 0; k < 31; k++)
        s += r[k];
    return s;
}

static void grtc(u32 *lo, u32 *hi)
{
    u32 l = 0, h = 0;
    for (int k = 0; k < 8; k++) {                          /* (H bits 30, 31: busy / overflow, as stock retries) */
        l = R32(GRTC_CNT); h = R32(GRTC_CNT + 4);
        if (!(h & 0xC0000000u))
            break;
    }
    *lo = l; *hi = h & 0xFFFFFu;
}

__attribute__((noreturn, used)) void fl_record(u32 frame, u32 exc, const u32 *hi_regs, u32 cause, u32 msp)
{
    volatile u32 *r = (volatile u32 *)(uintptr_t)FL_REC, *pv = (volatile u32 *)(uintptr_t)FL_PREV;
    int valid = r[0] == FL_MAGIC && r[31] == rec_sum(r);
    u32 count = valid ? r[1] : 0, streak = valid ? r[2] : 0;
    u32 lo, hi;
    grtc(&lo, &hi);
    if (valid)
        for (int k = 0; k < 32; k++)
            pv[k] = r[k];
    u64 now = (u64)hi << 32 | lo;                          /* (measured on the device 2026-11-30: 1 MHz, back to 0 at every reset) */
    streak = now < FL_EARLY ? streak + 1 : 0;              /* (a counter that does not run reads 0: early) */
    u32 w[32];
    for (int k = 0; k < 32; k++)
        w[k] = 0;
    w[0] = FL_MAGIC; w[1] = count + 1; w[2] = streak; w[3] = cause;
    if (ram_ok(frame, 32)) {
        volatile u32 *f = (volatile u32 *)(uintptr_t)frame;
        w[4] = f[6]; w[5] = f[5]; w[6] = f[7];
        for (int k = 0; k < 5; k++)
            w[7 + k] = f[k];
    }
    w[12] = frame; w[13] = exc;
    w[14] = R32(0xE000ED28u); w[15] = R32(0xE000ED2Cu); w[16] = R32(0xE000ED34u); w[17] = R32(0xE000ED38u);
    w[18] = R32(0xE000EDE4u); w[19] = R32(0xE000EDE8u);
    if (hi_regs)
        for (int k = 0; k < 8; k++)
            w[20 + k] = hi_regs[k];
    w[28] = lo; w[29] = hi; w[30] = msp;
    int boot = streak >= FL_BOOTLD;
    if (boot)
        w[3] |= 0x80000000u;
    for (int k = 0; k < 31; k++)
        r[k] = w[k];
    r[31] = rec_sum(r);
#ifdef FL_STK_REC
    {                                                      /* the caller's stack: above the frame (8 words, 26 with the FP context: EXC_RETURN bit 4 clear) */
        volatile u32 *sw = (volatile u32 *)(uintptr_t)FL_STK_REC;
        u32 base = frame + (exc && !(exc & 0x10u) ? 104u : 32u), sum = FL_SUMK;
        sw[0] = 0x3157534Bu; sw[1] = base;
        for (int k = 0; k < 24; k++) {
            u32 v = ram_ok(base + 4u * (u32)k, 4) ? R32(base + 4u * (u32)k) : 0xDEADDEADu;
            sw[2 + k] = v;
        }
        for (int k = 0; k < 26; k++)
            sum += sw[k];
        sw[26] = sum;
    }
#endif
    if (boot)
        R32(BL_WORD) = BL_MAGIC;
#ifdef FL_PRE_RESET
    FL_PRE_RESET();                                        /* (a build's own step before the reset: the receiver's clears its watchdog NMI, fw/dongle/crashlog.c) */
#endif
    __asm__ volatile("dsb sy" ::: "memory");
    R32(0xE000ED0Cu) = 0x05FA0004u | (R32(0xE000ED0Cu) & 0x700u);  /* SYSRESETREQ, as the firmware's own NVIC_SystemReset (0x0E074370) */
    __asm__ volatile("dsb sy" ::: "memory");
    for (;;)
        ;
}

/* the common entry: r0 = the frame, r1 = EXC_RETURN or 0, r3 = cause; off the faulting stack before anything else.
   r4..r11 are pushed on the private stack and passed by address; the entry MSP goes as the fifth argument. */
#define FL_ENTRY \
    "cpsid i\n\t" \
    "mov r12, #0\n\t" \
    "msr msplim, r12\n\t"              /* (the private stack is not under the interrupt stack's limit) */ \
    "ldr r2, =0xE000ED94\n\t" \
    "str r12, [r2]\n\t"                /* MPU_CTRL = 0 */ \
    "dsb sy\n\t" "isb sy\n\t" \
    "mrs r12, msp\n\t" \
    "ldr r2, =" FL_STACK_S "\n\t" \
    "mov sp, r2\n\t" \
    "push {r4-r11}\n\t" \
    "mov r2, sp\n\t"                   /* the third argument: r4..r11 */ \
    "sub sp, #8\n\t"                   /* (8-byte aligned at the call) */ \
    "str r12, [sp]\n\t"                /* the fifth argument: the entry MSP */ \
    "bl fl_record\n\t"

/* vectors 3..7: entered with LR = EXC_RETURN; the frame is on PSP or MSP by its bit 2. The cause: IPSR. */
__attribute__((naked, noreturn, used)) void fl_vec(void)
{
    __asm__ volatile(
        "tst lr, #4\n\t"
        "ite eq\n\t"
        "mrseq r0, msp\n\t"
        "mrsne r0, psp\n\t"
        "mov r1, lr\n\t"
        "mrs r3, ipsr\n\t"
        FL_ENTRY
        ".ltorg");
}

/* k_sys_fatal_error_handler's first call: r0 = Zephyr's reason, r1 = the exception frame (a basic frame first) */
__attribute__((naked, noreturn, used)) void fl_fatal(void)
{
    __asm__ volatile(
        "add r3, r0, #0x100\n\t"
        "mov r0, r1\n\t"
        "movs r1, #0\n\t"
        FL_ENTRY
        ".ltorg");
}

/* the debug channel's 'F' (fw/mouse/settings_cmd.c): [8] 1 clear the record (both slots), 2 a UsageFault (undefined instruction),
   3 a BusFault (a read of IronSide's MRAM, which faults on every read), 4 a fault on a wild stack (PSP = 0x10 then an undefined
   instruction: below PSPLIM, so STKOF: the frame is not stacked, the record's frame words are stale), 5 a software fatal error (Zephyr's kernel panic through SVC). Reply [6] 'F', [7] [8]. */
void fl_cmd(volatile u8 *p)
{
    u32 op = p[8];
    p[6] = 0x46; p[7] = (u8)op;
    if (op == 1) {
        for (int k = 0; k < 32; k++) {
            R32(FL_REC + 4 * k) = 0; R32(FL_PREV + 4 * k) = 0;
#ifdef FL_STK_REC
            R32(FL_STK_REC + 4 * k) = 0;                   /* (and the stack words, the reboot log, the watchdog's hang record) */
            if (k < 19) R32(0x2FC0FC00u + 4 * k) = 0;
            if (k < 4) R32(0x2FC0FCE0u + 4 * k) = 0;
#endif
        }
        return;
    }
    if (op == 2)
        __asm__ volatile("udf #0x46");
    if (op == 3)
        (void)R32(0x0E000000u);
    if (op == 4)
        __asm__ volatile("movs r0, #0x10\n\tmsr psp, r0\n\tisb sy\n\tudf #0x47" ::: "r0", "memory");
    if (op == 5)
        __asm__ volatile("movs r0, #4\n\tsvc #2" ::: "r0", "memory");
    if (op == 6) {                                         /* a hang, not a fault (plan/36's test): the protocol thread spins [9] seconds (0: for ever), interrupts on.
                                                              Every later request through the vendor channel goes unanswered; the USB interrupt's channel
                                                              (fw/mouse/usbdbg.c) still answers, and its reset ends it */
        u32 lo, hi, s = p[9];
        grtc(&lo, &hi);
        unsigned long long end = ((unsigned long long)hi << 32 | lo) + (unsigned long long)s * 1000000u, now;
        do {
            grtc(&lo, &hi); now = (unsigned long long)hi << 32 | lo;
        } while (!s || now < end);
        return;
    }
    p[7] = 0xEE;                                           /* (an op that does not exist, or a fault that did not happen) */
}
