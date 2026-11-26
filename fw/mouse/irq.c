/* irq.c -- option irq_level (was out/irq_level_patch.py): the sensor-read chain (IRQ 418, 421) and the button interrupt (308) at one hardware level, 3..6 (stock 7).
   418's and 308's priority arguments are immediates in their set-up (values, src/build.py); 421 shares its register with the SPIM interrupt enable, so its
   connect call goes through here. */
#include "../motion/m33.h"
extern void S_0x0E073814(u32 irq, u32 prio, u32 flags);    /* irq_connect: hardware level (prio + 0xB) & 7 */
void irq421_connect(u32 irq, u32 prio, u32 flags)
{
    (void)prio;
    S_0x0E073814(irq, IRQ_PRIO, flags);
}
