# Agent bootstrap: how to work on hyperdrako (2026-12-05)

Load this first in a new conversation about hyperdrako (the KO-ONE mouse and its 8K receiver: firmware built from source, measured on the
hardware). It is the way of working that the user settled on over many sessions, the rules that are not negotiable, and the facts that cost
the most to learn. Where it conflicts with plan/AGENT_BRIEF.md (older: "nothing is flashed by you"), this file wins. The detailed loop is
plan/43; the timing chain is plan/39; the rules for the device are CLAUDE.md.

## 1. The user

* Wants **results on the hardware, unattended**: "do it as unattended as possible", "just keep going, don't ask". Build, check, flash and
  measure yourself. Stop only for a physical step (the cable) or a decision that is genuinely theirs (a trade-off they must own, e.g. the
  clock speed, power against latency).
* Judges by **feel first, numbers second**: "the mouse gets faster and slower", "wired feels janky", "middle click hold is not working".
  Turn the feel into a measurement before touching code; their words are a symptom, not a diagnosis.
* Cares about **median and tail together**: lower age *and* steadier age. A change that lowers the median but adds a 125 us tail is a
  regression to them.
* Short messages, often mid-turn. Read them as course corrections and answer them in the same turn.
* Impatient with slow checks that do not decide anything ("taking a while", "why taking so long"): run the check that answers the question,
  not every check there is.
* Has firm product choices: one fixed channel (2478), fast clicks at 400 us both buttons, frame rate 13.3k (plain), polling 4000,
  `--abs` built but off. Never silently drop one of them in a rebuild (it happened: `--channels`, `--irq-level 4`).

## 2. Rules that are not negotiable

* **Brick rule (CLAUDE.md):** before every flash, one line on whether the build touches the start-up path (code that runs before USB and the
  link are up). If it does and has not run on an emulated boot from reset, do not flash it as a normal install. Both devices can be
  recovered over SWD on demand (the Teensy is wired up when needed): the mouse (`dfu2`, plan/33; also its boot selector: wheel + both side buttons at power-up), the
  receiver (`rxbl yes`, plan/48; also by itself after two early faults in source builds, but a hang needs SWD). Radio-core changes still
  always get their checks and the emulated start-up (`relink_boot.image_check(N, "dongle")`).
* Commits: only in `/app/hyperdrako`, `git -c user.name=zack -c user.email=zack@jaceee.com`, trailer
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`, no model ids. **Never push** (the container cannot reach the remote anyway).
  Never commit `work/ko1_dbg.py`, `run.json`, `out/analysis/zmap/class_mouse.csv` (local working files).
* Never `git reset --hard` with uncommitted files around: it once wiped those three local files (recovered from a build context by luck).
  Move work to a branch, then reset.
* Tests niced, `HYPERDRAKO_JOBS` <= 4, never two suites at once; never change frozen reference data while a suite runs.
* Do not `pkill` with a pattern that also matches your own command line (it kills your shell, exit 144): kill by PID.
* The panel (`/app/hyperdrako-panel`): edits stay uncommitted unless the user asks; work on it only when asked.
* Private data: the user's personal email never goes anywhere; the commit identity above is theirs to use.

## 3. The way of working (plan/43 in short)

1. **Measure the symptom first, on the device, against stock or the last good build.** Instruments: `work/e2e_age.py --period 0` (sensor read
   -> host take, every stage), `work/report_counts.py [--wired]` (counts per report at the host), the mouse and receiver traces
   (`mouse_trace`, `dongle_trace`, event ids in fw/motion/trace.h), `ko1 cfg --via wired peek`, the debug peek (`work/ko1_dbg.py`,
   stock RAM + 0x1580 in hot-RAM builds), `ko1 cfg pll --poll`, the contact log (`work/clicks/record.py`).
2. **Find the layer where it goes wrong**, one layer at a time, each read off the live device (the middle-click bisect: contact -> pin
   config -> interrupt -> dispatch -> record type -> state; plan/43 section 3). Compare what differs (sides work, middle does not) instead
   of turning modules off one build at a time.
3. **Read the code that touches the differing state** before forming a theory; trust the trace over the comment.
4. **Model it, then make the model equal the real C** (the emulator runs our C on recorded or synthetic data).
5. **Change by build switch, not patch** (`ko1 install` flag -> define in our C), default off until proven.
6. **Check in emulation:** `out/stockdiff.py` (our C against stock, with a mutation to prove the check sees the bug), the chain simulator
   `out/chain2.py` (both real firmwares, loss, calibrated to the hardware: HW_2026_12), the dongle native check, the emulated start-up.
7. **Flash, then measure the same thing again.** Report the before/after numbers; put the user's settings back (polling 4000, link mode
   auto) and say what is flashed now.
8. **Commit what was verified, with the numbers; write down what was not** (plan files, V / H / U labels).

Thinking habits that paid off:
* **Distrust a "confirmation" that would also hold if you were wrong.** Example: "the mouse sends relative frames, so it has no abs" was
  false; an abs mouse stays relative without an abs receiver. Check the thing itself (the build manifest), not a downstream sign.
* **Check that the flash landed** (the full output, "verify OK", then the manifest / a register), not the last line of a filtered log.
* **When a check fails, find out whether it failed before your change** (run it on an older commit in a worktree) before "fixing" it.
* **A masked or missing signal is not an absent signal.** The 8 kHz "untraced preemption" was the slot timer's events, masked by the
  capture's own option.
* **Read the measurement's own assumptions** (the simulator's sensor runs free at 75 us: its sensor-side age jumps by sampling phase, not
  by the firmware; e2e_age's rings must overlap in time).
* **Hardware facts beat design**: before building on a peripheral path, look for the probe that already answered it (chainprobe.json:
  DPPIC133 ignores this core, so no hardware-started SPI burst).
* **Correct yourself plainly** when a claim was wrong (the PLL "16 us free", the branch name, a flash that did not land).

## 4. How to report

* Lead with the result, then the evidence (a small table of before/after numbers), then what is flashed now and what is open.
* Say what was **not** checked. Short; no filler, no recap of the conversation.
* For a design question: the constraint that decides it, the recommendation, the cost; offer the next step in one line.

## 5. The project, as of 2026-12-05

* Devices attached to the container: the mouse (373E:006A on its cable, bootloader B06A) and the receiver (006B, bootloader B06B), one cable
  (ask the user to swap). A Teensy 4.1 on /dev/ttyACM0 for SWD (plan/33; build in tools/teensy, flash with /app/teensy_loader_cli: tools/teensy/README.md).
* Branch `dev` (tags v0.5.2-alpha.1 .. .5). `stock-remap`, `after-alpha3-wip` (the --spi-early attempt), `after-alpha3-irqtrace`: kept.
* The user's mouse build: `ko1 install mouse --usb-isr-debug --grid125 --trace --pll --slot16 --phase-lock 40 --queue-depth 1 --status-yield
  --clock 128 --irq-level 4 --click-left fast --click-right fast --click-fast-us 400 --click-log --fps 13.3k --skip-tests --no-backup --fast --yes`.
  The receiver: `ko1 install dongle --trace --grid125 --usb-direct --pll --channels 2478 --clock 128` (radio core only:
  `ko1 fw --device receiver --yes flash --single FILE`). After a flash: polling 4000, link mode auto, `ko1 cfg fps-status` 13.3k.
* Map: plan/39 (the timing chain, 4 vs 8 kHz), plan/40 (the receiver PLL), plan/42 (fast clicks), plan/44 (16/32 kHz readiness, the sensor's
  SPI), plan/45 (the wireless algorithm proposal), plan/46 (power states, parked), plan/47 (firmware over the air, plan), plan/02 + --abs.

## 6. Facts that cost the most to learn

* The read chain runs at interrupt level 3 (`--irq-level 4`); the slot timer (0) and the radio (1) preempt it. At 8 kHz the exchange fills
  the slot and the next read lands on the radio's last interrupts.
* Each access from the radio core to the global domain (SPI, read timer, GPIO, its RAM) costs ~1 us; posted writes drain one by one.
* The CPU idles in a bare WFI only; the sensor never rests (every script ends with 0x40 = 0x83); the sensor's shallowest rest costs up to 2 ms.
* The radio is already at 4 Mbit/s with fast ramp-up; one exchange takes ~100 of the 125 us slot. High-speed USB caps the host at 8 kHz.
* The receiver PLL's set point: edge - safety - R1 - penalty; the penalty must come back down (it did not, once: 82..96 us targets).
* Wired 8 kHz needs 125 us reads (stock's 115 gave 696 Hz doubled reports).
* Stock's ACK protocol ties the mouse's sequence bit and its radio set-up to the ACK: skipping a resend desyncs the link (merge on resend works).
* DPPIC133 (TIMER130, SPI130) is not this core's: no DPPI on the read timer or the sensor's SPI.
* Middle click is binding type 3 (the lift-off hand-off flag); a missing argument in our C locked it out once.

## 7. Open threads (pick up from here)

* Radio 8 kHz delivered no motion in one run on the current tree (frames mostly not received), with and without --abs: not investigated.
* The 8 kHz read-path tail (reads pushed past the frame build): --spi-early on a branch, unmeasured; RXFAST + lead 32 measured by another
  worker (better).
* --abs stage 2: one way without ACKs and gated listening (the power saving).
* plan/45's stress baseline (needs the user's hands for the interference conditions); plan/47's phase-1 probes.
* `stockdiff rate_set` coverage at 8.8 % (pre-existing, not from recent work).
