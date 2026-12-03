/* timeunit.h -- the mouse's slot timer (TIMER020) and read timer (TIMER130) tick (plan/38, --slot16): stock runs both at 1 MHz (1 us); --slot16
   at 16 MHz (62.5 ns), so the receiver's PLL can move the slot grid, and the phase lock the read, in 1/16 us. SU(us) -> ticks. */
#ifndef TIMEUNIT_H
#define TIMEUNIT_H
#ifdef MOD_SLOT16
#define SLOT_TPU 16
#else
#define SLOT_TPU 1
#endif
#define SU(x) ((x) * SLOT_TPU)
#endif
