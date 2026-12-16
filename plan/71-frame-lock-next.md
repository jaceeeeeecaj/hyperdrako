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

#### 1b. Cause and fix (2026-12-16, later)
* **Catches 3 and 4** (soak3, rc.2 plain): both again on the first motion after a pause (4.8 s, 18 s) -- 4 / 4 onsets across a pause.
  Catch 3's recorder: locked to the end of the burst before; after the pause two decisions, two with P = 0xFF (the gap rewrite, capture
  latency 24 / 29 us), then ~6 s with no MOTION edge (the frames stopped, plan/61 s11), then e +-40 us in the long state.
* **Escape steps** (work/lf_escape.py, run by lf_soak on each catch, 2 / 2 the same): E1 bank 7's startup block inside its latch: no;
  E2 the startup script by lab writes without bank 0x16 >= 0x6F / banks >= 0x17 (109 writes, 60 skipped): no; **E3 a soft reset (link
  auto -> wireless, the sensor powered): yes**. Bank 7 0x40..0x5F in the state = the good reference (as plan/61 s11 found in a stall). So
  the restoring write is in stock's boot init outside what E2 replays (the 60 skipped writes, or a boot step outside the startup script).
* **Cause (H, strong):** the modulator dithered P (base / base +- 1) on every read through pauses -- ~1000 P changes a second (fl_gchk grew
  ~115k in a 63 s idle) with no edge to place them; a change near a frame edge stops the frame engine (plan/61 s11) and the sensor comes
  back with its clock ~17 % slow until stock's init runs again.
* **Fix: the idle hold** (fw/motion/mouse_motion.c fl_decide, `fl_phold`: after 1200 reads without a MOTION edge -- 0.3 s at 4 kHz -- P is
  held, the accumulator cleared; the rewrite after a > 2 ms gap still goes out once; fl_phold 0xFFFF = off by SWD). Build
  builds/hs/mouse_phold_v1 (rc.2 plain + the hold; start-up path untouched). V: fl_gchk flat over 5 s still.
* **Soak4, 15 power-on boots x 6 bursts, pauses 1..20 s (sleep 300 s): 0 / 90 long** vs 3 / 55 on rc.2 the same day (expected ~5 at that
  rate: p(0) < 1 %). Data age mean 19.4 us, p90 23.9 (clean rc.2 bursts 18.8..20.7 / 23.2..27.6): no latency cost.
* Side effects to look at (step 3): the recorder froze (32 decisions unlocked, frame normal) on 3 / 15 boots -- slow re-locks after a
  pause; the guard's deferrals median 19 a boot, one boot 1153.

**Reopened (same day):** the margin sweep (work/margin_sweep.py, targets switched live by 'Q' between arms, ~1 s pauses) put the phold
build into the state once in 52 arms (boot 2, round 3: frames 94.9 / 96.1 us; afterwards the mouse rebooted itself -- link back to auto, no
crash logged -- and read nothing on the sensor until a soft reset). So the idle hold cut the rate (0 / 90 soak bursts) but P changes in
motion near a frame edge (here: right after a target jump) still trigger it. Next: a detector + recovery in the lock (the captured period
~1.15 x the P-predicted, or 0:17 != 0 -> stock's sensor init, or the core reboot E3 does), and fewer P changes near the edge (the guard
works on the predicted edge, which is wrong right after a target jump).

Item 1 (old text): closed as fixed pending a daily-use check (the state also cleared by any wake from sleep). Open, lower priority: which boot-init
write restores the clock (needs the bank rule lifted for a replay, or stock's init routine called); a detector + recovery (0:17 != 0 or the
captured period ~1.15 x) as a second line of defence.

### 2. Margin (the next real latency gain)
* Sweep FL_MARGIN_US 18 -> 15 -> 12 -> 10 (`ko1 install mouse --frame-lock-margin N`), 3 boots x 3 bursts each, interleaved with 18.
* Judge on data age mean, p90, **p99 and max** (quick_cmp: add p99 / max to its line) and on frame slips (a burst's p90 jumping to
  ~80 us = the newest frame missed). Keep the smallest margin with zero slips across all bursts; expected ~10..12 us (mean ~11..13).
* The write guard stays on; check `fl_gdef` per burst (it should stay near 0 while locked).

#### 1c. What restores it: the sensor's calibration (2026-12-16 evening; hunt on phold_v1 with fl_phold off by SWD, work/phold.py)
* The user OK'd replaying stock's own values into the banned banks for this search. Per catch (work/lf_escape.py): the 60 banned startup
  writes by group (b16, b19, b18 halves): **no**; E5 = the power-up reset 0:3A = 0x5A + the whole startup script (169 writes, delays): **no**.
* Stock's init core 0x0E07CB1C (disassembly) does more than the script: 0:3A = 0x5A, k_sleep, sensor_startup (its tail: 0:40 0x80,
  0:55 2, 0:23 0x70, 0:22 1 -- starts a procedure), then **polls 0:6C until 0x80 (60 x 940 us)**, then closes it: 0:22 0, 0:55 0,
  7:40 0x40, 0:68 1, reads 0x02..0x06, 0:5B 0x40. (Failure: 0x7F 0x14, 0x6C 0, 0x7F 0.)
* **E6 = only that tail (start, poll, close; 0:40 back to 0x83): frame 95.06 -> 83.33 us** (catch 1 of the hunt; 0:6C read 0 before,
  0x60 after 60 polls -- never 0x80, the clock came back anyway). H: the procedure is the sensor's oscillator calibration; the frame stop
  (plan/61 s11) ends in the sensor's own reset, which loses the trim, while the rest of its state (and stock's health check) look fine.
* Recovery plan: a detector in the lock (the edge's wrapped e-delta ~+-37 us a read, several in a row; or 0:17 != 0) -> stock's own
  restart (paw_main's RESTART message: 0x0E07CE1C = the full init incl. this calibration, the path stock's sensor check uses), or E6 alone.

#### 1d. Correction: E6 was a false positive; no register-level recovery found (2026-12-16 night)
* E6's "83.33 us" was teensy_edges.frame_period's fallback for too few MOTION edges: hunt7 counted **0 MOTION edges** after E6, with the
  lab on and 2 s after it off. The procedure stops the sensor's frames; it does not restore the clock. (frame() in lf_escape now counts
  edges; a capture under 60 edges is not a frame.)
* The detector (scored e-moves, k = 1..4 reads apart; plan/71-lf-detector-recal.patch) works: it fired on every catch (2, 9, 6, 8 times),
  never on clean boots (0 in ~25 bursts). But neither action ended the state: stock's RESTART (0x0E07CE1C: 0:3A + script + poll 0:6C,
  which in the state never reads 0x80 -> its failure branch) 9 / 9 no; RECAL (the poll + close regardless; 0:6C did reach 0x80) 14 / 14 no.
* Not restoring, in all: the bank-7 latch block, the startup script with and without the banned writes, the 60 banned writes by group,
  the power-up reset + the whole script, stock's restart, the calibration procedure. **Restoring: a core reboot (E3, 6 / 6), a wake from
  sleep (1 / 1), a power-on.** H: the sensor's clock trim is loaded at its power-on only, and a core reboot / sleep cycles its supply
  (P0.02 / P0.10 are SCK / MOSI, not power: the supply path is not found yet).
* The mouse is back on phold_v1 (verified); fw/ reverted to it, the detector + RECAL kept as the patch. Options: (a) the detector + a core
  reboot (proven; the link drops ~1 s), (b) find the supply switch (stock's sleep path) and cycle only the sensor, (c) leave it to sleep.

#### 1e. Power-switch search, software only (the user's choice, 2026-12-16 night)
* The radio core drives no sensor power pin: every GPIO helper call in the image (cfg 0x0E06BA58, 0x0E07D83A / D852 / D86A) is on the SPI
  pins only -- P0.02 SCK, P0.10 MOSI, P0.07 MISO, P2.07 chip select -- in spi_init and stock's SPI-off (0x0E06BCD4). The sensor's supply is
  not switched by this image.
* E7 (hunt8): the core halted by the debugger (DHCSR 0xA05F0003 / 0001, V: resumes cleanly, no reset) for 1 s, then 5 s: frame 94.6 /
  95.1 us -- **not restored**; the soft reset after it: 83.34. A pause of the core, its reads and the SPI does nothing; something only a reset
  does matters (the pins floating during reset, the SPIM re-initialised, stock's init before the read chain runs, or the supply).
* Left: the rail probe (plan/51: the 1.9 V rail, sensor pin 4 / C8) during a soft reset would settle the supply question directly. Until then
  the practical recovery is the detector + a core reboot (plan/71-lf-detector-recal.patch has the detector).

#### 2a. Margin sweep results (2026-12-16, phold build, work/margin_sweep.py: the target set live by 'Q', arms interleaved on one boot)
Sweep 2: 3 power-on boots x 4 rounds x 4 arms, ~3 s of Teensy captures an arm (out/rig/margin_sweep2.json, raw ages kept):

| margin | reads | mean | p50 | p90 | p99 | max | > 75 us (a frame late) |
|---|---|---|---|---|---|---|---|
| 18 | 6422 | 19.67 | 20.2 | 24.8 | 28.6 | 34.4 | 0.00 % (0 / 12 runs) |
| 14 | 6421 | 15.68 | 15.5 | 21.4 | 25.6 | 83.3 | 0.12 % (4 / 12 runs) |
| 12 | 6431 | 13.52 | 12.9 | 19.9 | 23.6 | 83.1 | 0.36 % (8 / 12) |
| 10 | 6410 | 12.02 | 11.6 | 16.7 | 22.8 | 83.3 | 0.67 % (11 / 12) |

Sweep 1 (+ 8 and 6): 8 -> mean 11.8, 2.1 % late; 6 -> 7.7 % late: no gain below 10. Slips appear in most runs at 10..12: the jitter's
tail (p90 - mean ~5..7 us), not single events. By this section's rule (the smallest margin with zero slips) the margin stays **18**; 14
trades 1 read in ~800 a frame late for -4 us mean. Shrinking it further needs the residual jitter (step 4) down first. Decision to the user.

### 3. Pauses and re-lock
* Re-lock curve after pauses of 0.1 / 0.5 / 2 / 10 s: data age of the first 20 reads after motion resumes (needs per-read ages from
  the Teensy, not burst means: extend quick_cmp or work/teensy_edges with a "first N after onset" mode).
* Expected: random phase after > ~0.3 s, pull-in in ~5..10 reads (1..3 ms). Only if the curve shows a real cost: a bank-0-only phase
  reference (never 0x7F != 0; the probe history is plan/67 / 70).

#### 3a. Re-lock curve (2026-12-16, phold_v1, work/relock.py: 8 trials a pause, interleaved; ages from the Teensy's continuous ncsl log)
Data age of the k-th read after motion resumes, median [p90], us:

| pause | read 1 | 6 | 11 | 16 | 21 | 26 | 31 | 36 | 41 | 46 | 51 | 56 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 0.1 s | 37 [63] | 37 [63] | 32 [61] | 31 [62] | 30 [38] | 28 [35] | 25 [33] | 24 [29] | 22 [27] | 20 [24] | 18 [26] | 18 [24] |
| 0.5 s | 39 [70] | 36 [70] | 24 [69] | 24 [70] | 23 [39] | 26 [37] | 23 [28] | 20 [30] | 23 [29] | 20 [29] | 24 [35] | 21 [36] |
| 2 s | 39 [58] | 42 [57] | 39 [58] | 43 [58] | 32 [44] | 26 [43] | 24 [34] | 31 [33] | 24 [26] | 19 [23] | 15 [19] | 16 [20] |
| 10 s | 59 [81] | 57 [81] | 50 [82] | 48 [67] | 31 [67] | 31 [76] | 15 [56] | 14 [64] | 14 [31] | 17 [26] | 17 [20] | 16 [25] |

Reads until 5 in a row within 19 +- 6 us: 0.1 s 18..51 (median ~30), 0.5 s 0..37, 2 s 21..42, 10 s 0..46 (one > 60). **The phase is
lost even after 0.1 s** (first-read ages spread 25..63 = random), and the pull-in takes ~5..12 ms, not plan's 1..3: the first ~10 ms of every
motion after a pause runs at no-lock latency (mean ~40 us) -- the first-motion delay this project is about. Why slow: one decision per
MOTION edge (every 2..3 reads at the servo's speed), its proportional share fl_up applied on that read only and the modulator capped at
+-1 step (~1.2 us of phase a read on average) -> ~33 reads for a 40 us error.
Options: (A) a one-shot phase jump: the error measured on the first edge, P set for one frame to shift the phase by it, then back (2 writes,
placed by the fresh edge); (B) the share spread over the reads until the next edge (~3.6 us a read: ~11 reads); (C) +-2 steps while
acquiring (~2x); each changes P more / differently near onset -- the long-frame hazard (1b) to be soaked.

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
