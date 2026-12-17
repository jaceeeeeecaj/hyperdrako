# plan/75 — Review 4 follow-up: the acq_v6 audit checked, acq_v7 (2026-12-17)

Source: the external review of plan/74 and commit 6812a7b. Each claim checked against the code before acting. V = verified on the rig,
C = checked in the code, H = hypothesis.

## Verdicts on the five "bugs"

| # | Claim | Verdict |
|---|---|---|
| 1 | fl_gdta measured to the 0x42 transfer's start, not the latch | **C, real but smaller than claimed.** `tw` was taken after the 0x7F write, before `fl_wr(0x42)`. The value byte is in at the transfer's END: CS down, 4 SPIM writes, START, 2 bytes at 8 MHz -- ~3 us, not 8..10 (the tSWW spin comes after CS up). The band was shifted ~3 us late. Also: a waited write's `tg = now + wt` fed preemption in the wait into the average. |
| 2 | fl_jst 3 holds P at p0 until the first clean edge | **C, real.** p0 is the integer base; the true P is p0 + the modulator's fraction (up to +-1 step). Held there, the phase drifts up to ~1.25 us x 3 frames = 3.7 us a read, over the 7..20 reads between onset edges. (The review's "untrimmed P 69 drifts 1.65 us/read" mixes this with the base; the mechanism is right.) |
| 3 | Jump math: M in {2,3,4} cliff, fl_r ignored, return write unguarded | **H, plausible; now measured, not assumed.** Frames at T1 = (p0 - d) steps within one 250 us read: 250 / T1 is not an integer for any d != 0, so how many frames run at the jump's P depends on the phase, error up to ~|d| x step (d = 11: ~14 us). The fraction ignored is <= 1 step x 3 frames (~3.7 us). The return write's guard: its prediction is the target (the jump aims there), so a predicted-phase guard would never fire -- the risk is the unknown M error, bounded by the clamp. Smaller clamps bound both. |
| 4 | fl_jr off by one | **C, real.** fl_apply runs in the SPI end before rt_work; rt_n counts up after rt_work. An edge later in the return write's own read slot gets fl_trn = rt_n + 1 and passed `(n - fl_jr) <= 0` -- the very half-changed edge the test was written to skip. |
| 5a | restart_fixed leaves fl_cal | **C, real (minor).** The gap rule already sets fl_cur 0xFF after the restart's > 2 ms gap; the rate calibration stayed. A restart can land on another trim level (plan/73: the levels). |
| 5a' | the MODE script resets 0x07:42 after the lock's write | ~~not real~~ **Wrong verdict, corrected (review 5): real.** The scripts are in fw/sensor/scripts.h (scripts.c is the interpreter, the only file searched): startup writes 07:42 = 0x28, mode_b/c/d = the build's FL_PB, copy1..3 = 0x28. Fixed in acq_v8 (below). |
| 5b | no retry when 0x6C never reads 0x80 | **C, real** (plan/73 Next 4). |
| 5c | rd(0x6C) context switches add jitter to the trim | **Moot.** The trim is coarse (plan/73: levels ~2.6 % apart); polls are start-to-start anyway. |

The review's Q2 / Q5 premise (trim P 67 to 83.33 us, then short pauses hold phase with no writes) is ruled out by plan/73's 1 us sweep:
the levels are ~81.7 / ~83.8 / ~85.3 us at P 67, so P keeps a fraction and drifts at the held integer. Its direction stands: during a
short pause the held P drifts (fl_phold 80 reads = 20 ms, then held) -- a longer flywheel is the lever there, testable by SWD (fl_phold).

## acq_v7 changes (all runtime; the start-up path untouched)

fw/motion/mouse_motion.c:
1. `fl_wrt(..., &te)`: the 0x42 write timestamps its END; fl_gdta = END - guard time. Waited writes (fl_gwt) left out of the average.
2. fl_jst 3: the flywheel (fl_sd(p0)) runs while waiting for the first clean edge. `fl_jold` bit 0 = old behaviour (SWD A/B).
3. `fl_jr = rt_n + 1`. `fl_jold` bit 1 = old.
4. Jump knobs by SWD: `fl_jsh` / `fl_jln` (clamps, 0 = 8 / 11), `fl_jbias` (us early, s8, 0 = on target). Defaults unchanged until
   measured.
5. `fl_jx[16]`: each jump's outcome, the first clean edge's error (s16 ticks) | reads to it << 16 (0xFFFF0000: none in 64 reads).
   Paired with fl_jl. This tests claim 3 directly: residual vs d.
6. `fl_rreq` / `fl_rack`: the sensor thread's restart request; rt_work recalibrates the rate when they differ (one writer each).

fw/sensor/paw_main.c:
7. `init_retry`: up to 3 attempts -- the init core; again after 20 ms; the boot's P2.08 pulse (1.5 ms low, as sensor_init) + 50 ms, again.
   Then stop. pm_rs[3] failed attempts, pm_rs[4] the last one's attempts (4 = gave up). On success fl_rreq++. Used by restart_fixed and
   'Z' 10 bit 5.

work/relock.py: `x` before each servo command (as pause_curve.py), one retry when no onset is logged, --log-ms 800, and each trial's new
jumps (d, e, residual) printed and saved under "_jumps".

## Results (V)

* Retry (work/pm_retry_test.py, no motion): normal restart 1 attempt, 24 polls, 40.6 ms. P2.08 pulse then the core at once: 1 attempt
  (the core's own 0x3A reset + 9.5 ms is enough). Forced failure (pp 100 us: 0x80 never within 60 polls): 3 failed attempts counted,
  gave up after 144 ms with the pulse attempt included, no SoC reset; a normal restart then recovered (23 polls).

**Trim register hunt** (the review's Test 2; work/sensor_dump.py, banks 0, 2..0x15, 0x40..0x7E, 2 passes, after the init core at 1000 and
at 1030 us; bank 1, 0x16 and 0x17+ not read). 120 registers live (differ between passes). Stable and different: 00:6E/6F, 08:57, 08:62,
0B:55, 0D:63..65. Then only those, after the init core at each pp (no motion):

| pp (us) | polls | 08:57 | 08:62 | level (plan/73, frame at P 67) |
|---|---|---|---|---|
| 1000 (x3) | 24 | 0x0B / 0x0C | **0x18** | ~81.7 |
| 1010 | 28 | 0x09 | **0x1C** | ~83.8 |
| 1020 | 32 | 0x08 | **0x1C** | ~83.8 |
| 1030 | 29 | 0x08 | **0x1D** | ~85.3 |
| 1050 | 17 | 0x06 | 0x1E | (not measured) |
| 900 | 41 | 0x01 | 0x1F | ~75.9 (plan/73 B1) |

* 00:6E / 6F and 0D:63..65 move between reads at the same pp: live, not the trim.
* **08:62 (H): the trim code.** Same value for the two pp that gave the same level (1010 / 1020: 0x1C), different for each other level,
  monotonic from 1000 to 1050. 900 (0x1F, the fast clock) breaks the order: a wrap or a different field, unknown.
* 08:57 drifts with pp within a level (1010: 9, 1020: 8) and ticks between reads (0x0B / 0x0C): a measurement, not a setting.
* Not tried: writing 08:62 directly. If the clock follows it, a trim without the ~40 ms calibration and its tracking gap (and maybe codes
  between the levels). A frame measurement needs the servo.
* State left: init core at 1000 (08:62 = 0x18, the boot's level).

**A reset seen during the dumps (not the restart, H):** the boot log showed a stock software reset (0x0E06B664, from 0x0E069F67) ending a
session. Its uptime word counts stock's 1 ms tick, which stops while the mouse idles (read "1.2 min" six times over a minute), so a
session's length there is not wall time. The same reset is in the log before acq_v7 (a 46.9 min session). Likely stock's own idle
sleep / wake path during the long still dumps; the caller not yet identified.

## Test 1: the jump fixes on / off (V)

work/relock.py on acq_v7, 6 reps x pauses 0.1 / 0.5 / 2 / 10 s x arms new (v7) / old (fl_jold 3: P held after the return, fl_jr = rt_n) /
off (fl_joff 1); out/rig/relock_v7_t1.json; 72 / 72 trials with an onset.

**Rig fix first.** The "no onset" trials (half of plan/73's A/B; 16 of the first 25 here) were the servo stopping: relock.py never read the
Arduino's per-move lines, the host's buffer filled, the Arduino blocked on its serial writes. Now drained at every servo command.

Each jump's outcome (fl_jx: the first clean edge's error after it; work/jump_outcome.py):

| arm | jumps | abs residual median | > 10 us | > 18 us |
|---|---|---|---|---|
| old (v6 behaviour) | 166 | 12.8 us | 108 | 56 |
| new (v7) | 89 | **4.4 us** | 7 | **0** |

* Bugs 2 and 4 were real and their fixes work: the old arm's residuals spread +-40 us (wraps); the new arm's sit at +1..+7 us.
* **Claim 3 (the M in {2,3,4} cliff) is not supported:** in the new arm d = -11 / -10 land at +0.8..+7 us, no wider than d = 3..6.
* What remains is a systematic **late** landing, median ~+4 us: shortening jumps undershoot (shift ~0.8..1.2 us / step / frame vs ~1.22),
  lengthening ones overshoot (~1.4). fl_jbias 4 targets it (test 2).
* Ages / lock time per pause: 6 trials per cell, too few to rank the arms by these; the jump outcome is the sharper measure.

## Review 5 (the same day): the scripts write 0x07:42 -- acq_v8

* `set_mode_end()` (fw/sensor/paw_main.c), at the end of every set_mode: `fl_preq++` (the motion side sets fl_cur 0xFF -- P unknown, written
  at the next fresh edge, never blind -- while the lock is on; with it off left pending), and a restart's recalibration request
  (`pm_recal_pend`, set by init_retry) goes out here, after the MODE message restart_tail queues last. Before, fl_rreq went out with
  script_startup's 07:42 = 0x28 / 06:53 = 3 still live.
* Both requests are now handled before the calibration branch (they were after it: ignored while calibrating).
* The review's Vernier point (pick the (level, integer P) pair nearest 83.33 us: fewer P writes, less held-P drift) goes on Next. Today's
  numbers: boot level P 68.35, ~83.8 level 66.64, ~85.3 level 65.49 -- and +-0.3 % session drift moves the fraction by ~0.2. Measure the
  write rate per level rather than assume.
* fl_wdly in fl_gdta: correct as it is (the delay really moves the write; the guard must predict it).
* acq_v8 also makes the 4 us early bias the default: `FL_JBIAS 4` (test 2); `fl_jbias` now adds to it (-4 = on target).
* `builds/hs/mouse_acq_v8.{elf,hex}` on the mouse. Start-up path: `set_mode_end` (two RAM counter increments through weak symbols) runs
  in set_mode, which the boot's queued MODE reaches; nothing else. Booted fine (fl_preq 1 = fl_pack 1 after boot).

## Test 2: the jump's bias and clamps (V)

acq_v7, 6 reps x 0.5 / 2 / 10 s x arms new / bias4 (fl_jbias 4) / cap6b4 (bias 4 + fl_jsh = fl_jln = 6); out/rig/relock_v7_t2.json; 54 / 54.
(A first run is invalid and kept as relock_v7_t2_INVALID_jold3.json: test 1's last arm had left fl_jold = 3 set, so every arm ran the old
behaviour. relock.py now resets every lab knob each trial unless the arm sets it, and at the end.)

| arm | jumps | residual median | p10 .. p90 | > 10 us late |
|---|---|---|---|---|
| new | 71 | +4.9 us | -1.8 .. +9.3 | 7 |
| **bias4** | 67 | **+0.8 us** | **-5.4 .. +5.8** | **0** |
| cap6b4 | 86 | +1.2 us | -6.2 .. +11.5 | 11 |

* Bias 4 adopted (acq_v8 default). The clamps stay 8 / 11: capping at 6 needs more second jumps and widens the late tail.
* |d| >= 7 vs <= 6 (new arm): +6.1 vs +4.8 us median -- no cliff (claim 3 again not supported).

## Test 3: fl_phold 80 vs 400 on short pauses (V)

acq_v8, 8 reps x 0.1 / 0.2 / 0.5 s; out/rig/relock_v8_t3.json; 48 / 48.
* No measurable difference. The first motion read's age is spread over the whole frame in both arms even after 0.1 s (p80: 16..73 us,
  p400: 0..69 us); reads 1..3 > 30 us: 6 / 24 vs 7 / 24 (0.1 s), 6 vs 5 (0.2 s), 6 vs 6 (0.5 s).
* So the phase is not held over 0.1 s by the rate flywheel (H: the sensor clock's own wander; the review's estimate of 10..17 us at
  0.1 s assumed a trimmed P and no wander). fl_phold stays 80 (fewer idle writes for no loss).
* 0 sensor restarts over the run (pm_rs), fl_gaps 3: the longer flywheel caused no frame stops (24 trials; weak evidence).

## Test 4: recalibration after a restart (V)

work/pm_recal_test.py, acq_v8, 2 reps: 'Z' 10 flags 36 -> init_retry + restart_tail. 1 s later (no motion): fl_preq / fl_rreq both +1 and
acknowledged, fl_cur 0xFF, fl_cal 0. Within 0.3 s of motion: fl_cals +1, fl_cal 1, P back at 68..69 (base 69). Both reps the same.

## Test 5: writing 08:62 (V, inconclusive)

work/pm_trimreg_test.py: the init core at 1000 us, 08:62 written by lab 'Z' 2, the frame at P 67 with the servo.

| written | runs | frame at P 67 |
|---|---|---|
| nothing (control) | 3 | 81.38 .. 81.44 |
| 0x18, 0x1D, 0x14 | 1 each | 81.44 / 81.46 / 81.46 |
| **0x1C** | 4 | **83.58, 81.46, 83.50, 81.42** |

* **08:62 is not a static trim code** (correcting the hunt above): after the same init it reads 0x12..0x1C, and 0x06..0x08 after motion;
  a written value does not read back (0x1C -> 0x15, 0x13, 0x17). The earlier "one value per level" readings were all taken still.
* Yet 0x1C gave the ~83.5 level in 2 / 4, the others never (0 / 8). Suggestive (p ~0.1), not shown. H: a live register (a loop's state)
  that a write can push across a level boundary.
* State left: init core at 1000 us (boot level).

**Test 5 repeated (V):** 0x1C vs control interleaved, 10 + 5 more each (pm_rs logged in the last batch: no natural restart in any run).
* All batches: 0x1C 6 / 20 on the ~83.6 level, control 1 / 23 -- the init core at 1000 itself sometimes lands there (also seen in Next 2).
  A skew (p ~0.04 after several looks), not a usable trim: the value never reads back, the effect is ~1 in 3. Dropped.

## Next 2: the P-write rate per clock level -- the review's Vernier point (V)

work/pm_wrate_test.py, acq_v8: the init core at pp, 2 s of motion, then writes / reads over 4 s of motion (~28 470 reads).

| pp (us) | base P landed (runs) | writes a read |
|---|---|---|
| 1000 | 68 (x2), 67 (x1) | 0.72, 0.74; 0.44 |
| 1010 | 67 (x2) | 0.56, 0.61 |
| 1030 | 66, 64, 67 | 0.76, 0.10, 0.56 |
| 1040 | **64 (x6)**, 68 (x1) | **0.09..0.12**; 0.76 |
| 1050 | 68 (x2) | 0.70, 0.71 |
| 1060 | 64 (x2) | 0.09, 0.10 |

* **The review was right where it lands:** the level that needs P ~64.1 cuts the lock's writes ~7x (0.10 vs 0.72 a read) -- the
  modulator's fraction is near 0 there today.
* The level is not a function of pp: 1050 lands on the boot level, 1040 and 1060 on the P 64 one, 1000 sometimes on P 67. 1040: 6 / 7.
* Tracking the same either way (relock 0.5 / 2 s x 6, reads 9+): P 64 level median 19.6 us, p99 24.7, 0 / 144 > 30 us; boot level
  (that run landed P 67) 17.9, p99 32.1, 2 / 144. out/rig/relock_v8_lv104.json, _lv100.json.
* The fraction drifts with temperature (~0.2 P per 0.3 %), so "near 0" holds only near today's conditions.
* To use it: a calibration at pp 1040 once after boot, checked (base P 64 after the recalibration, else again) -- ~40 ms without tracking
  each, while still; the start-up path untouched if it runs from the sensor thread after the link is up. Not built: fewer writes did not
  show better latency here, and the gain shrinks as the clock drifts. Worth it only if the writes themselves cost something measurable
  (frame-stop rate in the soak, or the radio).

## Next

1. ~~Test 5 with more trials~~ (above: dropped).
2. ~~The Vernier check~~ (above).
3. ~~Soak~~ (V): work/lf_soak.py on acq_v8, 20 power-on boots x 6 bursts (pauses 1..10 s, one 16 s); out/rig/lf_soak_v8.jsonl.
   **0 long-frame catches in 120 bursts**; frame 83.32..83.36 us in every burst; age mean median 18.8 us (17.2..20.5), p90 median 23.6
   (max 26.7); **0 natural restarts** (pm_rs), 0 deferred writes (fl_gdef); one calibration per boot. The 4 natural restarts counted
   earlier on acq_v8 came during the lab tests (08:62 writes, lab hand-offs, restarts back to back), not from normal use -- their exact
   cause not caught (pm_rs carries no time).
4. ~~Why the phase is not held over 0.1 s~~ (V): relock on acq_v8, fl_phold 80 vs off (0xFFFF: the flywheel through the whole pause), 8 reps
   x 0.1 / 0.5 / 1 s; out/rig/relock_v8_t3b.json. The first motion read's age within 19 +- 10 us:

   | pause | phold 80 | phold off |
   |---|---|---|
   | 0.1 s | 2 / 8 (ages 2..55) | **6 / 8 (13..32)** |
   | 0.5 s | 0 / 8 | 3 / 8 |
   | 1 s | 3 / 8 | 1 / 8 |

   * The flywheel holds the phase over ~0.1 s; by 0.5..1 s the clock's own wander (plan/69 s2.2: +-20..40 us per 0.33 s) has spread it.
     Test 3's 400 reads (100 ms) most likely ran out just before the onset (the servo's start adds tens of ms to the nominal pause).
   * **1 natural restart (pm_rs) during this run** -- the first since the clean soak; the only change was dithering through the pauses
     (plan/71: pause dithering preceded the long-frame catches). Not tied to a trial (pm_rs carries no time); one phold-off 0.1 s trial
     took 90 ms to lock.
   * Trade: one read per pause (the jump fixes the next within ~1 ms) against a ~2.5 s dropout risk. **fl_phold stays 80.** A restart
     timestamp (pm_rs with the GRTC time) would let the soak attribute restarts.
   * pause_curve.py was not used: its reference capture runs the LED probe during motion (the probe sits at the lens).
