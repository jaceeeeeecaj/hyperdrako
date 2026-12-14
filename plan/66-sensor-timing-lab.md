# 66 -- the sensor's timing measured directly (the sensor lab, 2026-12-14)

Why: the frame lock was built on assumptions (frame = 1.25 us x P; P writes act on the next frame; the rate 1/3 at 12k) and kept surprising
us. Here they are measured: the light probe (Teensy pin 14, frxe) sees every frame's LED flash with the mouse still; the mouse's 'Z' op
(frame-lock builds, fw/mouse/settings_cmd.c) hands P to the host (fl_lab) and reads / writes any register; work/sensor_lab.py drives it.
Labels: V measured, H inferred.

## Sweep 1 -- the frame model (V, P 50..120, every P read back, fits 0.96..0.99 coherence, ~670 flashes a capture)

**frame = 1.24888 us x P - 0.156 us, residuals 0.032 us rms (max 0.081)**: linear, ~0.09 % faster per step than 1.25 us x P plus a small
offset (Teensy's clock as the reference). out/rig/lab_sweep1_*.json. Exact divisions of the 250 us read: 4 frames P 50.17, **3 frames P
66.85** (P 67 with P 66 on ~15 % of reads, not 33 %), 2 frames P 100.21, 1 frame P 200.30.
Conditions: mouse still, the probe under the lens (SQUAL ~57; shutter bytes 0x0B / 0x0C = 172 / 4 steady). The servo runs (moving on the
pad) measured P 100 = 125.34 us from MOTION, here 124.725 us: **the frame depends on the conditions** (H: the exposure) -- open.

## Sweep 2 -- when a P write acts (V, 58 writes P 100 <-> 120 at every phase; flashes timed by their dip's centroid, ~1 us)

* The frame spanning the write is **about halfway** between the old and new lengths (100 -> 120: 134..141 us, 120 -> 100: 129..139 us)
  nearly independent of where the write falls (3..124 us after a flash); the next frame has the new length.
* A write in roughly the last 20 us before a flash acts one frame later (the halfway frame comes next).
* H: the flash sits near the middle of the sensor's frame and the new P starts at the next frame boundary. Either way: deterministic.
  out/rig/lab_ptiming_100_120.json.

## Found on the way
* Lab off left the sensor at the lab's P while the lock assumed its own (fl_cur 0 = "at the build's P"): fixed -- lab off forces a write.

## The model checked, and what it says about the lock (V)

* Seeding the lock's learned rate with sweep 1's value (P 66 on 14.9 % of reads at 12k: 'Q' rate 0.149), mouse still: the light shows
  **83.31 us** frames (target 83.333): the model predicts the rate the sensor needs to 0.03 %.
* The lock's rate clamp (plan/61 s12) is centred on 1/3 (from 1.25 us x P) +- 1/8: 0.21..0.46. Here the sensor needs 0.149: **outside the
  clamp**. On the pad, moving (v7, plan/61 s13), the rate settled at 0.333. The need moves with the conditions (H: exposure), over
  ~0.15..0.35+ at 12k. So: no fixed centre is right. To do: the rate free over the physical range (P - 1 on 0..100 % of reads), and the
  runaway (the earliest-of-4 edges wrapping while the phase sweeps) stopped at its cause instead of by the clamp.

## Sweep 3 -- frame stops at idle (V, mouse still, rest disabled: bank 0 0x40 = 0x83)

Back-to-back light captures (45 ms each, ~2.7 a second); a capture with < 20 flashes or a gap > 2.5 frames counts as a stop.
| 2 min | flagged | mostly stopped | a gap (0.2..23 ms) |
|---|---|---|---|
| rate 0 (P 67 constant, no writes) | 32 / 327 (10 %) | 12 | 20 |
| rate 0.149 (P 66 on ~15 % of reads: ~30 % of reads write) | 117 / 327 (36 %) | 37 | 80 |
The frames stop for milliseconds now and then even with no P write; the writes make it ~3.6x as frequent. Open: what else stops them.

## The frame clock drifts; the exposure does not set it (V)

P 67 constant, 10 min, 1242 points (shutter 0x0C:0x0B, SQUAL, light-measured frame): the frame 83.62..83.91 us (median 83.74), a slow
smooth drift (-0.003 us / min here; 83.55 right after boot, 83.77 an hour later: +0.26 %); the shutter stepped 953 -> 894 -> 839 and the
frame did not follow (correlation +0.09; SQUAL -0.02). **The sensor's frame clock is its own oscillator, drifting a few 0.1 % (H:
temperature).** Sweep 1's model holds at one moment; the scale moves. For the 12k lock: frame(P 67) 83.5..84.0 us -> the learned rate
needed 0.13..0.53 -- beyond the clamp (0.21..0.46) at both ends: the per-boot lock failures (plan/61 s13) are a sensor running cooler or
warmer than "1/3" allows. The drift is slow: a free learned rate tracks it.

### Stops vs the exposure (V, P 67 constant, 8 min, the shutter read at every capture)
104 / 1117 captures with a stop; 3 of them next to one of the 3 shutter changes, 101 elsewhere: **not the exposure.** The gaps: 0.25 ms ..
26 ms; ~half are whole numbers of frames (+-0.1: flashes missing or too weak for the detector -- the probe's dips are only ~35 counts
deep), half are not (the frames came back at another phase: a real stop or a changed frame). Needs a stronger light signal to separate.

## The lock changed from this (fw/motion/mouse_motion.c, built as builds/hs/mouse_flock_hs_v10.*, not yet on the mouse)
* FL_RMAX 0.5 -> 0.95 step a read; the rate learns only while |e| < a quarter frame (the runaway's cause: the earliest edge wrapping when
  far off); the clamp around 1/3 off by default (fl_rclamp 0; 'A' [12] = 3 still sets one).
* Validation needs motion (MOTION edges): the servo, with the probe out from under the lens.

## Holding the phase through pauses (V / H, 2026-12-14)
* The lock's flywheel in a pause is its learned rate. A rate off by d steps a read moves the phase d x 3 x 1.25 us a read: to hold it
  for ~1 s the rate must be right to a few 1/1000 step, for seconds to ~1/10000. Seeding the rate from a light-measured frame (+-0.02 us ->
  +-0.016 step) or 1/16 off: both lose the phase within ~1 s (light phase vs the reads every 1.8 s, 40 s each) (V).
* v11 (builds/hs/mouse_flock_hs_v11.*, not flashed): fl_ravg, the learned rate averaged over ~512 decisions near the lock (~0.2 s of
  motion), is the flywheel after FL_PAVG (8) reads without an edge (H: ~1 s hold). Beyond that only a phase measurement holds it: the
  0x01:53 probe (option B) is compiled out (FL_TAILSPI, never defined in the build); else the first motion re-locks in ~6..8 ms.
* The sensor warmed back: frame(P 67) 83.75 us at the time (83.52 three hours earlier): the rate needed back at 1/3.
* To validate with motion (the servo, the probe out): v10 vs v11, the lock's onset recorder (fl_olog: the first edges after >= 50 ms
  without) for the phase error at the first motion, plus the multi-boot run and a freeze count.

## The pause probe in the tail: deadlocks the sensor thread (V, 2026-12-14, v12 = v11 + KO1_FL_TAILSPI=1 + --frame-lock-pause probe)
* After boot the probe ran 20 times (fl_pd[5]), then **0x2300A8F4 (paw_main's "command running") stayed 1**: every later probe refused
  (fl_pd[3] = 554k of 554k), and with it paw_tick's burst, es_try, the hardware start and fl_apply's P writes -- the mouse would not have
  tracked. paw_main sets it before a command and clears it after; stuck at 1 = the sensor thread blocked inside a command (H: a stock
  blocking transfer's END lost -- fl_take masks IRQ 421 and fl_give clears its pend; an END of the thread's transfer landing in that
  window never gives its semaphore). plan/59 rule 2 ("no SPI work in the tail") stands. v11 restored: the flag 0.
* KO1_FL_TAILSPI stays a build switch (src/mouse_build.py), off, not to be used. A pause probe would have to run in the read chain's own
  slot (the SPI end, the bus free, no pend games) within a tight time budget.
* Note for SWD reads: source builds move stock's RAM (relink .bss): a stock address A is at r_bss + (A - (0x2300AAC8 - 19544)) here.

## 0x01:53 against the frames: a frame-phase marker on the SPI (V, 2026-12-14, builds/hs/mouse_flock_hs_v11zb)
* Method: work/reg_vs_light.py. The lab's 'Z' 4 reads BANK:REG 128 times back to back (~21 us apart, GRTC-stamped); the Teensy captures the
  light and every chip-select fall on one clock. The samples are placed on their own chip-select falls (95..100 %). The flashes inside the
  sampling window are predicted from a fit of the clean ones outside it: coherence period, then least squares, skipping dips within 8 us of
  any chip-select fall. Fit residual ~1.8 us a flash.
* **0x01:53 takes a new value once per frame**: 37 changes over 36.6 frames, 2 values in 321 of 322 frames. The values look random
  (0..255, any step).
* **The change sits at a fixed time after the flash, not a fixed fraction of the frame:**

  | P | frame (µs) | changes at one phase | change after the flash centroid (µs) |
  |---|---|---|---|
  | 60 | 73.03 | 233/242 | 44.92..45.11 |
  | 67 | 81.53 | 302/332 | 47.60..47.76 |
  | 75 | 91.26 | 131/132 | 46.68..46.98 |

  The ranges are the latest old sample and the earliest new one across all runs. The ±1.4 µs between P values is likely the flash centroid
  moving with the exposure (H).
* SQUAL (bank 0 0x07, also in the burst) changes at 49.80..50.06 us after the flash at P 67 (183/196 changes; 33 changes over 36.6
  frames: its values span only 114..126, so a frame can repeat one). So the frame's results land ~48..50 us after the flash: 0x01:53
  first, SQUAL ~2.2 us later.
* Use (H): this is the frame's phase readable over SPI alone, with no MOTION edge and no light. Reading it a few times around the expected
  change brackets the phase; that's the missing observable for holding the phase through pauses. It has to run in the read chain's own
  slot (see the deadlock below), not in a thread or the tail.
* Earlier data (v11z) showed runs of 4..7 frames with no change and 29 % 0xFF reads. Both were artefacts of the sampler sharing the bus
  with the 4 kHz bursts (below); on v11zb: 0 of 1152 reads were 0xFF, and every frame changed.

## The lab sampler hung the settings thread: stock's spi_abort (V, 2026-12-14)
* Seen twice on v11z: the settings link dead, zs_n stuck mid-run (14, then 50 of 128), the bus flag 0x230084CC free (1), paw_bank
  left at 1, the core idle (PC samples: 79 % arch_cpu_idle). So the thread was blocked, not spinning, and held no bus.
* Cause: paw_tick (ours, as stock) calls spi_abort ([0x2300A864] = 0x0E06BC70) after **two refused burst starts in a row**. The 'Z' op
  held the bus for half of every 21 us; two refused bursts were likely within a few ms. The abort's STOP takes the END of the thread's
  blocking transfer (0x0E06BD78), so its semaphore is never given and the thread blocks for good. It doesn't need the hardware start: the
  second hang was with hs_on = 0. Also: while bank N was selected, the bursts in between read bank N (four bad bursts restart the driver).
* Stock avoids this: paw_main holds the "command running" flag 0x2300A8F4 over its register sequences, so paw_tick returns before trying.
  Fix (fw/mouse/settings_cmd.c, 'Z' 2/3/4): the flag taken 0 -> 1 atomically (bounded wait if paw_main has it), re-set if paw_main clears
  it under us, 300 us for a burst already started, the bank checked against paw_bank each read, the flag cleared at the end only if ours.
  v11zb: 52 sampling runs, no hang, the link answers after.
* The same route (a refused-burst abort, or an END cleared under a waiting thread) is the likely mechanism of the tail-SPI deadlock above.
  Rule: **any SPI user outside the read chain holds 0x2300A8F4 for its whole sequence**, or it can be aborted under its blocking transfer.
  Audit of callers: in our code only the 'Z' op called paw_rd / paw_wr from a thread. Stock's sensor commands (855 register calls in 16
  functions, mostly reached indirectly) run in sensor_worker_thread (0x0E07CEAC). It sets 0x2300A8F4 to 1 (0x0E07CECE), waits up to two
  sleeps of 4 for the tick's burst flag 0x2300A8F8, then calls spi_abort itself, raises basepri to 0x60, dispatches, and clears it at 0x0E07CFCE
  (the commands' common exit). Not traced call by call: that the big init scripts (0x0E08335C..) run only from the worker or before the ticks start.

## The frame clock, this session (V)
* P 60 -> 73.05 us, P 75 -> 91.33 us: 1.2189 us a P step, against 1.24888 in sweep 1 (−2.4 %). P 67: 81.47..81.53 us now, 83.52 then
  83.75 earlier the same day. The sensor's frame clock moves by ~3 % over hours; the lock's learned rate has to follow it (it does: fl_r is
  learned, not fixed). Cause not measured (temperature, H).
* sensor_lab.dips(): the dip threshold now from the 1st percentile, not the minimum. One isolated spike deeper than the flashes (SPI
  coupling, ~65 counts against ~30) had hidden ~95 % of the flashes in 7 of 34 captures.

## The lock at the sensor's clock: the base calibrated (V, 2026-12-14 evening; builds/hs/mouse_flock_hs_v11zl)
* Wireless (link mode), servo bursts (quick_cmp, Teensy data age): **v11zd's "lock" held 83.3 us frames with a standing phase error** (fl_e
  ~ -37 us, the rate pinned at -FL_RMAX): data age mean 46 / p90 61 us. Cause: the base P is ceil(frame / 1.25 us) = 67, the sensor's step
  was 1.2189 us that day (P ~69 needed); the rate (one P excursion a read at most) can't make up > 1 step, so a constant error kept the
  proportional steps going.
* Tried and reverted (V): the base moved on the rate (ran away: the earliest-of-4 phase reads early while the phase sweeps, P 75, 88.9 us
  frames); a 1.9-step rate with two-step excursions (overshoot, frames 77..86 us); the median of 4 as the phase (rate pinned the other way,
  80..92 us); the base set to 68 by hand with the old estimator (rate ran to -1.8). The earliest-of-4 works when the base is right.
* **Now: the base calibrated at the first motion** (fl_decide, fl_cal): P held at the base, the edge's time after its read drifts by
  nf x frame - read period each read (mod a frame); 32 reads of it give the frame at that P and the P the read's share needs (fl_cq6 4413 /
  64 = 68.95 -> base 69, the fraction seeds the rate). Again when the rate stays pinned 512 decisions. The base also moves from a proven
  lock (64 decisions within 1/8 frame, the long average past 3/4 step).
* Result, 5 bursts: frame 83.3 us every one; data age mean 18.9..22.4 us (one 30.2), p90 24.4..35.1 us -- against alpha.8 (13.3k, no lock)
  35 / 67 and v11zd 46 / 61. Open: the base flipped 68 <-> 69 six times in ~1 min and the rate touched its cap; the lock held through it.
