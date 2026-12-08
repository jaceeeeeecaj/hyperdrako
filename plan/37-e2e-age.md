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
* At 4 kHz a read comes every other slot, and which one of the pair is not held: in 4 of 16 captures the reads sat in the other microframe
  (61 us vs 186 us into a 250 us period). **Not an extra microframe of age**, as first assumed: the host polls the receiver every microframe
  (the full measurement below never waited more than 92 us for a poll), so either slot's report is taken at the next poll.

## First full measurement (2026-12-01, `work/e2e_age.py`, 4 kHz, the stock receiver servo, the anchor lock 45, the receiver's source build
with --trace, the mouse in link mode): 58 pulses in 8 captures

| stage | median | min .. max |
|---|---|---|
| read -> frame received (the receiver's motion frame) | 103.7 us | 101.3 .. 111.2 |
| frame -> report armed (stock's thread hops) | 34.4 us | 33.7 .. 46.4 |
| armed -> taken (the host's next poll, 10.2 us after its SOF) | 67.4 us | 49.6 .. 92.1 |
| **age, sensor read -> host** | **213.1 us** | **198.1 .. 240.4** |

Where chain sync wins, in the gauge's terms:
1. read -> frame 104 us is mostly fixed cost (mouse trace, a pulse read at SOF + 48): read -> queued 32 us (the read path), queued -> frame
   built 20 us (the build 4 us after the slot boundary: the anchor's lead is right), built -> radio 19 us (the radio's ramp-up), on air ~20 us,
   then the receiver's receive handling. Left there: the lead's ~12 us of slack, the radio's ramp-up mode.
2. frame -> armed 34 us: the thread hops; usbdirect's arm on arrival (plan/30) measured ~2 us: ~32 us.
3. armed -> taken 67 us: the frame's place against the host's SOF is the stock servo's band; arriving a fixed few us before the poll: ~55 us.
Together ~213 -> ~120 us, the spread (42 us now) set by the clocks instead of the band.

## Measured against it (2026-12-02, 4 kHz, 21 pulses per point)

Receiver with usbdirect (arm on arrival), stock servo: frame -> armed 34 -> **2.5 us**, but the age only 213 -> 204 us: the report then waits
~100 us for the same poll. Arming earlier pays only if the frame also arrives just before the poll.
Stock servo with a static SOF shift (`ko1 cfg rxservo on --shift S`, -60..60): best -40, age median 114 us but bimodal (p90 213: frames
in the band drift past the poll); every other shift 196..203 us. A band cannot hold a frame a few us before the poll.
The radio PLL (plan/31; both sides `--pll`, receiver `--usb-direct`), target swept (`work/shift_sweep.py --pll`):

| target (us after SOF) | age median | min .. max | armed -> taken |
|---|---|---|---|
| 96 (the old default) | 137.0 | 129.3 .. 138.9 | 30.2 |
| 105 | 125.9 | 125.6 .. 127.2 | 21.4 |
| 110 | 120.3 | 118.9 .. 121.8 | 15.6 |
| **115** | **116.1** | **112.4 .. 116.7** | 11.1 |
| 120 | 111.1 | 93.8 .. 235.4 (one report missed its poll) | 5.7 |

**Locked at 115: 213 -> 116 us median, the spread 42 -> 4 us.** The default target is 115 now (fw/dongle/pll.c). The user's earlier verdict on
the PLL (feels like acceleration, plan/31) was at target 96 and unmeasured; what it does to the counts per report is the next measurement.

## State

| Step | What | State |
|---|---|---|
| 1 | mouse: SOF numbers and pulses in the trace | done, on the mouse 2026-12-01 |
| 2 | receiver: SOF numbers in its trace (`ko1 install dongle --from-source --trace ...`) | built, checks pass; not flashed (no SWD on the receiver then; SWD on demand since plan/48; the flash was held back by the permission check) |
| 2b | mouse only: reads and slots on the host's clock, per capture and per boot (`work/read_phase.py`) | done; the parity flips above |
| 2 | (done 2026-12-01: the receiver flashed with the source build and --trace) | |
| 3 | `work/e2e_age.py` on both: the baseline age (stock servo, the anchor phase lock) | done at 4 kHz: 213 us median (above); 8 kHz next |
| 4 | then each chain-sync piece judged by its age distribution first (the radio PLL again, usbdirect's arm on arrival, the read placement) | |
