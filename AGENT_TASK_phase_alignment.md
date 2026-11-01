# AGENT TASK: phase alignment, USB phase (dongle) and sensor phase (mouse) (system map R3 follow-up, R6, R11)

You are working on firmware for the **user's own KO-ONE mouse and 8K dongle**. The goal of the whole project is **consistency first, not raw speed**. Two phases in the end-to-end chain are not under control and together they are most of the *jitter* of the motion path:

* **USB phase:** where a report lands inside the host's 125 us microframe decides how long it waits for the poll. Measured at 4 kHz free-running: mean wait 101 us, p99 166 us (M). The stock servo that should hold this is a coarse bang-bang that **sawtooths** (35 -> 79 us, a 44 us swing at 8 kHz, M) and tops out at the cliff where frames miss their poll.
* **Sensor phase:** a read returns the last completed sensor frame, so the sample is 0..one frame old: uniform over 0..75 us at 13.3k fps (mean about 37 us, sigma about 22 us, H), and the read is free-running against the frame clock.

Part 1 (USB phase) has data and a design: do it first. Part 2 (sensor phase) starts with measurement, because its key facts are unknown. **The two are different firmware (dongle vs mouse); keep them separable.**

## 0. Hard rules

1. **Never flash and never run anything that opens a device** (`ko1_flash.py`, `ko1_cfg.py` against hardware, `ko1 install`, `ko1 e2e`, `ko1 fw`). You may read and import them and write scripts, patches, checkers and tests. The user flashes and runs the measurements.
2. Read first: `plan/AGENT_BRIEF.md`, `plan/14-dynamic-phase.md` (**the analysis this task follows**), `plan/08-code-space-and-safety.md`, `plan/09-tooling-and-tests.md`, `README_fwir.md`, `README_features.md`.
3. Constraints that bind you:
   * Dongle: backup first, always the **pair** (patched app + patched radio core). Wired USB mode stays stock. **Dongle thread priorities must not change** (the report ring has no locks; safe only because both users are cooperative).
   * Anything that changes behaviour on the air or in the sensor path is a **setting that defaults OFF** (proven behaviour by default). Say so in the `ko1 cfg` help and the README.
   * **The mouse's phase lock block is fragile**: an earlier version stopped all motion (README_latency.md). Do not change it without first extending the checker's reference model and closed-loop emulation (`out/stats_patch.py`), and keep the stray-write guard.
   * **Code space is nearly gone**: the mouse caves are more than 99 % used across builds; the main build has about 494 free bytes in the proven-executable tail (`0x0E08BE12..0x0E08C000`), and the optional `--irq-level` variant takes 8 of them. The dongle has about 3200 free bytes in the page behind its image (`0x0E0C833E..0x0E0C9000`). Count bytes before designing.
   * Judge every change by its **tail and loss rate before its mean** (C5).
4. **Use the project's terms** (defined at the top of `plan/14-dynamic-phase.md`; the old name "dynamic phase" is retired): *phase alignment* is the goal, *phase tracking* is the loop that follows drift to hold a fixed offset, a *set point* is that offset (static, measured, with a margin), and an *adaptive set point* is a separate, optional idea that needs evidence. Your notes and reports should say which of these a change is.
5. **Label every claim**: `V` read in the code, `M` measured on the user's hardware, `D` datasheet, `H` inferred (say why), `U` unknown. Never promote `H` to `V` without a test. **No latency or consistency gain may be claimed without a measurement**; simulations are labelled as such.
6. Every patch needs: an emulation checker (Unicorn, on the real stock code), a reference model, a mutation check (a deliberately wrong build must fail), and a write guard (plan/09). Reuse the patterns in `out/rx_servo_patch.py`, `out/rx_timelog_patch.py`, `out/rx_abs_patch.py`, `out/stats_patch.py`.
7. Register every new patch in `ko1_features.py` (id, dependencies) so it can be switched on and off at flash time (`README_features.md`), add tests (`tests/`), and keep `work/fwir_symbols_*.txt` and `work/system_facts.py` current (`work/fwir_build_all.sh`, `python3 work/fwir_system.py check`).
8. Do not edit the stock hex. Notes go under `out/analysis/`.

**Out of scope:** finding the best `lock-lead` value. It is a runtime setting with its own tool (`ko1 e2e sweep --vary lock-lead --repeat 3`) that the user runs. Spend the effort on what needs new implementation: the fine servo, the dongle stage-timing repair, the sensor-phase measurement build, and (only if your measurements support it) the items they unlock.

## 1. Inputs and tools

* Images: `official-firmware/*.hex`; current builds `patched_RXSERVO_RAD.hex` (+ `patched_RXLAYOUT_APP.hex`), mouse `patched_ABLODLOCKDBTRACKCLICKRX.hex`. Dongle RAM block flash `0x0E0C44BC` -> RAM `0x230007A0`, length `0x3B48` (RAM = flash + `0x14F3C2E4`); mouse RAM block flash `0x0E086AB4` -> `0x23000C58`, length `0x2BCC`.
* **FWIR** (instruction-level IR, call graphs, contexts, hardware priorities): `python3 work/fwir.py fn|flow|asm|touch|path NAME --ir out/ir/<image>.fwir`; `work/fwir_analyze.py brief|findings|interference|diff`; `python3 work/fwir_system.py show R3` (also `L1`, `L4`, `m_rdtimer`, `d_usbd`). `work/r3_pack.py` compiles the dongle evidence.
* Existing analysis you must build on, not redo: `out/analysis/sof_servo.md` (the decoded stock servo, validated in emulation), `usb_submit_phase_design.md`, `rxlog_results_20261031.md` (**the measurements**), `rxlog_build.md`, `sync_map.md`, `dongle_flow.md`, `paw3950_datasheet_notes.md`, `README_rxservo.md`, `README_rxlog.md`.
* Models and tools: `work/sof_servo_model.py`, `work/usb_phase_sim.py`, `ko1 e2e smoke|sweep|table|compare` (host-side, regularity only: **no absolute latency is measurable anywhere**).
* Deps: `pip install capstone unicorn keystone-engine`. Datasheet: ask the user for the PAW3950 PDF if you need a section beyond `paw3950_datasheet_notes.md`.

## 2. PART 1: USB phase, a FINE servo on the dongle

### What is known
* **The stock servo only runs at 8 kHz** (the SOF state machine starts only for polling code `0x80`, `V`). RXSERVO (`out/rx_servo_patch.py`, `ko1 cfg rxservo`, on by default for testing) starts it at 4 kHz, adds a band shift, and exposes group-6 commands `0x68` set / `0x69` status. Status line: `{'on','shift','sof_state','rate_code','pending'}`. It has not been A/B-tested on hardware (single runs only: servo-on late 1.30 % / missed 2.01 % / p99 493 us vs servo-off 0.84 / 1.10 / 363, inside the noise allowance).
* **The mouse side accepts any byte**: an ACK with payload `0xAA {byte}` sets CC3 = period + byte for one slot, then back to the period (`V`, every byte emulated; `sof_servo.md` "Mouse side"). So **one slot is stretched by exactly `byte` us and the grid is permanently `byte` us later**. Stock only sends 40, 50 and 106..125. A byte only ever **delays** the grid, and is unsigned.
* Measured (M, one session, one host, one port, **small samples: 15..34 frames per 5 us bin**): the poll is about 4 us after the SOF hook; the dongle needs about 40 us (median) from frame end to collectable, tail near 60; arrival phase vs miss rate: 60 -> 0 %, 65 -> 7 %, 70 -> 3 %, 75 -> 6 %, 80 -> 10 %, **85 -> 48 %, 90 -> 94 %**; mean wait 69 us at phase 60, 57..64 at 65..80, against 101 for the free-running sweep. The mouse crystal runs about 18 ppm **fast** against the host at 4 kHz (grid phase falling 18 us/s).
* The read lock re-converges in **one report** after any grid step (`CC0 = c + R - lead`, README_latency.md), so grid moves need no read-timer feed-forward; each costs one report with `+byte` us extra read-to-frame wait (`H`, from the decoded lock).
* Defect: the RXTIMELOG stage timestamps DISP / SUBMIT / ARM / DONE read 0 because TIMER131 has **six** capture registers (CC0..CC5), not eight (`M`).

### What to build
A **fine servo** that holds the arrival phase near a set point instead of sawtoothing: from the measured curve, a set point near RX phase 60..65 would give a mean wait of about 60..70 us with almost no misses, about **-30 us of mean and a much shorter tail (`H`, from the curve, not from a closed loop)**. Idea (design note step 3): replace the bang-bang by small corrections (1..4 us, sent often; at 18 ppm a 1 us stretch is needed about every 55 ms), driven by the measured phase error with a proportional-integral law, using the unchanged mouse side.

### Deliverables
**1A. Reference model + simulation** (`work/usb_phase_sim.py` extended, results in `out/analysis/`): the closed loop with **measured** parameters (drift -18 ppm fast, processing 40 median / 60 tail, poll +4, the miss curve as an empirical function), comparing the stock coarse servo (must reproduce the 35 -> 79 sawtooth), the RXSERVO shift, and the fine servo at set points 50..75. Report mean, p99, miss rate, moves/s, the phase-hold error, and sensitivity to drift size (0..60 ppm), **drift sign** (what happens if the mouse is slow: only the large wrap-around step exists; the fine servo must then fall back to stock behaviour or switch off, never oscillate), jitter, and a heavier processing tail. State the unmeasured parameters.
**1B. The patch** (dongle radio core only, builds on RXSERVO; registered in `ko1_features.py` as a new feature that needs `servo`; setting `ko1 cfg rxservo fine on|off [--setpoint N]`, **default off**): decode again where the servo computes its byte (`0x23001E76..0x23001F06`, builder `0x230021CE` / `0x230021AA`, see `sof_servo.md`); add only what you need; code space counted. Emulation checker on the real routines against the model for a grid of phases and set points; mutation check; write guard; status exposes the correction count and the phase error so the user can read how well it holds. Hard limits in code: the set point may never be above the cliff edge minus a margin; a correction is bounded; the sign problem falls back safely.
**1C. Measurement plan** (a short `README_rxfine.md`): what the user runs, in what order, to (a) A/B the existing coarse servo (`rxservo off/on`, three runs each, order swapped, `ko1 e2e compare`), (b) repeat the miss curve on another USB port and host (poll stability), (c) measure the arrival phase hold and the miss rate at 2..3 set points with `rxlog`, (d) A/B the fine servo against off.
**1D. Repair `rxlog`'s stage timing** (use only CC0..CC5, or another timebase) so the dongle's processing split (dispatch, submit, arm, done) becomes measurable, **only if** 1A shows that the processing tail drives the set point. Otherwise document why not.

## 3. PART 2: sensor phase on the mouse (start with measurement; implement only on the user's data)

### What is known / not known
* The sensor read returns the last completed frame (`V`, datasheet); frame period 75 us at 13.3k fps (`H`: from the fps preset), 50 us at 20k. Age uniform 0..one frame, mean half a frame (`H`, free-running read).
* Datasheet 7.5 (`D`): **Motion Sync** is on by default after init and ties the report timing; the MCU must then poll at a fixed, consistent interval (+-2 % of the polling rate) whenever MOTION is low, and **read the deltas twice** after MOTION goes low. Registers: bank `0x0D` reg `0x48` = `0xFC` off / `0xFD` on. **`U`: whether the stock firmware obeys that rule**, and what the user's setting `motion-sync` actually does to the sample timing.
* **`U`: which MCU pin the sensor's MOTION output is wired to, and whether the firmware uses it at all** (the read is timer-driven, `V`: read timer IRQ 418 starts an SPI burst; the PINLOG diagnostic build exists for logging pins).
* **`U`:** the phase between the sensor's frame clock and the read tick, how it drifts (two free-running crystals), and whether a frame boundary can be observed (MOTION edge, a register).
* Constraint (`V`): the read timer is already pinned to the **radio slot** by the phase lock (`lead` before the frame build). One timer cannot also be pinned to the sensor frame. The report period R (250 us at 4 kHz) is a multiple of the frame period only for some presets (62.5 us = 16k fps gives exactly 4 frames per read; 83.3 us = 12k fps gives 3); frames and reads then beat only by the ppm difference of their clocks.

### Deliverables
**2A. Find the MOTION pin and its use** (static, FWIR + the sensor driver at `0x0E06BBEE..`, GPIOTE/GPIO configuration, `touch` on the GPIO bases): is it read, interrupt-driven, ignored? Notes in `out/analysis/sensor_phase.md`.
**2B. A measurement build** (diagnostic, not the main build, registered like the other diagnostics in `ko1.py` MOUSE_BUILDS): histogram of (read tick time - last MOTION edge) over a few minutes, at each `fps` preset in use, with `motion-sync` on and off, and how the phase drifts over seconds. Timestamps from a free-running hardware timer; the cost per sample counted; the stray-write guard; `ko1 cfg` command to read it. This answers "how big is the sensor-age jitter really, and does motion sync already tie it".
**2C. Decide from 2A and 2B, in writing, before any behaviour change.** Options, cheapest first, with their cost: (i) a different `fps` preset whose period divides R (a setting that already exists: only needs the 2B data and `ko1 e2e` A/B, no firmware); (ii) motion sync on/off and the polling-rule compliance; (iii) a slow phase nudge of the **sensor-side** timing is not possible (the sensor frame clock is free), so (iv) retiming the **read** against the frame phase conflicts with the radio lock: only a **dithered compromise** (move the lead within its own tolerance to follow the frame phase) is plausible: model it before building anything. The MOTION-pin-driven hardware chain (GPIOTE -> DPPI -> SPIM START) removes the read timer's IRQ but also its pinning to the radio slot: treat it as a redesign of the lock, not a patch.
**2D. Implementation** only if 2C finds a change with a measured payoff: behind a default-off setting, with the lock-block rules above.

## 4. Definition of done

* Part 1: 1A and 1C written; 1B delivered as a patch with checker, mutation check, write guard, tests, `ko1_features.py` registration and README, default off; 1D done or its omission justified.
* Part 2: 2A and 2B delivered; 2C written with a recommendation; 2D only if justified.
* `python3 tests/test_fwir.py`, `tests/test_fwir_system.py`, `tests/test_ko1_features.py`, `tests/test_e2e_sweep.py` and your new tests pass; `python3 tests/test_ko1.py` shows no new failure (**one existing failure is known and is not yours: `test_e2e_slow_clean_stream`, a test fixture with no gap between its bursts**).
* `work/system_facts.py` (R3, R6, R11, L4) updated with what you learned and `python3 work/fwir_system.py check` passes; `plan/14-dynamic-phase.md` updated.
* Your report states what you verified, what you did not, and what the user must measure next. **Do not claim a latency or consistency gain; nothing here can be measured without the hardware.**
