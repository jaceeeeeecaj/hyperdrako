# AGENT TASK: instability near full battery (crash, hang, reset or link drop)

You are working on firmware for the **user's own mouse** (CRDRAKO KO-ONE, nRF54H20 radio core image
`54H_mouse_Cpurad_App_v01.09.02.05.hex`, wired `373E:006A`, bootloader `373E:B06A`). Triage and the
other tasks: `plan/archive/tasks/AGENT_TASKS_NEXT.md`.

## The report

> the mouse overall at the moment does work but when it's like at 100% and then depletes a little bit around
> like 90%-100% area it glitches and has occasional brown outs, no clue where it's coming from and whether or
> not this is caused by changes or the firmware itself is potentially unstable.

> even if I say brown outs it might be that firmware crashes or something

The goal is a cause, not a guess. In order:
1. Tell the event kinds apart: crash → reboot, watchdog reset, hang, link drop, receiver crash or reset, real
   undervoltage.
2. Decide how much is stock behaviour and how much hyperdrako adds. The user rates stock as **partially
   stable**, so stock is not a clean baseline: compare event **rates**, not presence.
3. Find where it happens.
4. Propose a fix if it is ours, or a workaround if it is stock.

You **never touch hardware**: the human flashes and runs everything.

## 0. Hard rules

1. **Never run** any `ko1_flash.py` or `ko1_cfg.py` command that opens a device. You may read, import and
   extend them, and test them only against `tests/fake_hid.py`.
2. **Label every claim** `V` / `P` / `H` / `U` (see `plan/archive/tasks/AGENT_TASKS_NEXT.md`). Never promote H to V without a
   test.
3. **Do not modify the stock files.** New builds are same-size edit specs in the `patch_spec_*.json` format,
   checked by the existing checkers plus your new checks.
4. **RAM:** any new RAM must be proven unused, every access to its containing structure enumerated. The block
   `0x2300B7A8..0x2300B866` is taken; `0x2300B867` is radio TX queue 3 and must never be written (two shipped
   builds broke the link by one byte there). Every RAM write by patch code is hooked and checked (`STRAY`,
   `Emu.guard` in `out/stats_patch.py`).
5. **No new work before the link is up** and nothing added to the radio interrupt or the sensor-read path.
6. **A crash-capture or debug build must not change behaviour** apart from recording. It is a diagnostic
   build, not a release: it does not go in the README's recommended table.
7. **Persistent tools:** every script you write lives in `work/` (analysis) or `out/` (checkers, builds) and
   is rerunnable. Logs from the human go to `work/logs/`.

## 1. Inputs

* Stock image: `official-firmware/54H_mouse_Cpurad_App_v01.09.02.05.hex` (SHA-256 in
  `out/stats_patch.py: STOCK_SHA`).
* Current builds: `out/patch_spec_*.json`; the user runs `ABLODLOCKDB` with the README's recommended config
  (`README.md`, "Recommended config").
* Known structure:
  * `CRDRAKO_54H_mouse_firmware_arch_analysis_en.md`: thread list (battery ADC thread, transport mode switch
    thread, keepalive, wake checks). Its addresses come partly from older versions: `sub_E05C5C8` is below
    the image base `0x0E067000`, so re-locate everything on v01.09.02.05.
  * `README_stats.md` and `out/stats_patch.py`: counters, the RAM block, the read/reset command.
  * `out/analysis/settings_store.md`: the save path (`0x0E0711A4`), factory reset, restart flag.
* Shared emulation pieces from `plan/archive/tasks/AGENT_TASK_test_framework.md` (stages 1–2) when they exist; until then, copy
  from `out/stats_patch.py`.

## 2. Hypotheses to test (start list; add your own)

| # | Hypothesis | Falsifying test |
|---|---|---|
| H1 | A battery level change runs something heavy or fragile (settings save / flash write, radio battery packet, sensor script replay, LED or power-mode change) | Path replay (stage 2): no such call on any level change |
| H2 | The level flaps at a step boundary near full (ADC noise, no hysteresis), so H1 runs many times | Path replay with noisy readings: no repeated changes |
| H3 | The cable → wireless switch after unplugging leaves something half-initialised | Path replay of the switch; A/B with "unplug at 100 %" vs "unplug at 95 %" |
| H4 | A hyperdrako hook faults or corrupts state under an input the checks never used | Differential fuzzing and interrupt injection (task 2); A/B on hardware |
| H5 | Charger / power hardware just off full (outside firmware) | Reset reason says power; rate independent of build |
| H6 | The receiver, not the mouse: it crashes, resets or drops the link when the mouse switches from the cable or reports battery changes | Host sees no USB re-enumeration and the mouse counters show no link loss at the event times; later, receiver counters (task 3) |

## 3. Work plan (in order; each stage ends with a gate)

### Stage 1: soak logger (host tool, no firmware change)

Build `ko1 soak` (in `ko1_cfg.py` or a new `ko1_soak.py`, wired into `ko1.py`):
* every N seconds (default 5): battery %, active profile and settings, and with a STATS build all counters
* reboot detection: counters or uptime going backwards, live-only settings back to defaults
* link-drop detection: receiver says the mouse is not connected, or battery % missing
* receiver reset detection: the receiver disappears from USB and re-enumerates (log both times); once task 3
  ships receiver counters, poll them too
* optional raw-report timing from `ko1 cfg link` (`README_e2e_polling.md`, already detects stalls): gaps
  above a threshold are logged with their time
* output: CSV plus a JSON event list in `work/logs/<date>_<build>_<label>.csv/.json`
* `ko1 soak summary FILE…` and `ko1 soak compare A B`: events per hour by kind, events per battery % band,
  gap histogram, with a confidence interval (Poisson) so "B has more events than A" is a stated
  probability, not an impression. Stock is partially stable, so the comparison is always rate against rate.
* tests against `tests/fake_hid.py`, including a replayed reboot and a replayed link drop

**Gate G1:** the logger and the analyser pass tests on the simulated device. The A/B protocol (section 4) is
written into `README_stats.md`.

### Stage 2: battery and transport paths in emulation

* Locate in v01.09.02.05 (V, with addresses):
  * the battery ADC thread
  * the ADC read and its conversion to mV and to %
  * the level-change path: everything called when the reported % changes
  * the transport mode switch (cable ↔ wireless)
* Build a **path replay** (`work/scenarios/battery_replay.py`, using the task-2 harness when available):
  * feed a scripted ADC series, from 4.20 V down to 4.00 V, with and without noise
  * run the real conversion and level-change code
  * record every call into kernel APIs (work submit, message queue put, semaphore give, timeouts), flash
    writes, radio queue puts, sensor writes and RAM writes
* Same for the unplug path.
* Output: a timeline per scenario in `out/analysis/battery_path.md`.

**Gate G2:** for each % step between 100 and 90, the list of what runs is known (V), and H1–H3 are each marked
confirmed or refuted.

### Stage 3: crash-capture build (`CRASH` feature, diagnostic)

* Hook the fault handlers (HardFault, MemManage, BusFault, UsageFault, SecureFault if routed) and the Zephyr
  fatal-error path.
* On entry, record into RAM that survives a reset:
  * PC, LR and xPSR from the stacked frame
  * CFSR, HFSR, MMFAR, BFAR
  * the current thread pointer
  * a boot counter and the reset reason register
* Prove it survives: find which RAM survives which reset types on this part (P, datasheet) and which RAM the
  image does not clear at boot (V). If none can be proven, store the record in a free flash page instead, and
  prove that page is unused.
* Readback: a hidden group 1 command in the existing `0x96` handler style; `ko1 cfg crash` prints it and
  `ko1 cfg crash clear` clears it.
* Checker: inject a fault in emulation (bad load, `udf`, stack overflow) and require the record to match.
  Every RAM write is guarded.
* Profile name suggestion: `ABLODLOCKDBCRASH`, built on `ABLODLOCKDB` so the user keeps their config.

**Gate G3:** the build passes `verify_patch`, `stats_patch check` and the fault-injection check.

### Stage 4: battery override (debug command, optional but cheap once stage 2 has the read site)

* A hidden command replaces the ADC reading with a value the host sets, until cleared or power-off.
* `ko1 cfg debug battery 4.15V` / `ko1 cfg debug battery off`.
* This turns a slow repro (discharge from full) into a fast one: step 100 → 99 → 100 on demand on the real
  mouse.
* Ship it in the same diagnostic build as stage 3.

**Gate G4:** in emulation, an override makes the stage-2 level-change path run exactly as with a real reading.

### Stage 5: analysis of the human's runs

* Read the logs and crash records from `work/logs/`.
* If the crash PC is in patch code: name the hook, reproduce the fault in emulation, fix, and add the case to
  the checker.
* If it is in stock code: name the function and the path that reached it, and propose a fix as a new patch
  (stock bugs are fair game) or a workaround (a guard in a hook, a setting to avoid).
* If the events are on the receiver side: hand over to task 3 (receiver map and counters) and tasks 6–7 (link) with the evidence.

**Gate G5:** a written cause with labels, and either a fix plus a regression check or a workaround.

## 4. Test plan for the human (put in `README_stats.md`)

1. Charge to 100 %, unplug and note the time.
2. Run `ko1 soak` from 100 % down to 85 %, under normal use or a scripted mouse-move load.
3. Repeat with the same profile and settings on:
   * **A:** stock or `AB`
   * **B:** `ABLODLOCKDB`
   * **C:** the crash-capture build (stage 3)

   Stock is partially stable, so one clean run proves nothing. Aim for the same total hours per build
   (`ko1 soak compare` says when the difference is significant).
4. After each glitch, note what it looked like (freeze, dongle % gone, reconnect). With build C, run
   `ko1 cfg crash`.
5. Send the `work/logs/` files.

## 5. Gates summary (record each in `out/stability_report.md`)

| Gate | Passed when |
|---|---|
| G1 | soak logger and analyser tested on the simulated device; A/B protocol documented |
| G2 | battery and transport paths mapped and replayed; H1–H3 decided |
| G3 | crash-capture build checked, including fault injection |
| G4 | battery override checked in emulation |
| G5 | cause found and fixed or worked around |

## 6. Stop conditions (report, do not proceed)

* No RAM or flash location that survives a reset can be proven safe: report, ship stage 1–2 only.
* The fault handlers cannot be hooked without touching code that runs before the link is up in a way stock
  does not: report.
* The cause is in hardware (H5 confirmed): report with the evidence. There is nothing to patch.
