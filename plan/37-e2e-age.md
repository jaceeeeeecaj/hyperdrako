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

## State

| Step | What | State |
|---|---|---|
| 1 | mouse: SOF numbers and pulses in the trace | done, on the mouse 2026-12-01 |
| 2 | receiver: SOF numbers in its trace (`ko1 install dongle --from-source --trace ...`) | built, checks pass; not flashed (no SWD on the receiver) |
| 3 | `work/e2e_age.py` on both: the baseline age (stock servo, the anchor phase lock) | after step 2 |
| 4 | then each chain-sync piece judged by its age distribution first (the radio PLL again, usbdirect's arm on arrival, the read placement) | |
