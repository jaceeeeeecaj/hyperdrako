# 70 — Frame lock: what changed after the review, and the open issues (2026-12-15)

Follow-up to plan/69 (the review brief). Written for the reviewer who answered it. Code: `fw/motion/mouse_motion.c` (fl_edge / hc_fix,
fl_decide, fl_sd, fl_apply). Numbers marked V are measured on the mouse (servo rig, wireless, 12k-lock = 3 frames per 250 us read).

## 1. What was done with the review's advice

| Review point | Outcome |
|---|---|
| Hardware MOTION timestamp | **Done.** DPPIC133 has no bridge, but stock already uses the bus-134 bridge: GPIOTE130 IN -> DPPIC130 ch 3 -> PPIB -> DPPIC134 ch 3 -> **TIMER132** CC[4] (stock's timer, 1 MHz, cleared every 100 us; both channels the radio core's, unused). In the GPIOTE handler TIMER132 is captured again right after TIMER130's software capture; the difference (mod 100 us) is the interrupt's latency, subtracted. No capture missed in >40 k edges. V: software lateness was p50 3, p90 4-5, p99 13-14 us; **edges 64-88 us after the read 17-40 us late** (something masks level 2 there); the loop's edges (216-240 us) only 3-5 us with rare 50-99 us spikes. So "20 us poisoning" was overstated at the operating point, but the capture removes it for free. |
| Unified PI + first-order sigma-delta | **Done, now the only loop.** Each read: `acc += rate + kp*e` (kp only on reads with a new edge), `dp = round(acc)` in {-1,0,+1}, `acc -= dp`, clamp +-1.5 steps, P = base - dp. kp = 273 Q16/tick (0.25 of the error a read), ki = 17 (= kp^2/4, ~1/250 of the old bang-bang kick), e clamped to +-ft/3, rate clamped +-0.95 step; the base follows the rate at +-3/4 (base range +-4). No deadband, no earliest-of-4, no forced return read. |
| Half-frame (F/2) probe, idle lock | Tried a measuring variant (scan +-28 us window around the expected 0x01:53 change, phase error into the same PI): its readings jumped ~30 us between scans unexplained. Then **found the idle probe causes the sensor fault (section 3)** -> all probes removed. Boot calibration is from the first 96 MOTION edges (median drift); the PI pulls in within ms. |
| Write guard always on / defer writes to mid-frame | Guard left off: the 2.5 s stalls vanished when MOTION's IRQ moved to level 2 (an MCU-side deadlock, as you suspected). Write-instant sweep (below): no effect. |
| Adjacent-pair calibration, base hysteresis handoff | Pairs 1-2 reads apart + median; base moves at +-3/4 in the PI. |

**Result (V):** 30 / 30 power-on boots lock from the first motion; data age (Teensy: MOTION edge -> the read) mean **17.5-19.7 us**,
p90 **21.5-29 us** (FL_MARGIN still 18 us). Old loop: bimodal per boot, good boots 19-22 / 23-31.

## 2. Isolation that found the sensor fault (done, for context)

On ~3/10 boots (and after 2/3 lock-off switches with the probe live) the frame ran 90-95 us whatever P was written (64-71), MOTION
edges scattered. 10 power-on boots each:

| Build | Result |
|---|---|
| Lock never starts | 10/10 normal (81.5-81.8 us at P 67) |
| Lock on, idle probe off | **10/10 locked**, 20/20 bursts ~18 us |
| Lock + idle probe | ~3/10 in the long-frame state |

Config registers (all 246 stock init writes) identical good vs bad; banks 0/5/6/7 locked-vs-long on one boot differ only in status
(0x07..0x0B image stats, 0x17, 06:5E; 0x0B shutter slightly *shorter* in the long state). Lab writes of P (stock's driver path) move the
frame linearly (P 60..75 -> 72.9..91.2 us) with no hysteresis.

## 3. Open issues

### 3.1 What is the long-frame state, and could anything else trigger it?
The idle probe did, per probe read: `0x7F=1`, a stale read of 0x53, 1..N reads of 0x53 (~17 us apart, up to ~150 us in bank 1), then
`0x7F=0` and the burst's TX/pointers restored -- all polled in the SPI-end slot at level 3, between bursts (hardware read start released
first). The P write (`0x7F=7, 0x42=P, 0x7F=0`, same slot, ~60 % of reads) does **not** trigger it.
* Is it the bank-1 *dwell* (time spent with 0x7F=1 while the sensor runs frames), the 0x53 reads themselves, or the polled timing
  (`fx_wr` waits ~5 us after a write; `fx_rd` ~2 us tSRAD / tSRR; cycle-counted at --clock 320)?
* Once in it, nothing we tried left it (P writes 64..71 by the lock). Not tried: stock-path P writes while in it, rewriting 06:53/06:62,
  toggling 0x00:40, a sensor reset. The datasheet's "self-adjusting variable frame rate" has no documented control.
* Stock's driver and our lab ops also switch banks. Is there a rule (e.g. never be outside bank 0 across a frame boundary) that would
  explain why the P write is safe and the probe is not?

### 3.2 A burst occasionally loses the lock (V: 2 in ~50 bursts)
Frame stays 83.3 us (frequency held) but data age mean 34-46 us, p90 72-79 -- the phase sits off target, or slips. The next burst is
fine. A flight recorder exists (`fl_tr`: per decision e, P, rate, base, acc; freezes 64 decisions after a held lock is lost for 32;
`work/lock_loss.py`) but has not caught one yet. Candidates: an aliased e (wrap at +-ft/2) pushing the integrator the wrong way; the base
move at +-3/4 firing on noise; a TIMER132 capture spike (latency >= 100 us aliasing mod 100). What would you log or guard first?

### 3.3 Removing dead code cost ~3.5 us at p90 (V)
v8 (probe compiled but switched off) vs v9 (probe code deleted), interleaved, 2 x 3 boots x 2 bursts each: mean equal (~18.5 us), p90
**21.5-25.8 vs 24.9-29.4**. Functionally identical (checked the diff); the binaries differ in layout / register allocation (fl_apply
6752 -> 2260 bytes, read_isr / rt_isr ~150 bytes smaller). Ruled out: the P write's instant (a delay of 0..30 us before it: p90 25..27
regardless; writes land 32..64 us after the read) and the read's start (every read started by the hardware compare in both). The code
runs from RAM. What timing-sensitive interaction could a few hundred bytes of layout change produce here?

### 3.4 Residual jitter: p90 - mean is ~6-10 us
With a 1 us capture and kp 0.25, where does it come from? The modulator's own +-1 step (3.66 us of phase a read) dithering around a
fractional rate (~0.3-0.5 step/read), the capture's 1 us quantization (TIMER132 is stock's 1 MHz), the sensor. Would a second-order
modulator, a smaller kp near lock, or averaging the 3 edges a read help? This decides how far FL_MARGIN (18 us) can come down; the review
suggested 8-10 us.

### 3.5 Pauses without a probe
With the probes gone, a pause runs on the learned rate's average only; V earlier (LED_P tap): the sensor's clock wanders +-20-40 us per
0.33 s, so after a pause of more than ~0.1 s the first motion starts off-phase and the PI pulls in (kp 0.25: a few ms, at most one step
= 3.66 us a read). Not yet quantified on this loop: data age of the first ~20 reads after pauses of 0.1 / 0.5 / 2 s. Is there a safe
phase reference that needs no bank switch (bank-0 registers only)?

### 3.6 Hardware-capture timebase
TIMER132 belongs to stock's setup (prescaler 4 = 1 MHz, CC2 = 100 with COMPARE2_CLEAR: P2.03 toggled at 5 kHz through the same bridge).
We rely on stock never changing it. Running it at 16 MHz (prescaler 0, CC2 = 1600, CC1 x16) would give 62.5 ns resolution, if stock
never rewrites CC values in us units. Worth it, given 3.4?

### 3.7 The shipped build is untested
All results used `KO1_MOUSE_HWSTART=1` (reads started by the timer in hardware; it writes a PERIPHCONF entry on a proven IronSide, so it
touches the start-up path), `KO1_FL_NOVEC=1`, `KO1_MOUSE_SPILOG=1`. A plain `--frame-lock` build starts reads in software; untested.

### 3.8 The level-2 blackout 64-88 us after the read (V)
Edges there are handled 17-40 us late (up to 90+). Level 2 is masked by Zephyr's irq_lock; levels 0/1 are the radio's. Something runs
~65..125 us after each read with level 2 masked or at a higher level. Irrelevant to the loop now (hardware capture), but it delays
anything else at level <= 2 in that window.

## 4. Parameters (current)
FL_MARGIN 18 us (target = frame - margin, folded into one frame); kp 273, ki 17 (Q16 per tick, 16 ticks = 1 us); FL_RMAX 0.95 step;
FL_PBMAX 4; acc clamp +-1.5 steps; calibration FL_CALN 96 edges (median of per-read drift, pairs 1-2 reads apart); recalibration after
FL_CPIN 256 decisions with the rate pinned or FL_CUNL 2048 decisions without lock (|e| < ft/8); FL_RAVG_N 512 (the pause rate).

## 5. After the second review (2026-12-15, builds pll2_v11..v13)

Done (V on the rig unless noted):
* **IRQ 105 at level 3** (was 2: *above* Zephyr's irq_lock, BASEPRI 0x60 -- the review was right, the old comment wrong; stock's button
  handler shares the vector and uses kernel queues). The live mouse actually read 0x80 (level 4): stock re-sets it after boot; fl_decide
  re-asserts level 3 (fl_prs counts: 1 a boot). IRQ 421 was level 3 already (the `spi_init` concern does not apply).
* **Loop:** acquire / track gains (track: |e| <= 8 us for 8 decisions; kp 80, ki 2; acquiring kp 273, ki 6 only within a quarter frame
  -- ki 0 there (v11) left the first motion's calibration error unlearned: 8 / 10 first bursts unlocked); base moves only in track and
  take effect the same read; modulator residue +-1/2 step; one-edge outlier gate (> 15 us jump while locked); fl_seq / fl_t read as one;
  hc_fix: CC[5] preset and polled, fl_rdc 0 guarded, histogram by the corrected time; after a > 2 ms gap P is rewritten (fl_cur 0xFF);
  fx_xfer reads its END clear back; the flight recorder arms on 32 decisions without lock (calibrated) and logs the capture latency;
  on_vec no longer installed.
* **Write guard on by default** (10 us before .. 4 us after the predicted edge): defers ~0.04 % of writes (20 / 49 654).
* **Receiver:** ud_put and pq_rate's sample read-and-zero under interrupts off (not flashed).

Results: v12 10 boots x 2 bursts 20 / 20 locked; v13 8 boots x 4 bursts **31 / 32 locked**, mean 16.4..18.7 us, p90 22.4..30.1 us.
Track gains lowered the mean ~1 us; p90 - mean still ~6-9 us.

New / still open:
* **The long-frame state without the probe** (v12, once, ~20 bursts into a boot, after a lab read of 7:42): frame 85..95 us, MOTION
  edges random against the read (e jumping +-40 us read to read), the lock unable to hold; it came and went over several bursts. The
  lock-off switch no longer triggers it (0 / 3 without the probe). Trigger unknown; the guard rarely fires, so P writes near the edge are
  unlikely. The ~1 / 30 burst failures may be this state's onsets.
* p90 - mean ~6-9 us remains with track gains: not the loop's own dither alone.
* **The plain `--frame-lock` build** (no KO1_MOUSE_HWSTART: reads started in software), v13, 8 boots x 3 bursts: **24 / 24 locked**,
  mean 18.3..21.1 us (~19.5), p90 22.3..26.6 (~24.4). Versus the hardware start: ~1.7 us later on average (the software start's latency)
  but a tighter p90. Receiver tests (usbdirect, usb_phase, dongle_space) pass with the receiver fix, except chain_age_as_on_the_hardware,
  which fails the same before it.
