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
     op 1  clear both records          op 2..6  the mouse's tests (fw/mouse/fault.c fl_cmd): 2 UsageFault, 3 BusFault, 4 wild stack,
                                                5 kernel panic, 6 hang the protocol thread [7] seconds (0: for ever)
     [7] = 0xEE: an op that does not exist, or a test that did not fault.

   The reboot log (plan/49): stock's own software resets (its three inlined NVIC_SystemReset copies, 0x0E0B2288 / 0x0E0B36F0 / 0x0E0B63F8, and
   0x0E0B4E68, the reset under the interrupt lock) wrapped: each records which, its caller (LR), the uptime and a count into retained RAM
   (0x2FC0FC00, 8 words: magic 'KRB1', count, which, LR, uptime low / high, the reset reason register, 0), then resets as before. Pages 8 (cmd 0x7E op 0). */
#define FL_STACK   0x2FC0FE00u
#define FL_STACK_S "0x2FC0FE00"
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
    __asm__ volatile("dsb sy" ::: "memory");
}
extern void orig_0e0b2288(void), orig_0e0b36f0(void), orig_0e0b63f8(void), orig_0e0b4e68(void);
#define RB_WRAP(name, which, orig) \
    __attribute__((used, noinline)) void name(void) { u32 lr; __asm__ volatile("mov %0, lr" : "=r"(lr)); rb_note(which, lr); orig(); }
RB_WRAP(rb_reset_a, 1, orig_0e0b2288)
RB_WRAP(rb_reset_b, 2, orig_0e0b36f0)
RB_WRAP(rb_reset_c, 3, orig_0e0b63f8)
RB_WRAP(rb_reboot_locked, 4, orig_0e0b4e68)

int crash_cmd(void)
{
    volatile u8 *q = REPLY;
    if (q[5] != 0x7E)
        return 0;
    u32 op = q[6], arg = q[7];
    q[6] = 0x46;
    if (op == 0) {
        if (arg > 8) {
            q[7] = 0xEE;
            return 1;
        }
        q[7] = (u8)arg;
        for (u32 k = 0; k < 8; k++) {
            u32 w = R32((arg == 8 ? RB_REC : FL_REC + 32 * arg) + 4 * k);   /* (page 8: the reboot log) */
            q[8 + 4 * k] = (u8)w; q[9 + 4 * k] = (u8)(w >> 8); q[10 + 4 * k] = (u8)(w >> 16); q[11 + 4 * k] = (u8)(w >> 24);
        }
        return 1;
    }
    if (op == 1)
        for (u32 k = 0; k < 8; k++)
            R32(RB_REC + 4 * k) = 0;                       /* (the reboot log too) */
    u8 t[16] = {0};
    t[8] = (u8)op; t[9] = (u8)arg;
    fl_cmd(t);                                             /* (2..5 do not come back: the record, then the reset) */
    q[6] = 0x46; q[7] = t[7];
    return 1;
}
