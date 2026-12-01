# 37. Each sample's age, sensor to host, measured on the devices on one clock (the gauge for chain sync)

Why: chain sync's designs were judged by feel (the radio PLL "feels like acceleration", plan/31) and by per-device traces that each have their own
timer. A design change needs one number before anyone's hand: how old each sample is when the host takes it, and where the time goes.

## The clock: the host's microframe numbers

The mouse (on its cable, in link mode: motion over the radio) and the receiver are both USB devices of the same host: both see its microframe number
(DSTS.SOFFN) at every SOF. Each side's trace records SOFs with their numbers; a line through each side's (number, timer) pairs laid on the earliest
stamps (interrupts and threads are late, never early: the least-late stamp in each half of the capture fixes the slope) maps either timer to host
microframes. No host clock, no PC scheduling in the measurement.

* Mouse: `fw/mouse/usbdbg.c` (the USB interrupt, level 3) records TR_USOF with SOFFN once a frame (every 8th microframe) in trace builds with
  `--usb-isr-debug`. Measured 2026-12-01: 34 of 34 steps of 8, grid jitter 0.08 us median, the mouse's timer +18 ppm against the host.
* Receiver: `fw/motion/dongle_motion.c` hid_sof's trace event 8 carries SOFFN (from a thread: late by tens of us, the fit takes the earliest).

## The samples: synthetic pulses

The debug channel's 'Y' with a period (`[11]`): one read in `period` carries +-amp in x (alternating), every other read none; TR_PULSE with its
number. One motion frame on the radio and one report per pulse: unambiguous on the receiver. `work/e2e_age.py`: arms both traces, joins each pulse's
read (the TR_READ before its decode) with the receiver's motion frame, the report armed and the host's poll that takes it (the first SOF after the
arm + the poll offset, 10.2 us measured by usbdirect's probe): read -> frame, frame -> armed, armed -> taken, the age; quantiles.
`tests/test_e2e_age.py`: made-up traces with known ages (different timer rates and offsets, late stamps, the 14-bit number wrapping): recovered
within 0.15 us.

## First measurement, mouse side only (2026-12-01, `work/read_phase.py`, 4 kHz, link mode, the stock servo, the anchor lock 45)

16 captures over ~2 minutes, each read and slot boundary placed on the host's microframes through the mouse's SOF grid:
* The radio slot boundary sits **89.7..133.3 us after the host's SOF** and wanders inside that band between captures (stock's servo: a band,
  not a lock; plan/31 saw the same from the receiver).
* Every read sits **47 us before a slot boundary** (the anchor's lead), steady within a capture (5..95 % under 1 us in most).
* At 4 kHz a read comes every other slot, and **which one of the pair is not held**: in 4 of 16 captures the reads sat in the other microframe
  (61 us vs 186 us into the host's 250 us period). The receiver is polled every second microframe at a fixed parity, so a read in the other
  slot waits a whole microframe longer: **+125 us of age, switching while the mouse runs**, plus the band's ~45 us of wander.
So the chain's largest variable is not the read path (19 us, steady) but where the read sits against the host's poll: the parity and the band.
What fixes it is the receiver telling the mouse where its reports are taken (the parity, then the place in the microframe), and the mouse
anchoring its reads to that: chain sync's L3 (plan/16), now with a gauge. The receiver's trace (step 2) shows the poll's parity directly.

## State

| Step | What | State |
|---|---|---|
| 1 | mouse: SOF numbers and pulses in the trace | done, on the mouse 2026-12-01 |
| 2 | receiver: SOF numbers in its trace (`ko1 install dongle --from-source --trace ...`) | built, checks pass; not flashed (no SWD on the receiver; the flash was held back by the permission check) |
| 2b | mouse only: reads and slots on the host's clock, per capture and per boot (`work/read_phase.py`) | done; the parity flips above |
| 3 | `work/e2e_age.py` on both: the baseline age (stock servo, the anchor phase lock) | after step 2 |
| 4 | then each chain-sync piece judged by its age distribution first (the radio PLL again, usbdirect's arm on arrival, the read placement) | |
