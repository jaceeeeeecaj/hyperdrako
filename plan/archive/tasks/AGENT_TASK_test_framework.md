# AGENT TASK: a persistent test framework for hyperdrako

You are working on the hyperdrako repo for the CRDRAKO KO-ONE mouse and its receiver (nRF54H20; images in
`official-firmware/`: mouse radio core `54H_mouse_Cpurad_App_v01.09.02.05.hex`, receiver
`54H_dongle_Cpuapp_App_v01.09.02.05.hex` and `54H_dongle_Cpurad_App_v01.09.02.05.hex`). The receiver is in
scope from now on (`AGENT_TASKS_NEXT.md`, decisions). Triage and the other tasks: `AGENT_TASKS_NEXT.md`.

## The request

> one of the main important goals is to figure out how to build out a better testing framework (in a style of
> claude code where the tools developed persist on the working directory, like work/, out/)

> what kind of sim tools or whatever can be built too like cheaply simulate say a run state with 100% to 99%
> or something

## What exists

* **Checkers:** `out/verify_patch.py` (independent patch verification), `out/lod_patch.py check`,
  `out/stats_patch.py check` (stats, lock, debounce, frame rate; RAM write guard `STRAY`/`Emu.guard`),
  `out/debounce_patch.py` (button model, fine-timer checks). Each sets up its own Unicorn instance, memory map,
  stubs and helpers.
* **Host tests:** `tests/test_ko1.py` with `tests/fake_hid.py` (simulated mouse and receiver).
* **Analysis scripts:** about 30 in `work/` (disassembly, call graph, constant propagation, write sites).
* **Gaps:**
  * duplicated emulator setup
  * mouse image only: nothing loads the receiver images
  * no model of kernel timers, work queues or threads: the sub-ms timer hitch on hardware was invisible
  * handlers run in isolation, never interleaved with an interrupt
  * no single command that rebuilds and checks everything
  * no hardware soak tooling (task 1 builds `ko1 soak`; this task makes it testable)

## 0. Hard rules

1. **Never open a device.** Host tools are tested only against `tests/fake_hid.py`.
2. **Label every claim** `V` / `P` / `H` / `U`.
3. **No behaviour change to shipped builds.** Refactoring a checker must leave every build's bytes and SHA-256
   unchanged (`out/SHA256SUMS`), and every existing check must still pass and still fail on the same broken
   inputs (keep or add negative tests).
4. **Persistent and rerunnable:** library code in `out/`, scenario scripts in `work/scenarios/`, results in
   `out/selftest/`, hardware logs in `work/logs/`. Each tool has a `--help` and one line in a new
   `README_testing.md`.
5. **Python only, offline:** `unicorn`, `capstone`, `keystone` as today; nothing that needs network at run
   time.

## 1. Work plan (in order; each stage ends with a gate)

### Stage 1: shared emulation harness (`out/emu_harness.py`)

* Image loader (hex → flash), RAM-code copy (`0x0E086AB4` → `0x23000C58`), memory map, stack setup.
* `call(fn, *args, ram=..., max_insns=...)` → return value, plus a log of:
  * RAM writes with PC
  * peripheral (MMIO) reads and writes, with programmable read values per register
  * calls to known functions (from the kernel API table, stage 2)
* Write guard: allowed ranges per build, from one definition shared with the checkers.
* Instruction budget per path, so "this hook adds at most N instructions to the radio interrupt" becomes a
  check.
* Port `stats_patch.py check` and `debounce_patch.py` checks onto it, one at a time, with identical results.
* **Image-agnostic:** the image, its base, its RAM-code copy ranges and its peripheral map come from a
  per-image profile (`out/emu_images/*.json`), so the same harness loads the mouse radio core and both
  receiver cores. The receiver profiles are filled in with task 3's stage 1.

**Gate T1:** all current checks pass on the harness; the negative tests still fail; build hashes unchanged.

### Stage 2: kernel API table (`out/analysis/kernel_api.json`)

* One table per image (mouse radio core, receiver app core, receiver radio core). Identify the Zephyr
  kernel functions, with address, name and argument meaning:
  * work submit / schedule / cancel (known: timeout start `0x0E07B788`, abort `0x0E082C9C`)
  * message queue put/get, semaphore give/take, sleep, uptime, spinlock or irq_lock helpers
  * fatal error and fault entry points
* Each entry carries its label and the evidence (call sites, struct layout).
* The harness can stub any entry: record the call and return a scripted value.

**Gate T2:** every entry is V or explicitly H; each stub is used by at least one scenario.

### Stage 3: scenario simulation (four levels)

1. **Path replay:** run a chain of real functions with scripted peripheral values; record the calls,
   writes and hand-offs. Example: the battery path at 100 % → 99 % (`AGENT_TASK_stability.md`, stage 2).
2. **One loop of a thread:** run one iteration (or N) of a thread's loop with sleep, queue get and semaphore
   take stubbed to return scripted items. Example: the battery thread for 50 samples; the sensor worker
   handling a DPI change across 6999.
3. **Event timeline with interrupt injection:**
   * a virtual clock and timeout queue drive the real handlers in scripted order: radio slot ends, GPIO
     edges, report timer ticks, ADC samples
   * while thread code runs, an interrupt handler fires at random instruction counts (seeded, repeatable)
   * invariants checked after every event:
     * no RAM write outside the allowed ranges
     * queue structures consistent
     * no timer compare written at or behind its count
     * no unhandled fault
   * Example: LOCK's radio-interrupt wrapper fired in the middle of the stock radio and motion code.

4. **Two-ended link (prepares tasks 6 and 7):** the mouse slot-end code and the receiver RX code run against each
   other through a modelled channel (loss, bursts, hops). Built once task 3 has mapped the receiver RX path.

Scenarios live in `work/scenarios/*.py`, each with a short docstring saying what it shows. Each scenario
writes a timeline or a pass/fail to `out/selftest/`.

**Gate T3:** at least the battery replay, one thread loop and one interrupt-injection timeline run, and a
seeded mutation (for example a deliberately wrong RAM write in a copy of a hook) is caught. Level 4 is its own
gate (T3b) after task 3's G1.

### Stage 4: differential fuzzing (`out/difffuzz.py`)

* For every hooked function in a build: random inputs (arguments, RAM state, peripheral values) within the
  domain the stock code accepts.
* Run stock and patched; compare return values, RAM writes (outside the hyperdrako block) and calls. With the
  feature off, they must be identical. With it on, only the documented differences are allowed.
* Seeds and failures are saved so a failure becomes a fixed regression case.

**Gate T4:** runs on all DB/LOCK/STATS builds with zero unexplained differences at a documented iteration
count.

### Stage 5: one command (`ko1 selftest`)

* Rebuild every profile (mouse and, once they exist, receiver) from the stock hex files and compare against
  `out/SHA256SUMS`.
* Run all checkers, scenarios, difffuzz (short mode by default, `--long` for a full run) and
  `tests/test_ko1.py`.
* Write `out/selftest/<date>.json` and `.md`: pass/fail per item, durations, seeds.

**Gate T5:** one command, clean run on the current tree, under 15 minutes in short mode.

### Stage 6: host-side replay

* Extend `tests/fake_hid.py` so it can replay a logged soak session (`work/logs/*.csv`): counters, battery,
  reboots, link drops.
* Tests for `ko1 soak summary` / `compare` (task 1) run against replays.

**Gate T6:** a replayed reboot and a replayed link drop are detected by the analyser in tests.

## 2. Not in scope (record why in `README_testing.md`)

* **Full-firmware boot emulation.** It needs models of many nRF54H20 peripherals plus the inter-core
  messaging with the application core. No ready-made nRF54H20 model is known for Renode or QEMU (U: check
  and note the result). Levels 1–3 cover most of the value.
* **Exact kernel timing.** The timeline uses a simple virtual clock. Real timing questions still need
  hardware runs and the counters.

## 3. Gates summary (record each in `out/selftest/README.md`)

| Gate | Passed when |
|---|---|
| T1 | harness carries all existing checks, hashes unchanged |
| T2 | kernel API table with evidence |
| T3 | three scenario levels run; a seeded bug is caught |
| T3b | two-ended link simulation runs (after task 3, G1) |
| T4 | differential fuzzing clean on all builds |
| T5 | `ko1 selftest` clean, short mode under 15 minutes |
| T6 | soak replays detected in tests |

## 4. Stop conditions

* A refactor changes any build's bytes: revert and report.
* An existing check cannot be reproduced on the harness: keep the old checker, report the difference.
