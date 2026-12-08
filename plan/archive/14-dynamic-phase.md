# 14. Phase alignment and phase tracking: what is tied, what is not, and the order to do it in (2026-10-31)

## Terminology (2026-10-31): "dynamic phase" is retired
The old name suggested that everything moves. What the project actually needs is narrower, and these words keep it that way:
* **Phase alignment:** the goal. Each boundary in the chain (sensor frame, read, radio slot, dongle arrival, USB poll) is given a deliberate phase offset to its neighbour, so a sample waits only for processing, not for a random part of a tick.
* **Phase tracking:** the mechanism that is **mandatory and good**. A loop that follows the slow drift between two free-running clocks (the mouse crystal is about 18 ppm fast against the host) so that a *fixed* offset stays fixed. The read lock is one; the host servo is another; a fine servo would be a better one.
* **Set point:** the fixed offset a tracking loop holds (the lead, the arrival phase). **Static and measured**, with a safety margin; not something the loop chooses.
* **Adaptive set point:** a loop that changes the set point itself (an adaptive lead). **Optional and careful**: it makes latency vary over time, the opposite of consistency, so it is a separate decision that needs evidence the optimum actually moves.
Rules for any tracking loop: it must be much slower than the loop inside it, it must not react to per-sample noise, its authority is bounded, it falls back to static behaviour, it exposes counters, and it defaults off.


Status: analysis and a measurement tool (`ko1 e2e sweep --vary lock-lead`). **Nothing here changes firmware behaviour.** Labels: V code / measured, H inferred, U unknown.

## The chain and its phases
| phase | tied to | by | state |
|---|---|---|---|
| sensor frame -> read | nothing | free-running (age 0..one frame, mean about 37 us at 13.3k fps, H) | untied |
| read -> radio frame build | the slot grid | phase lock L1: **one-shot**, every motion slot end sets the next read so it lands `lead` before the build (V, README_latency) | tied; the lead is a hand-tuned constant (92 us) |
| slot grid -> host SOF | the host microframe | servo L4: stock starts it only at 8 kHz (V); RXSERVO runs it at 4 kHz | tied, coarse, large steps |
| dongle submit -> host poll | the arrival phase only | nothing: the poll is about 4 us after the SOF hook (M); whatever arrives waits | not controllable except through arrival phase |

## What the analysis changed
1. **A servo grid step costs the read lock one report, not a transient.** The lock re-measures at every motion slot end and sets the next read in one step (`CC0 = c + R - lead`, for any c). So a stretch of `byte` us leaves one report with `byte` us more read-to-frame wait, and one read interval of R + byte; about once a second at 4 kHz. Feeding the grid step into the read timer (the "obvious" dynamic-phase patch) would remove almost nothing. Not built.
2. **The servo's gain is consistency, not mean** (`rxlog_results_20261031.md`, simulation): spread of the USB wait about 137 -> 55 us, mean about the same. The measured free-running wait at 4 kHz: mean 101, p99 166 us. The later band is not useful (the sawtooth top already sits at the miss cliff, RX phase about 85). So **R3 is a tail fix, not a way to halve latency.**
3. **The lead is the one phase with a mean-latency payoff.** 92 us must cover the read-to-queue tail of the software path, which the direct path and a higher interrupt level (R2) may have shrunk. It was tuned with the thread path (lead 64: 19 % late, 80: 0.9 %, 96: 0.5 %, all at 2 kHz).

## Order (revised 2026-10-31: implementation first; finding the best lead is a setting, not a work item)
The lead is a runtime setting with a ready tool (`ko1 e2e sweep --vary lock-lead --repeat 3`). Nobody should spend design or build effort on a "perfect lead number"; the user runs the sweep when they want to. The work below needs **new implementation**:
1. **Fine servo (phase tracking, USB phase, dongle).** Small continuous corrections to hold a static, measured set point instead of the coarse sawtooth. The biggest payoff left that firmware can deliver (`AGENT_TASK_phase_alignment.md`, Part 1). Include the 8 -> 4 kHz link-switch reset and a sign-problem fallback.
2. **Sensor-phase measurement build (mouse).** Find the MOTION pin and its use, histogram the read tick against the sensor frame, at each fps with motion sync on and off. Decides whether any sensor-phase change is worth building (Part 2).
3. **Dongle stage timing repair.** `rxlog`'s DISP / SUBMIT / ARM / DONE read 0 (TIMER131 has six capture registers): without it the processing tail that sets the set point stays inferred.
4. **A miss signal in the click build** (a tick-to-queue timestamp and counters in the normal build, not only the diagnostic ones). Useful on its own for every later A/B, and the prerequisite for an adaptive set point.
5. **Hardware SOF capture** (R4): check whether the USB core can publish SOF to DPPI so the phase reference needs no CPU.
6. Only then, and only with evidence that the optimum moves: an adaptive set point (R11).
Run-time A/Bs that need no new code (the servo A/B in `README_rxservo.md`, `--irq-level`, the lead sweep) are the user's measurements, not implementation work.

## Update: the fine servo is built, and the numbers above moved (2026-10-31)
`RXFINE` (`out/rx_fine_patch.py`, `README_rxfine.md`) holds a set point at 4 kHz; default off, not in the main build. Its first version failed on hardware (stale arrival, H); the second has only run in emulation. The coarse servo at 4 kHz passed a first A/B: late 0.94 -> 0.22 %, p99 375 -> 255 us (M, fast motion, 2 runs a side). Re-reading the logs (`out/analysis/phase_alignment_sim.md`) changes this file: the 35 -> 79 sawtooth is most likely 8 kHz only (blind +50 then a landing on d = 75, H), RX phase is about d + 10 rather than d + 34 (H), and so the coarse servo at 4 kHz likely sits near RX 13..58, not at the cliff. The "-30 us" against free run holds in simulation at RX 60, and v2's limit, d 50, reaches it. The order stands: A/B the coarse servo first. Sensor phase: no MOTION use in the read path (V), P2.03 is the one candidate (H), and the existing PINLOG build tests it: `out/analysis/sensor_phase.md`.

## Why not "sync everything at once"
Each tied phase here is already locked to its neighbour; what is missing is data. The sensible increment is the one that has a payoff and can be validated on the hardware in minutes (item 2), and its result decides whether the firmware work in item 4 is worth its risk.

## All grids together: one master, and a FINE servo (added after the question "what about all grids in total?")
The narrow result above (no feed-forward from servo steps into the read timer) is not the whole picture. Taken together the grids form a hierarchy whose master is the **host microframe**, because the poll is the last gate: sensor frame -> read timer -> mouse slot grid -> (radio) -> dongle slot grid -> arrival at the dongle -> poll. Each link except two is already locked to its neighbour (read -> slot: the lock; dongle slot -> mouse frames: the dongle follows). The two that are not: sensor frame -> read (untied), and **mouse grid -> host microframe, which is tied only by a coarse bang-bang servo.**

That coarse servo is the real limit, not the grid steps' effect on the lock:
* The stock servo reacts with large corrections (about 40 us, or 106..125 us in the other regime) and a dead band, so the arrival phase **sawtooths**: measured at 8 kHz 35 -> 79 us, a swing of about 44 us (M, `rxlog_results_20261031.md`).
* The miss curve (M, small samples: 15..34 frames per 5 us bin) has a cliff: misses 0 % at RX phase 60, 7 / 3 / 6 / 10 % at 65..80, 48 % at 85, 94 % at 90; mean wait 69 us at phase 60, 57..64 at 65..80, against **101 us for the free-running sweep**.
* So a servo that sawtooths up to the cliff edge can only improve the tail. **One that holds a set point near phase 60..65 would, from the same measured curve, give a mean wait of about 60..70 us with almost no misses: roughly -30 us of mean and a much shorter tail (H: from the curve, not yet from a closed loop).** This reconciles the earlier numbers: the simulation's "mean unchanged" was for the coarse servo; the withdrawn "up to 50 us" was too high but the fine-servo case is real.

How to hold a phase (H, design step 3 of `usb_submit_phase_design.md`): the existing mouse mechanism already accepts **any byte** (CC3 = period + byte: one slot stretched by exactly `byte` us, all later slots at the period). Stock only ever sends 40 / 50 / 106..125. A servo that sends **1..2 us corrections often** (a proportional-integral control on the measured arrival phase, one correction per N slots) turns the 18 ppm drift (about 18 us/s at 4 kHz = one 1 us stretch every ~55 ms) into a steady stream of tiny moves, and the read lock absorbs each one within one report (so no read-timer feed-forward is needed). Limits:
* A stretch only delays the grid. That is the right sign when the mouse is **fast** against the host (measured: about 18 ppm fast, M at 4 kHz); if the sign were ever the other way, only the large wrap-around step exists.
* The set point must come from the dongle's own measured arrival phase and processing tail (about 40 us median, tail near 60), with the cliff edge as a hard limit; it must not be a constant copied from this one session.
* One session, one host, one port: poll phase stability is unmeasured (`rxlog` result 4).

What it would take: dongle only (the mouse side already accepts any byte), in the RXSERVO radio-core code; a reference model and the emulation checker (the existing servo model `work/sof_servo_model.py` is the base); a `ko1 cfg rxservo` setting for the set point, default off. Not built. **Order unchanged: A/B the existing servo first** (it decides whether the grid moves are already visible), then this.
