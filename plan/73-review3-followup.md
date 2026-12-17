# plan/73 — Review 3 follow-up: the sensor clock fault solved, guard fix, acquisition jump (2026-12-17)

Source: the external review of plan/72, worked through in batches. Each claim checked against code and hardware before acting.
V = verified on the rig, H = hypothesis.

## B1. Problem A (the "long-frame state") — root cause found and fixed (V)

**Mechanism: the PAW3950 times its frame clock by the host's 0x6C polls.** Stock's start-up calibration (0x22 = 1 ... poll 0:6C until
0x80, then the close) measures the interval between the host's reads of 0x6C. Its result sets the frame step. Run on the rig with our C copy
of stock's init core, with the poll start-to-start interval set exactly, the lock running, servo motion:

| 0x6C poll period | polls to 0x80 | frame after |
|---|---|---|
| 900 us | 41 | 75.90 us (fast) |
| 1000 us | 24 | 83.32 us (locked, good) |
| 1130 us | 29 | 95.54 us (the "long-frame state") |

* Boot init polls every 1.000 ms: stock's busy 940 us + a ~60 us read. Chip-select capture: 24 polls.
* Stock's runtime RESTART (0x0E07CE1C) runs from the sensor thread under its interrupt lock. Each read takes ~190 us there, so the polls
  come every ~1.13 ms (29 polls) and the clock is mis-trimmed ~+13..17 %.
* Field chain: a P write near a frame end stops the frames (plan/61 s11), the sensor resets itself ~2.5 s later and returns zeros, stock's
  4-bad-reads check (paw_tick) queues RESTART, and the clock comes back slow until the next boot.
* This explains plan/71–72: no register write ever restored it (the trim is set only by a calibration), while a core reboot or a wake
  always did (both run the boot init).

**Reproductions (V):** stock RESTART on a healthy sensor gave a slow clock 3 / 3 (lab path) and 3 / 3 (natural chain: 0:3A = 0x5A by lab
write -> bad reads -> stock's check -> RESTART). Neither a P2.08 pulse before RESTART nor a 5 / 50 ms pause after it helped.

**Fix (fw/sensor/paw_main.c `restart_fixed`):**
* The sensor thread's RESTART and CHECK cases run `my_init`: stock's init core in C, with the 0x6C poll start-to-start at exactly `pm_pp`
  us (0 = 1000).
* Then `restart_tail`, RESTART's own tail: the driver on, and the cached settings re-queued.
* `pm_stock` = 1 selects stock's RESTART again (SWD A/B).
* Gotcha found on the way: stock's init core reads 0x15 **into 0x2300BD22**, the observation byte paw_tick checks. A local copy left the
  stale bad byte in place, and the driver restarted 86 times in 2 s.
* Natural-chain A/B after the fix: fixed 4 / 4 good (one restart each, the lock back to 83.3 us within ~2 s); stock 1 / 1 slow.
* Boot is untouched: its init does not go through the sensor thread.

**Consequence:** a frame stop now costs only the sensor's own ~2.5 s dropout and no longer leaves the mouse slow until reboot. The detector
in plan/71-lf-detector-recal.patch is no longer needed for recovery.

**P2.08 (review claim: V, with corrections):**
* `sensor_init` drives P2.08 (0x48: OUTSET / OUTCLR at P2 0x5F938400) high, low 1.5 ms, high. It is configured as an output (DIR bit 8,
  PIN_CNF 3). plan/72 s3.3's "no sensor power pin" was wrong: that search covered the pin-config helper only.
* Pulsing it low over SWD (~5 ms) resets the sensor to its defaults (P 50, 06:53 = 2).
* Held low for tens of ms (two separate pokes) it **reset the whole SoC** (GRTC restarted, reset reason 0). Don't poke it by hand.
* It is not the recovery: boot and RESTART differ in the poll timing, not in the pin.

**Stock's RESTART can also fail outright.** If it runs while the sensor is still powering up (right after a P2.08 pulse) or after an SPI
glitch (seen after a Teensy reflash), 0x6C never reads 0x80, the failure branch runs, and the driver stays down until a reboot. `my_init`
keeps the same failure branch. Not yet handled: a retry after failure.

**paw_main / HWSTART race (review claim: real, narrower):**
* A hardware-started burst sets 0x2300A8F8 only in paw_tick, ~1–2 us after the compare, and not at all once A8F4 = 1. So the thread could
  lock interrupts with a burst running, and its transfers would fail silently.
* The window is ~1–2 us per 250 us read, and any k_sleep inside the command frees the bus.
* Fix: `hs_quiesce()` (= hs_disarm_wait) before irq_lock, through a weak reference. Inert in builds without KO1_MOUSE_HWSTART, including
  the one flashed now.

**Not done:** the 7:40 = 0x41 / 0x40 bracket around live 0x42 writes (optional; the guard fix below addresses frame stops at the source).

**Lab tool:** 'Z' sub 10 (fw/mouse/settings_cmd.c) queues `hard_restart(flags, pp/10)` in the sensor thread:
* bit 0: P2.08 pulse;
* bit 1: 50 ms;
* bit 2: driver flag cleared first;
* bit 3 / 4: 5 / 50 ms after;
* bit 5: `my_init`.

Results go to `pm_hr`. Scratch scripts: hr_test.py, chain_test.py, initcap.py, trim_test.py.

## B2. Frame lock (fw/motion/mouse_motion.c)

1. **The write guard was guarding the wrong instant (V).** Measured from the guard's timestamp to the 0x42 byte, `fl_gdta` = 300..357
   ticks = **19–22 us**. With fl_goff 0 the [-10, +4] us band actually sat at ~[+9..12, +23..26] us *after* the edge; the deadly zone just
   before a frame end was never guarded. Now the offset is the measured average (self-calibrating; fl_goff overrides).
2. **Same-read wait.** A write predicted in the band waits out the rest of it (<= glo + ghi + 1 us) in the same SPI end if the read has
   room, instead of deferring to the next read. 540 waits per 63 k checks, 0 deferrals.
3. **No blind P write after a > 2 ms gap.** fl_cur 0xFF waits for the first fresh edge, in both the PI and calibration branches.
4. **Outlier gate:** fl_plk cleared after 4 reads without an edge, so the first edge after a pause is no longer held back.
5. **Idle hold** 1200 -> 80 reads (20 ms).
6. **One-shot phase jump.** On the first fresh edge after >= 5 ms without one (or a gap), with |e| > 10 us and a known P near the base:
   * P = p0 - d for exactly one read, then p0; d = e / (nf x step), the step taken from the calibration (fl_cq6);
   * clamps: shorten <= 8 steps, lengthen <= 11; otherwise the other way round (a frame later);
   * up to 3 jumps per acquisition;
   * the return write is not guarded (the edges are near the target by then);
   * the first clean edge after it runs with ki 0.
   * Logged in fl_jl; off with fl_joff = 1.
   * V: jump sizes match their errors, 0..2 timeouts in ~150 jumps.

**Measurement artefact found (work/relock.py, V).**
* MOTION falls once per read only while there is new motion. At the servo's start the falls are 7..20 reads apart.
* The old rule took every read's age from the newest fall, mod a frame. For reads with no new fall that is a constant from an old edge,
  not the data's age: the "53 53 53 ..." stretches.
* plan/72 s4's slow first reads were partly this artefact.
* Fixed: only motion-carrying reads (a fall since the read before) count. The A/B below uses the new rule.

A/B jump on / off (same build, interleaved): see Results.

## B3. Other review items

* `ud_put` / `pq_rate` races (receiver): already fixed in the 2026-12-15 audit (PRIMASK sections). No change.
* `on_vec`: already removed 2026-12-15. `fx_xfer` read-back: present. `hc_fix`: CC[5] preset, bounded poll, rd fallback, bin after the
  subtraction: all present.
* IRQ 421 priority: our C `spi_init` passes a literal 4, so the build's irq421_connect redirect (stock's call site) is never reached.
  Live value: IPR[421] = 0x60 (level 3) -- set later; the literal is cosmetic. No change.

## Builds

* `builds/hs/mouse_acq_v6.{elf,hex}`: on the mouse.
  * Flags as phold_v1: --frame-lock --phase-lock 26 --grid125 --pll --slot16 --status-yield --ota, clicks fast 400, --irq-level 3,
    --clock 320.
  * The start-up path is unchanged.
* The chain simulator in the build checks fails on frame-lock builds before and after these changes (unicorn exception). Pre-existing.

## Results

**Re-lock A/B** (work/relock.py --arms on,off, acq_v6, 6 reps x 4 pauses x 2 arms; out/rig/relock_acq_ab.json):
* 24 of 48 trials logged no MOTION fall: the servo did not start inside the 500 ms log (rig flakiness; ~2000 reads, 0 MOTION falls).
* 12 trials per arm remain. Ages of the motion-carrying reads after the onset, pooled:

| reads | jump on: median / >30 us | jump off: median / >30 us |
|---|---|---|
| 1..2 (before any decision) | 25 / 46 % | 33 / 58 % |
| 2..5 (~1..6 ms) | **16 / 10 %** | 23 / 29 % |
| 5..10 | **17 / 1 %** | 20 / 6 % |
| 10..40 | 19 / 3 % | 20 / 0 % |

* Single trials with the jump: the first motion read 44..64 us, the next (~1 ms later) 14..16 us: one jump.
* Still to do: more trials, and a servo-start retry in relock.py.

**Clock trim by the calibration's poll period** (work/pm_trim_test.py; frame at P 67, the lock handed off):

| pp | 1000 | 1010 | 1020 | 1030 us |
|---|---|---|---|---|
| frame at P 67 | 81.440 | 83.540 | 85.000 | 87.020 us |
| step | 1.2179 | 1.2492 | 1.2710 | 1.3011 us |

* pp 1000 repeated: 81.440 again. The trim is reproducible to < 0.01 us.
* ~1009 us would make P 67 = 83.33 us exactly: no P dither needed (Q7: fewer writes, less jitter).
* Next: 1 us resolution in 'Z' 10 (the lab takes 10 us units now), then a trim run once after the link is up.
* Open questions: drift over hours / temperature at a fixed trim (plan/66: +0.26 % in the first hour), and the ~50 ms tracking gap of a
  calibration (do it while still).

**Trim at 1 us resolution (work/pm_trim1_test.py, V, 2026-12-17 later):**
* Method: pm_pp poked over SWD, then the natural chain (0:3A = 0x5A -> bad reads -> RESTART = my_init(pm_pp)), then P 67 under the lab.
  No reflash. 17 restarts, 0 failures.

| pp (us) | 1000 | 1005 | 1006..1012 | 1015, 1020 | 1030 |
|---|---|---|---|---|---|
| frame at P 67 | 81.68 | 81.64 **or** 83.82 | 83.72..83.80 (7 runs) | 83.74, 83.76 | 85.26 |

* **The trim is coarse, not continuous.** It has levels ~2.6 % apart (~81.7 / ~83.8 / ~85.3 / ~87 us at P 67). Near a boundary the
  same pp lands on either level (1005: once each). The poll count (21..32) does not predict the level.
* The earlier table's 83.54 at 1010 vs 83.78 now, and 81.44 vs 81.68 at 1000, are a common +0.3 % drift between sessions, not extra levels.
* **Consequence: P 67 = 83.33 us exactly is not reachable.** Best levels: ~83.8 (P 66.64 -> dither 66/67 at ~1:2) or ~81.7 (boot,
  P 68.35). A 0.3 % drift moves the fraction by ~0.2 anyway, so the lock's dither stays necessary. The trim's value is limited to picking
  a level; not worth a ~50 ms calibration at run time. Dropped from Next.
* State left: pm_pp = 0 (restarts at 1000 again); the sensor is on the ~83.8 level until the next restart / boot.

## Next

1. ~~The trim~~: coarse levels only (above); no further work.
2. relock A/B with more trials (servo-start retry); then decide fl_joff's default (on now).
3. Soak (lf_soak.py) on acq_v6: long-state catches should be 0. A frame stop now costs only ~2.5 s.
4. A retry when `my_init` fails (0x6C never 0x80: the driver stays down until a reboot).
