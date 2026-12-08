# 43 -- the unattended tightening loop (methodology, 2026-12-04)

How the firmware was tightened in the plan/41..42 sessions with the agent building, flashing and measuring on its own, and the user's hands
needed only for what hands are needed for. Written down so the next session (or another agent) can run the same loop.

## 0. Roles

* **The agent:** builds, checks in emulation, flashes both devices over the cable, reads the device back (debug peek, trace ring, contact
  log), compares against a model, commits. It does not hand install commands back to the user, and does not ask before acting.
* **The user:** the things that need hands or a judgement: pressing buttons in a guided test, moving the mouse, swapping the one shared
  cable between mouse and dongle, saying how it feels ("400 on both is fine, keep it"), and real decisions (which trade-off to keep).
* **Stops:** a cable swap, a decision only the user can make, or a permission denial. A denial is never worked around.

## 1. Ground rules (in force on every iteration)

* **Brick rule** (CLAUDE.md): before every flash, one line on whether the build touches the start-up path (code that runs before USB and the
  link are up). If it does and has not run on an emulated boot from reset, it is not flashed as a normal install.
* **Recovery known before flashing:** a build that fails after USB is up is reflashed from the bootloader (`ko1 fw --yes flash FILE`, the
  previous good hex); a mouse that never reaches USB: the boot selector (wheel + both side buttons at power-up) or SWD (the Teensy, plan/33).
  The receiver: SWD on demand (`rxbl yes`, plan/48) and, in source builds, its own boot-loop exit; its radio core changes still get the emulated boot.
* **Fixed install flags**, so builds differ only in what is being tested: `--clock 128 --irq-level 4 --skip-tests --no-backup --yes`
  (receiver builds also `--channels 2478`), plus the user's own switch set (`--usb-isr-debug --grid125 --trace --pll --slot16 --phase-lock 40
  --queue-depth 1 --status-yield --click-left fast --click-right fast --click-fast-us 400`).
* **Leave the device as the user had it:** a test build (a module left out, a measurement flag, polling at 8000, link mode forced) is
  replaced by the user's build when the test is done, and the settings are put back. Say what is flashed now.
* **Tests:** niced, `HYPERDRAKO_JOBS` <= 4, one suite at a time; never change frozen reference data while a suite runs (that run is void).
* **Commits:** only in `hyperdrako/`, as the repository's author, never pushed; measurement scratch (`work/ko1_dbg.py`, `run.json`, large
  CSVs) is never committed.

## 2. The loop

Every change, small or large, went round the same loop:

1. **Observe on the device first, and against stock.** Reproduce the symptom with an instrument, not from memory: `work/clicks/buttons_watch.py`
   (the host's input events next to the firmware's pressed mask, button engine state and the port pins), the contact log, the trace ring,
   `e2e_age`. Where the question is "did we break it": the same instrument on the official firmware (`--pc-only`, stock has no debug peek).
2. **Write the model.** What the change should do, as code that runs on recorded data (`work/clicks/fastsim.py` for the click filter:
   press / release / veto per read tick). Numbers from the recordings set the parameters (the longest top-contact opening without a press,
   650 us, gave 625 us for zero touch misclicks).
3. **Make the model and the real C agree.** The real C runs on the same recordings in the emulator (`work/clicks/replay_c.py`: the built
   click core called at every read tick). The model is only trusted once it equals the C press for press; after that the model answers
   "what if 400 us" in seconds, and the C answers it the same way.
4. **Change by build-time switch, not by patch.** A flag of `ko1 install` -> a module option -> a define in our C (`--click-fast-us-left 400` ->
   `click-core.fast-us.left` -> `CK_FUS0`). The reference data the checks compare against is frozen (`src/native_v5.json`: every click-mode
   pair; `src/patched_refs.json.gz`: every toggle combination), so a check is an exact comparison, not a re-derivation.
5. **Check in emulation:**
   * `out/stockdiff.py mouse --only NAME`: our C for a stock function against the stock function, the same random state through both,
     every call each makes compared (target and argument registers), RAM compared after. 1500 trials per function.
   * **The mutation check:** `--mut 'OLD=>NEW'` puts a known bug back and the check must fail. A check that cannot see the bug it is meant
     to catch is fixed before it is believed (see 4.1).
   * `work/native_check.py` (the module's C against its frozen reference), the chain simulator with a dongle that matches the build (pll /
     grid125), and for start-up code the emulated boot from reset.
6. **State the brick line, flash, confirm.** `verify OK` and the running version read back; the device enumerates; the user's settings
   are still there.
7. **Measure on the device, against the prediction.** Debug peeks of the firmware's own state (stock RAM is moved by 0x1580 in the hot-RAM
   builds: peek the stock address + 0x1580, else zeros), the contact log over the cable (over the receiver it is ~1 read/s and overflows),
   the trace ring. Prediction and measurement must agree; e.g. on the device the logger showed presses = model, taps / rest = no change,
   26 slams vetoed by anti-slam.
8. **One guided test from the user when hands are needed.** Start the recorder first, then ask for exactly one sequence with a reference:
   "one LEFT click, then the button you are checking, press / hold / release". The reference proves the instrument and the host path work, so
   a missing event means the firmware, not the tool.
9. **Commit what was verified, write down what was not.** The commit says what was checked and how; open findings go to the plan file
   (V verified / H inferred / U unknown). Then put the user's build back (rule above).

## 3. Bisecting a regression (worked example: middle click, 2026-12-04)

Symptom: middle click never reached the host on our build; stock reported it; the sides and the wheel worked. Work down the path one
layer at a time, each layer read off the live device, until the layer where stock's behaviour and ours part:

| layer | read | result |
|---|---|---|
| contact | the port's IN register while the user presses | P2.05 toggles: the switch is fine |
| pin set-up | PIN_CNF of every pin of the port (SENSE level, a pin holding DETECT high) | only P2.05 armed, at the right level |
| interrupt | GPIOTE channels, INTEN, IRQ 105 enable / priority / pending | as expected |
| dispatch | the pin-key records the port handler matches (`gpio_dispatch`) | 0x45 (P2.05) -> the single-pin record -> `btn_sense`, like the sides |
| record type | the record bytes | middle's binding is type **3**: the only one through `btn_sense`'s hand-off branch |
| hand-off state | 0x230083E0 (flag), 0x230083D4 (slots) | flag set at idle, slot 1: every middle edge sets middle's lockout and returns |

Who sets and clears the flag: the lift-off thread sets it; stock's debounce timer clears it with `atomic_set(0x230083E0, 0)`. Ours called it
with one argument: r1 left over (the pin level), so after the first lift-off middle stayed locked out. Fixed in dfab56a.

What made it fast: (a) "the sides work, middle does not" narrows to what differs between their records, not to the whole button path;
(b) reading the replaced code that touches the differing state, not toggling modules off one build at a time (that was tried first:
`--without debounce-fixed` cost a flash and a user test and said nothing).

## 4. Lessons (each cost a flash, a boot loop or a wrong conclusion once)

1. **A stub that compares only r0 hides a missing argument.** stockdiff's stub for the atomic set in btn_timer compared r0 alone, so the
   call without its value passed 1500 trials. Every stub compares every argument register the callee reads; the mutation check proves it.
2. **Initialised data in our C lands on stock's RAM** (`.cdata`, a relinker bug, open): the first contact-log build boot-looped on it.
   Zero-initialised state only until the relinker is fixed; the start-up check did not see it either.
3. **"Equivalent" substitutions must be proven, not assumed:** replacing a click mode by "stock" also changed the pair veto, ownership and
   PIN_CNF. Freeze every combination instead.
4. **A test build's chain simulation needs the matching dongle** (pll / grid125 builds against a stock dongle fail for the wrong reason).
5. **Tools:** `pkill` patterns that match the agent's own shell kill it (stop by PID); peeks without the RAM shift read zeros; the receiver
   is too slow for the contact log; measure with the cable.
6. **Leave no experiment behind:** a polling rate or link mode left changed after a measurement made the user chase a "faster / slower"
   feel that the measurement had caused.

## 5. Open

* The relinker's `.cdata` placement (4.2).
* PLL: the target backs off to 80..84 us (a 16 us penalty after ~0.35 % missed polls).
* `e2e_age`'s 8 kHz stream mode joins no samples (the tool).
* A cursor-follow sampler (dot to dot, 3..5 samples per stride), requested, not started.
* The browser half of the panel's new build switches is not exercised in a browser here (no browser in this container): the service and
  its tests are.
