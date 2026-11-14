# AGENT TASK: phase lock hardening (plock as a correct phase-tracking loop, every rate, optional stable self-adjusting lead)

You are working on the **user's own KO-ONE mouse** (nRF54H20 radio core image `54H_mouse_Cpurad_App_v01.09.02.05.hex`), module `plock`
(`out/plock_patch.py`, built by `out/modbuild.py`). Read `out/analysis/lean_lock.md` sections 2 and 5..11 first: they record every hardware run.

## What plock is, and what it is not

* plock times the MCU's **sensor read** so it lands `lead` before the radio frame build of its slot. It is phase tracking in the sense of
  `plan/14-dynamic-phase.md`: it follows drift so that a fixed offset stays fixed.
* It is **not** Frame Sync or SensorLock. Those move the sensor's own frame capture to the poll; plock never touches the PAW3950's frame timing,
  so sensor frames free-run against the reads. Frame lock is `state_review_20261111.md` A10, a separate research item.
* Chain: sensor frame (free) -> read (**plock**) -> mouse radio grid (the dongle's servo / fine servo, to the host SOF) -> dongle -> USB poll.

## Why harden it (V / M)

| Fact | Label | Source |
|---|---|---|
| Read timer = `timer130` (`0x5F9A2000`, IRQ 418), clocked by `fll16m`; radio grid = `timer020` (`0x53028000`), clocked by `hfxo` | D | Zephyr `nrf54h20.dtsi` |
| With `xtal` both count the crystal: the read timer held +-1 us with nothing correcting | M | lean_lock.md s10 |
| So, with xtal, the read and the grid move apart only when the **dongle stretches the grid**: fine servo ~19 x 1 us/s, stock servo 40 / 50 / 106..125 us steps | M, V | README_rxfine.md, sync_map.md |
| The mouse applies a stretch in its ACK handler: TIMER020 CC3 = nominal + byte for one slot (flash `0x0E087FEA..0x0E08803E`) | V | sync_map.md |
| plock measures at the radio-timer interrupt's entry (CC2 capture); entry latency and the 4..15 us stock handler time were read as phase error | M | lean_lock.md s6 |
| It corrects phase with `TASKS_CLEAR`; each clear re-rolls the read by the handler time; deadband 8 us; once per 65 radio-timer interrupts (3..4 per slot) | V, M | lean_lock.md s2, s6, s10 |
| A PI frequency trim exists (16 MHz ticks, P_F integral << 3, P_DV << 6, sigma-delta accumulator) | V | lean_lock.md s8 |
| **8 kHz is not covered**: stock reads every 115 us against 125 us slots; plock keeps stock there. The lead must stay < R/2 - 8 (116 us at 4 kHz) | V | plock_patch.py, FEATURES.md |
| Without plock at 4 kHz the read races the build as the grid is stretched: frames alternate between the two slots of a read (0.125 / 0.375 ms squares, H; model `work/feel_model.py` C1: +173 us mean, +321 us p99) | H, model | state_review_20261111.md |
| `eager-wake` does not fit with `xtal + plock + click-core + anti-slam` (tail); caves copy1 / copy3 are ~98 % used in the full mix | V | FEATURES.md, lean_lock.md |
| The stock mouse image never touches DPPIC130 or any PPIB; TIMER020 uses all of CC0..CC7 | V | `work/fwir.py touch` |

## 0. Hard rules

1. **Never flash, never open a device.** The user flashes and measures.
2. Read only: `plan/AGENT_BRIEF.md`, `plan/14-dynamic-phase.md`, `plan/15-hot-path-rules.md`, `plan/09-tooling-and-tests.md`,
   `out/analysis/lean_lock.md`, `out/plock_patch.py`, `out/modbuild.py` (plock, xtal, eager-wake parts), `out/analysis/sync_map.md` (the 0xAA path),
   `out/analysis/radio_window.md` (DPPI map), `out/analysis/state_review_20261111.md` s3, `work/hotpath_ledger.py` usage. More only when a step needs it.
3. plan/14's rules for any tracking loop: much slower than the loop inside it; never reacts to per-sample noise; bounded authority; falls back to
   static behaviour; exposes counters; defaults off for anything not yet proven. **The adaptive lead is an adaptive set point: optional, default off.**
4. Hot path: the per-slot-end fast path stays at or below today's +9 instructions (all before the stock handler); the full path stays rate-limited;
   no MRAM call on a deadline path; ledger gate against the current plock build.
5. Wired mode stays stock. Every rate other than the ones designed falls back to stock timing.
6. Checks for every change: real code in Unicorn, reference model, closed loop, mutations, write guard (plan/09). Labels V/M/D/H/U on every claim.
7. **Credits:** `pytest tests/test_plock.py` and `-k plock` subsets while iterating; the full suite once at the end.

## 1. Stage 1: measure the phase exactly - gate P1

The loop is only as good as its measurement. Today's measurement includes the interrupt's entry latency.
* **Preferred: hardware cross-capture.** Route a radio-grid event to a capture of the read timer without the CPU: a TIMER020 COMPARE that marks the
  frame-build slot (an existing compare: CC0..CC7 are all used, V) -> its DPPIC020 channel -> a PPIB bridge -> a DPPIC130 channel -> TIMER130
  `TASKS_CAPTURE[k]`. Inventory first (D from the SVD / devicetree, V from the image): which PPIB pairs link the radio domain to DPPIC130, free
  DPPIC130 channels (8 exist), a free TIMER130 capture register (plock uses CC0 read, CC1 period, CC2 entry capture; stock start writes CC3 = 0;
  CC3..CC5 must be checked against every module), and whether a published event can feed both its existing subscriber and the bridge.
  Expected precision: one 16 MHz tick plus a fixed bridge delay (H).
* **Fallback:** keep the entry capture and characterise its latency distribution in `measure` mode.
* Extend `plocktrace` / `plockstat` to show the new error signal.

**Gate P1 (the user's run, measure mode, xtal on):** phase error noise from the cross-capture under 1 us p99 with fine off; then with fine on, the
error steps by exactly the stretches (1 us, about 19 per second).

## 2. Stage 2: the control law (design, model, closed loop) - gate P2

Design a type-2 phase-locked loop with feed-forward, not a bang-bang corrector:
* **Feed-forward of known grid moves.** Where the ACK handler applies CC3 = nominal + byte, add the same byte to the read timer's next period
  (one-shot). The read then moves with the grid exactly, with nothing to measure or correct. A stretch larger than a guard (for example R/2) is a
  re-phase event, handled by the state machine.
* **Frequency term:** the existing PI trim, with a long time constant (>= 1 s), bounded authority (for example +-200 ppm), frozen while there are
  no valid measurements. With xtal and feed-forward it should sit near 0.
* **Phase term:** no `TASKS_CLEAR` in steady state. Remove the residual by trimming the period, slew-limited (for example <= 0.5 us per period),
  through the existing sigma-delta accumulator. Gains chosen for a critically damped loop with a bandwidth far below the measurement rate. No
  deadband bang-bang: a deadband plus a quantized actuator hunts. Dither below the quantum instead.
* **Measurement gate:** reject a sample outside k x sigma of the prediction; a real step needs N agreeing samples (the existing 2-agree rule,
  revisited with the new noise floor). Exclude eager reads (`eager-wake`) and the first reads after a rate change, link-up or wake.
* **State machine:** OFF -> ACQUIRE (one computed clear onto the target, then LOCKED) -> LOCKED -> HOLDOVER (no grid events: link down, sleep,
  idle radio; keep the period, keep the frequency trim) -> ACQUIRE on return. FAULT (captures missing) -> stock behaviour. Counters for every
  transition, clears, rejected samples, feed-forward events.
* Model in `work/` and the closed loop in `plock_patch.py check`: drift +-80 ppm, handler jitter 4..15 us, fine stretches 19/s, coarse steps
  40..125 us, link drops, rate switches, sleep/wake.

**Gate P2:** in LOCKED, read-to-build error p99 < 2 us; zero clears in steady state; corrections match the stretch count; re-acquire within 10 ms
of a step; no oscillation (the autocorrelation of the error shows no limit cycle); mutations caught (no feed-forward, no slew limit, no gate,
clear in steady state, no holdover).

## 3. Stage 3: every rate and every transition - gate P3

* Rates 1 / 2 / 4 / 8 kHz. **8 kHz:** replace stock's 115 us read with a 125 us read locked 1:1 to the slots, if the measured read-to-queued tail
  allows it (LAT build: 30..62 us direct path, M). Derive the lead bounds per rate from first principles:
  lead_min = read-to-queued p99.9 + guard; lead_max = the latest a read can start and still be queued before its own build, with one read per
  build. Replace the blanket R/2 - 8 rule with the derived bounds, and say why each holds.
* A rate change arrives through the set-period function (`0x0E06C240` -> WPER): go to ACQUIRE with the frequency trim kept, the lead clamped to
  the new rate's bounds.
* Link loss, sleep and wake, cable plug and unplug (wired stays stock), eager reads: each one named with its state transition and checked.

**Gate P3:** the closed loop passes at every rate and through a scripted sequence of rate changes, link drops and wakes, with no read skipped or
doubled outside the documented transition reads.

## 4. Stage 4 (optional, default off): a self-adjusting lead that finds its spot and stays

The lead trades latency for misses: too short and a sample misses its build (one report late); too long and every report is older. The goal is the
shortest lead with no misses, found once and held.
* **Signals:** a per-read miss flag (the sample was queued after its frame build: exact and binary), and the read-to-queued time per read
  (cross-capture or DWT->CYCCNT at the queue site).
* **Estimator:** a stochastic quantile tracker for p99.9 of read-to-queued (asymmetric steps, as RXFINE v9 does for the dongle), plus a miss count
  over a window.
* **Decision, asymmetric with hysteresis and dwell:**
  * raise the lead one step (4 us) at once when misses in a window exceed a threshold (fast attack: misses cost a report);
  * lower it one step only after a long clean dwell (for example 60 s with zero misses) **and** when p99.9 + guard <= lead - step (slow decay);
  * never move while not LOCKED; bounded by the rate's [lead_min, lead_max]; a rate change resets it to the rate's static default.
* **Why it will not hunt:** the band between the raise and lower conditions is wider than the estimator's noise, and a lower needs both a clean
  dwell and quantile room. Show it in the model: in stationary noise, at most one move per 10 minutes after convergence, ending within one step of
  the best lead; after a step change in the tail, a new resting point within about a minute.
* RAM only; power-up uses the static lead. Status: current lead, target, quantile, misses, moves.

**Gate P4:** the model results above, plus mutations (no hysteresis, no dwell, symmetric steps) each shown to hunt.

## 5. Stage 5: space and integration - gate P5

* Retire diagnostic paths the user's runs have answered (keep `measure` mode until P1 passes on hardware). Report code sizes per region.
* Target: `fix-a,fix-b,lod,sds,debounce-fixed,click-core,anti-slam,plock,path,eager-wake,fps-fixed,xtal,ce-static` plus the `--irq-level 3`
  stub fits. If it cannot, say exactly how many bytes are missing and where.
* Ledger: fast path <= +9 per slot end, full path rate-limited, read / SPI / motion rows +0.

## 6. Stage 6: hardware protocol (the user)

One change per flash; same mouse, surface, port; 3 runs each side, order swapped.
1. Measure mode with the cross-capture: `ko1 cfg plockref measure`, `ko1 cfg plocktrace --seconds 2 --every 0.003`, fine off then on.
2. LOCKED: `ko1 cfg plockstat --seconds 20` at 4 and 8 kHz: clears per second (want ~0), feed-forward events (~ the stretch rate), rejects.
3. `ko1 e2e smoke` at 4 kHz with the fine servo on: plock off vs on; the 0.5 x and 1.5 x period bins of the histogram (the squares) should vanish
   with it on. Then 8 kHz.
4. Rate switching 1 -> 4 -> 8 -> 4 kHz while moving: no stuck state (`plockstat` state field).
5. Only then, with Stage 4 built: adaptive lead on, 10 minutes of normal use, moves counted.

## 7. Design for the chain-sync layering (do not build the frame lock here)

plock is one stage of a chain whose master is the host SOF. The user's direction is one coherent "chain sync" design, built as separable stages:

| Stage | Locks | Owner | State |
|---|---|---|---|
| L1 grid | mouse radio grid -> host SOF | dongle `servo` / `fine` (1 us stretches in the ACK) | built |
| L2 read | sensor read -> its frame build | **plock** (this task) | hardening |
| L3 frame | sensor frame -> the read | frame lock ("SensorLock"-class): MOTION edge timestamped on TIMER130, frame period trimmed through `07:42` | research, `state_review_20261111.md` A10, `AGENT_TASK_framesync.md` |

Rules this task must leave in place for L3:
* **Shared resources, one plan:** reserve (document, do not use) one TIMER130 capture register and one DPPIC130 channel for the MOTION edge
  (GPIOTE130 IN on P0.09 -> DPPIC130 -> TIMER130 CAPTURE). Record the allocation in `lean_lock.md`.
* **One timebase:** L2 and L3 both measure on TIMER130, so L3 can read the frame phase against the same read the lock places. Keep plock's period
  and phase registers the only writers of TIMER130's period and clear.
* **Separable and fallible:** L3 will be its own module that `needs: plock`; it can be off, or fail (the article reports sensor stalls in early
  SensorLock versions), and L2 must keep working alone. No L3 code in this task.
* **What changes with L3:** with the frame fixed relative to the read, the lead's job shrinks to "frame processing (~28 us, P) + read path". The
  Stage 4 adaptive lead should be designed so L3 can later pin it to that value.

## 8. Prompt to paste into Claude Code

```
Read AGENT_TASK_plock_hardening.md and do Stage 1 (the cross-capture inventory and measurement design) and
Stage 2 (the control law with feed-forward, model and closed loop) only. Read only the files in its rule 2.
Follow plan/14's loop rules; the adaptive lead (Stage 4) stays out until asked. Never flash or open a device.
Label every claim V/M/D/H/U and run targeted tests only.
```
