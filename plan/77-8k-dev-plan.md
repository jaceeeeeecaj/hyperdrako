# plan/77 — 8 kHz development plan: frame lock, onset and pipeline at 125 us reads (draft for expert review, 2026-12-17)

**Audience.** This plan is written for an expert reviewer (human or model) who will read it **together with the code**, amend it, and
return a revised version that becomes the working plan. It helps to know:
* **PixArt optical sensors** (PAW3950 / PAW3395 / PAW3399 / PMW3389 / PMW3360): bank switching via 0x7F, the motion burst 0x16, the MOTION
  pin, the frame-period / frame-rate registers (here bank 7 reg 0x42, "P"), shutter and exposure limits vs frame period, SQUAL, rest
  modes, run-mode frame-rate presets, corded "motion sync" (read twice after MOTION at a fixed interval, 8 kHz max).
* **Nordic nRF54H20 radio core** (Cortex-M33 at 320 MHz): TIMER130 (the read timer, 16 MHz ticks), TIMER132, GRTC (1 us), GPIOTE130,
  DPPIC13x / PPIB, SPIM130 (8 MHz), NVIC priorities and Zephyr's BASEPRI irq_lock; a 125 us proprietary radio slot locked to USB SOF.
* **Control / timing theory:** a discrete phase-locked loop whose actuator is a quantised frequency (frame period) with a first-order
  sigma-delta modulator; phase detector from a sparse, motion-gated event; acquisition vs tracking; holdover; beat between two
  free-running clocks (frame vs read); deadline / slot scheduling and latency budgets.

**Ground rules.**
* The code is the ground truth: `fw/motion/mouse_motion.c`, `fw/motion/onset.c`/`.h`, `fw/sensor/paw_main.c`, `fw/sensor/scripts.h`,
  `src/mouse_build.py` (lines below as of commit 9571959).
* Tags: **V** verified on hardware, **H** hypothesis, **U** unknown. Keep them when you amend; change a tag only with evidence.
* Repo rules apply to every step: `CLAUDE.md` (the **brick rule**: state for every build whether it touches the start-up path; never
  hand out a start-up-touching build that has not run an emulated boot), `plan/53-rigor.md` (one owner and an invariant per shared
  variable, every failure path handled, lifecycles tested), `plan/55-hot-path-isolation.md` (one hot-path change per release, declared
  gates), zero-init / no `.cdata`.
* Prior briefs: plan/69, 72, 74 (frame lock reviews), plan/75 (their follow-up), plan/76 (onset read on the lock). This plan does not
  repeat their content; it applies it to 8 kHz.

**What we want back** (section 9): a corrected and re-ordered plan; for each workstream the mechanism you expect, concrete algorithms and
parameters, register-level facts with confidence and source (datasheet, application note, vendor code, analogy), and what to measure
first. "Unknown" is better than a confident guess: a wrong lead costs rig days.

---

## 1. Goal

Make 8 kHz polling (125 us reads and reports) at least as good as today's 4 kHz build on every sensor-side metric, and better where 8 kHz
should be better (time from motion to the first report). Today it is worse on most of them (section 3).

Targets (measured with the rig and tools of section 7, link mode, 6400 DPI):

| metric | 4 kHz today (acq_v9on) | 8 kHz today (acq_v8) | 8 kHz target |
|---|---|---|---|
| data age, steady (reads 7-40), mean / p99 | 18.7 / 29.5 us | 21.7 / 111.4 us | <= 19 / <= 30 us |
| re-lock (reads 2-6), mean / p90 | 22.4 / 28.6 us | 39.0 / 109.3 us | <= 23 / <= 30 us |
| read 1 data age, mean | 18.3 us (onset read) | 59.1 us | <= 20 us |
| MOTION edge -> first read, p50 / p90 | 15.8 / 24.9 us (onset read) | 67.4 / 114.6 us | <= 16 / <= 25 us |
| frame slips (age > one frame - margin) | ~0 | p99 shows them | 0 in the soak |
| natural sensor restarts (soak, 20 boots x 6 bursts) | 0 | not measured | 0 |
| host: report interval p99 in motion, missed polls | (plan/30) | U | no worse than 4 kHz scaled |

---

## 2. The system at 8 kHz (what changes from 4 kHz)

* **Reads:** TIMER130 period rd = 2000 ticks (125 us), phase-locked 26 us before every radio frame build (`--phase-lock 26`; at 8 kHz
  every 125 us slot carries a report: stock pacing B39D = 1, plan/29 table).
* **Frames per read (nf):** chosen at run time, `mouse_motion.c:5453`:
  `nf = fl_nf ? fl_nf : (rd + FL_PB*10) / (FL_PB*20)`. With the 12k-lock build (FL_PB 67) at 8 kHz: nf = **1**, p0 = ceil(ft/20) +
  fl_pbo -> **104** observed (fl_p0c), target fl_tgc = ft - FL_MARGIN = 2000 - 288 = **1712 ticks** (107 us). So at 8 kHz the sensor runs
  **8 kfps, 125 us frames**, not 12 kfps. (V: fl_rdc 2000, fl_nfc 1, fl_p0c 104, fl_tgc 1712, read over SWD at 8000 Hz.)
* **Mode scripts** write 0x07:42 = FL_PB (67) on every mode change (scripts.h mode_b/c/d); `set_mode_end` raises fl_preq and the lock
  re-learns P (plan/75 review 5). At 8 kHz the base it re-learns to is ~104, so every mode change is a large P excursion. (V for the
  mechanism at 4 kHz; at 8 kHz U.)
* **Time constants are counted in reads**, so at 8 kHz they are half as long in time: FL_PAVG 8 (1 ms), FL_PHOLD 80 (10 ms), FL_JPN 20
  (2.5 ms), FL_CALN 96 (12 ms), FL_RAVG_N 512 (64 ms), FL_CPIN 256, FL_CUNL 2048, FL_LLK 4, ON_IDLE 4 (0.5 ms), FL_RMAX 0.95 step a read.
  None of them was chosen for 8 kHz.
* **Actuator authority scales with nf.** One step of P (~1.22..1.27 us, the trim, plan/74 s2) held for one read moves the phase by
  nf x step: 3.75 us at 4 kHz (nf 3), **1.25 us at 8 kHz (nf 1)**. The modulator's output is clamped to +-1 step a read (`fl_sd`, 5335),
  so the PI's maximum slew is ~15 us/ms at 4 kHz and **~10 us/ms at 8 kHz**, while the phase range to cover is +-62.5 us (a frame) instead
  of +-41.7.
* **The one-shot jump** (5512.., decision 5552..; d = round(e / (nf x step))) is clamped to 8 steps shorter / 11 longer (FL_JSH / FL_JLN,
  5371), up to FL_JMAXN 3 jumps. At nf 1 that is **at most 10..14 us of correction per jump** against errors up to 62.5 us. (H: this,
  with the slew limit, is why reads 2-6 at 8 kHz have p90 109 us: uncorrected phase errors wrapping past the read.)
* **Margin.** FL_MARGIN_US 18 (5190) is absolute; at 125 us frames a slip costs a whole 125 us frame (the p99 111 us), at 83 us it cost 83.
* **The P write** (`fl_apply`, 5874): `0x7F=7; 0x42=P; 0x7F=0`, three polled transfers ~40 us starting ~20 us after the read, at level 3,
  plus the guard's busy-wait (<= ~15 us) and its defer rule `now + wt + 960 > fl_rdc` (60 us headroom: at rd 2000 that is half the
  period). At 8 kHz every read's SPI end is ~2x as frequent; the write window between a read's END and the next read is ~100 us.
* **Onset read** (plan/76, `--onset-read`): ON_GUARD 30 us is 24 % of a 125 us read (12 % at 4 kHz); untested at 8 kHz.
* **The radio and USB** at 8 kHz (context; separate owners, plans 30 / 45 / 48 / 57): every slot carries a frame, so a lost frame costs
  two reports (plan/45: "2-for-1", L1 merge on resend proposed, not built); 6.9 % of 8 kHz reports missed a USB poll before plan/30's
  servo work (status after it: U at the current build); a receiver dispatch tail at 8 kHz (plan/48); the receiver PLL target at 8 kHz
  sits at the 100..105 edge (plan/57, 2026-12-10).

### 2.1 Per-read data flow (unchanged code, 8 kHz timing)
```
TIMER130 CC0 every 125 us -> read_isr (6091, level 3): es_try early burst (4883) -> read_tick (paw_tick 4624, divider, wheel, rt_pend)
SPIM END -> spi_end_isr (284, level 3): decode -> motion_cb (on_count) -> fl_apply (5874) unless the onset's extra read (on_xr)
read tail rt_isr (5962, level 4) -> rt_work -> fl_decide (5403): PI, jump, calibration, pause handling -> fl_want for the next SPI end
MOTION fall -> GPIOTE130 vector 105 (level 3) -> on_gpiote (onset.c:113): onset edge (armed) -> fl_edge (5282): t, hc_fix (5261)
```

---

## 3. Measured at 8 kHz (V, 2026-12-17; out/rig/onset_acq_v8_8k.json, 72 servo onsets; acq_v8 = 12k-lock build, no onset read)

| | 4 kHz (acq_v8) | 8 kHz (acq_v8) |
|---|---|---|
| MOTION edge -> first read, mean / p50 / p90 / p99 | 113.9 / 108.4 / 219.7 / 248.8 | 60.8 / 67.4 / 114.6 / 125.9 |
| read 1 data age, mean | 43.3 | 59.1 |
| reads 2-6, mean / p90 / p99 | 23.3 / 27.7 / 59.8 | 39.0 / 109.3 / 122.4 |
| reads 7-40, mean / p90 / p99 | 18.3 / 23.2 / 30.3 | 21.7 / 28.0 / 111.4 |

Reading of it (H): 8 kHz halves the wait for a read (125 vs 250 us grid) but pays for 125 us frames three times: older data in read 1
(uniform over a longer frame), slow re-acquisition (authority and jump clamp above), and slips that cost a whole frame. The 4 kHz build
with the onset read (plan/76) already gets a 16 us edge -> read, so 8 kHz's remaining advantage is the report cadence (every slot) and
the shorter slot wait after the read.

Earlier 8 kHz history (V unless marked):
* plan/61 s11: an 8k-lock build (P 100, an exact share, no learned-rate dither) "still froze (1 / 233)" during the frame-stop
  investigation; abandoned then because **lower frame rate is not the strategy** (user). The freezes were later traced to the sensor
  clock fault and restart path (plan/72..75), which is now fixed (init_retry, recalibration; soak 0 restarts at 4 kHz).
* plan/57: the first frame-lock prototype ran **16k-b** (P 50 = 62.50 us on a surface, 4 frames a 250 us read). 16k-b's preset: 06:53 =
  06:62 = 1, 06:6D/6E = 0x8F/0x70, 07:42 = 50 (plan/38).
* plan/71 "Not doing": 8 kHz sensor reads at 4 kHz reports.
* plan/74's non-goal "do not switch to nf = 2" was about **4 kHz** (nf 2 there = 125 us frames: worse). At 8 kHz nf = 2 means
  **62.5 us frames (16 kfps)**: a different trade, not covered by that non-goal. The reviewer should confirm or overrule.

---

## 4. Options for the frame lock at 8 kHz

| | frames | nf at 8k | effect (H) | cost / risk (H) |
|---|---|---|---|---|
| **A. nf 1 (today)** | 125 us, 8 kfps | 1 | longer exposure (+~21 us mean age), slips cost 125 us, authority 1.25 us/step | lowest sensor power |
| **B. nf 2** | 62.5 us, 16 kfps | 2 | ages like 4 kHz's lock or better (half-frame 31 us), slip costs 62.5, authority 2.5 us/step, errors within +-31 us | sensor power, shorter max shutter (tracking on dark / glossy surfaces: SQUAL), P near the low end of its range; the frame-stop hazard at P 50 (U) |
| **C. nf 1 with retuned loop** | 125 us | 1 | fixes re-lock (bigger jump, more slew) but not the exposure or the slip size | P excursions of tens of steps (legal range U) |
| D. 12 kfps at 8 kHz (nf 1.5) | 83.3 us | — | not a whole number of frames a read: no lock | rejected |

**Proposal (to be reviewed): B, with C's retuning applied to whichever nf runs.** B halves every frame-sized cost and keeps the lock's
4 kHz geometry (errors within +-31 us, one jump covers 8..11 steps x 2.5 us = 20..27 us). The data must confirm that 16 kfps does not
cost tracking quality or bring back frame stops.

---

## 5. Workstreams

Each: what, why, how, acceptance. Order = proposed order of work.

### W0. Measure before building (SWD knobs on the current image; no flash)
* At 8000 Hz on acq_v9on (onset build), with `work/onset_shape.py --ft 125` and `work/onset_cost.py`-style steady capture:
  1. **Baseline 8 kHz with the onset read** (it has never run at 8 kHz): edge -> read, read 1 age, reads 2-6, 7-40, onset counters.
  2. **nf 2 at run time:** poke `fl_nf = 2` and then raise `fl_rreq` (the calibration was for the old frame: fl_decide derives
     ft = rd / nf = 1000, p0 ~ 50 + fl_pbo, target 1000 - 288, and must re-measure the base). Same
     measurements, plus 10-minute steady motion for frame stops / restarts (fl_gln, pm_rs) and the lock's write rate.
  3. **Jump clamps at nf 1:** fl_jsh / fl_jln = 40 / 50 (the knobs exist, 0 = defaults), relock.py arms vs defaults.
  4. **Margin at 125 us frames:** fl_target sweep (target = frame - 12 / 18 / 24 us) vs the age p99 / slip count.
* Acceptance: a table per variant against section 1's targets; a decision between A / B / C with data.
* Risks: poking nf changes P by ~50 steps at once (a large excursion); do it at rest, check pm_rs after. 16k-b's other registers
  (06:53, 06:62, 06:6D/6E) are not set by poking nf; a W1 build would set them (U whether they matter for P 50).

### W1. A per-rate lock geometry (build)
* A table instead of `FL_PB` + the nf formula: per read period, {nf, base P, margin, jump clamps, PAVG / PHOLD / JPN in microseconds}.
  The mode scripts' 0x07:42 write (scripts.h) takes the lock's current base, not the compile-time FL_PB, or the lock keeps re-learning
  after each mode change (fl_preq path). Rate changes (rate_set, 987) re-derive the geometry and reset the lock (fl_rreq).
* If B wins W0: the 16 kfps preset's other registers (06:53 / 06:62 / 06:6D / 06:6E) at 8 kHz; their 12 kfps values at 4 kHz. Which of
  them the sensor needs at P 50 is a question for the reviewer (section 9).
* Brick rule: scripts.h runs in the start-up path (the boot's queued MODE). Any change there needs the emulated boot (tests/test_relink
  start-up, the chain simulator) before a flash, and must be stated.
* Acceptance: 4 kHz numbers unchanged (A/B on one boot); 8 kHz meets W0's chosen variant's numbers; rate switch 4k <-> 8k in motion
  keeps the lock (no restart, re-lock within the targets).

### W2. Loop dynamics normalised to time and to nf
* Express gains and limits in physical units: kp / ki per edge as a fraction of the phase error, the modulator clamp as a maximum slew
  in us/ms, time constants in ms; derive per-read values from rd and nf. Today's 4 kHz values are the reference (they are tuned, V).
* Modulator clamp: allow +-2 steps a read at nf 1 (or nf 2) only while acquiring (|e| large), +-1 in track: test against frame stops
  (plan/61: the P change, not the access, is the hazard -- a bigger step may be a bigger hazard; U).
* Jump: d = round(e / (nf x step)) clamped by a **phase** limit (e.g. +-0.4 frame) instead of a step count; multi-read jumps (spread d
  over k reads) if one-read excursions above some size stop frames (U: the legal excursion range of 0x42).
* Acceptance: relock.py at 8 kHz (pauses 0.1 / 0.5 / 2 s, 8 reps): reads 2-6 p90 <= 30 us; 0 restarts; 4 kHz unchanged.

### W3. Onset read at 8 kHz
* Verify plan/76's design at 125 us: ON_GUARD 30 us (24 % of the period: maybe 15..20 at 8 kHz), on_busy's ON_BUSY_MAX 200 us (more
  than a read period at 8 kHz: re-derive), ON_IDLE 4 reads (0.5 ms).
* The slot model at 8 kHz: a read must start >= 26 us before a slot; slots every 125 us, a regular read before each. The onset read
  gains only when the edge lands in the window [slot - 125 + ~30, slot - 26 - burst]: compute the expected gain (H: ~half of 4 kHz's) and
  measure it with onset_raw.py's model (set RD = 125).
* Acceptance: edge -> read p90 <= 25 us; no change to steady ages; counters (on_why) sane; slow-motion cost (onset_cost.py) < 5 % reads.

### W4. The read-period budget at 125 us (hot path)
* Per read at 8 kHz: read_isr + burst (~12 us) + spi_end (decode, motion_cb, the P write ~40 us + guard wait <= 15) + the tail (fl_decide)
  + the radio's own interrupts + the onset handler. Measure with `KO1_MOUSE_LATREC=1` (plan/59 recorder: lateness, freeze, tail
  histogram, fl_adur) at 8 kHz, lock on, writes on.
* Questions: does the P write ever delay the next read's start (rt_miss, the read entry lateness)? Is the guard's 960-tick headroom right
  at rd 2000? Would the plan/75 Next 2 "P 64 level" (7x fewer writes; at nf 2 the analogue is the trim level that makes the needed P
  an integer) matter more at 8 kHz, where writes are 2x as frequent?
* Acceptance: read start lateness p99 <= 2 us, 0 rt_miss, 0 deferred writes from lack of headroom.

### W5. Steady-state and soak at 8 kHz
* pattern_cmp.py (9 servo patterns) at 8 kHz vs 4 kHz on the chosen build: ages, report intervals, timing / count jitter.
* lf_soak.py at 8 kHz: 20 power-on boots x 6 bursts; frame period per burst, long-frame catches, pm_rs, fl_gdef.
* Tracking quality at the chosen frame rate (if B): counts per distance on the rig at slow / fast sweeps vs 12 kfps (same servo
  path); SQUAL (reg 0x07?) per surface if the reviewer can name the register and its meaning on the PAW3950 (U).
* Acceptance: section 1's targets; counts within 0.5 % of 12 kfps's on the same path; 0 restarts, 0 long frames.

### W6. Radio / USB at 8 kHz (scoping only, other owners)
* Re-measure on the current build what plans 30 / 45 / 48 / 57 left open at 8 kHz: missed polls, resend 2-for-1, receiver dispatch
  tail, PLL target edge. Decide which of them sets the end-to-end floor at 8 kHz once the sensor side meets its targets.
* Acceptance: a table of the remaining 8 kHz end-to-end costs with owners; no code in this plan.

---

## 6. Risks and invariants
* **Frame stops** (plan/61): the P change is the hazard. Every workstream that makes P move more (nf 2's lower P, bigger jumps, a wider
  modulator clamp) must be soaked against it (decoy / steering interleaved on one boot; the rate varies between sessions).
* **Sensor clock trim** (plan/74 s2): set by the init's 0x6C poll timing; a restart re-trims (init_retry raises fl_rreq). At nf 2 the
  base P ~50 makes one step 2 % of a frame (1.25 % at P 67, 1.2 % at P 104): the modulator's dither is relatively coarser.
* **Mode scripts** write 0x42 (scripts.h). Any per-rate base must reach them, or each mode change is an excursion (fl_preq handles it,
  but it costs a re-learn).
* **Brick rule**: scripts.h and anything in the sensor's init / mode path are start-up code.
* **One hot-path change per release** (plan/55): W1, W2, W3 are separate releases unless the reviewer argues otherwise.
* 4 kHz must not regress: every A/B includes a 4 kHz arm on the same boot.

---

## 7. Measurement apparatus (V)
* Servo rig: Arduino `uno_servo` (`loop FROM TO MS [PAUSE]`, `sweep FROM TO MS`, `a DEG`, `off`; its serial output must be drained).
  Host evdev grabbed (quick_cmp.grab_node). DPI 6400 (stage 5) for counts; verify after every flash.
* Teensy 4.1 on NCS and MOTION (`ncsl MS`, 600 MHz stamps), SWD `dump` / `poke` for every knob and counter.
* Data age = read start - the MOTION fall before it, mod the frame, motion-carrying reads only. **Reads are separated from the lock's
  three-write cluster by `relock.read_starts`** (plan/76: the old 100 us grouping hid reads that followed a write).
* Tools: onset_shape.py (`--ft`, `--elf --arms`, `--raw`), onset_report.py, onset_raw.py (slot model: set RD / SLOT for 8 kHz),
  onset_cost.py, relock.py, pattern_cmp.py, lf_soak.py, pm_wrate_test.py, latrec (KO1_MOUSE_LATREC=1).
* Rate switch: `./ko1 cfg set polling 8000` (and back to 4000); the lock re-derives rd / nf at the next decisions.

---

## 8. Negative results and decisions (do not repeat unless the reviewer argues with data)
* 2nd-order sigma-delta; TIMER132 at 16 MHz; Bank-1 0x01:53 idle probes; aiming writes at the half-frame edge (plan/71, 74).
* 8 kHz sensor reads under 4 kHz reports (plan/71).
* A lower frame rate as the fix for frame stops (plan/61, user).
* Holding the phase through pauses beyond ~0.1 s (plan/75 Next 4, plan/76: the clock wanders +-20..40 us per 0.33 s; worth ~21 us on
  the first count only, against a restart risk).
* Sending the onset frame off the slot grid (plan/29: the host's 125 us poll absorbs it).

---

## 9. Questions for the reviewer (ranked; answer with confidence and source)
1. **PAW3950 at 16 kfps (P ~50):** which registers besides 0x07:42 define a 16 kfps run mode (the 16k-b preset's 06:53, 06:62, 06:6D,
   06:6E -- what are they: shutter max, LED duty, rest thresholds?). Max shutter at 62.5 us; effect on tracking on dark / glossy surfaces;
   LED current / power vs 12 kfps.
2. **Legal range and dynamics of 0x07:42:** the smallest and largest P the sensor accepts in run mode; whether a large one-frame excursion
   (e.g. P 100 -> 60 -> 100) is safe; what a P change does to the frame in progress (plan/66 measured a half effect) and whether some
   change sizes or placements stop frames (plan/61).
3. **MOTION pin timing at high frame rates:** delay from frame end to the MOTION fall, and whether it depends on frame rate or shutter;
   whether the burst can latch a frame's motion before the pin falls (plan/76 saw a read start ~1 us before the fall).
4. **Loop design:** for a PLL whose phase detector fires only on motion-carrying frames and whose actuator is a 1-step-per-read
   sigma-delta on the period, what acquisition scheme fits nf 1 vs nf 2 best (one-shot jump with phase-limited clamp, multi-read jump,
   gear-shifted gains)? Give parameters in time units.
5. **Margin vs frame length:** the slip probability as a function of margin, clock wander and P quantisation at 62.5 vs 125 us frames;
   is 18 us right for both?
6. **Corded "motion sync"** (read twice after MOTION at a fixed interval, 8 kHz max): is it relevant to the wireless lock at 8 kHz, or a
   different mechanism?
7. **Radio at 8 kHz:** given every slot carries a report, which of resend merge (plan/45 L1), USB poll alignment (plan/30) and receiver
   dispatch (plan/48) dominates end-to-end at 8 kHz once the sensor side is fixed?
8. Anything in this plan that is wrong, missing, or in the wrong order.

---

## 10. Pointers
* Code: `fw/motion/mouse_motion.c` -- FL_* constants 5180..5236, fl_sd 5335, jump constants 5368..5374, fl_decide 5403 (nf 5453,
  jump 5512 / 5552, PI gains 5586), fl_wrt 5619, fl_apply 5874, rt_isr 5962, read_isr 6091, spi_end_isr 284, es_try 4883, paw_tick
  4624, rate_set 987, hc_fix 5261, fl_edge 5282; `fw/motion/onset.c` on_gpiote 113, edge(); `fw/motion/onset.h` on_count;
  `fw/sensor/scripts.h` (mode scripts, 0x07:42); `fw/sensor/paw_main.c` (my_init, init_retry, set_mode_end); `src/mouse_build.py`
  89..107 (fps-fixed 12k / 8k / 4k-lock, FL_PB).
* Plans: 29 (onset read, rate table), 30 (USB flow), 38 (16k-b preset), 45 (wireless at 8 kHz), 48 / 49 (receiver), 57 (wireless
  latency, the 16k-b prototype), 59 (shared resources, latrec), 61 (frame stops), 66 (sensor timing lab), 69 / 72 / 74 (lock reviews),
  75 (follow-up), 76 (onset read on the lock).
* Data: out/rig/onset_acq_v8.json, onset_acq_v8_8k.json, onset_acq_v9on.json, onset_v9on_raw.json, onset_cost.jsonl, relock_v8_*.json,
  lf_soak_v8.jsonl, pattern_cmp.jsonl.
