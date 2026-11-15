# AGENT TASK: the whole chain on the host's SOF clock (dongle ⇄ mouse, 4 and 8 kHz) (system map R3, L4 follow-up)

You are working on firmware for the **user's own KO-ONE mouse and 8K dongle** (nRF54H20 radio cores). The user's benchmark captures (MousePlotter, ETW xHCI interrupt trace, and `ko1 cfg link`) show two failure modes that they read as clock problems rather than RF dropouts:

* **4000 Hz:** a band of about 850 ms where the report interval alternates 0.125 / 0.375 ms instead of a flat 0.250 ms, plus single spikes about every 1..1.6 s.
* **8000 Hz:** late 5.53 %, bunched 6.19 %, missed 0.32 %, worst gap about 1.8 ms, against 0 % missed at 4 kHz.

The user's hypothesis: High Speed USB only collects on the host's 125 us microframe grid, and nothing holds the mouse+dongle phase to that grid, so it wanders across the poll boundary. 8 kHz suffers more because every microframe must carry a fresh report (no slack); 4 kHz has one microframe of slack per report.

The goal is a strict **master → slave** chain with the host's SOF as the only master:

```
host xHCI SOF (125.000 us)  ->  dongle SOF-sync timer (TIMER131)  ->  mouse radio slot grid (0xAA in the ACK)  ->  mouse read timer (LOCK / TRACK)
```

**Much of this already exists. Read section 2 before designing anything:** the dongle already measures each frame against the host's SOF and steers the mouse grid (stock at 8 kHz, RXSERVO at 4 kHz, RXFINE with 1 us steps). Several mechanisms the hypothesis asks for are impossible on this hardware or were tried and dropped. The task is to find what is still missing, build only that, and say plainly which benchmark symptoms the arrival phase does not explain.

## 0. Hard rules

1. **Never flash and never run anything that opens a device** (`ko1_flash.py`, `ko1_cfg.py` against hardware, `ko1 install`, `ko1 e2e`, `ko1 fw`). You may read and import them and write scripts, patches, checkers and tests. The user flashes and measures.
2. Read first: `plan/AGENT_BRIEF.md`, `plan/14-dynamic-phase.md`, `plan/08-code-space-and-safety.md`, `plan/09-tooling-and-tests.md`, `README_fwir.md`, `README_features.md`. Then the evidence this task builds on (section 1).
3. Constraints that bind you:
   * Dongle: backup first, always the **pair** (patched app + patched radio core). Wired USB mode stays stock. **Dongle thread priorities must not change** (the report ring has no locks; it is safe only because both users are cooperative threads).
   * Anything that changes behaviour on the air or in the sensor path is a **setting that defaults OFF**. Say so in the `ko1 cfg` help and the README.
   * **The mouse's phase lock block is fragile** (README_latency.md). Do not change it without first extending the checker's reference model and closed-loop emulation (`out/stats_patch.py`).
   * Dongle code space: about 3100 bytes free behind RXFINE in the tail page (`0x0E0C833E..0x0E0C9000` minus what is built). No new dongle RAM: never in the ring-queue area. Keep state in timer registers, as RXSERVO and RXFINE do.
   * Judge every change by its **tail and loss rate before its mean** (C5).
4. **Label every claim**: `V` read in the code (or run in emulation), `M` measured on the user's hardware, `D` datasheet / SVD, `H` inferred (say why), `U` unknown. Never promote `H` to `V` without a test. **No latency or consistency gain may be claimed without a measurement**; simulations are labelled as such.
5. Every patch needs an emulation checker on the real stock code, a reference model, a mutation check (a deliberately wrong build must fail) and a write guard. Reuse `out/rx_fine_patch.py`, `out/rx_servo_patch.py`, `work/sof_servo_model.py`.
6. Register every new patch or version in `ko1_features.py` / `feature_catalog.py`; regenerate its `out/patch_spec_*.json` and `out/SHA256SUMS` entry; add tests under `tests/`. Notes go in `out/analysis/`. Do not edit the stock hex.

**Out of scope:** PAW3950 frame-rate registers and any coupling of sensor fps to polling rate (`AGENT_TASK_framesync.md`). Raising RF retry counts to hide phase errors (`README_rx_abs.md`). Anything that changes how motion deltas are computed: count conservation must hold exactly; this task only changes *when* frames arrive.

## 1. Inputs

* `out/analysis/sof_servo.md` (the decoded stock servo, emulated), `usb_poll_signal.md` (which USB signals exist), `usb_submit_phase_design.md`, `rxlog_results_20261031.md` (**the measurements**), `phase_alignment_sim.md` (the fine servo's three hardware runs), `README_rxservo.md`, `README_rxfine.md`, `README_latency.md` (the mouse read lock).
* Patches: `out/rx_abs_patch.py` (RXABSSOF: SOF capture in the USB interrupt), `out/rx_servo_patch.py` (RXSERVO), `out/rx_fine_patch.py` (RXFINE), `out/xtal_patch.py` (dongle `xtal`), `out/stats_patch.py` (mouse LOCK / TRACK, offsets `LOCK=176`, `LEAD=178`, `LOCK_ADJ=180`, `LOCK_SKIP=184` in the block `0x2300B7A8..0x2300B867`).
* Models: `work/sof_servo_model.py` (checked against the real code), `work/usb_phase_sim.py` (closed loop with the measured parameters).
* Memory of the hardware runs: the fine servo **first held on hardware with the dongle `xtal` feature** (2026-11-05: d median 30, 20..32, 18.8 corrections/s). Before it, TIMER131 counted FLL16M in open loop (~2000 ppm, wandering).
* Deps: `pip install capstone unicorn keystone-engine pytest intelhex` (a venv: the system Python has no pip).

## 2. What is known: the hypothesis against the code

| Claim in the original request | What the repo shows | Label |
|---|---|---|
| Neither chip is disciplined to the host's SOF; the locks only remove mouse↔dongle drift | The dongle measures every good frame's arrival `d` against the last SOF capture and sends the mouse `0xAA {byte}` in the ACK, which stretches one mouse slot by `byte` us. That is the master → slave chain drawn above. Stock runs it at 8 kHz only; RXSERVO (main build, on from power-up) starts it at 4 kHz; RXFINE holds a set point with 1 us steps (4 kHz, default off) | V |
| `xtal` is crystal *trimming*; near 0 ppm it makes the boundary dwell longer | `xtal` switches FLL16M, the clock of TIMER131, from open loop to bypass from the crystal. It trims nothing. The mouse grid's drift against the host (18 ppm fast, M) comes from the mouse's radio crystal and `xtal` does not change it | V (code), M (drift) |
| `LOCK` / `TRACK` lock the mouse to the dongle | They time the **sensor read** against the mouse's **own** radio slot (read → slot). The slot grid follows the dongle through the ACK corrections | V |
| Route `USBHS->EVENTS_SOF` through DPPI into a timer capture (zero ISR jitter) | **No SOF event exists.** USBHS publishes only `EVENTS_CORE`, the OR of every unmasked core interrupt, cleared in the ISR. The closest is RXABSSOF's capture at the top of the USB interrupt's SOF branch (`0x0E0B80CE`): CC1 = latest SOF, CC2 = the one before. Late by about 12 us in about 3 % of SOFs | D, V, M |
| Capture into `TASKS_CAPTURE[2]` / `[3]` | TIMER131 has six capture registers (CC0..CC5, M: the rxlog defect), all in use: CC0 stock and fine captures, CC1/CC2 SOF captures, CC3 the 250-tick period compare, CC4/CC5 servo state. None is free | V, M |
| A second target `phi_usb_commit` for arming the endpoint | The endpoint is armed by the dwc2 driver thread (cooperative -8), not at a chosen time. Hold-and-release never beat an immediate submit in the model and was dropped | V (path), H (model) |
| `sof_parity` at 4 kHz | TIMER131 already runs a 250-tick period, two microframes. A phase held mod 125 also holds the parity, since the grid cannot move 125 us without a 125 us stretch. Nothing to add | V (period), H |
| A signed PI controller; the integral learns the ppm | The byte is unsigned and only **delays** the grid (V, every value emulated). Each correction moves the grid for good, so the plant integrates and the existing law is already type 1 on phase: steady error = drift / loop gain, about 0.3 us at 4 kHz. Signed corrections need a mouse change (a matched pair) | V (actuator), H (loop) |
| 4 kHz: 850 ms band of 0.125 / 0.375 | Fits a free-running sweep through the poll cliff at the measured 18 us/s: the 3 % → 97 % miss zone is about 17 us wide (`rxlog`), about 0.9 s to cross. So the arrival phase was not held during that capture | H |
| 4 kHz: spikes about every 1..1.6 s | Fits the coarse servo's grid moves, "about once a second, by about 40 us" (README_rxservo.md), each a phase step for the read lock | H |
| 8 kHz: late 5.5 %, bunched 6.2 % | The model with the stock 8 kHz servo gives late ≈ 0.01 %, so the arrival phase alone does not explain it. "Bunched" (< 62.5 us apart) cannot happen on the wire with one IN transaction per microframe: it is in the host's timestamps (H: xHCI interrupt moderation or DPC batching). Missing slots, RF retries and a dongle without `xtal` are the other candidates | H, U |

### What is actually missing (V)

1. **8 kHz has no fine hold.** It runs stock's coarse servo: a sawtooth of d 35 → 79 whose top sits at the miss cliff (M: `slow_8k`).
2. **The SOF reaches the servo through the `usbd` thread.** RXABSSOF captures the SOF in the interrupt, but the servo reads it from `cur`, which the thread copies. A frame that beats the thread finds `cur = 0xFF`: stock sends a blind +50 (the 8 kHz teeth); v3 skips the sample (21.7 skipped/s at 4 kHz, M).

## 3. Deliverables, in order

**A. Audit (static, no new code).** `out/analysis/xhci_clock_sync.md`: what RXABSSOF, RXSERVO and RXFINE servo against today, per rate, with addresses. Every row of the table in section 2 confirmed or corrected, with evidence. Explain the two benchmark symptoms in terms of known mechanisms, labelled, and say which ones the firmware cannot reach.

**B. Simulation** (`work/usb_phase_sim.py`, results in `out/analysis/`):
* a **phase-error convergence trace** of the fine servo at 4 and 8 kHz with the measured parameters, from below and from above the set point. It must decay to a steady error within the jitter, not bounce around a deadband;
* the existing law against a **PI law** (model only): steady bias, settling time, rms. Build PI in firmware only if it wins by more than a timer tick;
* host-side figures per dongle build (free run, coarse, fine v3, fine at several set points, a slow mouse) in the terms `ko1 cfg link` uses: late ≥ 1.5 periods, bunched < 0.5 period, missed ticks, interval p50 / p99.

**C. The patch: RXFINE v4** (dongle radio core only, on RXSERVO, same feature `fine`, same default: off after every power-up):
* at each evaluation, while the fine servo is active, reload `cur` / `prev` from the USB interrupt's own captures (CC1 / CC2), so the SOF reference never depends on the `usbd` thread. Stock's 120..130 gap check then filters late or pending interrupts; count those rejections where v3 counted skipped blind +50s;
* run at **4 and 8 kHz**. Show in emulation that the mouse keeps a 1 us stretch for exactly one slot in both slot modes;
* set point limits as v3 (15..50 in `d` units, checked in the firmware), byte 1, no new RAM, shift must be 0;
* checker cases for: the thread behind with a valid interrupt pair, late and pending interrupt pairs, the closed loop at both rates; a write guard on the new code; mutations for every new branch. Regenerate the spec, hex and SHA256SUMS; update `ko1 cfg rxservo fine` (status field, rate note), README_rxfine.md and the catalog.

**D. Mouse side (check, build nothing unless C's analysis demands it).** The mouse applies the byte to its slot timer in the running slot (V), and the read lock re-converges in one report (README_latency.md). State, with evidence, whether a 1 us stretch can make `LOCK_SKIP` count, and give the user the measurement: `LOCK_SKIP` with the fine servo on against off. This is a dependency of `AGENT_TASK_lock_v2.md`: the two loops must not fight, which needs the lock's read → slot time to stay inside its lead.

**E. Measurement plan** (in README_rxfine.md): flash order, `fine watch` at both rates, `ko1 cfg link` A/B at both rates, `stats --once` for `lock_skip`, and how to tell host-side bunching from device-side bunching.

## 4. Benchmark gates (the user measures; no agent may claim them)

| Rate | Window | missed | late | bunched | interval p50 | interval p99 |
|---|---|---|---|---|---|---|
| 4000 Hz | 10 s | 0.00 % | < 0.05 % | < 0.05 % | 250 us | ≤ 255 us |
| 8000 Hz | 10 s | < 0.05 % | < 0.30 % | < 0.30 % | 125 us | ≤ 135 us |

MousePlotter: the 0.125 / 0.375 squares and the periodic spikes gone, a flat line at 0.250 ms (4 kHz) or 0.125 ms (8 kHz). Where a gate depends on something outside the arrival phase (RF loss, host-side batching), the report says so instead of tuning the servo to it.

## 5. Definition of done

* A and B written and reproducible (commands in the note); C delivered with checker, mutations, write guard, tests, spec, hex, SHA256SUMS, catalog and README, default off; D answered; E written.
* `tests/test_usb_phase.py`, `tests/test_ko1_features.py`, `tests/test_feature_catalog.py` pass, apart from failures that predate the change (name them).
* The report says what was verified (emulation), what was simulated, and what the user must measure next. **No latency or consistency gain is claimed.**

## 6. Prompt to paste into Claude Code

```
Read AGENT_TASK_xhci_clock_sync.md and do it in order. Start with section 2: most of the
master -> slave chain already exists (stock servo at 8 kHz, RXSERVO at 4 kHz, RXFINE), and
several mechanisms in the original request do not exist on this hardware (no USBHS SOF event,
no free TIMER131 capture register, an unsigned delay-only correction byte). Confirm or correct
each row with evidence, then build only what is missing: RXFINE v4, which judges each frame
against the USB interrupt's own SOF capture (CC1/CC2) instead of the usbd thread's copy and runs
at 4 and 8 kHz. Simulate the convergence and a PI law against the existing law before deciding
on PI. Never flash or open a device. Label every claim V/M/D/H/U and claim no gain without a
measurement.
```
