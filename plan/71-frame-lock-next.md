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

#### 1a. Results 2026-12-16 (rc.2 plain build on the mouse, builds/hs/mouse_pll2_v13_plain.elf; receiver beta.5 + fix)
* **Caught twice without the probe.** (1) A boot made by `link wireless` (soft reset) after hours idle: burst 1 locked (recorder: track,
  e +-5 us), 16 s still, burst 2 never re-locked: e +-40 us, recorder frozen after 1397 unlocked decisions. (2) Soak (work/lf_soak.py, sleep
  set to 15 s): boot 6 burst 4, after a wake from sleep (burst 2), one locked burst, then a 7.6 s pause. Tally: 2 catches in ~50 bursts
  (soak boots 0..5 and the 6 s pre-run: 42 / 42 clean), i.e. the ~1 / 30..40 burst failures are this state's onsets.
* **It is the sensor, not the loop.** With the lock handed off (lab on, no writes) the frame stayed 94.4 us at P 67 (normal 81.6). The frame
  still follows P linearly (P 60 -> 85.8 us, P 67 -> 94.4..95.8: ratio 1.116 = 60 / 67) with a step ~17 % long that drifts (94.4 -> 95.8 in
  minutes): the sensor's own clock runs slow. MOTION falls fit the long period exactly (residual 0.004 frame).
* **Bank 0 in the state:** 0x17 = 6 (catch 1), 3 (catch 2), 0 when good; 0x07..0x09 (image stats) higher (103/105/120 and 107/107/121 vs
  58/99/108 good); 0x40 = 0x83, 06:53 = 06:62 = 1, P as written. 0x17 != 0 is a candidate detector (a bank-0 read).
* **Escape tests (catch 1):** stock-path P writes (60, 67), 0:40 0x03 -> 0x83, 06:53 / 06:62 rewritten: none left it. **A wake from
  sleep left it (catch 2: the first capture after the wake locked, 83.3 us, age 19)**, as does a power-on reset. So stock's wake
  re-initialisation (~352 chip-select falls, the same every wake) holds the register(s) that restore the clock.
* Collateral: the write guard deferred ~1 write per read in the state (fl_gdef 271948 / 403386; 13002 in one burst) -- a symptom
  (random phase), not the cause (no writes at all with the lab on and the state stayed).
* **Not the trigger (all clean):** 16 sleep / wake cycles (3 with a soft reset while asleep), the wake init sequence (5 / 5 identical,
  no dropped writes: Teensy `ncsl`), 3 soft-reset inits identical. Stock's register-write callers never check the result (a write that
  loses the SPI claim is dropped silently, never retried): a latent hazard, not seen in any init captured.
* **Measurement fix:** teensy_edges.frame_period searched 55..95 us, so a 95.8 us state read as a bogus 83.3 (catch1 / quick_cmp
  lines); now 55..110.
* **Lost:** catch 2's flight recorder -- the 15 s sleep re-booted the core before it was read. Next soak: sleep back at 300 s, or dump
  the recorder in lf_soak right on the catch (before the lab reads).

Next (1): (a) dump the recorder at the next catch (lf_soak: SWD first); (b) find the restoring write: the stock wake script's register
list (disassembly) replayed in halves by lab writes while in the state; (c) then a guard in the lock: detect (the captured MOTION period >
~1.08 x the P-predicted frame for N decisions, or bank-0 0x17 != 0) -> run that write / the wake re-init. Sleep restored to 300 s.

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
