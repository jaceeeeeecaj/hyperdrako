# plan/69 — Frame lock: state, architecture, evidence, open problems (review brief, 2026-12-14)

Purpose: a self-contained brief for an expert reviewer (human or model) to assess the KO-ONE mouse's **sensor frame lock** — a
discrete-time phase-locked loop that steers a free-running optical sensor's frame clock onto the MCU's fixed read grid. The codebase is
the ground truth; this document says where to look, what is measured (V = verified on hardware) versus assumed (H = hypothesis), what
failed, and which questions need a better answer. Section 11 lists the questions explicitly.

Standard-terminology map (our names -> textbook concepts) is in section 10; use it to connect this system to known theory
(PLL / DLL design, bang-bang phase detectors, sigma-delta dithering of a quantized actuator, oscillator phase noise / Allan deviation,
Kalman / alpha-beta tracking, CMOS image-sensor frame timing).

---

## 1. System in one paragraph

A wireless gaming mouse (Nordic **nRF54H20**, radio core, Cortex-M33, Zephyr/NCS, our C replacing stock functions in a relinked image)
reads a **PixArt PAW3950** optical sensor over SPI at a fixed **4 kHz** (one burst read every 250 us). The read time is itself
phase-locked to the radio slot (receiver locked to USB SOF), so the read grid is fixed and cannot move. The sensor free-runs on its own
internal RC-like oscillator and produces a frame every ~81-84 us. Without a lock the newest completed frame is, at read time, uniformly
0..1 frame old (data age mean ~F/2, p90 ~0.9 F). The **frame lock** adjusts the sensor's frame-period register so that exactly 3 frames
fit one read period (12k fps, 83.33 us) **and** a frame completes a fixed small margin before each read. Result when locked: data age
~20 us mean / ~25-30 us p90 instead of ~35-40 / ~67-73 (V).

---

## 2. Hardware facts the design rests on (all V unless marked)

### 2.1 Sensor frame timing (PAW3950)
* Frame period = (0x06:53 / 0x06:62, min / max multiplier, both = 1 here) x **P** (bank 7, register 0x42) x **step**.
  Nominal step 1.25 us; **measured step 1.2189..1.249 us** depending on the sensor's oscillator (moves ~3 % over hours, and between
  boots). Model at one moment: frame = step*P - 0.156 us, rms 32 ns over P 50..120.
* With min != max the sensor varies its frame itself (variable frame rate) — must stay equal for the lock. (User-supplied knowledge;
  not yet tested which register is min / max.)
* A P write: the frame in progress gets ~half the change, the next frame the full new value; a write landing in the last ~20 us before
  a flash acts one frame later (plan/66 sweep 2).
* Earlier observation (plan/61 s11): the sensor can **stall ~2.5 s** on a P change landing within ~10 us of a frame edge; a write guard
  exists (`fl_glo/fl_ghi`), default off.
* Register 0x01:53 takes a new (pseudo-random) value once per frame, **~45-48 us after the LED flash centroid**, fixed in time (not a
  fraction of the frame) (plan/66). SQUAL (0x00:07) updates ~2.2 us later. While **locked in motion the 0x01:53 change is ~113-117 us
  after the read** (plan/67).
* In rest mode (0x00:40 = 0x03 allows rest) 0x01:53 reads 0 (frames stop); waking (0x40 = 0x83) restarts frames after 341..867 us at a
  **random phase** — no write found that restarts the frame at a chosen instant (229-register sweep, plan/68).
* MOTION pin: asserted when a frame has motion, cleared by the burst read; so in motion it falls **once per read**, at the first frame
  with motion after the read — not once per frame. Its timing = frame end + sensor processing + our interrupt latency.

### 2.2 The sensor's clock is noisy (the key constraint)
* Long-term: step 1.2189 vs 1.249 us across hours / boots (~2.5 %).
* Short-term, measured through an open-loop pause (section 7): phase wander **+-20..40 us between windows 0.33 s apart, back and forth**
  (a random walk on a trend, not a constant rate error). Equivalent fractional frequency noise ~1e-4 over 0.3 s (H: an Allan-deviation
  measurement has not been done).

### 2.3 MCU side
* Read timer TIMER130, 16 ticks/us (`fl_now()` captures CC1: ticks since the read). Read period `fl_rdc` = 4000 ticks.
* SPI: SPIM130; one burst (0x16 motion burst, 7 bytes) per read, started by hardware (DPPI from the read compare, `hs_*`, plan/63) or
  software (`es_try`, `spi_burst`). SPI-end interrupt IRQ 421 at level 3; the read's tail (`rt_isr`) at level 4.
* Global-domain peripheral access ~1 us per read access; a polled 1-byte SPI transfer ~5.5 us; a 2-byte register write ~13 us; a
  register read ~17-19 us (plan/67).
* One SPI owner at a time: atomic claim on 0x230084CC (`spi_take/spi_give`, `paw_wr/paw_rd` at mouse_motion.c:129/143). Stock's
  sensor worker holds 0x2300A8F4 during its register sequences; **any SPI user outside the read chain must hold that flag**, else
  stock's `paw_tick` aborts the SPI after two refused bursts and a blocked thread's transfer END is lost -> deadlock (V, plan/66).

---

## 3. Architecture (data flow per read)

```
TIMER130 CC0 (read, 4 kHz, radio-locked by the phase lock pl_step)
  -> read ISR (level 3): paw_tick (mouse_motion.c:4616) -> burst start (hardware via DPPI, or es_try/spi_burst)
  -> SPI-end ISR spi_end_isr (mouse_motion.c:284): decode, then
        fl_apply(spim) (mouse_motion.c:5950): [sl_probe | ps_slot | pp_slot] then writes P = fl_want if needed
            (3 polled transfers: 0x7F=7, 0x42=P, 0x7F=0; 421's END pend cleared; bus released)
        hs_after_end (re-arm hardware start)
  -> read tail rt_isr (level 4, mouse_motion.c:6034) -> rt_work -> fl_decide (mouse_motion.c:5360): decides fl_want for the NEXT read
MOTION pin falling edge -> GPIOTE IRQ (level 2) -> fl_edge (mouse_motion.c:5237): fl_t = TIMER130 count (ticks after the read),
  fl_trn = read number, fl_seq++ , fl_log ring
```

Key property: **one P decision per read, applied in the next read's SPI-end slot; an "excursion" lasts exactly one read** (the next
`fl_decide` sees `cur != p0` and returns to the base). One excursion of +-1 unit moves the phase by nf x step = 3 x ~1.22 = **~3.66 us**.

---

## 4. The control law (fl_decide, mouse_motion.c:5360-5535) — read this function first

State (all `volatile`, readable over SWD): `fl_cur` (P written last), `fl_want` (P for the next write), `fl_r` (learned rate, Q16
steps/read, sign + = frames earlier = shorter P), `fl_ravg` (EMA of fl_r over FL_RAVG_N decisions), `fl_acc` (Q16 accumulator for the
feed-forward), `fl_pbo` (base offset), `fl_cal` + `fl_c*` (calibration), `fl_plk` (decisions in lock in a row), `fl_cpin` / `fl_cunl`
(re-calibration triggers), `fl_pn` (reads without an edge = pause length).

Per read:
1. **Base**: `p0 = ceil(ft / 20 ticks) + fl_pbo` (ft = read / nf = 1333 ticks). The `/20` assumes 1.25 us/unit — wrong by up to ~2.5 %,
   hence `fl_pbo`.
2. **Calibration** (mouse_motion.c:5410, `!fl_cal`): P held at p0; each new edge's time after its read drifts by `nf*F - read` per read
   (mod F); FL_CALN=96 read-steps of it give the true frame at p0 -> `q6 = p0*64*ft/F` -> base = round(q6/64), the fraction seeds `fl_r`.
   Re-run when the rate stays pinned FL_CPIN=256 decisions or no lock for FL_CUNL=2048 decisions.
3. If `cur != p0`: return to base this read (`fl_facc` accumulates the rate share).
4. **Pause** (no new edge): `fl_pn++`, `fl_ffw(p0)` = feed-forward only: `fl_acc += fl_rnow()`; when |acc| >= 1 step, one excursion
   (mouse_motion.c:5289). `fl_rnow()` = `fl_ravg` once `fl_pn >= FL_PAVG`, else `fl_r` (5273).
5. **Edge**: error `e = fold(fl_t)` - target (5459): `((t mod rd) * nf mod rd) / nf - fl_tgc`, wrapped to +-F/2; target
   `fl_tgc = ft - FL_MARGIN` (18 us before the frame boundary in the fold).
6. **Phase estimate = the earliest of FL_NE=4 edges** (rationale: interrupt latency only delays an edge). Shortcut: one edge earlier
   than -FL_FAR (15 us) decides at once; later than +FL_FAR after 2.
7. **Rate learning (integral term)**: `fl_r += sign(e) * FL_KI` (FL_KI = 1/16 step), clamp +-FL_RMAX (0.95 step), **only if |e| < F/4
   and the lock has held FL_LLK=4 decisions in a row** (added after runaway episodes, section 8). `fl_ravg` EMA updated there.
8. **Proportional step**: if |e| > FL_DB (2.5 us): `fl_want = p0 - sign * m`, m = round(|e| / (nf*20 ticks)) clamped 1..FL_MMAX (1)
   near, 1..FL_MFAR (4) beyond FL_FAR. Else feed-forward only.
9. `fl_apply` (5950) writes `fl_want` in the next SPI-end slot.

So the loop is: **type-2-like PLL with a bang-bang (sign) integral, a quantized proportional kick, and a sigma-delta-like feed-forward
that dithers P between p0 and p0+-1 to realise a fractional frequency**. The actuator is quantized to 1 unit (3.66 us of phase per
one-read excursion; 1.22 us per frame of frequency).

---

## 5. Supporting mechanisms (code map)

| Piece | Where | Role |
|---|---|---|
| `fl_edge` | mouse_motion.c:5237 | MOTION edge timestamp (TIMER130 CAPTURE[2], optionally captured at vector entry `fl_vcap`) |
| `fl_decide` | :5360 | the control law (section 4) |
| `fl_ffw`, `fl_facc`, `fl_rnow` | :5289, :5278, :5273 | feed-forward accumulator / rate selection in pauses |
| `fl_apply`, `fl_wr` | :5950, :5536 | P write in the SPI-end slot (3 polled transfers), write guard, decoy mode |
| `spi_end_isr` | :284 | read chain end: decode, `fl_apply`, hardware re-arm |
| `paw_tick` | :4616 | stock's tick op: burst or skip; **two refused bursts -> spi_abort** |
| `es_try`, `hs_*` | :4875, :4957.. | burst started early / by hardware (DPPI) at the read compare |
| `paw_wr`, `paw_rd` | :129, :143 | the one SPI claim for register access |
| `pp_slot` (MOD_PPROBE) | :5909 | pause probe: 0x01:53 read at ref-L and ref, P +-1 (in progress, section 9) |
| `ps_slot` (MOD_PURESYNC) | :5831 | timed register write (PureSync experiment, negative on PAW3950) |
| `sl_probe` (SPILOG) | :5757 | diagnostic 0x01:53 sampler in the slot |
| `fx_wr`, `fx_rd` | before sl_probe | cheaper polled transfers (no STOP, cycle-counted waits) |
| `hs_init_tick/run` | :5117, :5077 | boot-time grant check; hardware start auto-on once DPPI grant is live |
| constants | :5170-5235 | FL_RD, FL_DB, FL_MARGIN_US, FL_NE, FL_MMAX/MFAR/FAR, FL_KI, FL_RMAX, FL_PBO*, FL_CAL*, FL_RAVG_N |
| settings ops | fw/mouse/settings_cmd.c | 'Q' lock on/off/mode, 'A' tuning, 'Z' sensor lab (register r/w, sampler, PureSync 5-9, probe 10) |
| tools | work/flock.py, quick_cmp.py, led_lock.py, pause_curve.py, sensor_lab.py, reg_vs_light.py | rig measurement |

Build: `ko1 install mouse --frame-lock ...` (sets `--fps 12k-lock`: P base 67, nf 3), env switches `KO1_MOUSE_HWSTART`, `KO1_FL_PPROBE`,
`KO1_MOUSE_PURESYNC`, `KO1_FL_TAILSPI` (unsafe, off). Our C may not have initialised data (.cdata forbidden; zero-init + run-time
defaults).

---

## 6. Measurement apparatus (how the numbers below were obtained)

* **Teensy 4.x rig**: captures MOTION (pin 16) and NCS (pin 18) edges with cycle timestamps, and an analog channel (pin 14).
  "Data age" = read's NCS fall minus the preceding MOTION edge, per read (`work/teensy_edges.py`) — sensor-to-MCU age only, not
  end-to-end.
* **Servo** (Arduino) sweeps the mouse for motion bursts; input grabbed (evdev EVIOCGRAB) so the desktop isn't driven.
* **LED_P tap** (sensor pin 15, LED anode on the charge-pump rail): 10 uF -> single NPN common-emitter amplifier (~20x) -> Teensy
  ADC pin 14, 5.6 us/sample. Each frame's LED current pulse appears as a ~40 us hump; SPI traffic (reads, P writes) adds humps of similar
  size on the same rail. Per-frame detection is clean only without SPI traffic; with it, frames are taken only away from chip-select
  falls (`led_lock.py`), giving reliable **per-window mean phase (+-1-2 us over ~17-45 ms)** but not clean per-frame timing.
* Sensor register access during runs via the 'Z' op (holds 0x2300A8F4).

---

## 7. Results so far (V)

| Configuration (wireless, servo bursts) | Frame | Data age mean | p90 |
|---|---|---|---|
| alpha.8, no lock, 13.3k preset (P~61) | 74.8 us | ~35 us | ~67 us |
| v11zd lock-on (uncalibrated base, rate pinned) | 83.3 | 46 | 59-63 |
| v11zd lock-off (P held at 67) | 81.5 | 40 | 73 |
| v11zd 13.3k, no lock | 74.9 | 35 | 67 |
| v11zl..zn lock-on, base calibrated | 83.3 | **19-22** | **24-34** |

Pause behaviour (LED tap, `pause_curve.py`, 8 s motion then stop):
* At the stop the phase is held (+1..+7 us; within +-10 us over the first 45 ms).
* Then it **wanders +-20..40 us per 0.33 s**; past +-20 us within ~0.2-0.4 s; anywhere in the frame by ~1 s.
* Lengthening the rate EMA (512 -> 4096 decisions) changes nothing: the limit is the sensor clock's wander, not the rate estimate.
* The flywheel (feed-forward) steps P on ~50-70 % of reads in pauses (the base sits ~1/2 step off the true frequency).

In motion the lock steers ~200 times/s (proportional kicks), phase error snapshots -21..+10 us. Whether this is real phase error or
MOTION-edge noise is **unresolved** (needs clean per-frame truth; section 6).

---

## 8. What failed (negative results — avoid repeating)

* **Base moved on the instantaneous rate** -> runaway (P 75, 88.9 us frames): while the phase sweeps, the earliest-of-4 edge reads
  early (bias), the rate goes negative, the base goes up, frames lengthen, the sweep continues.
* **Rate cap 1.9 steps + two-step excursions** -> overshoot, frames 77-86 us.
* **Median-of-4 instead of earliest** -> rate pinned the other way, frames 80-92 us. (Earliest-of-4 works when the base is right; when
  the phase moves ~7.5 us/read, the earliest is simply the oldest.)
* **Base moved only from a proven lock** -> never fires while unlocked (deadlock) — superseded by the calibration.
* **Rate EMA 4096** -> no improvement in pauses.
* **PureSync-style frame restart** (the Beast X firmware re-anchors reads to a frame restarted by a timed 0x00:40=0x83 write on a
  PAW3955): on the PAW3950 no rewrite of any of stock's 229 registers, nor a rest-wake, places the frame (plan/68).
* **Re-anchoring reads instead of steering frames**: doesn't reduce end-to-end latency (reports leave on a fixed radio grid; it only
  moves the waiting from frame->read to read->report).
* **Pause probe v1** (`pp_slot`, plan/67): reads 0x01:53 correctly (raw log V) but nudging `fl_ravg` 1/128 step per probe ran the rate to
  its cap. **v2/v3** (no nudge): early/late split = random (22 % early, as a random phase gives) -> the probe's +-1 excursion does not
  reach the phase: it collided with the flywheel's own excursion in the same read (`fl_want` overwritten / `w == fl_cur` skip).
  **Fixed in v4** (correction = +-1 step into `fl_acc`): see section 9.1.
* Bulk register reads from the 'Z' op once returned all failures (cause not found; single reads work).

---

## 9. Current open problems (ranked)

1. **Pause hold — now working (V, pp_v4)**: the probe (0x01:53 read at ref-20 us and ref, every 4th read in pauses, +-1 step into
   `fl_acc`) holds the phase within +-2..3 us of the motion phase through 4 s pauses with ref = 128 us; without it the phase wanders
   -88..-137 us. Open: its cost (~130 us in the level-3 slot on probe reads: delays the level-4 tail — clicks, wheel), it also runs in
   servo turnarounds, the ref (128 us) is a measured constant that may depend on P / the sensor, and acquisition from far off walks at
   ~3.7 us per probe. A reviewer could assess an optimal estimator fusing the binary probe with the rate (question 3).
2. **Steering noise in motion**: ~200 proportional kicks/s with a dead band of 2.5 us and a quantum of 3.66 us; MOTION-edge latency
   jitter (GPIOTE IRQ at level 2, held behind higher-priority work) enters the phase estimate directly.
3. **Robustness of acquisition**: needed up to 3 calibrations on one boot; the recalibration triggers (pinned rate / no-lock counts)
   are heuristic; servo turnarounds (pauses of a few ms) count as pauses.
4. **Target choice**: FL_MARGIN 18 us was chosen empirically (6 us crossed the read). The optimum depends on sensor processing time
   between frame end and data availability, and on edge-latency jitter.
5. **Clock drift over time / temperature**: base calibrated once per boot (+ on triggers); the step moved ~2.5 % within hours.

---

## 10. Terminology map (ours -> standard)

| Ours | Standard concept |
|---|---|
| frame lock | PLL / DLL steering a slave oscillator (sensor) to a reference (read grid) |
| P (0x07:42), base p0 | the slave's frequency control word (integer, quantized); nominal divider |
| one-read excursion P0+-m | quantized phase kick (impulse on the frequency word) |
| learned rate fl_r, accumulator fl_acc | integral path + first-order sigma-delta modulator realising a fractional frequency word |
| fl_ravg | low-pass of the integral path (holdover frequency estimate) |
| flywheel / pause | holdover mode (no phase detector input) |
| earliest of 4 edges | order-statistic (min) phase estimator under one-sided latency noise |
| FL_DB | phase-detector dead zone |
| bang-bang 0x01:53 probe | binary (Alexander-type) phase detector against a reference instant |
| base calibration | open-loop frequency acquisition (frequency detector) from edge drift |
| sensor clock wander | slave-oscillator phase noise / random-walk FM; characterise with Allan deviation |
| data age | sampling latency (frame completion -> sample) |

---

## 11. Questions for the reviewer (where more knowledge or compute would help)

1. **Loop design**: given a quantized actuator (1 unit = 1.22 us per frame, one-read excursions of 3.66 us phase), a one-sided-noise
   phase detector (MOTION edges, latency 0..~20 us, ~1 sample per read in motion, none in pauses), and a slave oscillator with random-walk
   FM of roughly 1e-4 over 0.3 s: what is the right estimator and loop filter? (e.g. alpha-beta / Kalman tracking of phase + frequency with
   a latency-aware measurement model; a proper type-2 PLL with a designed bandwidth instead of sign-integral + kick; sigma-delta shaping
   of the P dither to minimise phase error at read instants.)
2. **Estimator under one-sided noise**: is min-of-N right? With motion of the true phase between samples, what estimator is unbiased
   (e.g. min of latency-corrected, drift-compensated samples; a robust line fit over a window)?
3. **Holdover**: with the measured wander, what pause-probe cadence and filter hold +-5 us? Can probe information (binary, ~20 us
   window, ~45 us SPI cost) be fused with the rate estimate optimally (e.g. a Kalman update with a binary observation)?
4. **Actuation timing**: P writes act half on the current frame and fully on the next, and late writes act a frame later; can this be
   exploited for finer effective resolution (writing at a chosen offset to split a step across frames)?
5. **Sensor knowledge**: any known PixArt PAW39xx mechanisms for external frame sync / trigger, frame-counter or timestamp registers,
   finer frame-time resolution, or the true min/max semantics of 0x06:53 / 0x06:62; why a P change near a frame edge stalls the sensor
   ~2.5 s.
6. **Target / margin**: how to choose the lock target to minimise end-to-end age given sensor processing latency after exposure and
   edge-latency jitter; whether 3 frames per read (12k) is the right ratio versus e.g. 2 frames per read with a longer margin.
7. **Architecture alternatives** within constraints (fixed 4 kHz read grid; reads cannot move; ISR budgets; one SPI owner; no hardware
   rework): anything better than steering P?
8. **Code review targets**: `fl_decide` (5360-5535) sign conventions and integer arithmetic (Q16, tick units, wrap handling), the
   calibration math (5410-5450), `fl_ffw` / `fl_facc` accumulator handling across excursions, `pp_slot` interaction with `fl_want`, and
   ISR-level / SPI-ownership correctness of `fl_apply` and the probes.

---

## 12. Pointers

* Plans: plan/57 (frame lock origin), plan/59 (SPI ownership rules), plan/61 (rate, write guard, stalls), plan/63 (hardware start),
  plan/66 (sensor timing lab: frame model, P-write timing, clock drift, 0x01:53), plan/67 (pause hold, probe, pause curves),
  plan/68 (PureSync analysis and negative results).
* Data: out/rig/*.json (quick_cmp.jsonl, pause_curve_*.json, led_lock_*.json, reg_*_vs_light.json, ps_sweep_stock.json).
* Builds: builds/hs/*.elf with matching builds/running/*.hex (latest: mouse_pp_v4 = lock + calibration + working pause probe, off until 'Z' 10).
