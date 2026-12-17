# plan/77 — 8 kHz end to end: the whole stack from photons to the host's poll at 125 us (draft for expert review, 2026-12-17)

**Audience.** This plan is for an expert reviewer (human or model) who reads it **together with the code**, amends it, and returns a
revised version that becomes the working plan. It spans the whole wireless chain, so it helps to know:
* **PixArt optical sensors** (PAW3950 / PAW3395 / PAW3399 / PMW3389 / PMW3360): bank switching via 0x7F, the motion burst 0x16, the MOTION
  pin, the frame-period registers (bank 7 reg 0x42 "P", bank 6 regs 0x53 / 0x62 "D"), shutter / exposure limits vs frame period, SQUAL,
  rest modes, run-mode frame-rate presets, corded "Motion Sync".
* **Nordic nRF54H20** (both ends; firmware on the radio cores, a relinked stock image plus our C): Cortex-M33, TIMER020 / TIMER021 (radio
  domain), TIMER130 / TIMER132, GRTC, GPIOTE130, DPPIC / PPIB, SPIM130, the 2.4 GHz radio in proprietary 4 Mbps GFSK with fast ramp-up,
  EGU, NVIC priorities and Zephyr's BASEPRI irq_lock, FLL16M vs the crystal.
* **USB 2.0 high-speed HID** on a DesignWare (dwc2) device controller: microframes (125 us SOF), interrupt IN endpoints with bInterval 1,
  NAK / EPENA / TX FIFO semantics, the host controller's poll placement within a microframe (xHCI), interrupt moderation.
* **Timing / control:** chained phase-locked loops across clock domains (sensor frame <- read <- radio slot <- SOF), quantised actuators
  with sigma-delta dither, deadline scheduling with margins, latency budgets as distributions (mean, p99, tails), interference (Wi-Fi
  PPDU lengths, single-channel links, ARQ).

**Ground rules.**
* The code is the ground truth. Mouse: `fw/motion/mouse_motion.c`, `fw/motion/onset.c`/`.h`, `fw/sensor/paw_main.c`, `fw/sensor/scripts.h`,
  `src/mouse_build.py`. Receiver: `fw/dongle/usbdirect.c`, `fw/dongle/pll.c`, `fw/motion/dongle_motion.c`, `src/dongle.py`. Line numbers
  below as of commit 0750db2. Simulators: `chain2` (both images, event level), `work/ud_ep_model.py` (dwc2 endpoint model).
* Tags: **V** verified on hardware (with the plan that holds the evidence), **H** hypothesis, **U** unknown, **P** published (with the
  source). Keep them when you amend; change a tag only with evidence. Numbers from older plans may be from an older configuration:
  each says which; re-baselining is workstream E0.
* Repo rules apply to every step: `CLAUDE.md` (the **brick rule**: say for every build whether it touches the start-up path; never hand out
  a start-up-touching build that has not run an emulated boot; the receiver recovers by SWD or its crash-log bootloader, the mouse by SWD),
  `plan/53-rigor.md` (one owner and an invariant per shared variable, every failure path handled, lifecycles tested: boot, relink, sleep),
  `plan/55-hot-path-isolation.md` (each hot-path change behind its own switch, interleaved A/B, one per release), zero-init / no `.cdata`.
  Mouse and receiver changes that change the wire format ship together.
* Prior plans this one builds on: 24 (end-to-end principle), 28 (8 kHz link), 29 (rates, onset read), 30 (USB report path), 31 (radio
  PLL to SOF), 39 (the chain's windows), 44 (16 / 32 kHz readiness), 45 (interference algorithm), 48 / 49 (receiver report path, HRT), 57
  (wireless latency budget), 59 (shared resources), 61 (frame stops), 69 / 72 / 74 (frame lock reviews), 75 (follow-up), 76 (onset read).

**What we want back** (section 10): a corrected, re-ordered plan; for each layer the mechanism you expect, concrete algorithms with
parameters, register- and protocol-level facts with confidence and source, and what to measure first. "Unknown" beats a confident guess:
a wrong lead costs rig days.

---

## 1. Goal and the end-to-end metrics

At 8 kHz polling (one report every 125 us microframe), make every motion sample reach the host **young and with the same age every time**
(plan/24's principle: consistency first, then latency), and make the first sample after a rest reach it as early as the 125 us grid allows.

Three metrics, measured end to end (section 8 says how):

| metric | definition | 8 kHz today | target (H) |
|---|---|---|---|
| **E1 frame -> host** | host's IN-token take of a report - the end of the newest sensor frame in it | ~120 us mean (estimate: 22 + ~99, below), p99 dominated by frame slips (+125) and missed polls (+125) | mean <= 110, p99 <= 130, 0 slips, missed polls < 0.1 % |
| **E2 onset -> host** | host take of the first report with motion - the first MOTION fall after >= 0.3 s at rest | U (never measured at 8 kHz) | p50 <= 130, p99 <= 260 |
| **E3 consistency** | spread of E1 in steady motion (p99 - p1), and reports that carry 0 or 2 reads' motion | U | spread <= 25 us, 0 doubled / empty reports in motion |

Plus the photon term: exposure = half a frame on average (62.5 us at 8 kfps, 31 us at 16 kfps): not in E1, but the frame rate choice
moves it (section 4 S-options).

**Benchmark (P):** XBAB's SensorLock (https://xbabtech.com/blog/sensorlock/, plan/57): PAW3950-class frames phase-locked to USB polls,
"frame capture -> USB" **80 us wireless** (Kunai), 37 us wired, 285 us for a Viper V4 Pro with Frame Sync. Our E1 ~120 us. The plan should
say what closing that gap would take, stage by stage, and which part is physics (air time, poll granularity).

---

## 2. The chain at 8 kHz: clocks, owners, and today's budget

### 2.1 Clocks and the locks between them
```
host SOF (125 us, the master)
  <- receiver PLL (pll.c): the mouse's frame END (TIMER021 capture) held at SOF + target; corrections to the mouse in every ACK (plan/31)
     <- mouse slot grid (TIMER020, 62.5 ns ticks, --slot16): steps from the receiver's ACKs
        <- mouse read (TIMER130 CC0, period rd = 2000 ticks at 8 kHz): phase lock pl_step, read = frame build - lead (26 us, --phase-lock 26)
           <- sensor frames (the PAW3950's own oscillator, trimmed at init by the 0x6C poll period, plan/74 s2): frame lock fl_decide,
              actuator P (bank 7 0x42), detector the MOTION fall (GPIOTE130 -> hardware capture, hc_fix)
```
Mouse and receiver crystals: the mouse's FLL16M was in open loop (~2000 ppm, wandering) until the xtal module (plan/31); mouse slot vs host
measured -17.9 ppm, receiver vs host 18 ppm (plan/39, V at the time).

### 2.2 One report's stages at 8 kHz (best numbers known; the config each was measured in varies: E0 re-measures all)

| # | stage | mechanism | 8 kHz known | source | lever |
|---|---|---|---|---|---|
| S0 | motion -> frame end | integration over a frame | half a frame: 62.5 us at 8 kfps (nf 1) | arithmetic | frame rate (16 kfps: 31) |
| S1 | frame end -> read start | frame lock target 18 us before the read | steady mean 21.7, p99 111 (slips); re-lock reads 2-6 p90 109 | V plan/77 s3 (2026-12-17) | lock geometry at 8 kHz (L-S) |
| S1o | onset: MOTION fall -> first read | next read (0..125) or the onset read (~16 us) | 60.8 mean without onset read; onset read untested at 8 kHz | V plan/76, s3 | onset read at 8 kHz |
| M1 | read event -> SPI end -> decode -> queued | early SPI start, 7-byte burst at 8 MHz, decode in the SPI-end ISR, motion_cb, queue depth 1 | read event -> SPI end p50 11, p99 13, max 19 us (4 kHz, normal build) | V plan/57 | the tail, CPU at 320 MHz |
| M2 | queued -> frame build | the phase lock's lead | 26 us lead (--phase-lock 26); plan/28: lead 30 missed builds at 128 MHz in the simulator | V config / H margin | the lead, measured per build |
| A1 | build -> on air -> END at the receiver | ramp-up ~19 us + preamble / address / payload / CRC ~21 us | build -> END ~43 us | V plan/44 | shorter packet, ramp |
| A2 | ACK / resend | every slot carries a frame at 8 kHz; a resend takes the next slot: a loss costs two reports | resends ~1 per 10 min on a clean 2478 (plan/50); bursts behind Wi-Fi: one report 1.39 ms late behind 11 resends (plan/38) | V | L1 merge on resend (plan/45, not built) |
| R1 | END -> report armed in the IN endpoint | HRT path: radio IRQ -> IRQ 41 (above the kernel lock) -> arm | HRT 13.1 us at 8 kHz (plan/49 table); EGU path 15.7 / 16.2 | V plan/49 | |
| R2 | armed -> host take | the PLL places END at SOF + target; the host's IN token at SOF + ~6..72 (mean 11); the arm must be in >= m (~11..14 us) before | 8 kHz target **103** static: read -> host ~99.3 us median, p90 ~100, 0 / 122 missed; auto target lands ~20 us later from one lock to the next (open) | V plan/57 (2026-12-10) | a derived set point; the auto-target bug |
| H1 | host controller -> driver -> app | xHCI poll placement, interrupt moderation, the OS input stack | out of scope for firmware; constant per host | U | measure only (usbmon), report |

Today's E1 estimate at 8 kHz: S1 ~22 + M1..R2 ~99 = **~120 us mean**, with tails from S1 slips (+125), missed polls (+125) and resends
(+125 each). Configs differ between rows (plan/57's was a 13.3k unlocked build at 128 MHz, PLL 103; today's mouse runs the 12k lock at 320
MHz, phase lock 26): E0 re-measures the whole chain on one config before anything is changed.

---

## 3. What 8 kHz does to each layer (V unless marked)

### 3.1 Sensor and frame lock (measured 2026-12-17, out/rig/onset_acq_v8_8k.json; acq_v8 = 12k-lock build, no onset read)

| | 4 kHz | 8 kHz |
|---|---|---|
| MOTION fall -> first read, mean / p50 / p90 / p99 | 113.9 / 108.4 / 219.7 / 248.8 | 60.8 / 67.4 / 114.6 / 125.9 |
| read 1 data age, mean | 43.3 | 59.1 |
| reads 2-6, mean / p90 / p99 | 23.3 / 27.7 / 59.8 | 39.0 / 109.3 / 122.4 |
| reads 7-40, mean / p90 / p99 | 18.3 / 23.2 / 30.3 | 21.7 / 28.0 / 111.4 |

**Sanity on the 0.5.2-alpha.9 release build** (the panel's command: `--frame-lock 12k --frame-lock-margin 18 --onset-read`, 2026-12-17,
work/fl_sanity.py, out/rig/fl_sanity_alpha9.json; 16 onsets + 2 servo patterns per rate, small samples):

| | 4 kHz | 8 kHz |
|---|---|---|
| geometry (rd / nf / p0 / target ticks) | 4000 / 3 / 67 / 1045 | 2000 / 1 / 101 / 1712 |
| MOTION fall -> first read p50 / p90 (onset read) | 15.9 / 24.7 | 15.4 / 28.2 |
| read 1 age, mean | 17.4 | 16.7 |
| reads 2-6, mean / p90 | 23.4 / 29.3 | 25.3 / 47.6 |
| reads 7-40 after the onset, mean / p99 | 18.6 / 26.4 | **44.0 / 118.2** |
| steady servo patterns (P2, P7), mean / p99 | 18.6 / 27.4 | 20.5 / 28.3 |
| restarts, glitches, deferred writes, rt_miss | 0 | 0 |

The onset read works at 8 kHz (the first read as early as at 4 kHz). Steady motion at 8 kHz is close to 4 kHz. The re-acquisition after a
rest is the 8 kHz weakness: reads 7-40 (~1..5 ms after the onset) still miss frames (p99 a frame late). Whether the onset read's extra
reads slow the 8 kHz acquisition (acq_v8 without it had reads 7-40 mean 21.7) is open: 16 onsets only, W-S0 item 1.

Mechanism (V for the code, H for the attribution):
* **nf (frames a read) is chosen at run time** (mouse_motion.c:5453, `(rd + FL_PB*10) / (FL_PB*20)`): with the 12k-lock build (FL_PB 67) at
  rd 2000 it is **1**: the sensor runs **8 kfps, 125 us frames** (V: fl_nfc 1, fl_p0c 104, fl_tgc 1712 over SWD at 8000 Hz).
* **Actuator authority scales with nf:** a 1-step P change held one read moves the phase nf x step (~1.25 us at nf 1, 3.75 at nf 3); the
  modulator (`fl_sd`, 5335) is clamped to +-1 step a read: max slew ~10 us/ms at 8 kHz vs ~15 at 4 kHz, over a +-62.5 us range.
* **The one-shot jump** (5512 / 5552, d = round(e / (nf x step)), clamps FL_JSH 8 / FL_JLN 11 at 5371) corrects at most ~10..14 us at nf 1
  against errors up to 62.5 us. H: with the slew limit, this is reads 2-6's p90 of 109 (unfixed errors wrapping past the read).
* **FL_MARGIN_US 18** is absolute: a slip costs a 125 us frame (the p99 111).
* **Time constants are counted in reads** (FL_PAVG 8, FL_PHOLD 80, FL_JPN 20, FL_CALN 96, FL_RAVG_N 512, FL_CPIN 256, FL_CUNL 2048, ON_IDLE 4):
  half as long in time at 8 kHz; none chosen for it.
* **Mode scripts** write 0x07:42 = FL_PB (67) on every mode change (scripts.h); at 8 kHz the lock's base is ~104, so each mode change is a
  large excursion the lock re-learns (fl_preq, plan/75 review 5).
* plan/74's non-goal "do not switch to nf = 2" was for 4 kHz (125 us frames there). At 8 kHz nf 2 means **62.5 us frames, 16 kfps**; the
  first lock prototype ran 16k-b (P 50, 06:53 = 06:62 = 1, 06:6D/6E = 0x8F/0x70; plan/38, 57). The user keeps frame rates <= 13.3k for
  tracking stability (plan/57) and also said "lower frame rate is not the strategy" against frame stops (plan/61): a 16 kfps choice needs
  the user's decision on data (W-S0).

### 3.2 Mouse read path and CPU
* Every SPI end now carries a possible P write (`fl_apply`, 5874: three polled transfers ~40 us, starting ~20 us after the read, plus the
  guard's busy wait <= 15 us, at level 3) and the tail (`rt_isr`, level 4: fl_decide) runs every 125 us. The guard's defer rule keeps 960
  ticks (60 us) of headroom: half of the 8 kHz period. Unmeasured at 8 kHz: read-start lateness, rt_miss, deferred writes (U).
* The onset read (plan/76): ON_GUARD 30 us = 24 % of the period; ON_BUSY_MAX 200 us is more than a period (U at 8 kHz).
* The radio's own interrupts (levels 0..1, at TX +75 / +85, plan/39) preempt the read path every slot at 8 kHz, not every other.

### 3.3 Radio and link
* Every slot carries a frame (B39D = 1; plan/28: the receiver's slot restarts at each frame's ADDRESS, so 8 kHz is a real 125 us link,
  WINDOW 250 leaves a retry half only when a slot has no frame). Queue depth 1 (plan/28) prevents the standing backlog; a refused motion
  rides the next frame (conserved).
* A loss costs two reports (the resend takes the next read's slot): "2-for-1" (plan/45). One Wi-Fi PPDU can hold the channel 5.484 ms (P)
  = 44 slots. The link is a single sticky channel (2478 on the user's setup); plan/45's L1 (merge on resend) / L2 (move on evidence) /
  L3 are designed, not built.
* One exchange (build -> END ~43 us, ACK after) uses most of a 125 us slot (H ~100 us, plan/44): no room for a second exchange.

### 3.4 Receiver and USB
* HRT report path (plan/49, MOD_HRT): radio IRQ -> IRQ 41 above the kernel lock, the endpoint's one owner; wedge recovery (fwait / fskip /
  unstuck) for the dwc2 TX FIFO; status group 6 cmd 0x7C op 6.
* PLL (plan/31, pll.c): END at SOF + target, corrections to the mouse in each ACK; 8 kHz target 103 static in the receiver's store
  (plan/57); the automatic target lands ~20 us later from one lock to the next (open, U why); a 16 us penalty after missed polls (open,
  plan/44).
* Host poll: SOF capture + 5.7 .. 71.9 us, mean 11.2 (46117 polls, the user's PC, plan/39); the arm needs ~11..14 us before the IN token.
  Before plan/30's work 6.9 % of 8 kHz reports missed a poll; with HRT + PLL 103: 0 / 122 in one interleaved run (small sample).
* A receiver software reset ~60 s into 8 kHz motion once (plan/49, not seen again); the receiver's dispatch tail at 8 kHz (plan/48).

### 3.5 Power (U)
* 8 kHz doubles reads, SPI ends, radio exchanges and receiver interrupts; 16 kfps would double the sensor's LED / imaging duty vs 8 kfps.
  No battery-life number exists for any of them (plan/46 power states). The plan needs one before choosing 16 kfps as a default.

---

## 4. Options per layer

**Sensor / lock (S):**

| | frames | nf at 8k | effect (H) | cost / risk (H) |
|---|---|---|---|---|
| S-A today | 125 us, 8 kfps | 1 | exposure +31 us vs 16k, slips cost 125, authority 1.25 us/step | lowest sensor power |
| **S-B** | 62.5 us, 16 kfps | 2 | S0 31 us, S1 like 4 kHz's lock, slip costs 62.5, authority 2.5 us/step over +-31 us | sensor power; max shutter at 62.5 us (dark / glossy surfaces, SQUAL); P ~50 (low end, legal range U); frame-stop hazard at P 50 (U); the user's <= 13.3k preference |
| S-C | 125 us | 1 | loop retuned (phase-limited jump, more slew): fixes re-lock, not S0 or the slip size | bigger P excursions (legal range U) |
| S-D 12 kfps | 83.3 us | 1.5 | no whole number of frames a read: no lock | rejected |

**Mouse path (M):** M-1 measure the 8 kHz budget (latrec); M-2 shorten the lead 26 if M1's p99.9 + margin allows; M-3 move the P write
out of the SPI-end ISR's busy waits at 8 kHz (or fewer writes: plan/75 Next 2's trim level).

**Link (A):** A-1 L1 merge on resend (both ends, no new frame format; plan/45); A-2 shorter packet / preamble if the PHY allows (U); A-3
L2 move on evidence (plan/45), only after A-1, against plan/45's "never worse than sticky" gates.

**Receiver / USB (R):** R-1 a derived PLL set point per rate (target from the measured poll placement and m, not tuned), fixing the
auto-target drift; R-2 the missed-poll penalty (plan/44); R-3 arm earlier when END is early (the window m is the floor).

**Out of scope here, named so the reviewer can argue:** batching several sensor samples per radio frame (plan/44, for 16 / 32 kHz);
8 kHz reads under 4 kHz reports (rejected, plan/71); sending off the slot grid (plan/29: the host's poll absorbs it).

**Proposal (to be reviewed):** S-B with S-C's loop changes for whichever nf runs; M-1 before any M change; A-1 as the one link change; R-1.
Order in section 6.

---

## 5. Workstreams

Each: what, why, how, acceptance. All A/Bs interleave arms on one boot (plan/61: rates vary between sessions) and include a 4 kHz arm.

### E0. One end-to-end baseline at 8 kHz on today's config (no code)
* Mouse acq_v9on (frame lock + onset read), receiver as installed (channel 2478, HRT, PLL target 103). Measure E1 / E2 / E3 and every
  stage of 2.2 in one session: Teensy (S0..S1), mouse trace + receiver trace joined (`e2e_age`, plan/37; its 8 kHz stream mode joined no
  samples once: plan/43, fix first), usbmon on the host (H1 placement), latrec (M1, M2 headroom).
* Acceptance: a filled 2.2 table at 8 kHz with medians and p99s from one config, and E1 / E2 / E3 measured, not estimated.

### W-S0. Sensor at 8 kHz: measure the options on the current image (SWD knobs, no flash)
1. Baseline 8 kHz with the onset read (never run at 8 kHz): onset_shape.py --ft 125, onset_raw.py with RD = 125 (slot model).
2. **nf 2 at run time:** poke `fl_nf = 2`, then raise `fl_rreq` (ft = 1000 ticks, p0 ~50 + fl_pbo, target 1000 - 288: the base must be
   re-measured). Ages, re-lock, 10 min steady motion for frame stops (fl_gln, pm_rs), write rate. Note: poking nf does not set 16k-b's
   bank-6 registers.
3. Jump clamps at nf 1: fl_jsh / fl_jln = 40 / 50 vs defaults (relock.py arms).
4. Margin at 125 / 62.5 us frames: fl_target = frame - 12 / 18 / 24 us vs age p99 and slips.
5. Tracking quality at 16 kfps: counts per servo path vs 12 kfps (same path, 0.5 % tolerance), on the user's pad and one dark / glossy
   surface; SQUAL if its register is known (section 10).
* Acceptance: a table per variant against E1's sensor share (S0 + S1); the user decides S-A / S-B / S-C with it.

### W-S1. A per-rate lock geometry (build; start-up path: the mode scripts)
* A table per read period: {nf, base P, D, margin, jump limits in phase, PAVG / PHOLD / JPN in us}. The mode scripts' 0x07:42 (scripts.h)
  take the lock's current base, not the compile-time FL_PB; rate changes (rate_set, 987) re-derive the geometry and reset the lock (fl_rreq).
* If S-B: the 16 kfps preset's bank-6 registers at 8 kHz, 12 kfps's at 4 kHz.
* Brick rule: scripts.h runs at boot (the queued MODE): emulated boot (tests/test_relink start-up, the chain simulator) before any flash.
* Acceptance: 4 kHz unchanged; 8 kHz meets W-S0's chosen numbers; 4k <-> 8k switch in motion keeps the lock (no restart).

### W-S2. Loop dynamics in time units and per nf
* Gains and limits in physical units (fraction of the phase error per edge, slew in us/ms, constants in ms), per-read values derived from
  rd and nf; today's 4 kHz values are the tuned reference.
* Modulator clamp +-2 steps a read while acquiring at nf 1 / 2, +-1 in track; jump clamp by phase (e.g. 0.4 frame), multi-read jumps if a
  one-read excursion above some size stops frames (plan/61: the P change is the hazard).
* Acceptance: relock.py at 8 kHz (0.1 / 0.5 / 2 s, 8 reps): reads 2-6 p90 <= 30 us; 0 restarts; soak clean.

### W-S3. Onset read at 8 kHz
* Re-derive ON_GUARD (30 us of 125), ON_BUSY_MAX (200 us > a period), ON_IDLE (0.5 ms) for 125 us. Slot model: a read must start >= lead
  before a slot; the onset read gains only for edges in [slot - 125 + guard, slot - lead - burst]: compute, then measure (onset_raw.py).
* Acceptance: S1o p90 <= 25 us; E2 measured end to end; slow-motion cost < 5 % reads (onset_cost.py).

### W-M1. The mouse's 125 us budget
* latrec (`KO1_MOUSE_LATREC=1`) at 8 kHz, lock on, onset on: read-entry lateness, SPI end, the tail, fl_adur (write time), rt_miss, deferred
  writes; irqscope v2 for the radio's preemptions (plan/57).
* Then M-2 (lead) and M-3 (P write placement / rate) only if the numbers show room or harm.
* Acceptance: read-start lateness p99 <= 2 us, 0 rt_miss, 0 deferred writes for lack of headroom, M1 p99.9 + margin < lead.

### W-A1. Link: merge on resend (both ends)
* plan/45 L1: a resend carries the new motion too; the receiver, holding the original, delivers only the difference; no new frame format.
  Gates from plan/45 (metric = late reports per minute at p99 / p99.9, no cost on a clean band, never worse than sticky).
* Chain simulator against loss models (2 %, 5 %, Wi-Fi bursts of 5.5 ms) first; then hardware with the receiver's counters.
* Acceptance: at 2 % loss, late-by-2 reports -> ~0; clean band unchanged (E1, E3).

### W-R1. Receiver: the PLL set point at 8 kHz
* A derived target (measured poll placement - m - safety) per rate, re-derived per link; find why auto lands ~20 us later from one lock to
  the next; the missed-poll penalty.
* Acceptance: R2 median within 2 us of the derived optimum on 10 consecutive relinks; missed polls < 0.1 % over 10 min.

### W-H1. Host characterisation (measure only)
* usbmon on the rig host (and the user's gaming PC if possible): IN-token placement within the microframe at 8 kHz, its jitter, missed
  polls the host causes (skipped microframes), and the OS input stack's handling of 8 kHz (coalescing in evdev / Raw Input).
* Acceptance: a host row in 2.2 with numbers; a statement of what no firmware change can move.

### W-P1. Power
* Current at 4k / 8k reports and 8 / 12 / 16 kfps on the bench supply (the cable powers only), idle and in motion; the receiver too.
* Acceptance: battery-life estimates per configuration, for the user's decision on defaults.

---

## 6. Order and releases
1. E0 baseline, W-S0 measurements, W-M1 measurements, W-H1, W-P1: no code shipped, one rig session each.
2. The user decides the frame rate at 8 kHz (S-A / S-B / S-C) on W-S0 + W-P1.
3. Release 1: W-S1 (+ W-S2 if needed) — the sensor side. Release 2: W-S3 tuning. Release 3: W-R1 (receiver only). Release 4: W-A1 (both
   ends). One hot-path change per release (plan/55); every release re-runs E0's measurement.

---

## 7. Risks and invariants
* **Frame stops** (plan/61): the P change is the hazard; every change that moves P more (nf 2's lower P, bigger jumps, wider clamp) is soaked
  with steering vs decoy interleaved.
* **Sensor clock trim** (plan/74 s2): set by the init's 0x6C poll timing; a restart re-trims (init_retry raises fl_rreq). At P ~50 one step is
  2 % of a frame (1.25 % at P 67): coarser dither.
* **The lock chain** (2.1): changing one loop's bandwidth near another's (pl_step, the receiver PLL, the frame lock) can couple them; each
  loop's bandwidth and the order of their corrections within a slot must be stated (section 10 Q4).
* **Wire format**: W-A1 changes both ends; old mouse + new receiver and the reverse must still link (or the update must be atomic: OTA
  plan/47, receiver store).
* **Brick rule** for scripts.h and anything in the sensor init / mode path, and for any receiver change in its start-up.
* **4 kHz must not regress**: a 4 kHz arm in every A/B.

---

## 8. Measurement apparatus (V)
* **Sensor side:** Teensy 4.1 on NCS and MOTION (`ncsl MS`, 600 MHz stamps); data age = read start - the MOTION fall before it, mod the
  frame, motion-carrying reads only; reads separated from the lock's three-write cluster by `relock.read_starts` (plan/76). Tools:
  onset_shape.py (`--ft`, `--elf --arms`, `--raw`), onset_report.py, onset_raw.py, onset_cost.py, relock.py, pattern_cmp.py, lf_soak.py.
* **Chain:** mouse trace (`--trace`, `--usb-isr-debug`) + receiver trace joined by `e2e_age` (plan/37); irqscope v2; latrec; rdlat.
  Trace builds stretch the read path (plan/57: judge fixes in the build that ships).
* **USB / host:** usbmon on the rig host; the receiver's poll probe (SOF capture vs IN token, plan/39); the receiver's counters (`ko1 cfg
  --via receiver`, HRT status group 6 cmd 0x7C op 6, PLL `ko1 cfg pll`).
* **Servo rig:** Arduino `uno_servo` (`loop`, `sweep`, `a`, `off`; its serial output must be drained); host evdev grabbed (quick_cmp.
  grab_node); DPI 6400 for counts, verified after every flash; rate via `./ko1 cfg set polling 8000`.
* **Simulators:** chain2 (both images; loss and interference models), ud_ep_model.py (dwc2 endpoint).

---

## 9. Negative results and decisions (do not repeat unless the reviewer argues with data)
* 2nd-order sigma-delta; TIMER132 at 16 MHz; Bank-1 0x01:53 idle probes; aiming P writes at the half-frame edge (plans 71, 74).
* 8 kHz sensor reads under 4 kHz reports (plan/71); sending the onset frame off the slot grid (plan/29).
* A lower frame rate as the fix for frame stops (plan/61, user).
* Holding the frame phase through pauses beyond ~0.1 s (plan/75 Next 4, plan/76: ~21 us on the first count only, against a restart risk).
* The receiver's link8k (WINDOW = one slot): worse under loss (plan/28). Queue depth 2 at 8 kHz: a standing backlog (plan/28).
* Halving the phase lock's error per read (plan/57: chases the measurement's noise).
* An inline arm in the receiver's radio ISR (wedged the endpoint, plan/39 / 49).

---

## 10. Questions for the reviewer (ranked; answer with confidence and source)
1. **PAW3950 at 16 kfps (P ~50, D 1):** what the 16k-b preset's bank-6 registers (06:53, 06:62, 06:6D, 06:6E) control; max shutter at 62.5
   us; tracking on dark / glossy surfaces; LED current / power vs 8 and 12 kfps; is there a SQUAL / shutter readout to monitor it?
2. **0x07:42's legal range and dynamics:** smallest / largest P in run mode; whether large one-frame excursions are safe; what a P change
   does to the frame in progress (plan/66 measured a half effect) and which changes stop frames (plan/61).
3. **MOTION pin timing** at high frame rates: frame end -> MOTION fall delay, its dependence on fps / shutter; can a burst latch a frame's
   motion before the pin falls (plan/76 saw reads start ~1 us before the fall)?
4. **Three chained loops** (frame lock <- read phase lock <- radio PLL to SOF): bandwidth separation and the order of corrections within a
   slot so they do not couple; which loop should own which disturbance (sensor clock wander, mouse crystal, host SOF).
5. **Frame-lock acquisition** for a motion-gated phase detector and a 1-step-per-read sigma-delta actuator at nf 1 vs nf 2: one-shot jump
   with a phase-limited clamp, multi-read jump, or gear-shifted gains; parameters in time units.
6. **The 2.4 GHz link at 125 us:** with 4 Mbps GFSK and fast ramp-up, the shortest exchange (frame + ACK) the nRF54H20 radio allows; whether
   ACK-less or delayed-ACK schemes fit 8 kHz without losing the "never worse than sticky" property; how competitors reach ~80 us frame ->
   USB wirelessly (P: XBAB) — what part of our ~120 us they avoid.
7. **USB high-speed interrupt IN at 8 kHz:** xHCI poll placement within the microframe and its jitter on common hosts (Intel / AMD xHCI,
   Windows / Linux); whether placement can be inferred from the device side reliably; how hosts skip microframes under load.
8. **Margins:** the slip probability vs frame margin, clock wander and P quantisation at 62.5 vs 125 us frames; the arm margin m vs the
   host's IN-token jitter.
9. **Corded Motion Sync** (read twice after MOTION at a fixed interval, 8 kHz max): relevant to the wireless chain or a different mechanism?
10. Anything in this plan that is wrong, missing, or in the wrong order.

---

## 11. Pointers
* Mouse code: `fw/motion/mouse_motion.c` -- FL_* constants 5180..5236, fl_sd 5335, jump constants 5368..5374, fl_decide 5403 (nf 5453,
  jump 5512 / 5552, PI gains 5586), fl_wrt 5619, fl_apply 5874, rt_isr 5962, read_isr 6091, spi_end_isr 284, es_try 4883, paw_tick 4624,
  rate_set 987, hc_fix 5261, fl_edge 5282; `fw/motion/onset.c` (on_gpiote 113, edge), `onset.h` (on_count); `fw/sensor/scripts.h` (0x07:42
  in the mode scripts); `fw/sensor/paw_main.c` (my_init, init_retry, set_mode_end); `src/mouse_build.py` 89..148 (frame lock, onset, early
  SPI, read tail, latrec).
* Receiver code: `fw/dongle/usbdirect.c` (HRT owner, arm, wedge recovery), `fw/dongle/pll.c` (target, steps), `fw/motion/dongle_motion.c`
  (rate mapping), `src/dongle.py`.
* Plans: 24, 28, 29, 30, 31, 37, 38, 39, 43, 44, 45, 46, 48, 49, 50, 57, 59, 61, 66, 69, 72, 74, 75, 76.
* Data: out/rig/onset_acq_v8.json, onset_acq_v8_8k.json, onset_acq_v9on.json, onset_v9on_raw.json, onset_cost.jsonl, relock_v8_*.json,
  lf_soak_v8.jsonl, pattern_cmp.jsonl.
