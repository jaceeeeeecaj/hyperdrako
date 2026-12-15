# 71 — Frame lock: the plan from alpha.9-rc.2 on (2026-12-15)

Where we are (plan/70 s5): `--frame-lock` = hardware-timed MOTION (TIMER132) + one PI loop into a first-order sigma-delta on P, no probes.
Plain build (rc.2, mouse `--frame-lock ... --irq-level 3 --clock 320`): 24 / 24 bursts locked over 8 power-on boots, data age mean
18.3..21.1 us, p90 22.3..26.6 us, margin 18 us. Receiver: rc.2 (alpha.8 + race fix) and beta.5 + fix (branch `beta5-rxfix`) measure the
same on the rig; the receiver runs beta.5 + fix. Rules as always: short bursts, input grabbed before the servo, one device job at a time,
caps on everything, verified flashes, the brick line stated before any flash.

## Order

### 1. The long-frame state's trigger (blocks everything that follows being trusted)
Seen once without the probe (v12, ~20 bursts into a boot): frames 85..95 us that P does not control, coming and going over bursts.
The ~1 / 30 burst failures may be its onsets.
* Soak: rc.2 plain build, 10 power-on boots x 6 bursts with 1..10 s pauses between (work/iso_boots.py --bursts 6, add random pauses);
  the flight recorder now arms on 32 decisions without lock -- dump it on every failed burst (work/lock_loss.py, adapted: fl_tr[.][3]
  has the capture latency and track flag).
* On a catch: what preceded it (pause length, gap re-init `fl_gaps`, a lab read, a P write in the guard window `fl_gdef`), the sensor's
  bank 0 status (0x02..0x0B, 0x17) in it, and the Teensy's frame. Then the escape test while in it: stock-path P write, 0x00:40 toggle
  (0x03 -> 0x83), rewriting 06:53 / 06:62.
* Done when: either a trigger reproduced on demand (then fixed / avoided and the soak re-run clean), or 60+ bursts with none (then it is
  ranked as rare and documented).

### 2. Margin (the next real latency gain)
* Sweep FL_MARGIN_US 18 -> 15 -> 12 -> 10 (`ko1 install mouse --frame-lock-margin N`), 3 boots x 3 bursts each, interleaved with 18.
* Judge on data age mean, p90, **p99 and max** (quick_cmp: add p99 / max to its line) and on frame slips (a burst's p90 jumping to
  ~80 us = the newest frame missed). Keep the smallest margin with zero slips across all bursts; expected ~10..12 us (mean ~11..13).
* The write guard stays on; check `fl_gdef` per burst (it should stay near 0 while locked).

### 3. Pauses and re-lock
* Re-lock curve after pauses of 0.1 / 0.5 / 2 / 10 s: data age of the first 20 reads after motion resumes (needs per-read ages from
  the Teensy, not burst means: extend quick_cmp or work/teensy_edges with a "first N after onset" mode).
* Expected: random phase after > ~0.3 s, pull-in in ~5..10 reads (1..3 ms). Only if the curve shows a real cost: a bank-0-only phase
  reference (never 0x7F != 0; the probe history is plan/67 / 70).

### 4. Residual jitter (p90 - mean ~6-9 us)
* Is it the loop or the measurement? Log fl_e in track over a burst (recorder) next to the Teensy's per-edge age: if fl_e is +-2 us
  while the age spreads 8 us, the spread is downstream (read start, MOTION -> data, the Teensy's own edge timing), not the loop.
* Hardware vs software read start: the plain build had the tighter p90; repeat 3 boots each, interleaved, before deciding which
  `--frame-lock` should use.
* The v8 / v9 layout effect (plan/70 3.3): revisit only if step 4's logging points at fl_apply's timing.

### 5. Receiver
* Decide the receiver line: beta.5 + fix vs rc.2 by the end-to-end latency (sensor -> host), not only the rig's host intervals
  (the alpha.5 preference came from feel). Needs the end-to-end rig mode; if none is wired, ask the user to choose.
* Pre-existing: tests/test_usbdirect.py::test_chain_age_as_on_the_hardware fails on dev (passes on beta.5): find which change since
  beta.5 moved the modelled age (116.7 vs < 116.5 us).

### 6. Release
* alpha.9 final when 1 is closed (or documented as rare) and 2 picked a margin: VERSION, CHANGELOG (the margin, the measured numbers,
  known issues), tag; the receiver line from 5. Push only when the user says.
* The 12k lock vs no-lock data-age histogram still owed to the user: do it on the final build (lock off = `--fps 12k`-free build or
  fl_on 0), same rig, a plot.

## Not doing (decided)
Second-order sigma-delta; TIMER132 at 16 MHz; aiming writes at the half-frame edge; any bank-1 probe; 8 kHz sensor reads at 4 kHz
reports (no fresher data reaches the report, and 125 us is 1.5 frames at 12k).
