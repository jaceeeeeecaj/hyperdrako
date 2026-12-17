# plan/74 — Frame lock, fourth review brief: the clock-trim opportunity, fast acquisition, residual jitter (2026-12-17)

**Audience.** This brief is for an expert reviewer, human or model. It helps to know:
* **PixArt sensors** (PAW3950 / PAW3395 / PAW3399 / PMW3389 / PMW3360): register banks via 0x7F, power-up reset 0x3A = 0x5A, the start-up
  sequence 0x40 / 0x55 / 0x23 / 0x22 then polling 0x6C for 0x80, rest modes, the motion burst 0x16, the MOTION pin.
* **Nordic nRF54H20:** Cortex-M33 radio core, GPIOTE130, DPPIC13x / PPIB, TIMER130 / TIMER132, GRTC, Zephyr irq_lock (BASEPRI 0x60).
* **Control theory:** a discrete PLL with a quantised frequency actuator, sigma-delta dither, acquisition vs tracking, holdover.

**Ground rules.**
* The code is the ground truth: `fw/motion/mouse_motion.c` and `fw/sensor/paw_main.c` (lines as of commit 6812a7b), `fw/sensor/scripts.c`.
* Tags: V = verified on hardware, H = hypothesis, U = unknown.
* This brief replaces plan/72's problem statement. plan/72's sensor-clock hypotheses (H1..H3) were all wrong: section 2 has the real
  mechanism.
* plan/73 is the work log behind this brief.

**What we want back** (section 8): precise mechanisms, register-level facts with your confidence and the source (datasheet, application
note, vendor code, analogy), and concrete algorithms with parameters. "Unknown" beats a confident guess, because a wrong lead costs rig days.

---

## 1. The system (one paragraph)

A wireless gaming mouse on an nRF54H20; the firmware runs on the radio core (a relinked stock image plus our C).
* A PixArt **PAW3950** is read over SPI (SPIM130, 8 MHz) in one 7-byte motion burst (reg 0x16) every **250 us**. The read grid is fixed:
  it is phase-locked to the radio slot, which the receiver locks to USB SOF.
* The sensor free-runs on its internal oscillator. Its frame period = **P x step** (P = bank 7 reg 0x42).
* The **frame lock** steers P so that exactly 3 frames fit one read (12 kfps, 83.33 us) and a frame completes **18 us** before each read.
* The phase is observed from the sensor's MOTION pin falling edge, captured in hardware (GPIOTE -> DPPI -> PPIB -> TIMER132) with the
  interrupt latency corrected (`hc_fix`). MOTION falls once per read, at the first frame end with motion after the read, and never when
  the mouse is still.
* Locked steady state (V): mean data age 19.4..19.7 us, p90 ~24 us, 0 % frame slips at margin 18. Unlocked: ~40 us (uniform 0..83).

---

## 2. Solved since plan/72 (V): the sensor's clock is calibrated by the host's poll timing

**The calibration.** The PAW3950's start-up procedure is stock's init core `0x0E07CB1C`:
```
wr(0x3A,0x5A); k_sleep(313 ticks); sensor_startup()          // script ends 0x40=0x80, 0x55=0x02, 0x23=0x70, 0x22=0x01
for (60x) { busy(940 us); rd(0x6C,&v); if (v==0x80) goto ok; }
fail: wr(0x7F,0x14); wr(0x6C,0); wr(0x7F,0); return 0
ok:   wr(0x22,0); wr(0x55,0); wr(0x7F,7); wr(0x40,0x40); wr(0x7F,0); wr(0x68,1); rd 0x02..0x06; wr(0x5B,0x40); rd(0x15 -> 0x2300BD22); return 1
```
**It sets the frame step from the interval between the host's 0x6C reads.**

The same init in C (`my_init`, paw_main.c:171), the poll start-to-start set exactly, the lock running, servo motion:

| 0x6C poll period | polls to 0x80 | frame afterwards |
|---|---|---|
| 900 us | 41 | 75.9 us |
| 1000 us | 24 | 83.3 us (lock holds) |
| 1130 us | 29 | 95.5 us (the old "long-frame state") |

With the lock handed off and P fixed at 67:

| poll period | frame at P 67 | step |
|---|---|---|
| 1000 us | 81.440 us (twice, identical to 0.001 us) | 1.2179 us |
| 1010 us | 83.540 us | 1.2492 us |
| 1020 us | 85.000 us | 1.2710 us |
| 1030 us | 87.020 us | 1.3011 us |

**Why the field saw it.**
* Boot polls every 1.000 ms: a busy 940 us + a ~60 us read.
* Stock's runtime RESTART (`0x0E07CE1C`) runs from the sensor thread under irq_lock. Each read there takes ~190 us (the blocking SPI
  transfer waits on a semaphore given by a masked ISR, so it context-switches), which makes the polls ~1.13 ms apart.
* The field chain: a P write near a frame end stops the sensor's frame engine -> ~2.5 s later the sensor resets itself and reads zeros ->
  stock's 4-bad-reads check (`paw_tick`, mouse_motion.c:4616) -> RESTART -> a mis-trimmed clock until the next boot.

**Fix.** `restart_fixed` (paw_main.c:217) = `my_init(1000 us exactly)` + `restart_tail` (paw_main.c:193, RESTART's own tail, copied from the
disassembly). Natural-chain A/B: fixed 4/4 good, stock 3/3 slow. The boot path is untouched.

**Corrections to plan/72.**
* P2.08 (pin 0x48) is a sensor supply / reset line, driven by `sensor_init` (high, 1.5 ms low, high).
* Held low for tens of ms it resets the whole SoC (V, once).
* It is not what makes the boot's clock right.

---

## 3. What is in the firmware now (acq_v6)

### 3.1 Data flow per read
```
TIMER130 CC0 (read, 4 kHz) -> read_isr (level 3) -> burst -> spi_end_isr (284) -> fl_apply (5830): the P write wanted
read tail rt_isr (level 4) -> rt_work (5906) -> fl_decide (5381): sets fl_want for the next read's SPI end
MOTION fall -> GPIOTE130 IRQ 105 (level 3) -> fl_edge (5274): t = edge time after its read (ticks, 16/us), hc_fix (5253) latency-corrected
sensor thread paw_main (paw_main.c): commands under irq_lock; RESTART -> restart_fixed
```

### 3.2 The loop (`fl_decide`, 5381..)
* **Base.** p0 = ceil(ft/20) + fl_pbo, where ft = rd/nf = 1333 ticks. The base is calibrated by the median per-read drift over 96 edges
  (FL_CALN); fl_cq6 = the exact P x 64.
* **PI per MOTION edge.**
  ```
  e = ((t % rd) * nf % rd) / nf - fl_tgc, wrapped to +-ft/2   (+ = edge late)
  ```
  * acquire gains: kp 273, ki 6 (ki only within ft/4);
  * track gains: kp 80, ki 2, when |e| <= 8 us for 8 decisions in a row;
  * an outlier gate in track (a jump > 15 us is held for one decision).
* **Modulator** (`fl_sd`, 5327): first-order sigma-delta, output **clamped to +-1 step a read**, residue clamped to +-1/2 step.
  ```c
  s32 a = fl_acc + fl_up; fl_up = 0;
  if (!(fl_moff & 1)) a += fl_rnow();               // rate (Q16 steps/read), or its long average in a pause
  s32 dp = a >= 32768 ? 1 : a < -32768 ? -1 : 0;
  a -= dp * 65536; fl_acc = clamp(a, +-32768);
  fl_want = p0 - dp;
  ```
* **Pause handling (plan/73).**
  * Reads without an edge run the rate alone. After FL_PHOLD = 80 reads (20 ms) P is held (no writes).
  * After a > 2 ms gap in the reads, P is unknown (fl_cur 0xFF). It is written at the first fresh edge only, never blind.
  * fl_plk (the lock counter) is cleared after 4 reads without an edge.
* **One-shot phase jump** (5484..5530; FL_JPN = 20 reads armed):
  * Fires on the first fresh edge with |e| > 10 us, P known and near p0. It writes P = p0 - d for exactly one read, then p0, with
    d = round(e / (nf x step)) = round(e x q6 / (rd x 64)).
  * Clamps: shorten <= 8 steps, lengthen <= 11; otherwise the other way round (a frame later). Up to 3 jumps per acquisition.
  * The return write is not guarded. The first clean edge after it gets ki = 0.
  * Rationale: one read of a d-step excursion moves later edges by nf x d steps, whatever the write's place in the frame. A P write takes
    effect half in the frame in progress and fully from the next, so the shift is d/2 + (nf - 1) d + d/2 (V for the half-effect, plan/66).

### 3.3 The P write and its guard (`fl_apply`, 5830; `fl_wr`, 5579)
* The write is three polled transfers: `0x7F=7; 0x42=P; 0x7F=0` (~40 us, starting ~20 us after the read).
* **Guard** (5849..):
  * It predicts the edge phase from the last captured edge: `(now + off + 8 ft - fl_t % ft) % ft`.
  * `off` = **the measured delay from the guard's timestamp to the 0x42 byte**, a running average `fl_gdta` = 300..357 ticks (19..22 us).
    The old code used 0, so its [-10, +4] us band sat 9..26 us after the edge.
  * Inside the band, the write busy-waits the rest of it (<= 15 us) in the same SPI end, if the read has room. Otherwise it defers.
  * Counts: fl_gwt 540 waits per 63 k checks, 0 deferrals.

---

## 4. Open problems and challenges

### C1. Exploit the clock trim (biggest lever, H)
* The step is set by the calibration's poll period, continuously and reproducibly (section 2).
* At ~1009 us, P 67 should give exactly 83.33 us. The lock would then need nearly no dither: fewer P writes (each one a frame-stop risk),
  and no +-1-step modulation jitter (+-1.2 us a frame).
* **Challenges:**
  * Resolution: the response is non-linear per 10 us (+2.6 / +1.7 / +2.4 %). It may be quantised: is the trim a counter of oscillator
    cycles per poll interval, and with what resolution?
  * Drift: plan/66 saw +0.26 % in the first hour after boot, ~0.003 us/min later. How often would a re-trim be needed?
  * Cost: a calibration takes ~50 ms with no tracking. Run it only while the mouse is still, or right after boot.
  * Is the start-to-start interval the quantity measured? It could be from the read's address byte, its CS edge, or the busy-wait end.
  * Does the trim affect anything besides the frame timer (exposure, the LED, the DSP's motion scaling, CPI accuracy)? **U, and it
    matters:** if it scales the sensor's internal time base, the counts per inch could change.

### C2. Acquisition after a pause
* **Measurement correction (V).** Data age only matters for reads that carry new motion. At motion onset MOTION falls 7..20 reads apart.
  plan/72 s4's "first 5..12 ms at ~40 us" was partly an artefact of counting reads with no new data.
* **A/B on acq_v6** (12 trials per arm; the rest lost to the servo not starting): ages of motion-carrying reads after onset.

  | reads | jump on: median / >30 us | jump off: median / >30 us |
  |---|---|---|
  | 1..2 | 25 / 46 % | 33 / 58 % |
  | 2..5 | 16 / 10 % | 23 / 29 % |
  | 5..10 | 17 / 1 % | 20 / 6 % |

* **Challenges:**
  1. The first motion read cannot be helped by the loop: it happens before any edge. Its age is set by where the phase drifted during
     the pause. Holdover options:
     * keep P at the exact rate (the trim, C1);
     * find a phase reference during stillness that does not touch the sensor's banks (bank-1 reads caused faults; plan/67).
  2. The jump's accuracy depends on e from one edge (capture jitter 3..8 us) and on the step estimate (fl_cq6). Some p90s of 68 us at
     reads 2..5 suggest occasional wrong jumps. Ask: should d come from 2 edges, or be scaled down (e.g. 0.75 e)?
  3. The jump's return write is unguarded (by construction it lands ~25 us from the edges). Is there a provably safe write schedule given
     one fresh edge and the half-effect semantics?
  4. Alternatives not built: spreading the proportional share over the reads until the next edge; +-2-step slew while acquiring.

### C3. Frame stops (the remaining hazard)
* A P change within ~10 us before a frame end can stop the frame engine (plan/61 s11). Recovery is now automatic but costs ~2.5 s
  without motion: the sensor's own watchdog, then `restart_fixed`.
* **Challenges:**
  * Does writing 0x42 inside stock's latch bracket (7:40 = 0x41 ... 0x40, as every stock script does) avoid the stop? This costs 2 more
    transfers (~26 us). U, not yet tested.
  * Detect the stop in ~ms rather than waiting 2.5 s:
    * 0x01:53 (changes every frame) is in bank 1, and bank visits are hazardous;
    * MOTION silence is ambiguous when the mouse is still;
    * a bank-0 per-frame register is U.
  * Forcing a restart right after a detected stop is possible (lab 'Z' 10 / `restart_fixed`); the open part is the detection.

### C4. Residual jitter (margin)
* Locked p90 - mean ≈ 5..7 us.
* Margin sweep:

  | margin | frame slips | mean age |
  |---|---|---|
  | 18 us | 0 % | 19.7 us |
  | 14 us | 0.12 % | 15.7 us |
  | 10 us | 0.67 % | 12.0 us |

* Candidates: the modulator's +-1 step (+-1.2 us a frame; removable by C1), capture latency jitter (hc_fix corrects it, residual U), and
  the sensor's own frame-to-MOTION timing.
* **Challenge:** with C1, re-run the sweep to see how much margin the dither was costing.

### C5. Restart robustness
* If the init's 0x6C never reaches 0x80, the failure branch leaves the driver down until a reboot. Seen when a restart ran while the sensor
  was still powering up, and after an SPI glitch.
* `my_init` keeps that behaviour. **Challenge:** a bounded retry policy (delay? a P2.08 pulse first, as `sensor_init` does?) that cannot
  loop forever.

### C6. Rig
* About half the re-lock trials lose the servo's start within the 500 ms log. Needs a start-retry before larger A/Bs.

---

## 5. Measurement apparatus
* **Teensy 4.1** on NCS and MOTION (600 MHz stamps):
  * `ncsl MS`: edges, up to 6000;
  * `frxe N`;
  * SWD: `dump`, `poke`, `gpulse US` (P2.08; each SWD write takes ~3 ms, so the pulse can't be shorter than ~4.5 ms).
* **Data age** = (read start - the MOTION fall that preceded it) mod frame, **for motion-carrying reads only**. Frame from the circular
  fit; fallback 83.33 when there are < 20 edges (check the edge count).
* **Lab 'Z'** (settings_cmd.c):
  * 0/1: lab off/on (the lock hands off);
  * 2/3: write/read a register;
  * 10: `hard_restart(flags, pp/10)` in the sensor thread, results in `pm_hr`.
* **Tools:** work/relock.py (`--arms on,off`), pm_trim_test.py, pm_chain_test.py, pm_hr_test.py, pm_initcap.py (the init's chip-select
  pattern, boot vs runtime), margin_sweep.py, lf_soak.py.
* **Flight recorder** fl_tr[256][4]. Re-arm it with fl_ti = 0, fl_trend = 199, fl_trs = 1 to log the first 200 decisions.

---

## 6. Negative results (do not repeat)
* Register-level recovery of the slow clock: all of plan/71's list. The trim is set only by a calibration.
* A P2.08 pulse before RESTART, or a 5 / 50 ms pause after it: still slow.
* SWD poking P2.08 low by hand (it reset the SoC).
* The old relock metric (all reads).
* Bank-1 idle probes. The bang-bang loop.

---

## 7. Code: read these first
* `fw/sensor/paw_main.c`:

  | Symbol | Line | What it is |
  |---|---|---|
  | `my_init` | 171 | the init core in C, exact poll timing |
  | `restart_tail` | 193 | RESTART's tail |
  | `restart_fixed` | 217 | the runtime restart (pm_pp, pm_stock A/B) |
  | `hard_restart` | 225 | the lab path |
  | `case RESTART:` | 251 | where the thread dispatches RESTART |
  | `hs_quiesce` call | 306 | before irq_lock |

* `fw/motion/mouse_motion.c`:

  | Symbol | Line |
  |---|---|
  | `paw_tick` (stock's 4-bad-reads check) | 4616 |
  | `hc_fix` | 5253 |
  | `fl_edge` | 5274 |
  | `fl_sd` | 5327 |
  | FL_PHOLD | 5349 |
  | jump constants | 5361.. |
  | `fl_decide` | 5381 |
  | jump state machine | 5484 |
  | jump decision | 5516 |
  | `fl_wr` | 5579 |
  | `fl_now` | 5607 |
  | guard variables | ~5625 |
  | `fl_apply` | 5830 |
  | guard | 5849 |

---

## 8. Questions (ranked; answer each with confidence and source)

**Q1. The calibration.**
* What does the PAW39xx start-up calibration measure between 0x6C reads? CS falling edges, the address byte, the time between reads?
* What is its resolution, and is the result readable or writable directly (a trim register we could set without a 50 ms calibration)?
* Does it scale only the frame timer, or the sensor's whole time base (exposure, LED pulse, velocity, CPI)?

**Q2. Using the trim for an exact frame rate.**
* Is trimming the sensor clock so that an integer P gives exactly the read share a sound design? How would you track slow drift:
  occasional re-trims while still, or keep a slow sigma-delta on P?
* What would you expect for temperature drift of the PAW3950's oscillator?

**Q3. Frame stop.**
* Mechanism and a safe write rule for 0x07:42: the latch bracket (7:40 = 0x41 / 0x40), a "safe window" relative to the frame end, or an
  update-at-frame-boundary bit?
* Is there a bank-0 register that exposes frame progress or a frame counter? We would use it to detect a stop quickly without bank
  visits.

**Q4. Acquisition.**
* Given one fresh edge per 1..20 reads at motion onset, capture jitter 3..8 us, a quantised actuator (integer P, half-effect in the
  frame in progress), and the frame-stop hazard, what acquisition law minimises the expected data age of motion-carrying reads 2..10?
  Evaluate: the one-shot jump with a gain < 1, two-edge estimation, spreading, +-2-step slew.
* What is the minimum number of P writes per acquisition?

**Q5. Holdover.**
* For the first motion read after a pause: with the trim (C1) the free-running drift is set by the oscillator alone. Model the expected
  phase error after a pause of 0.1 / 1 / 10 s for a trimmed RC / ring oscillator (plan/66: random walk ±20..40 us per 0.33 s at P
  constant).
* Is any phase reference available while still?

**Q6. Restart policy.** A bounded retry for a failed calibration: when to pulse P2.08, how long to wait after power-up before 0x3A, and
whether the 0x6C failure has a known cause.

**Q7. Code review targets.**
* The jump math and its clamps (5516..);
* the jump state machine's timeouts and its interaction with the gap rule and the guard;
* `my_init` vs stock's init core (section 2 listing);
* the guard's `fl_gdta` average (biased by the same-read wait?);
* `restart_tail` argument mapping (cached BD24..BD2B vs the boot's profile bytes).

---

## 9. Pointers
* plan/73 (this round's log, tables, builds); plan/72 (the previous brief, superseded in part); plan/71 (the fault hunt); plan/69
  (architecture, terminology map); plan/66 (the sensor timing lab); plan/61 s11 (the frame stop).
* Build on the mouse: `builds/hs/mouse_acq_v6.{elf,hex}`.
* Data: `out/rig/relock_acq_ab.json`, `out/rig/relock_acq.json`.
