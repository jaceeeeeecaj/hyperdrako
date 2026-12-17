# plan/72 — Frame lock, third review brief: the sensor clock fault and first-motion re-lock (2026-12-16)

> **Superseded in part by plan/73 (2026-12-17):**
> * Problem A is solved: the PAW3950 calibrates its frame clock by the host's 0x6C poll period, and stock's runtime RESTART polled ~13 %
>   slow.
> * s3.3 was wrong: P2.08 (0x48) is a sensor reset / supply line driven by sensor_init.
> * s4's first-read ages were partly a measurement artefact (reads without new motion).

**Audience:** an expert reviewer, human or model. Bring what you know about PixArt optical mouse sensors (PAW3950 / PAW3395 / PAW3399 /
PMW3389 / PMW3360 lineage: register banks via 0x7F, power-up reset 0x3A = 0x5A, rest modes in 0x40, motion burst 0x16, SROM / firmware
download, internal oscillator trim and self-calibration, "self-adjusting variable frame rate"). Also Nordic nRF54H20 (Cortex-M33 radio
core, GPIOTE130 / DPPIC13x / PPIB, TIMER130 / TIMER132, GRTC, Zephyr), and control theory: discrete PLL / DLL with a quantized frequency
actuator, sigma-delta dither, acquisition vs tracking, holdover.

**Ground rules:**
* The code is the ground truth: `fw/motion/mouse_motion.c` (lines as of commit c82b629), `fw/sensor/paw_main.c`, `fw/sensor/scripts.c`.
* V = verified on hardware, H = hypothesis, U = unknown.
* Everything here replaces plan/69 sections 3–4. That loop (bang-bang, earliest-of-4) is gone.
* Earlier briefs: plan/69 (architecture, terminology map, section 10) and plan/70 (open issues after review 2).

**What we want back** (section 9):
* precise mechanisms;
* register-level facts with your confidence and their source (datasheet section, application note, vendor firmware, analogy);
* concrete algorithms with parameters.

"Unknown" is a useful answer. A guess presented as fact costs us days on the rig.

---

## 1. The system now (one paragraph)

Wireless gaming mouse with a Nordic **nRF54H20**; firmware runs on the radio core (relinked stock image plus our C). A PixArt
**PAW3950** optical sensor is read over SPI (SPIM130, 8 MHz) in one 7-byte motion burst (reg 0x16) every **250 us** (4 kHz). The read
grid is fixed: it is phase-locked to the radio slot, which the receiver locks to USB SOF. The sensor free-runs on its **internal
oscillator**. Its frame period = **P x step** (P = bank 7 reg 0x42, step ~1.22 us; banks 6 0x53 / 0x62 = 1 / 1).

The **frame lock** steers P so that exactly 3 frames fit one read (12 kfps, 83.33 us) and a frame completes **FL_MARGIN = 18 us** before
each read. Phase measurement: the sensor's MOTION pin falling edge. It falls at the first frame end with motion after a read, so in
motion about once per read, and never when still. The edge is timestamped in hardware (GPIOTE -> DPPI -> PPIB -> TIMER132 capture),
corrected for interrupt latency.

| State | Data age at read: mean | p90 | Source |
|---|---|---|---|
| Locked | 19.4..19.7 us | 23.9..24.9 us | V, 90-burst soak; margin sweep |
| Unlocked | ~40 us (uniform 0..83) | ~75 us | |

Two problems remain, plus one constraint:
* **(A) the sensor clock fault** ("long-frame state");
* **(B) first-motion re-lock**: the phase is lost in every pause, and pull-in takes 5–12 ms;
* **(C) residual jitter**, which limits the margin.

---

## 2. Plant facts (sensor), V unless marked

* **Frame period model.** frame = step x P - 0.156 us (rms 32 ns over P 50..120).
  * step = 1.2189..1.249 us; it moves ~2.5 % over hours and across boots.
  * Short-term phase wander with P constant: ±20..40 us per 0.33 s, a random walk on a trend.
  * A P write takes effect half in the frame in progress and fully from the next; a write in the last ~20 us before a frame end acts one
    frame later (plan/66).
* **Frame stop.** A P change landing within ~10 us of a frame end can stop the sensor's frame engine (plan/61 s11):
  * reg 0x01:53 (changes every frame) sticks;
  * MOTION stays quiet;
  * the status and observation bytes still look healthy (0x02 = 0x34, observation 0xBF & 0xF7 = 0xB7), so stock's health check
    (`paw_tick`: 4 bad reads -> re-init) does not fire;
  * ~2.43..2.86 s later the sensor answers all zeros (its own watchdog / self-reset), stock's check fires, and stock re-inits
    (0x3A = 0x5A plus a 376-transfer init).
  * The "killing" writes seen: 67 -> 68, 71 -> 67, 67 -> 68. Both directions; ~77..79 us after the previous MOTION edge (5 us before the
    next frame end). But a third of all writes land in that band harmlessly.
* **Stock init core** (`0x0E07CB1C`, disassembly, V):
  ```
  wr(0x3A,0x5A); k_sleep(313 ticks); sensor_startup();            // script ends: 0x40=0x80, 0x55=0x02, 0x23=0x70, 0x22=0x01
  for (i=60; i; i--) { busy(940 us); rd(0x6C,&v); if (v==0x80) goto ok; }
  wr(0x7F,0x14); wr(0x6C,0x00); wr(0x7F,0); return 0;             // failure branch: caller (0x0E07CE1C) skips re-applying settings
  ok: wr(0x22,0); wr(0x55,0); wr(0x7F,7); wr(0x40,0x40); wr(0x7F,0); wr(0x68,1); rd 0x02..0x06; wr(0x5B,0x40); rd(0x15); return 1;
  ```
  Live scripts: startup (190 ops) then mode_c (95 ops, our build's overrides in banks 6 / 7). Every script brackets bank-7 changes with
  7:40 = 0x41 ... 7:40 = 0x40 (bit 0 self-clearing: an update latch, H).

---

## 3. Problem A — the sensor clock fault ("long-frame state")

### 3.1 Signature (V, 9 catches today)

**Frame.** 93.1..97.9 us at P 67 (normal: 81.6). It still follows P linearly with the same ratio: P 60 -> 85.8 us, P 67 -> 94.4..95.8.
So the per-P **step is ~1.43 us instead of ~1.22 (+17 %)**, and it drifts (94.4 -> 95.8 us within minutes).
* It runs with the lock handed off (no writes of ours).
* MOTION falls fit the long period exactly (residual 0.004 frame).

**Registers in the state:**
* Bank 0: 0x17 = 6 / 3 / 3 / 1 (0 when good); 0x07..0x09 (image statistics) higher (e.g. 103/105/120 vs 58/99/108).
* Bank 7 0x40..0x5F: **identical** to the good state (40=0x40 41=0x0F 42=P 49=0x10 4A=0x08 4B=0x82 4D=0x4E 4E=0x34 50=0x0A 51=0x16
  52=0x50 53=0x04 54=0x0A).
* 0x40 = 0x83; 06:53 = 06:62 = 1.

**Onset.** Every catch began at the first motion after an idle pause (pauses of 3.9..18 s). One recorder shows the frame stop explicitly:
* tracking (e ±8 us) to the end of the burst before;
* after the pause, 2 decisions, then 2 decisions with P marked unknown (the >2 ms gap rewrite);
* then ~6 s with no MOTION edge (the frames stopped);
* then e scattered ±40 us in the slow state.

So: **frame stop -> sensor self-reset -> it comes back with a slow clock, and stock's check never notices.** (H for the middle step.)

### 3.2 Cause of the P changes (V)

The modulator (`fl_sd`, section 5.2) ran on every read, also through pauses, dithering P between base and base ±1. That is ~1000 P
changes a second with no edge to place them: `fl_gchk` grew ~115 k in a 63 s idle. Fix: the **idle hold** (`fl_phold`). After 1200 reads
(0.3 s) without a MOTION edge, P stays fixed and the accumulator clears. The rewrite after a >2 ms read gap still goes out once.

| | Bursts | Long-state catches |
|---|---|---|
| Before (rc.2) | 55 | 3 (~1 / 18) |
| Idle hold (`builds/hs/mouse_phold_v1`) | 90 | 0 |

The hold costs nothing in latency. But **it occurred once more** on the hold build: in a margin sweep that jumped the lock's target by
±4..8 us between arms. So P changes in motion near a frame edge still trigger it, more rarely.

### 3.3 What restores the clock (V, each tried in the state, frame measured with the lock handed off)

| Attempt | Restores? |
|---|---|
| P rewritten (stock driver path), 60 and 67 | no |
| 0x00:40 0x03 -> 0x83 (rest allowed -> run) | no |
| 06:53 / 06:62 rewritten (1 / 1) | no |
| Bank 7 block of the startup script, inside its latch (7:40 = 0x41 ... 0x40) | no |
| Whole startup script by register writes (109 writes; the 60 to bank 0x16 >= 0x6F and banks 0x18 / 0x19 left out) | no |
| The 60 writes to banks 0x16 / 0x18 / 0x19 alone, in 4 groups, stock's values | no |
| Power-up reset 0x3A = 0x5A + the whole startup script (169 writes, stock's delays) | no |
| Stock's runtime RESTART (`0x0E07CE1C`) from the sensor thread, 9 times | no: 0x6C never reads 0x80 in the state, failure branch |
| Calibration procedure alone with the close always written (start, poll 0x6C, close), from the thread, 14 times; 0x6C did reach 0x80 | no |
| Same procedure via host register writes | **frames stop** (0 MOTION edges); first misread as restored (a measurement-fallback artefact) |
| Core halted by the debugger 1 s, then 5 s (no reset; pins and supply unchanged; SPI and reads stopped) | no |
| **Radio-core soft reset** (link-mode switch -> core reboot -> stock boot init) | **yes, 6 / 6** |
| **Wake from the mouse's sleep** (deep sleep ends in a core reset) | **yes, 1 / 1** |
| Power-on (Teensy CTRL-AP reset of the SoC) | yes |

The radio core drives no sensor power or reset pin: every GPIO helper call is on SCK P0.02, MOSI P0.10, MISO P0.07 and CS P2.07 only.
Whether the sensor's supply dips during a radio-core reset is **U** (no rail probe; the user declined wiring).

### 3.4 Detection (V)

In the state the edge's phase, folded mod 83.33 us, moves ~12.5 us per frame. The lock moves it by at most one P step per read
(~3.6 us).
* Score per decision k = 1..4 reads apart: a wrapped move > 8 + 3.6 k us scores +8, anything else −1 (floor 0); trigger at 160.
* Result: hit rate 15..45 % in the state, 0 / 410 decisions while tracking. It fired on every catch and never on clean boots.
* Kept out of the firmware as `plan/71-lf-detector-recal.patch`, because no in-place recovery exists.
* Alternative detector: bank 0 reg 0x17 != 0 (seen 1, 3, 6 in the state, 0 good; meaning U).

### 3.5 Hypotheses (rank them; section 9 Q1–Q4)

* **H1:** the self-reset after a frame stop leaves the internal oscillator at its untrimmed default (~17 % slow). The trim is loaded
  only at the sensor's power-on, or by a sequence our replays don't contain (an SROM / firmware upload, an OTP reload, a calibration
  with a precondition). Against "power-on only": a radio-core reset restores it and the core drives no power pin. Unless the supply dips
  in reset, or the boot path sends something we have not identified.
* **H2:** the self-reset puts the sensor into a different clock source or mode (a "low-power / safe" oscillator) that a mode register
  selects. We have not found which register; bank 7 matches, banks 0 / 5 / 6 matched in plan/70 (except status).
* **H3:** something in the boot that the runtime restart lacks: the SPI peripheral re-initialised; CS held low (`spi_init` sets P2.07
  output low before the SPIM config); the init running with no motion bursts interleaved; timing between writes. Our host replays were
  slow (ms per write), the thread's fast.

---

## 4. Problem B — first-motion re-lock (V, `work/relock.py`, 8 trials per pause, Teensy edge log)

Data age of the k-th read after motion resumes, median [p90], us:

| Pause | Read 1 | 6 | 11 | 16 | 21 | 26 | 31 | 36 | 41 | 46 | 51 | 56 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 0.1 s | 37 [63] | 37 [63] | 32 [61] | 31 [62] | 30 [38] | 28 [35] | 25 [33] | 24 [29] | 22 [27] | 20 [24] | 18 [26] | 18 [24] |
| 0.5 s | 39 [70] | 36 [70] | 24 [69] | 24 [70] | 23 [39] | 26 [37] | 23 [28] | 20 [30] | 23 [29] | 20 [29] | 24 [35] | 21 [36] |
| 2 s | 39 [58] | 42 [57] | 39 [58] | 43 [58] | 32 [44] | 26 [43] | 24 [34] | 31 [33] | 24 [26] | 19 [23] | 15 [19] | 16 [20] |
| 10 s | 59 [81] | 57 [81] | 50 [82] | 48 [67] | 31 [67] | 31 [76] | 15 [56] | 14 [64] | 14 [31] | 17 [26] | 17 [20] | 16 [25] |

* **The phase is lost even after 0.1 s:** first-read ages spread 25..63 us, i.e. random. Reads until 5 in a row fall within 19 ±6 us:
  median ~30 (range 0..51), i.e. 5–12 ms at no-lock latency.
* **Why it is slow:**
  * one decision per MOTION edge, every 2..3 reads at the servo's speed;
  * the proportional share applies only on that read;
  * the modulator output is clamped to ±1 step (1 step ≈ 1.2 us of phase per frame, 3.6 us per read).
  * Net ~1.2 us per read on average: ~33 reads for a 40 us error.
* **Constraints on any faster acquisition:**
  * P changes near a frame end can stop the sensor (section 2) and lead to problem A;
  * the frame-edge prediction after a pause is stale until the first edge;
  * the first edge comes at the first frame with motion, latency jitter about 3..8 us after the hardware capture.

---

## 5. Code: read these first

### 5.1 Data flow per read

```
TIMER130 CC0 (read, 4 kHz) -> read_isr (5960, level 3) -> burst (SPIM130) -> spi_end_isr (284): decode, fl_apply (5757): P write if fl_want
read tail rt_isr (5835, level 4) -> rt_work (5824) -> fl_decide (5355): sets fl_want for the next read's SPI end
MOTION fall -> GPIOTE130 IRQ 105 (level 3) -> fl_edge (5269): t = TIMER130 CC2 (ticks after the read); hc_fix (5248) subtracts the
  latency measured by TIMER132 CC4 (hardware capture via DPPI/PPIB) vs CC5 (captured in the handler); fl_t, fl_trn = rt_n, fl_seq++
sensor thread paw_main (fw/sensor/paw_main.c): stock's commands under irq_lock (masks level 3); scripts in fw/sensor/scripts.c
```

### 5.2 The modulator (`fl_sd`, mouse_motion.c:5322)

```c
s32 a = fl_acc + fl_up; fl_up = 0;                 // fl_up: this read's proportional share (Q16 steps)
if (!(fl_moff & 1)) a += fl_rnow();                // rate (integrator) or its long average in a pause (fl_pn >= 8 reads)
s32 dp = a >= 32768 ? 1 : a < -32768 ? -1 : 0;     // first-order sigma-delta, output clamped to +-1 step
a -= dp * 65536;
fl_acc = clamp(a, -32768, 32768);                  // residue +-1/2 step (no windup)
fl_want = p0 - dp;                                 // P for the next write (+rate = frames earlier = shorter P)
```

### 5.3 The decision (`fl_decide`, 5355..5512), in order

1. **First read:** lock on; write guard on (glo 10 / ghi 4 us, all writes); IRQ 105 at level 3.
2. **Gap rule:** if more than 2 ms has passed since the last read (GRTC), `fl_cur = 0xFF` (P unknown: written again), `fl_acc = 0`.
3. Read period `rd` from the phase lock (4000 ticks); `nf = 3`; `ft = 1333` ticks; base `p0 = ceil(ft / 20) + fl_pbo` (= 67 + fl_pbo);
   target `fl_tgc = ft - 18*16`.
4. **Calibration** (5398..5446, while `!fl_cal`). P is held at p0. The per-read drift of edges 1..2 reads apart, folded and wrapped, is
   collected until FL_CALN = 96. The median of 2x drift gives the frame at p0, which sets `fl_pbo` (±4) and seeds `fl_r` with the
   fraction.
5. **No new edge** (5457):
   ```c
   fl_pn++;
   if (fl_phold != 0xFFFF && fl_pn >= (fl_phold ? fl_phold : 1200) && fl_cur != 0xFF) { fl_want = 0; fl_acc = 0; return; }  // idle hold
   fl_sd(p0);
   ```
6. **New edge** (5463..5510):
   ```c
   e = ((t % rd) * nf % rd) / nf - fl_tgc;  wrap to +-ft/2;            // ticks, + = edge late = frames late
   outlier gate: locked (fl_plk >= 8) and |e - fl_e| > 15 us -> hold one decision
   fl_plk = |e| < ft/8 ? fl_plk+1 : 0;  trk = |e| <= 8 us && fl_plk >= 8
   recalibrate if rate pinned 256 decisions or unlocked 2048 decisions
   kp = trk ? 80 : 273;  ki = trk ? 2 : (|e| < ft/4 ? 6 : 0);   ec = clamp(e, +-ft/3)
   fl_r += ki*ec (clamped; base p0 moves +-1 when |fl_r| reaches 3/4 step, only in track);  fl_ravg EMA (512) in track
   fl_up = kp * ec;  fl_sd(p0)
   ```
   Normalisation: a 1-step excursion for one read moves the phase nf x 20 ticks (3.75 us nominal). kp 273 = 0.25 of the error per read,
   but the output is clamped to ±1 step.

### 5.4 The P write (`fl_apply`, 5757; `fl_wr`, 5514)

* Runs in the SPI-end slot after the burst.
* Skipped when:
  * `w == fl_cur`;
  * the **write guard** fires: predicted edge phase `(now + 8 ft - fl_t % ft) % ft` within [-glo, +ghi] us of the write instant, so the
    write waits a read;
  * stock holds the bus (0x2300A8F4);
  * a thread's bank sequence is open (`paw_bank`, MOD_SPIOWN).
* Then 3 polled transfers: `0x7F = 7; 0x42 = P; 0x7F = 0` (~40 us).
* Guard deferrals: 0..19 per boot normally; ~1 per read in the slow state, where the phase is random. In the slow state they are a
  symptom.

### 5.5 Stock's register write ignores failure (V, hazard)

* `paw_wr` (mouse_motion.c:129) returns 0 without a transfer when the SPI claim (0x230084CC) is taken.
* Stock's callers never test the result (55 call sites; disassembly).
* So a stock script write racing a burst or a lock write is silently dropped. Not observed in any captured init (wake 5 / 5 and soft
  reset 3 / 3 identical by chip-select count), but unproven safe.

---

## 6. Measurement apparatus

* **Teensy 4.1** (600 MHz cycle stamps) on the sensor's NCS (Teensy pin 18) and MOTION (pin 16):
  * `frxe N` (~45 ms windows, light samples too);
  * `ncsl MS` (edges only, up to 5 s / 6000 edges);
  * SWD to the radio core (memory read; `poke` 32-bit write; DHCSR halt / resume).
* **Data age at a read** = (read start - the newest MOTION fall) mod the frame. Frame = the period best fitting the MOTION falls (circular
  coherence, 55..110 us).
  * **Fallback 83.33 when < 20 edges:** check the edge count. Twice today it masked a stopped sensor.
* **Servo rig** (Arduino) sweeps the mouse; all KO-ONE input nodes grabbed (EVIOCGRAB).
* Tools:

  | Tool | Purpose |
  |---|---|
  | `work/lf_soak.py` | power-on boots x bursts with random pauses; catch on frame > 88 us; recorder + registers + escape steps |
  | `work/lf_escape.py` | escape steps E1–E7, b16 / b18 / b19 groups |
  | `work/margin_sweep.py` | target set live via 'Q' |
  | `work/relock.py` | re-lock curve |
  | `work/phold.py` | idle hold on / off by SWD |
  | `work/lf_trigger.py` | target jumps in motion (did not trigger in 200 jumps) |

* Flight recorder `fl_tr[256][4]` per decision: e, P, rate, base, accumulator, capture latency, track flag. It freezes 64 decisions after
  32 without lock.

---

## 7. Results (V)

| Item | Value |
|---|---|
| Steady lock (90 bursts, 15 boots) | mean 19.4 us, p90 23.9 |
| Margin sweep: 18 µs | mean 19.67, p99 28.6, 0 % a frame late |
| Margin sweep: 14 µs | 15.68 / 25.6 / 0.12 % |
| Margin sweep: 12 µs | 13.52 / 23.6 / 0.36 % |
| Margin sweep: 10 µs | 12.02 / 22.8 / 0.67 % |
| Margin sweep: 8 µs | 11.8 / 2.1 % a frame late |
| Margin sweep: 6 µs | 7.7 % a frame late |
| Margin chosen | 18 (user) |
| Long state, rc.2 (dither in pauses) | 3 / 55 bursts |
| Long state, idle hold | 0 / 90 bursts; 1 in a 52-arm target-jumping sweep |
| Re-lock after any pause ≥ 0.1 s | ~30 reads median (section 4) |

---

## 8. Negative results (do not repeat)

* Section 3.3's table: no register-level recovery found. Host-written calibration stops the frames.
* Target jumps of 12 us every 0.4 s in continuous motion: 0 catches in 200 jumps. Pauses matter.
* The bang-bang / earliest-of-4 loop, the idle probe (bank-1 0x01:53 reads: these themselves caused the slow state, ~3 / 10 boots), the
  pause probe, PureSync-style frame restart (no write places the PAW3950's frame), rate EMA 4096 (plan/69 s8, plan/70).
* A recovery by stock's RESTART: its init takes the failure branch in the state (0x6C never 0x80).

---

## 9. Questions (ranked; answer each with confidence and source)

**Q1. PAW3950 clock.**
* What sets the PAW3950's internal oscillator frequency or trim, and how is it restored after the sensor's own watchdog reset?
* Is there an OTP / eFuse trim reload command, an oscillator-select register, or an SROM / firmware upload (as on PMW3360 / 3389:
  0x13 / 0x62 SROM_Enable / SROM_Load_Burst) that the PAW39xx boot needs?
* What do 0x22 / 0x23 / 0x55 / 0x6C (bank 0) do, and what does 0x6C = 0x80 mean?
* What is bank 0 0x17 (values 0 / 1 / 3 / 6)?
* Give register sequences with values if known.

**Q2. Frame stop.**
* Why would a P (0x07:42) change near a frame boundary stop the frame engine, with 0x01:53 stuck and status healthy, until a self-reset
  ~2.5 s later?
* Is there a documented safe window, a required latch (7:40 = 0x41 ... 0x40 around 0x42, as stock's scripts do), or a "frame rate update
  at frame boundary" bit?
* Would writing 0x42 inside the 7:40 = 0x41 / 0x40 bracket avoid it? We write 0x42 bare, ~1000 times a second in motion.

**Q3. Reset vs restart.**
* Given section 3.3, what could a radio-core reset do to the sensor that a full register-level re-init (0x3A + all scripts + the 0x6C
  procedure) does not?
* Consider: CS held low during reset; SPI lines floating; a supply dip; the init's timing; the absence of motion bursts during init.
* Which cheap software-only experiment best separates these?

**Q4. Detection and in-place recovery.**
* A better in-band detector than the phase-move score, e.g. a register that exposes the frame time or the oscillator state?
* Any way to force the sensor's own power-on reset in software (a "full chip reset" register distinct from 0x3A)?

**Q5. Fast acquisition under the constraints (section 4).**
* Design an acquisition that reaches ±5 us within ≤ 2..3 reads of the first MOTION edge after a pause:
  * actuator: integer P, ±1 or more steps;
  * observation: one edge per 1..3 reads, latency jitter 3..8 us;
  * hazard: a P change within ~10 us of a frame end may stop the sensor.
* Candidates:
  * (a) one-shot phase jump: one frame at P0 + Δ (Δ = e / step), then back: 2 writes placed at a predicted safe phase;
  * (b) spreading the proportional share over the reads until the next edge;
  * (c) ±2-step slew.
* Which minimises the expected count of hazardous writes per acquisition? What timing rule makes a write provably far from a frame
  end, given one fresh edge and the measured P-write semantics (half the change in the current frame)?

**Q6. Holdover.**
* Is there any phase reference available during stillness that does not touch banks other than 0 (bank-1 visits caused the fault)?
  E.g. a bank-0 register that changes per frame, or MOTION behaviour with motion thresholds lowered (0x00:5A / lift settings).
* Without one: is the best policy to hold P constant (current) or to keep the flywheel with fewer writes?

**Q7. Jitter.**
* Locked, p90 - mean ≈ 5..7 us; the steady margin rule needs zero late reads (sweep: 14 us -> 0.12 % late).
* Which is likely dominant: the modulator's ±1 step dither (±1.2 us per frame), capture latency jitter, or sensor-side frame-to-data
  timing?
* What would a noise-shaped (higher-order) modulator or a 2-frames-per-read ratio buy?

**Q8. Code review targets.**
* `fl_decide` (5355..5512): sign conventions, the fold `((t % rd) * nf % rd) / nf`, gain normalisation, calibration math (5424..5440).
* `fl_sd`: the residue clamp.
* `fl_apply`'s guard prediction `(now + 8 ft - fl_t % ft) % ft` and its staleness after pauses.
* `hc_fix`: TIMER132 wrap at 100 us; preset / poll.
* The interaction of the gap rule (fl_cur 0xFF), the idle hold and the guard at motion onset.

---

## 10. Pointers

* plan/71 sections 1a..1e (the fault hunt, chronological), 2a (margin), 3a (re-lock).
* plan/61 s11 (frame stop); plan/66 (sensor timing lab); plan/67 (pauses, probe); plan/69 (architecture, terminology map); plan/70.
* Builds: `builds/hs/mouse_phold_v1.{elf,hex}` (on the mouse); `mouse_lfr_v1..3` (detector + RESTART / RECAL experiments).
* Data: `out/rig/lf_soak.jsonl` (every burst, recorders, escape output), `margin_sweep*.json`, `relock.json`.
* Detector patch: `plan/71-lf-detector-recal.patch`.
