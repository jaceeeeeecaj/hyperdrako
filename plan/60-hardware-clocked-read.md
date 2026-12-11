# 60 -- the sensor read clocked by the radio's timer in hardware (2026-12-11)

Why: the user's goal is a synchronous pipeline: one clock, every stage at a fixed offset from it. Today the read has its own timer
(TIMER130, global domain) that the phase lock chases in software by rewriting its period (CC0) every read. Every freeze of 2026-12-10 / 11
came from that servo: a CC0 written late (behind the count) is never matched and no read comes for minutes. Here the read's time is derived
in hardware from the radio's slot timer, so there is nothing to chase and nothing that can be written late. Labels: V (code / measured), H, U.

## 1. What is proven (V)
* TIMER021 (0x53029000, the radio domain) is unused: no literal in the stock image, reset values with the radio running (ko1_dbg snap,
  2026-12-11). Vector 41 is the common wrapper and its software-table entry the spurious handler: free for a direct vector.
* chainprobe on this mouse (plan/17, out/analysis/chain_sync_static.md): TIMER021 holds what is written and runs; TIMER020 and TIMER021 keep
  their offset within 1 us over 60 captures (one clock); IRQ 41 delivers; TIMER020's COMPARE6 (the frame build, CC6 = CC3 - 10) published on a
  free DPPIC020 channel is captured on TIMER021 in hardware with a steady phase.
* DPPIC020: channels 0..4 are the radio's (TIMER020 PUBLISH_COMPARE[0..3] -> 3, 2, 0, 1; RADIO's subscriptions on 0..4); our radio C and stock
  only ever write single bits of CHENSET / CHENCLR, never CHEN whole. Channel 5 is free.
* TIMER020's link set-up and teardown write PUBLISH_COMPARE[4..6] = 0 (chain_sync_static.md 3): a publish we set is gone after either.

## 2. Why rlock (plan/21 7, the same idea in November) froze, and what is different
rlock froze the link after the first pause in every selection (M, 2026-11-18). Its TIMER021 ran with nothing to stop it when the radio's
clock stopped; it also duplicated the read lifecycle. Here:
* **one read source at a time, by a state machine with two states**, the switch in one function each way;
* **a hardware watchdog on the radio clock**: TIMER021's CC1 fires if no frame build has cleared it for two slots (the slot timer stopped:
  teardown, idle, a new link set-up wiping the publish) and the reads fall back to TIMER130 at once;
* **stock's read lifecycle untouched**: TIMER130 keeps running in both states (only its compare interrupt is switched); stock's own start
  (0x0E06C138, at init) and stop (0x0E06C1E0, only on the way into deep sleep, which ends in a reset) still own it.

## 3. The design
States: `hw_src` 0 = TIMER130 (today's path, with the phase lock), 1 = the radio clock.

Wiring (state 1): TIMER020 PUBLISH_COMPARE[6] -> DPPIC020 channel 5 -> TIMER021 SUBSCRIBE_CLEAR. TIMER021: timer mode, 32 bit, TIMER020's
prescaler (the same tick), CC0 = slot - lead (the read `lead` before the next frame build, as the phase lock's target), CC1 = two slots + 30 us
(the watchdog), interrupts COMPARE0 and COMPARE1, IRQ 41 at the read chain's level.

* **IRQ 41, COMPARE0:** every slot; every `n`th one (n = the read period / the slot, 2 at 4 kHz on 8 kHz slots) runs the read: the same
  prologue (the phase capture, the early SPI start) and the same tick (the driver's op, the divider, the wheel / tail) as read_isr's, factored
  out of it. The link flags gone (0x2300B20E / F): back to state 0.
* **IRQ 41, COMPARE1 (the watchdog):** back to state 0.
* **Into state 1 (hw_on):** from the phase lock's step (the SPI end), after `HW_RUN` reads in a row inside the dead band with the radio on and
  a whole number of slots per read: the publish, the subscription, channel 5 on, TIMER021 started, TIMER130's compare interrupt off. The
  step runs ~15 us after the read; the next frame build clears TIMER021 ~10 us later; its first COMPARE0 is one slot after this read, the
  second the next read: no jump.
* **Out of state 1 (hw_off):** TIMER021 stopped, its interrupts off, channel 5 off, the publish and subscription cleared, IRQ 41 off and its
  pend cleared; TIMER130's stale compare event cleared, its compare interrupt back on. The phase lock re-acquires (its jump correction).
* **The phase lock in state 1:** measures each read (the histogram: the hardware read's phase error, expected ~0) and writes nothing.

## 4. Invariants
1. Exactly one read source enabled: state 1 <=> TIMER021's COMPARE0 interrupt on and TIMER130's off; state 0 <=> the reverse.
2. TIMER021 never drives a read without a frame build for more than two slots (the watchdog).
3. Stock's read timer is never stopped or reconfigured by this module (only its interrupt enable bit).
4. The switch is only made at level 3 (the SPI end, IRQ 41): it cannot interleave with a read.

## 5. Scope and switches
* `KO1_MOUSE_HWREAD=1` (MOD_HWREAD), off by default (plan/55). Needs --phase-lock, --slot16, --irq-level 3..6; not with the frame lock (its
  edge timing is the read timer's count) or onset (the read timer's CC3) until they learn the radio clock.
* Counters: hw_on_n, hw_off_n, hw_watch_n, hw_reads; the recorder (KO1_MOUSE_LATREC) and the lock histogram (KO1_MOUSE_RDLAT) as before.

## 6. Tests
* Simulator (chain2): TIMER021's START / CLEAR subscriptions on the mouse (one line); test_setpoint / test_usbdirect with HWREAD: the age at
  least as good, the read's phase steady, a link teardown and a pause handled (state 0 then back to 1).
* Bench: the lock histogram in state 1 (hardware phase), hw_on / hw_off around the user's pauses, plugging and unplugging, a soak with the
  recorder; then the user's feel test.

## 7. Added in the simulator (2026-12-11, out/chain2.py)
* **A supervisor on an independent clock.** The first simulated run handed over and then had no read and no IRQ-41 watchdog either (a
  silent IRQ 41 silences its own watchdog). In state 1 TIMER130 keeps its interrupt with a 2 ms period (HW_SUP); read_isr then only checks
  that hw_reads advanced and falls back if not. It runs nothing else (its read prologue's early SPI start once started a stray burst every
  2 ms: the real read 12 us late, a report in 13 one slot late, until removed).
* **The slot parity from the slot timer**: hw_on captures TIMER020 and compares with CC6 (this slot's frame build passed or not), instead of
  assuming the step runs before it.
* Simulator: TIMER021 / 022 on the radio domain's 32 MHz base (were a fixed 1 us), and TIMER021's START / STOP / CLEAR subscribable.
* Results: reads on target (2079 of 2080 at 0 us), the chain's age on par with the phase lock (early poller p50 117.7 vs 118.9, late 117.3
  vs 116.5); fault injection (IRQ 41 cut, the frame build's publish cut): back to TIMER130 within the supervisor's or the watchdog's period,
  the reads continuing, re-locked and handed over again by itself.
