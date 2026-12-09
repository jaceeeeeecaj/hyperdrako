/* crashlog.c -- (ported alone from 0.5.2-alpha.6 / c5b9e8e onto beta.3's receiver, 2026-12-09: no reboot log, no watchdog record) the receiver's crash log and boot-loop exit (plan/48): the mouse's fw/mouse/fault.c as is, on the radio core of the receiver.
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
     [7] = 0xEE: an op that does not exist, or a test that did not fault. */
#define FL_STACK   0x2FC0FE00u
#define FL_STACK_S "0x2FC0FE00"
#define FL_PRE_RESET() (*(volatile unsigned int *)0x53013328u = 1u)   /* (plan/50: WDT010 NMIENCLR before any reset of ours: harmless while nothing arms it, as here) */
#include "dongle.h"
#include "../mouse/fault.c"

int crash_cmd(void)
{
    volatile u8 *q = REPLY;
    if (q[5] != 0x7E)
        return 0;
    u32 op = q[6], arg = q[7];
    q[6] = 0x46;
    if (op == 0) {
        if (arg > 7) {
            q[7] = 0xEE;
            return 1;
        }
        q[7] = (u8)arg;
        for (u32 k = 0; k < 8; k++) {
            u32 w = R32(FL_REC + 32 * arg + 4 * k);
            q[8 + 4 * k] = (u8)w; q[9 + 4 * k] = (u8)(w >> 8); q[10 + 4 * k] = (u8)(w >> 16); q[11 + 4 * k] = (u8)(w >> 24);
        }
        return 1;
    }
    u8 t[16] = {0};
    t[8] = (u8)op; t[9] = (u8)arg;
    fl_cmd(t);                                             /* (2..5 do not come back: the record, then the reset) */
    q[6] = 0x46; q[7] = t[7];
    return 1;
}
