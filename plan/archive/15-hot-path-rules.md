# 15. Building features for latency and consistency (2026-11-01)

What the phase-alignment work taught, as rules. Give this to every agent with `plan/AGENT_BRIEF.md`. Labels: V code, M measured, D datasheet, H inferred, U unknown.

## Priorities, in order
1. Feel on the user's hardware. It can reject a build whose numbers look better (ABSLITE passed every gate and felt towed on a string).
2. Tail and loss rate.
3. Size of the hot path, and position age.
4. Mean latency.

## Hot-path rules
* The hot path must not grow. Prefer changes that remove work. Anything else needs a measured reason.
* Map every context a change touches first: read timer, SPI end, motion callback, slot end, radio, dongle dispatcher, USB.
* Most urgent contexts first: slot end and radio have deadlines. Never add a call out to MRAM there.
* Order of preference:
  1. Change a constant or an immediate (a sensor script runs on a mode change, not per report).
  2. Reuse a value the code already holds (the stock sums can be the totals).
  3. Same-size in-place edit, with no new call.
  4. Code in the RAM block.
  5. Code in the MRAM tail, and only off the deadline paths.
* Prefer always-on over a runtime setting when the setting is the only reason for extra code: each flag test sits on the path forever. Exception: a change that alters behaviour on the air and is not yet proven defaults off.
* A patch must not depend on another patch by accident. If the code does not need it, the build ladder must not either.
* Peripheral access on slow-domain timers is not free, and a read straight after a capture task can return the old value (README_latency.md). Wait for the capture.

## Measure the right thing
* Run `work/hotpath_ledger.py` on every change, against stock and against the last build. It counts executed instructions per context, split into RAM, MRAM and peripheral access.
* The ledger (2026-11-02) runs at 4 kHz with the link up and the rate set by the image's own set-period function; every row names addresses it must reach and says `PATH NOT REACHED` otherwise. `pre` counts what runs before the stock slot handler. The idle slot end is a mean over 130 slots (a rate-limited path shows in the mean, its worst case in `worst`). Dongle rows: radio interrupt, SOF callback, the USB SOF branch, the dispatcher for a delta and a totals frame.
* The ledger is necessary, not sufficient. It counts instructions, not time, and stubbed kernel calls count nothing. It says nothing about how old a position is.
* Check that each ledger row really ran the path: inspect its output. The first frame row built an empty frame, and the SPI row reported a false +0.
* `ko1 e2e` measures regularity only. It cannot see absolute latency, or a steady backlog.
* No common clock means no latency number. For that, use a camera or sensor rig, with a reference mouse.
* Keep what a tool cannot see in view: position age, for one, has no gate yet.

## Evidence
* Recompute from raw data before building on a summary. Three readings in the results note did not survive it.
* Compare with the right baseline. A gain against free run is not a gain against what is already shipped.
* A model that fits is a hypothesis. Name the rival reading and the test that separates them.
* An assumption listed as U must stay visible in the model. The `t <= 51` assumption was marked U, then built into the simulation and checker, and it failed on hardware.
* A partial fit is not a cause. 59 % of jumps fitting the blind +50 turned out to be coincidence.
* If a fix fails twice, stop fixing and build a diagnostic that separates the causes.
* Every status field should answer a question: `age` and `stale_pct` proved a diagnosis in one run.
* Look at time series, not only summaries: the raw trace showed the hold working, then being thrown off.

## Emulation
* Emulation proves logic, not timing. It cannot show thread lag, slow-domain reads or feel. Two versions that passed emulation failed on hardware.
* Do not reuse a checker's assumption as its proof. The scenario must include the case that can fail, such as late frames.
* Every patch still needs a checker on the real code, a reference model, a mutation check and a write guard, scaled to its risk. A one-byte value change needs the verifier and the ledger, no more.
* Keystone encodes an out-of-range `cbz` without a word: every tail branch must land on a label.
* Use `ko1 features build` to prove a selection, and run the code path the user will run. `--raw` crashed on a shadowed import that a unit call never reached.

## Hardware loop
* Test the cheapest thing first: settings, then existing builds, then a new build.
* One change per flash. Ask for a flash only with a stated question and what each answer would mean.
* Start from stock, add one thing at a time, and let feel and the ledger judge each.
* A/B: same mouse, surface, port, clock and battery range, at least three runs a side, order swapped. Compare like with like.
* A run that fails its own validity check (`slow` with too few bursts) is not evidence.
* Keep the goal in sight. A mechanism is only worth fixing while it still serves consistency: stop when the remaining room is small.

## Dropped or open
* Fine servo: never held on hardware, off by default. Cause of the jumps is U.
* ABSLITE: smaller on the mouse, +33 instructions on the dongle, rejected on feel. Cause is U. Position age is the first suspect.
* ABLODSDS: A, B, LOD and the set-down value, hot path +0 against stock. Not yet judged on feel.
* Main build audit (out/analysis/lean_lock.md): the lock adds +124 to every idle slot end (34 before the stock handler), the click core +30 to every read tick and +100 to a button edge in stock click mode too. The old ledger reported +0 or +72 for these.
* Modules (out/modbuild.py): fix-a, fix-b, lod, sds, debounce (fixed), fps (fixed), plock, path, abs, click-core, anti-slam, any subset, independently checked; the fixed ones are +0 on every ledger row. The live settings, the old lock and rx are still the old generator's.
* abs module (out/abs_patch.py, plan/02): same-size edits only; motion send -5, frame build +0, slot end +0. Not flashed. The dongle keeps its baseline across a mouse reset (open, plan/02).
* Lean lock `ABLODSDSPLOCK[PATH]` (`ko1 install mouse --mouse-features=fix-a,fix-b,lod,sds,plock,path`; the `--build lean` name was dropped): period on CC1, phase by TASKS_CLEAR once per 65 interrupts, idle tracking merged; +9 per slot end. Passes emulation, closed loop, mutations. Not flashed, not judged on feel.
* anti-slam (module, `out/analysis/anti_slam.md`, `work/anti_slam_probe.py`): the stock firmware already locks every button out for 28 ms after a landing (the lift-off thread, 0x0E068A52; Speed Click's timer path makes the same decisions); click-core bypasses it. The module makes the window an option (+0) and, with click-core, holds a press that starts while lifted or inside the window (+10 on a press change, +2 on a release, counted in its check); only a lift of `anti-slam.minlift` (5 ms) arms the window, so lift-flag flutter does not. Emulation only; the defaults have no slam measurement yet (stage 3, the pin-logger test in the note).
