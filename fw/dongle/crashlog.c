/* crashlog.c -- the receiver's crash log and boot-loop exit (plan/48): the mouse's fw/mouse/fault.c as is, on the radio core of the receiver.
   Every fault (vectors 3..7) and every Zephyr fatal error (k_sys_fatal_error_handler's call at 0x0E0C26C4; stock: arch_system_halt, a halt
   for ever with the receiver dead until it is unplugged) leaves a 32-word record in retained RAM (0x2FC0FE00, the one before at 0x2FC0FE80)
   and resets the radio core; two faults in a row each within 5 s of boot also write the boot selector's magic, so the reset starts the
   vendor bootloader (USB 373E:B06B), where `ko1` flashes the receiver without SWD.
   Nothing here runs at start-up or in normal operation: only after something has already failed, and the command below.

   The private stack the handler moves to at once is in retained RAM, below the record (0x2FC0FD00..0x2FC0FDFF): the receiver's own RAM above
   stock's (0x23028000..) is the modules' and the trace's. Stock uses 0x2FC0FFF8 (the selector's boot counter, cleared at start) and
   0x2FC0FFFC (the bootloader magic) there; the selector 0x2FC0FFF0..0x2FC0FFFF (read over SWD, 2026-12-06).

   Group 6 cmd 0x7E: [6] op, [7] argument -> [6] 'F', [7]:
     op 0  page [7] (0..7): [8..40) = 32 bytes of the two records (0x2FC0FE00 + 32 * page)
     op 7  a hang under the kernel's lock (the watchdog's record: plan/50)
     op 1  clear both records          op 2..6  the mouse's tests (fw/mouse/fault.c fl_cmd): 2 UsageFault, 3 BusFault, 4 wild stack,
                                                5 kernel panic, 6 hang the protocol thread [7] seconds (0: for ever)
     [7] = 0xEE: an op that does not exist, or a test that did not fault.

   The reboot log (plan/49): stock's own software resets (its three inlined NVIC_SystemReset copies, 0x0E0B2288 / 0x0E0B36F0 / 0x0E0B63F8, and
   0x0E0B4E68, the reset under the interrupt lock) wrapped: each records which, its caller (LR), the uptime and a count into retained RAM
   (0x2FC0FC00, 8 words: magic 'KRB1', count, which, LR, uptime low / high, the reset reason register, 0), then resets as before. Pages 8 (cmd 0x7E op 0). */
#define FL_STACK   0x2FC0FE00u
#define FL_STACK_S "0x2FC0FE00"
#define FL_PRE_RESET() (*(volatile unsigned int *)0x53013328u = 1u)   /* (plan/50: WDT010 NMIENCLR before any reset of ours: a soft reset keeps the watchdog's
                                                              state, and an NMI enable left on fired again at the next boot and in the bootloader, whose NMI handler parks) */
#include "dongle.h"
#include "../mouse/fault.c"

#define RB_REC 0x2FC0FC00u
static void rb_note(u32 which, u32 lr)
{
    volatile u32 *r = (volatile u32 *)(uintptr_t)RB_REC;
    u32 lo, hi;
    grtc(&lo, &hi);
    u32 n = r[0] == 0x3142524Bu ? r[1] + 1 : 1;
    r[0] = 0x3142524Bu; r[1] = n; r[2] = which; r[3] = lr; r[4] = lo; r[5] = hi; r[6] = R32(0x5301E4A4u); r[7] = 0;
    FL_PRE_RESET();
    __asm__ volatile("dsb sy" ::: "memory");
}
extern void orig_0e0b2288(void), orig_0e0b36f0(void), orig_0e0b63f8(void), orig_0e0b4e68(void);
#define RB_WRAP(name, which, orig) \
    __attribute__((used, noinline)) void name(void) { u32 lr; __asm__ volatile("mov %0, lr" : "=r"(lr)); rb_note(which, lr); orig(); }
RB_WRAP(rb_reset_a, 1, orig_0e0b2288)
RB_WRAP(rb_reset_b, 2, orig_0e0b36f0)
RB_WRAP(rb_reset_c, 3, orig_0e0b63f8)
RB_WRAP(rb_reboot_locked, 4, orig_0e0b4e68)

/* (plan/50) stock's watchdog (WDT010, started by its main thread: 1 s, reloaded every ~0.8 s) resets a hung core without a trace. Its TIMEOUT
   interrupt (IRQ 19, ~61 us before the reset) goes to fl_vec (the vector in the image, src/dongle.py) at the highest priority: the record holds
   where the core was (cause 35), and the crash log's own reset and boot-loop rule follow. Armed once the receiver is up (usbdirect's first SOF). */
/* The watchdog resets the core ~61 us (2 LFCLK cycles) after its timeout: the full record (~100 global-RAM accesses) does not fit in that.
   So its entry (the NMI: WDT010's NMIEN, which also reaches interrupts-off code) writes a 4-word hang record (0x2FC0FCE0: 'K_D1', the
   stacked PC, LR, the uptime's low word), clears the NMI enable and waits for the watchdog's own reset, which resets the watchdog too.
   (2026-12-06, first try: it went on into the crash record's software reset; the watchdog kept its expired state and its NMI enable through
   it, fired again 57 ms into the next boot, twice, so the boot-loop rule sent the core to the bootloader, which parked in the NMI: SWD to recover.) */
#define WD_REC 0x2FC0FCE0u
__attribute__((naked, noreturn, used)) void fl_wdt(void)
{
    __asm__ volatile(
        "tst lr, #4\n\t"
        "ite eq\n\t"
        "mrseq r0, msp\n\t"
        "mrsne r0, psp\n\t"
        "ldr r1, =0x2FC0FCE0\n\t"
        "ldr r2, =0x31445F4B\n\t"           /* 'K_D1' */
        "str r2, [r1]\n\t"
        "ldr r2, [r0, #24]\n\t"             /* stacked PC (the frame is the hung context's: an NMI stacks wherever it lands) */
        "str r2, [r1, #4]\n\t"
        "ldr r2, [r0, #20]\n\t"             /* stacked LR */
        "str r2, [r1, #8]\n\t"
        "ldr r2, =0x5F99C770\n\t"           /* GRTC SYSCOUNTER low: the uptime */
        "ldr r2, [r2]\n\t"
        "str r2, [r1, #12]\n\t"
        "ldr r1, =0x53013328\n\t"           /* WDT010 NMIENCLR */
        "movs r2, #1\n\t"
        "str r2, [r1]\n\t"
        "dsb sy\n\t"
        "1: b 1b\n\t"                       /* (the watchdog resets the core; an NMI from elsewhere: no thread kicks it now, so it does within 1 s) */
        ".ltorg");
}

__attribute__((used)) void crash_arm(void)
{
    R32(0x53013000u + 0x100) = 0;                          /* EVENTS_TIMEOUT */
    R32(0x53013000u + 0x324) = 1;                          /* NMIENSET TIMEOUT: the NMI (vector 2: fl_wdt, src/dongle.py) */
}

int crash_cmd(void)
{
    volatile u8 *q = REPLY;
    if (q[5] != 0x7E)
        return 0;
    u32 op = q[6], arg = q[7];
    q[6] = 0x46;
    if (op == 0) {
        if (arg > 9) {
            q[7] = 0xEE;
            return 1;
        }
        q[7] = (u8)arg;
        for (u32 k = 0; k < 8; k++) {
            u32 w = R32((arg == 8 ? RB_REC : arg == 9 ? WD_REC : FL_REC + 32 * arg) + 4 * k);   /* (page 8: the reboot log; 9: the watchdog's hang record) */
            q[8 + 4 * k] = (u8)w; q[9 + 4 * k] = (u8)(w >> 8); q[10 + 4 * k] = (u8)(w >> 16); q[11 + 4 * k] = (u8)(w >> 24);
        }
        return 1;
    }
    if (op == 1)
        for (u32 k = 0; k < 8; k++) {
            R32(RB_REC + 4 * k) = 0;                       /* (the reboot log and the hang record too) */
            R32(WD_REC + 4 * k) = 0;
        }
    if (op == 7) {                                         /* (plan/50 test) a hang under the kernel's lock: no thread runs, the watchdog fires (its interrupt is above the lock) */
        __asm__ volatile("movs r0, #0x60\n msr basepri_max, r0\n 1: b 1b" ::: "r0");
    }
    u8 t[16] = {0};
    t[8] = (u8)op; t[9] = (u8)arg;
    fl_cmd(t);                                             /* (2..5 do not come back: the record, then the reset) */
    q[6] = 0x46; q[7] = t[7];
    return 1;
}
