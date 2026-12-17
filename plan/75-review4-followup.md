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
| 5a' | the MODE script resets 0x07:42 after the lock's write | **C, not real.** No script in fw/sensor/scripts.c writes 0x42; set_mode does not either. |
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
