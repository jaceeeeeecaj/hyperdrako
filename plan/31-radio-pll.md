# plan/31: the radio slot phase-locked to the USB SOF (replacing stock's band servo)

## Why
Stock's SOF servo is a band controller: the dongle measures the SOF phase and, only when it is out of bounds, sends the mouse a one-off
stretch (the 0xAA byte in the ACK payload; the mouse sets TIMER020 CC3 = base + byte for one slot, plan/17 3.3). So the frames wander inside
the band (+-10 us within a run, 4 kHz 2026-11-28) and lock at a different place in it on each link (shift -50: 112 one run, 91 the next).
An outer loop on top of it (usbdirect phase_loop, kept as an experiment, off) inherits both. With arm on arrival (plan/30) the dongle adds
~2 us; the remaining latency and its variability are this phase alone.

## How it is done properly
One master clock, the host's SOF; the radio schedule a fixed, computed offset from it; a continuous PLL, not a band:
1. Measure in hardware, every frame. RADIO EVENTS_ADDRESS -> DPPI -> TIMER021 CAPTURE (no interrupt latency in it; the ruler did this,
   plan/17 WP5) against the SOF capture on the same timer. Phase error e = arrival - SOF - target, every frame.
2. A PI controller on the dongle (every frame; integrator for the crystal offset between mouse and host, ~+-50 ppm = ~6 ns per slot; low
   bandwidth so the SOF capture's interrupt jitter averages out).
3. The correction to the mouse in every ACK (a signed slot adjustment in ticks, replacing the out-of-bounds 0xAA stretch), the mouse applying
   it to that slot's length (TIMER020 CC3) with the fraction carried, so the mean is sub-microsecond. The sensor read stays phase-locked to
   the slot (already: phase_lock), so it follows.
4. The target computed, not tuned: the host's poll position (measured once per link: the endpoint's EPENA clear, sampled) minus a margin
   from the measured jitter; arm on arrival (plan/30) then has a fixed, known wait.
Result: the same phase on every link and every boot, the frame-to-poll wait fixed (expected a few us of spread instead of +-10 and a
different place each lock).

## Steps
1. (Done: both sides are our C, active in the source builds.) Dongle fw/motion/dongle_motion.c: servo() compares the frame's arrival with
   the last SOF capture on TIMER131 (1 us, 8 bits): 0..74 us no correction (the band), 75..94 a kick of 200 - arrival, 95..124 a fixed 40,
   each after two out-of-band frames in a row; ack_payload() sends it as 0xAA + byte. Mouse fw/motion/mouse_motion.c: grid_shift() sets
   TIMER020 CC3 = slot + byte for one slot (the grid moved by the byte), slot_boundary() puts it back. All in 1 us units.
2. Dongle: the hardware capture (DPPI channel from RADIO ADDRESS to TIMER021 CAPTURE[3]) and the phase error per frame, traced (no control yet).
3. Mouse: accept a per-slot signed adjustment in the ACK (the existing byte, new meaning under a flag both sides agree on at link-up, so a
   stock peer still works), with the fraction carried.
4. Dongle: the PI loop replacing stock's servo when both sides have it; status in `ko1 cfg usbdirect`.
5. Hardware traces: phase spread, lock time, the same place after re-link and reboot; then the computed target from the poll position.
