# How SOF synchronisation is done properly, and what it means for the KO-ONE (2026-11-09)

Research before more building. Labels: **P** public source (linked), **V** our code, **M** measured on the user's hardware, **H** inferred.

## What the field does

**1. Razer: a fixed offset to the USB frame, and frequency correction rather than phase nudges (P).**
* US 2022/0100685 (Razer, "optimizing input latency in a wireless HID system"): the wireless frame starts `d2 + d3` (air time + loading into the USB buffer) before the USB frame, and sampling starts `d1` before that. The offset is built from *measured stage durations*, not tuned by feel. [Google Patents](https://patents.google.com/patent/US20220100685A1/en)
* WO2018021961A1 (Razer), the clock sync it refers to: the dongle counts its own clock over N SOFs (`F0 = T0 / N`), later again (`F1`), and sends the mouse an **adjustment factor** only when the drift exceeds a threshold (10..50 ppm). The mouse runs its timeslot at the corrected *rate*. They explicitly avoid a PLL on the mouse (power). [Google Patents](https://patents.google.com/patent/WO2018021961A1/en)

**2. USB clock recovery in general locks a *frequency* to SOF by measuring over many frames (P).**
* NXP Kinetis (AN4905), Microchip SAM D21 (USB clock recovery mode), ST STM32L5 CRS: hardware compares the measured SOF period with the expected one and trims the oscillator. [AN4905](https://www.nxp.com/docs/en/application-note/AN4905.pdf), [SAM D21](https://onlinedocs.microchip.com/oxy/GUID-51DDFE08-15B0-47B7-B507-52F360800F5A-en-US-3/GUID-A9A6B8E5-1614-40EA-9DCB-1D96745274FB.html), [STM32L5 CRS](https://www.st.com/content/ccc/resource/training/technical/product_training/group1/fc/47/34/e7/58/2c/4b/a7/STM32L5-System-Clock_Recovery_System_CRS/files/STM32L5-System-Clock_Recovery_System_CRS.pdf/_jcr_content/translations/en.STM32L5-System-Clock_Recovery_System_CRS.pdf)
* Without hardware recovery, a firmware digital PLL tracks the SOF interrupt interval with a timer. Interrupt latency makes single SOF timestamps unreliable, so the period is estimated statistically. [Keil forum](http://www.keil.com/forum/16250/sof-event/), [USPTO 8943351](https://image-ppubs.uspto.gov/dirsearch-public/print/downloadPdf/8943351)
* USB audio asynchronous feedback: count the sample clock over several (micro)frames, average, and use a *proportional* law, not bang-bang ("the raw on/off adjustment made the audio unclean"). TinyUSB averages over `fb_n_frames`. [diyAudio](https://www.diyaudio.com/community/threads/usb-audio-asynchronous-mode-explicit-feedback-implementation-on-stm32-but-interested-more-generally.391731/), [TinyUSB PR #1463 commits](https://git.cuvoodoo.info/kingkevin/passkey_fw/commit/fdeac8508be5cdd95966422d1e776604efbc9b3f)

**3. Where the hardware allows it, the SOF is timestamped by hardware, not by an interrupt (P).**
* On STM32's DWC2-based OTG cores the SOF pulse is wired to TIM2's trigger input, so a timer capture on every SOF needs no CPU. Firmware SOF-interrupt timestamps are the fallback. [ST reference manual](https://www.manualslib.com/manual/3287447/St-Stm32f405.html?page=1396)
* nRF54H20: the USBHS wrapper publishes only EVENTS_CORE (the OR of all core interrupts), with no SOF event (D, from the SVD; `usb_poll_signal.md`). Our capture at the top of the SOF interrupt branch is the fallback, as on the STM32F103.

**4. Polling architectures (P).** A family of patents has the dongle open each exchange with a polling packet that fixes the frame timing ([US 12,306,770](https://image-ppubs.uspto.gov/dirsearch-public/print/downloadPdf/12306770), [12,519,500](https://image-ppubs.uspto.gov/dirsearch-public/print/downloadPdf/12519500)). There the receiver is the timing master by construction. The KO-ONE is ESB-like: the mouse transmits on its own grid and the dongle acknowledges (V). Changing that is a protocol redesign on both ends.

## Four principles

1. **Separate frequency from phase.** Estimate the rate error over many frames and apply it continuously; the phase loop then only removes a small residual.
2. **Timestamp in hardware where possible, average where not.** Single interrupt timestamps are noisy and occasionally badly wrong.
3. **Act on estimates, never on raw samples.** One wrong sample must not move the grid.
4. **Choose the offset from measured stage durations** (air time, dongle processing tail, poll position) plus a margin.

## Our system against them

| Principle | Today (v7) | Gap |
|---|---|---|
| 1 | The mouse runs on its own crystal, 18..19 ppm fast (M). The dongle emits 1 us stretches decided **per sample** by a sigma-delta on the sample error. That is frequency correction by dithering, but it is re-decided from every sample | No rate estimate. Bad samples steer it, and during bad periods it stops correcting |
| 2 | The SOF is captured at the top of the USB interrupt's SOF branch (RXABSSOF). d = the radio interrupt's capture minus that capture: **two interrupt timestamps** | Latency in either interrupt reads as a phase move (bursts M; late hooks 1..3 % M). No hardware path exists, so we must estimate |
| 3 | The fine law acts on samples. **Stock's coarse branches act on two raw samples** (+40, `200 - d`, blind +50), and v5..v7 only guard them one branch at a time | **The root fragility.** Every remaining event (burst wraps, the blind +50s with no burst) is stock's raw-sample logic moving the grid by 40..125 us |
| 4 | Set point d 30 from the measured miss curve (cliff RX 85, RX offset about 10 H) | Fine as a start; the stage durations (dispatch, submit, arm) are still unmeasured |

## What a proper design looks like here (v8 proposal, not built)

**Dongle: one estimator owns the decision; stock's servo is taken out of the loop while it is locked.**
* Per evaluation: predict the phase (`phi += drift * dt - corrections sent`), compute the innovation `e = wrap(d - phi)`, and gate it (|e| > about 6 us: reject and count; nothing else happens). Otherwise `phi += a * e` and `drift += b * e` (an alpha-beta filter, i.e. a second-order PLL in fixed point).
* Corrections: a sigma-delta driven by `drift` (feed-forward, about 19 stretches/s from the estimate) plus `k * (phi - sp)`. Correcting continues through bad periods because it runs on the estimate. This is the "integral learns the ppm" of the original task, justified by robustness, not by steady-state error.
* While locked, rf_eval exits through stock's do-nothing path, so **no stock branch runs at all**: no +40, no `200 - d`, no blind +50, whatever `cur` holds.
* Loss of lock only on sustained one-sided innovations (for example 50 ms). Re-acquire with **one computed stretch**, `(sp - phi) mod 125`, which lands on the set point. Stock lands on 75, at the cliff.
* Visibility: the status shows `phi`, `drift` (ppm), the last innovation, rejects, lock state and moves, so nothing is hidden and the estimator can be judged on its own numbers.

**Mouse (later, a matched pair): Razer-style rate trim.** The dongle sends a signed ppm word now and then; the mouse dithers its own slot period (sigma-delta on CC3). The radio then carries no per-sample corrections. Only worth doing once the dongle estimator is proven.

**Prerequisite (blocking):** the estimator needs about 8..12 bytes of state, and TIMER131's six capture registers are full. Dongle RAM must be **proven** free: the ring-queue area is ruled out by an earlier lesson. Finding it is the first task.

**And measure the end result.** Host-side report intervals (`ko1 cfg link`, MousePlotter) at 4 and 8 kHz, fine off against on, with and without `watch` running (the watch's 50 USB requests/s may disturb the very interrupt it measures).

## RAM for v8 (2026-11-09)

* **V:** no literal, `movw`/`movt` pair or aligned data word in the dongle image points into `0x2301F000..0x23030000`. The only reference is the MPU setup's bound `0x23030000` (`0x0E0B5CDE`). No heap symbol, no `sbrk`-style end pointer. Every static object ends near `0x2301FF3C`; reset MSP is `0x23013E80`.
* **M:** RXTIMELOG wrote 16 KiB at `0x23028000` on the user's dongle and logged coherent records.
* **Choice:** v8 keeps its state in 64 bytes at `0x23028000`, starting with a magic word. The status reports whether the magic is intact, so any foreign writer would show instead of silently corrupting. Not proof (a runtime pointer could still reach it); the magic is the run-time check.

## v8 in the model (`python3 work/usb_phase_sim.py v8`, results `v8_sim_results.txt`)

Design as above, refined by the simulation:
* **Acquisition and lock loss use the same rule: a new phase must agree with itself.** Samples outside the gate (8 us) feed a shadow estimate. 16 of them agreeing in a row (4 ms at 4 kHz, 2 ms at 8 kHz) move the estimate there. Random bad samples never agree, and unusable SOF pairs count for nothing. The first version (16 samples in a row within ±4 us, lock lost after 64 rejects) kept failing to reacquire under 3 us of jitter.
* **Computed stretch on both sides:** the estimate more than 15 us from the set point, early or late, gets one stretch of `(sp - phi) mod 125`. That covers a slow mouse rising, a grid stepping either way, and acquisition.

| Case (set point d 30) | v7 late % / wait p99 / large moves/s | v8 |
|---|---|---|
| 4 kHz, hardware-like (bursts + grid jumps) | 0.05 / 95.9 / 0.19 | 0.00 / 95.7 / 0.11 |
| 4 kHz, grid jumps x5 | 0.20 / 100.2 / 0.80 | 0.01 / 96.1 / 0.61 |
| 4 kHz, slow mouse +18 ppm | **4.89** / 175.5 / 17.3 | **0.02** / 92.7 / 1.29 |
| 8 kHz, hardware-like | 0.00 / 219.2 / 0.20 | 0.00 / **95.5** / 0.09 |
| 8 kHz, slow mouse +18 ppm | 0.25 / 186.0 / 19.3 | 0.02 / 92.4 / 1.33 |
| clean, both rates | equal at 4 kHz; 8 kHz wait 218 against 95 | |

The large moves left in v8 are the computed stretches answering real grid jumps, one each (grid jumps under 15 us need none). The 8 kHz v7 wait of about 218 us is the standing one-poll backlog: with every slot carrying a frame, nothing drains it. The real link has about 3 % empty slots, so that row overstates v7's loss (H).

## v8 built (2026-11-09; emulation only)

`out/rx_fine_patch.py` now builds v8 (profiles RXFINE / RXFINEOFF, feature `fine`). It is RXSERVO plus three edits: the evaluation entry, the veneer (evaluation or link-up), and the command hook. The 4 kHz band and hit hooks of v4..v7 are gone, because stock's decision does not run while v8 is set.
* Checker (`check --mutations`): 67 945 cases, PASS in both variants. Covered: the stock d grid with v8 off; 20 000 random states with the estimate placed on every boundary, against `fine8_eval`, field for field, including stock's variables and the ACK; a wrong magic acting as off; the computed stretch landing within 0.5 us for every set point and estimate; closed loops at both rates and both drift signs, with grid steps, in lockstep with the model; link-up; commands and the status layout; a write guard (RAM only the block, arrival, cur, prev, byte, flag; never the USB core or the NVIC); the mouse keeping stretches of 1..124 for one slot in both slot modes. 19 mutations, all caught.
* Cost: 103..129 tail instructions per evaluated frame (v7: 112..116). Code 1144 bytes, 2494 free behind it.
* v7 and v4 are kept as flashable files in `out/archive/`.

## v8 on hardware, and v9 (2026-11-09)

**M:** v8 held at 4 kHz (30 s: estimate 27.2..30.8, locked 100 %, no jumps or moves during the run, 19.35 corrections/s, 0 % rejected, 2.6 % unusable SOF pairs) and at 8 kHz (30 s: 28.8..30.6, the same). One computed stretch of 15 us answered a spontaneous grid step between two runs. `e2e smoke` (one run a side, 8 kHz): late 0.11 % against 0.38 %, p99 155 against 156.5 us; no difference resolvable. The 8 kHz baseline is far better than the original report (late 5.5 %), and about 1.1..1.4 % of reports are missing on both sides, a link question, not the phase.

**v9** sets the set point from measured stage durations (principle 4, Razer's `d2 + d3`), measured on the dongle's own timer, so the RX offset uncertainty (H) drops out:
* processing P = the endpoint armed (dwc2 thread, `0x0E0C1682`, the mouse's endpoint 0x81 only) minus the frame's evaluation capture; p99.9 by a stochastic quantile tracker (up 0.25 us, down 1/1024 of that);
* poll = the IN endpoint 1 transfer complete (USB interrupt, `0x0E0B817C`) minus the latest SOF capture; a median;
* target `125 + poll - P(99.9) - 8 us`, clamped 15..50 / 15..40; with `--adaptive`, the set point steps 1 us per 256 reports toward it (CC5 written under `cpsid i`, since link-up writes CC5 from the radio interrupt).
Captures use CC4 (free since v8); the thread side disables interrupts around capture and read. Both hooks were run on hardware by RXTIMELOG. With the measured tail (p99.9 61 us) the target is about 60, so the ceilings decide.

The checker found a real defect while v9 was being built: v8's status copy took the block length as its count, and the 64-byte block made it copy 64 bytes, 8 past the reply buffer. Fixed (32), and the checker now guards the bytes past the reply.

### v9 on hardware, first run (M, 2026-11-10, 8 kHz, 30 s)

* The hooks work: about 6980 reports/s and 6990 collects/s, so the endpoint filter (0x81) is right.
* **The poll measurement was wrong:** `poll_us` climbed about 430 us/s and parked near 6528. The computed poll position was about 6650 µs, nowhere near 0..124. TIMER131's capture registers carry upper bits that are not the 0..249 count; v8 reads every one through its low byte (`uxtb`), the new hooks took the full word. Fixed (low byte in both hooks); the model and the checker now feed garbage upper bits, and the flashed build fails the new check. Its `target` (40) was an artefact of the bad poll.
* **The processing measurement is plausible and important:** at 8 kHz 1.45 % of reports took over 80 us from evaluation to collectable (bins: under 30 us 57 %, 30..40 12 %, 40..50 25 %, 50..60 1 %, 60..80 1.5 %, 80 or more 1.4 %), p99.9 about 119 us. A report that slow misses its poll at set point 30..40. **1.45 % is about the 1.1..1.4 % "missed" that `e2e smoke` showed at 8 kHz with v8 on and off (H):** the remaining misses look like the dongle's processing tail, thread scheduling, not the radio. With a correct poll the target is the 15 floor at 8 kHz: about 25 us more wait for an expected tenfold drop in misses (H). The next lever after this is the tail itself: why the dongle sometimes takes 80..120 us to arm the endpoint.

### v9, adaptive on hardware (M, 4 kHz) and the follow-ups (2026-11-10)

On by default at 4 kHz: locked from the first sample, 3966 reports and collects/s, processing p99.9 71..72 us (93 % at 30..40 us), poll about 0 +- 2.5 us (signed now; the earlier 123.94 was the fold reading -1 as +124), target 44..48. The poll median moved 1/16 us per report, so the target and the set point wandered 43..50: the tracker is now 1/256 us per report, and the set point moves only when the target is 2 us or more away. `--fine-setpoint D` (install) makes the power-up default a static D, `--fine-adaptive` adaptive from D: two checked bytes of the built image (`rx_fine_patch.py variant`), applied before the other post-passes.
