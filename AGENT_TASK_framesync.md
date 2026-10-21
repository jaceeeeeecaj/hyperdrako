# AGENT TASK: sensor framesync (frames locked to the report rate)

You are working on firmware for the **user's own mouse** (CRDRAKO KO-ONE, PAW3950, nRF54H20 radio core image
`54H_mouse_Cpurad_App_v01.09.02.05.hex`). Triage and the other tasks: `AGENT_TASKS_NEXT.md`. Frame-rate
presets: `README_debounce.md` ("Frame rate"); the lock: `README_latency.md`.

## The request (verbatim)

> since the sensor frame rate can be controlled and phase-aligned, do you reckon a full framesync is doable?
> i.e. lock the sensor rate to an integer multiple of the report rate (1k/2k/4k/8k), so every report carries a
> consistent number of frames and the phase doesn't drift.
>
> and does the 6999 dpi auto-select path break that, or is it fine?

## What is known

* **Frame rate is controllable (V):** `07:42` unit × 1.25 µs, longest/shortest frame `06:53`/`06:62`. Presets
  on all four scripts (B, C, D, copy2).
* **Frame phase is not (U):** no register for frame phase, sync input or frame counter is known. LOCK pins the
  MCU's reads to the radio slot, not the sensor's frames.
* **Nominal integer ratios exist (V):** fixed presets `20k`, `16k`, `10k`, `8k`, `4k` against R = 1000, 500,
  250 µs (and 125 µs at 8 kHz for `16k`, `8k`).
* **Slips:** with a clock error e between the sensor and the receiver, one frame slips every
  `frame / (R × e)` reports. e is U: the sensor oscillator accuracy is not in the datasheet as far as read.
* **6999 DPI:** with a fixed preset the B/C switch does not change the frame rate (V, hooks on both). With
  `stock` it does (B variable, C fixed). Every script replay (DPI, mode, polling change, wake) rewrites timing
  registers and may restart frame timing (H).
* **Motion Sync:** register write page `0x0D` reg `0x48` (V); its effect on frames is U. On PixArt sensors it
  is understood to tie frame capture to the MCU's reads (P/H: find a source). If true, Motion Sync + LOCK
  already chains frames → reads → radio slots.

## 0. Hard rules

1. **Never open a device.** Host tools are tested only against `tests/fake_hid.py`.
2. **Label every claim** `V` / `P` / `H` / `U`.
3. **Stock files are not modified.**
4. **Measure before building.** No firmware change in this task until stage 2 has an answer.
5. Live sensor register writes from the host stay within what `poke-script` already does, and only on the
   user's instruction.

## 1. Work plan (in order; each stage ends with a gate)

### Stage 1: Motion Sync in the firmware

* Map the enable/disable sequence (`sub_E06FE2C` / `sub_E070490` in the architecture notes; re-locate on
  v01.09.02.05) and every sensor write it makes, per mode and script.
* Check the PAW3950 datasheet the user has (they will paste the relevant pages; do not save it in the repo)
  and public sources for page `0x0D` reg `0x48`.

**Gate F1:** the exact Motion Sync writes (V) and what is known about their meaning (P/H/U).

### Stage 2: measure frame slips (host tool, human runs it)

* Tool `ko1 cfg link --slips` (extend `ko1 cfg link`, which already watches every raw report; there is no
  separate `track` command, although `README_latency.md` mentions one):
  * constant-speed movement (a rig or a turntable; document a cheap setup)
  * per-report counts at a fixed DPI
* Detection: a slip shows as a periodic count step of about 1/N (N = frames per report, for example ±20 % at
  5). The step period gives the clock error e.
* Measurement matrix:
  * 4 kHz with `20k` and `16k`
  * 2 kHz with `20k`
  * Motion Sync on and off for each
* Analyser in `work/` with tests on synthetic data (known e, known N).

**Gate F2:** the tool and analyser, tested on synthetic data; the protocol written in `README_latency.md`.

### Stage 3: decide (after the human's runs)

* If Motion Sync on removes the slips with LOCK on: framesync exists. Document the recommended setting
  (fixed integer preset + Motion Sync + LOCK) per polling rate. Nothing to build.
* If slips remain: estimate e. Then decide whether a slow trim of the frame length is possible and safe:
  * the frame length moves only in 1.25 µs units of a 25–47.5 µs base
  * live page-06 writes may disturb tracking
  * there is no frame counter to close the loop

  Report; build only if a real error signal exists.
* Note the 8 kHz case separately: reads run at 115 µs against 125 µs slots, and LOCK does not cover it.

**Gate F3:** a written answer with the measurements.

## 2. Gates summary (record each in `out/framesync_report.md`)

| Gate | Passed when |
|---|---|
| F1 | Motion Sync writes mapped |
| F2 | slip measurement tool and analyser tested |
| F3 | decision with measurements |

## 3. Stop conditions

* No error signal for a closed loop exists, and Motion Sync does not lock frames: report the open-loop result
  (consistent count most of the time, periodic slips at the measured rate) and stop.
