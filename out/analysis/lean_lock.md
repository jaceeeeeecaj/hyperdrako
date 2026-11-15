# Lean phase lock and the hot-path audit (2026-11-02)

Labels: **V** read in the code or run in emulation, **D** datasheet behaviour, **H** inferred, **U** unknown. Nothing here has run on the mouse yet.

## 1. The ledger was blind where it mattered

`work/hotpath_ledger.py` now runs every row at 4 kHz with the link up, on the rate set by the image's own set-period function, with a model of the read timer (count, `TASKS_CLEAR`, captures that land after `--lag` reads). Every row names the addresses it must reach. If it misses them, the row is marked `PATH NOT REACHED`. `tests/test_usb_phase.py::test_ledger_rows_reach_their_paths` holds this.

What the old ledger missed (V):

* **Read timer row:** stopped at the report divider (0 in the emulator), so it never reached the tick op. The click build runs its click core there at every read: +30, reported as +0.
* **Lock wrapper:** the old rows never ran its correction path (no divider, no rate, no capture).
* **Missing rows:** no idle slot end, no resend slot end, no button edge.
* **Dongle:** the dongle row ran a stock-format frame only, so every `abs` build showed +0. The dispatcher rows now show +15 for a delta frame and +37 for a totals frame. They also show the SOF hook in the USB interrupt: +8 (sof), +18 (servo).

New column `pre`: instructions run before the stock slot handler's first instruction. They delay the handler that has the frame-build deadline.

| context (4 kHz, link up) | stock | ABLODSDS | main (`ABLODLOCKDBTRACKCLICKRX`, flags 0xE0) | lean `ABLODSDSPLOCK` | lean + path |
|---|---|---|---|---|---|
| read timer interrupt | 143 | 143 | 173 | 143 | 143 |
| SPI end interrupt | 113 | 113 | 239 | 113 | 202 |
| sample to queue | 186 | 186 | 239 | 186 | 202 |
| motion sample: sum and send | 73 | 73 | 105 | 73 | 73 |
| slot end: build the frame | 299 | 299 | 427 (pre 35) | 361 (pre 13)* | 361 (pre 13)* |
| slot end: idle, mean of 130 | 146 | 146 | **270 (pre 34)** | **156 (pre 9)** | 156 (pre 9) |
| slot end: idle, worst of 130 | 146 | 146 | 274 | 203 (the full path) | 203 |
| slot end: no ACK, resend | 130 | 130 | 251 (pre 34) | 187 (pre 13)* | 187 (pre 13)* |
| button edge: left press | 129 | 129 | 229 | 129 | 129 |

\* These rows happened to land on the lean lock's full path, which runs once every 65 interrupts. Its fast path is the +9 of the idle mean.

Where the main build's extra work comes from (feature ladder, V):

* **lock:** +52 at the frame build, and +124 at every idle slot end. That is 8000 slot ends a second at 4 kHz, all from MRAM, with a slow-domain capture at each one. 34 of those instructions come before the stock handler.
* **db:** +4 at the slot end.
* **track:** its cost is inside the lock's idle path.
* **click:**
  * +30 at every read tick (the click core), and +100 at a button edge (WEDG, WDSP). Both are paid in stock click mode too.
  * The abs, path and set-down flag tests cost +32 on the motion path, and the WHDR/WRTX calls out to MRAM from the RAM slot-end handler cost +16.

## 2. The lean lock (`out/plock_patch.py`)

Design (V for the stock code, D for the timer):

* **Period moved to CC1.** The read timer's period moves from CC0 to CC1: SHORTS changes from COMPARE0_CLEAR to COMPARE1_CLEAR, and CC0 = period − lead. The read still fires on the COMPARE0 interrupt, `lead` before the wrap. With the lock off, CC0 = CC1, which behaves exactly like stock.
  * Only four functions reference the timer (literal scan, no `movt`): start `0x0E06C138`, stop `0x0E06C1E0`, set-period `0x0E06C240` and the read ISR. The start edit is same-size. The set-period body jumps to WPER.
  * The count can no longer run past the period. That removes the old lock's restore rule, its rescue rule and the stall hazard.
* **Phase held by `TASKS_CLEAR` alone.** The lock runs once every 65 radio-timer interrupts (`PLOCK_N` = 64), after the stock handler, at a real slot end with the link up. It corrects only when:
  * the count is within R/4 of the wrap (the slot end on the frame's side; the other one retries at the next interrupt);
  * the error is at least 4 µs.

  Idle and moving slots are handled alike, so idle tracking is no longer a separate feature.
* **Cost.** The other 64 interrupts cost 9 instructions, all before the stock handler, and nothing after it.
* **Settings.** The lead and on/off are live, using the commands `ko1 cfg` already sends (`lock on|off`, `lock-lead`). They are not saved: on and 80 µs at power-up. The lead must be ≤ R/2 − 8; above that the lock is inactive at that rate. 8 kHz (115 µs) and divided rates keep stock behaviour.
* **Counters.** `ko1 cfg plockstat` reads corrections, parity retries and capture faults.
* **Space.** The code goes in the copy1 body, retired with exactly the edits every lock build already uses. RAM: STATS + 176..189.

Checks (`plock_patch.py check`, also run by `ko1 patch` / `ko1 install` through the `plock` key in the spec):

* **WRAD against a reference model:** 3000 random cases over counter, slot-end event, link state, divider, period, count and capture lag, including captures that never land.
* **Set-period and start function:** set-period runs on 180 combinations of rate, divider, on/off and lead, against stock and a model. The start function's peripheral writes must equal stock's except SHORTS 1 → 2, CC1 0 → 1000 and no CC3 write.
* **Closed loop:** the real WRAD and set-period run on a timeline of the read timer against slot ends on a clock ±80 ppm off, with stray non-slot interrupts and capture lags of 0 and 2. The checks:
  * read-to-slot-end stays at lead ± 6 µs after settling;
  * read gaps stay within R ± 6 µs (≤ 2R while settling);
  * the full path runs on ≤ 2.5/64 of the interrupts (measured 2.5–3.5 %).
* **GET 0x96:** command replies, and their effect on CC0 and the lock period.
* **Write guard:** every RAM write outside STATS + 176..190, the ticks byte, the stack or the packet is a failure.
* **Ledger gate against ABLODSDS:** idle mean pre ≤ 10 and ≤ +12; the read, SPI end, motion and button rows +0; the full path between +30 and +90.
* **Mutations:** 8, each caught by a real check rather than a crash: counter not reloaded, no parity rule, no deadband, stock SHORTS, no lead, no period guard, no CC1, full path on every interrupt.
* **Generic checks:** `verify_patch` PASS. The spec and the build are bit-identical (`tests/test_plock.py`).

What emulation cannot show (U):

* **The timer's slow domain.** The capture and `TASKS_CLEAR` land after a sync delay. The model assumes a constant 0.5 µs and up to 2 extra polls. A variable delay shows up as lead jitter of the same size.
* **That COMPARE0 fires before a COMPARE1 clear on the real part (D).** The stock 8 kHz setting with CC0 = CC1 relies on the same thing.
* **Reference point.** The phase reference is the end of the stock handler, as in the old lock. A frame-build slot ends about 2–3 µs later than an idle one, which is inside the deadband.
* **Feel.** Plan/15, priority 1.

## 3. Runtime switches → build-time choices

| switch in the click build | hot-path cost of the switch | lean ladder |
|---|---|---|
| set-down smoothing (bit 7) | WSDS call in the scripts (mode change only) | **baked**: ABLODSDS immediates |
| path direct (bit 5) | flag test in WPTH | **baked**: `path` feature (WPTH without the flag test; wired keeps the thread) |
| idle tracking (bit 0) | the idle half of the lock wrapper | **merged** into plock |
| lock on/off, lead | flag + lead load at every slot end | **moved off the hot path**: the lead lives in CC0, so the slot end reads no setting |
| abs (bit 6) | WTOT/WSND/WHDR/WRTX tests: +32 motion, +16 slot end | **not in the lean ladder**: deltas as stock. ABSLITE (always-on, smaller than stock) exists but was rejected on feel, and needs RXABSLITE, which drops the dongle's SOF fix and servo |
| click modes (bits 1–4) | +30 every read tick, +100 per button edge, even in stock mode | **not in the lean ladder.** To do: a build-time fast/safe variant whose stock mode has no code at all |
| debounce presets, frame-rate presets (`db`), dock feed (`rx`) | +4 slot end (db); rx sends extra radio messages | **not in the lean ladder**: stock debounce, stock frame rates, no dock status |

## 4. On the mouse: what to ask, one flash at a time

1. **Flash `ko1 install mouse --mouse-features=fix-a,fix-b,lod,sds,plock,path`, dongle unchanged** (this build sends stock delta frames, so it pairs with the main dongle). Then:
   * Run `ko1 cfg plockstat --seconds 20` while moving.
     * **Corrections** should be about the drift: a few to a few tens a second. **0 with the lock on** means it is not engaging: link state, divider or rate.
     * **Faults > 0** means the capture or period assumption is wrong. Go back to the main build.
     * **Parity** retries are expected around a correction; many of them mean the phase is being thrown off.
   * Then A/B against the main build (same surface, port, battery range, three runs each side, order swapped): `ko1 e2e compare`, and feel.
2. **Only if (1) is at least as good, flash `ABLODSDSPLOCK` (no direct path)** against `lean`. This separates the path from the lock.
3. **If the plock build feels worse than the main build with clicks in stock mode,** the cause is among abs, db, frame-rate presets and the lock design. Test the cheapest first: `ko1 cfg set abs off` and `set path thread` on the main build.

## 5. First run on the mouse (2026-11-02)

`ko1 cfg plockstat`, 4 kHz (rate code 0x40), 10 s windows:

| lead | dongle servo | corrections/s | parity retries | capture faults |
|---|---|---|---|---|
| 100 µs | on | 421.6 | 4068 | 0 |
| 72 µs | on | 446.5 | 4448 | 0 |
| 72 µs | off | 406.3 | 3688 | 0 |

What this shows:

* **Interrupt rate (V).** The counter reloads at 64 after every full path, so ~420 corrections a second means ~27,000 radio-timer interrupts a second: 3–4 per slot end, not one. The fast path (+9) runs on each, so it costs about +30 per slot end. The legacy lock wraps the same interrupt and scales the same way.
* **Not the drift.** Drift alone would give a few to a few tens of corrections a second. Instead, nearly every accepted check finds the phase 4 µs or more off.
* **Not the dongle servo.** With the servo off the rate stays the same.
* **Cause still open (H).** The leading suspect is a fixed bias between the capture (where the lock measures) and the clear (where it acts) in the slow clock domain. The rival reading is a slot grid that moves for some other reason.
* **New diagnostic.** The plock builds now log the signed error of every accepted check (last, min, max; `ko1 cfg plockstat` prints it). A constant value is a bias; a spread is a moving grid.
* **Emulator issue found while adding the log.** Unicorn loses the IT-block state across repeated runs and skips the next instruction. The log uses branches for that reason.

## 6. Second run (2026-11-05): the dongle is out, the handler time is in

Same mouse build, dongle on `layout` only (stock radio core at 128 MHz: no SOF fix, no servo, no abs), lead 80 µs, 4 kHz, 20 s while moving:

* 373 corrections/s, 290 parity retries/s, 0 faults: the rate does not depend on anything the dongle's patches do (V).
* Accepted errors after the handler: −18..+1 µs, 62 % in −16..−9, against a learned offset of −6: most checks sit past the 4 µs deadband, always on the same side.
* At interrupt entry the same checks fall in two bins (−24..−17: 64 %, −16..−9: 36 %). The handler ran 4..15 µs.

So the after-handler error moves with the stock handler's own work (an 11 µs swing) and the lock corrects that. **Change (V in emulation):** the full path keeps the unclamped entry error (r7) and, when there is an entry capture and `P_REF` (STATS + 84) is 0, decides on it and learns the clear's offset from it (clear capture − entry capture). No entry capture: the after-handler count, as before. `P_REF` is live: GET 0x96 `0xF1` entry (the power-up default), `0xF0` after, `0xEF` query (3 bytes, [7] = 'R'); `ko1 cfg plockref entry|after|status`. Cost: the full path only (two more registers saved and the switch, a few instructions once per 65 interrupts; ledger worst idle slot end +158 against ABLODSDS, gate 170); the fast path is unchanged (idle mean pre 9, +14).

Checks added: the WRAD model takes the reference (random per case), a mutation that ignores it (`ref`), the GET commands, and a closed loop with 4..15 µs handler jitter and a 6 µs clear delay (`check_jitter`):

| reference | ppm | corrections/s | read → slot end |
|---|---|---|---|
| entry | −80 | 25.7 | 55.7..67.3 µs |
| entry | +60 | 14.3 | 59.5..71.4 µs |
| after | −80 | 48.6 | 59.0..69.8 µs |
| after | +60 | 57.1 | 59.3..71.2 µs |

**What this does not explain (U):** the simulated after-handler rate is ~50/s, not 373/s. Handler jitter is part of the hardware rate, not all of it. If entry on the mouse still shows hundreds a second, the entry error itself moves: interrupt latency (higher-priority interrupts in front of the radio timer) or a grid that really moves. The read also sits lead − (handler + delay) of the clear that placed it (55..71 µs for lead 80), as before: each correction re-rolls that by the handler time.

To run: flash `--mouse-features=fix-a,fix-b,lod,sds,plock,path`, then `ko1 cfg plockstat --seconds 20` (entry), `ko1 cfg plockref after`, plockstat again, `ko1 cfg plockref entry`.

## 7. Third run (2026-11-05): the gap is in the clear, and a build to prove it

`ko1 cfg plockstat`, entry build, 128 MHz, sensor IRQs at level 3, 10 s each:

| reference | corrections/s | learned offset | main bin | gap |
|---|---|---|---|---|
| entry | 413.8 | −11 µs | entry −24..−17 (87 %) | ≈ −9 µs |
| after | 400.7 | −3 µs | after −16..−9 (80 %) | ≈ −9 µs |

The measuring point does not matter; the gap is the same with both. The learned offset comes from the capture fired with the clear, so the clear seems to take effect ≈ 9 µs after that capture (slow-domain sync, H). Each next check reads ≈ 9 µs short, past the deadband: a correction at almost every full path (~415 full paths a second at 3–4 radio-timer interrupts per slot end). New since the first runs: 5–7 % tails at −64..−25 / +16..+47 µs (13 outliers skipped a second); suspect: `--irq-level 3` (untested).

**Diagnostic build (V in emulation).** `P_REF` is now the lock's mode, live (GET 0x96 `0xF1` entry, `0xF0` measure, `0xEE` learn, `0xEF` query with marker 'S'; `ko1 cfg plockref`):

* **entry**: as section 6, minus the `after` choice. The measurement is always the entry capture when there is one.
* **measure**: every check runs and logs, nothing is cleared. With `ko1 cfg plocktrace` (last / min / max every 0.1 s) it shows whether the grid holds still against the read timer.
* **learn**: after a clear, the first check that reaches the decision sets the expected error (and is not acted on). Any capture-to-clear delay cancels.
* **Post-clear histogram** (STATS + 0..31, was the after-handler histogram): the deviation of that first check, 2 µs bins −16..+15. Tight around −9: a constant gap.

Removed for room: the after-handler histogram, the handler-time min/max and the stale-event counter (all answered). The full module mix fits (copy1 774/808, copy3 790/812).

Closed loop with the hardware's numbers (handler 4..15 µs, clear capture 6 µs after the measurement, clear 9 µs after that capture, `check_modes`):

| mode | ppm, jumps | corrections/s | post-clear peak |
|---|---|---|---|
| entry | +60, none | 134.3 (every full path: one interrupt per slot here) | −10..−9 µs |
| learn | +60, none | 14.3 | −10..−9 µs |
| learn | −80, 5 % ±40 µs | 20.0 | −10..−9 µs |
| measure | both | 0 | — |

Mutations `pc` (flag never cleared), `learn` (learn ignored) and `ref` (measure ignored) are caught.

## 8. Fourth run (2026-11-05): a 0.2 % rate offset, and the frequency lock

`plocktrace --every 0.003` in measure mode (samples ~23.6 ms apart): wherever an interval does not wrap, last = min and max is the start, so the phase
falls monotonically, ~50 µs per sample after unwrapping by the 125 µs half slot: **~2.1 µs per ms, ~2100 ppm**, the slot grid fast against the read timer
(V on the mouse). That reinterprets sections 5–7: the "−6 µs post-clear gap" was mostly the drift over the ~2.4 ms between checks (2.1 × 2.4 ≈ 5 µs);
entry at ~415/s and learn at ~203/s were each at their ceiling (one correction per full path; learn spends every other one on learning). Whose clock is
off is open (H: the read timer runs from the system clock, which is not locked to the crystal; 2100 ppm is past a crystal and past USB's 500 ppm).

**Frequency lock (`out/plock_patch.py`, V in emulation):**

* The read timer counts 16 MHz ticks (PRESCALER 0, stock 4): CC0/CC1/periods ×16. With the lock off CC0 = CC1 = 16 × period, the same timing as stock.
* `P_F` (s16, 1/256 tick per period): every accepted check adds its deviation (clamped −16..+15 µs) << 3 (the integral); `P_DV` keeps the last
  non-outlier deviation (the proportional term, << 6, zeroed by a clear).
* The trim is applied at every full path whose count is ≥ 10 µs from CC0 (either side) and before CC1: CC1 = base + int(F + acc + DV << 6), CC0 = CC1 −
  lead, an 8-bit accumulator carrying the fraction (sigma-delta). A trim moves the registers by ≤ 4.3 µs, so the margin keeps a read from being skipped
  or repeated and CC1 from passing the count.
* The phase clear stays for what the trim leaves. Modes: entry (the lock), measure (no clears, trim frozen: shows the residual drift). `0xED` reads the
  trim; `ko1 cfg plockstat` prints it in ticks, µs and ppm.
* Room: set-period tail-calls WAPL instead of carrying a copy of it; the post-clear histogram is gone. The full mix fits (copy1 790/808, copy3 798/812).

Closed loop (`check_modes`: handler 4..15 µs, 3..4 interrupts per slot, clear capture 6 µs after the measurement, clear 2 µs after that):

| grid | jumps | corrections/s after 0.4 s | trim (want) |
|---|---|---|---|
| +2100 ppm | none | 0 | +8.5 ticks (+8.4) |
| −2100 ppm | none | 0 | −8.6 (−8.4) |
| +2100 ppm | 5 % | 2.5 | +8.7 (+8.4) |
| +300 ppm | 5 % | 2.5 | +1.2 (+1.2) |

Gains KI 3 / KP 6 chosen from a sweep over 4 kHz with 3..4 interrupts a slot (the mouse) and 1..2 kHz with one. Simulator fixes found on the way: a jump is
now a late or early interrupt (both captures and the clear move with it), not a wrong count; a compare fires once a period when the count reaches CC0 with
CC0 in place. In the one-interrupt-a-slot loop with 5 % jumps, two agreeing jumps pass the outlier rule and the clear lands with the jump, displacing the
phase for a couple of checks; those cases are gated at the jump size.

To run: flash, `ko1 cfg plockstat --seconds 10` (trim near ±8.5 ticks if the 2100 ppm holds, corrections a few per second), then `ko1 cfg plockref measure`
and `ko1 cfg plocktrace --seconds 2 --every 0.003` (with the trim frozen the phase should now barely move).

## 9. Fifth run (2026-11-05): the offset is the read timer's clock, and a command to fix it at the source

Frequency-lock build, 10 s windows: 52/s (mouse 128 MHz, stock-radio dongle, trim −7.25 ticks), 46/s (mouse 64 MHz, −8.84), 46/s (128 MHz, main dongle
with servo, −9.25). The trim does not follow the global clock setting or the dongle; the measure traces (trim frozen) all show a slow swing of ±20–40 µs
with a ~1 s period (±100 ppm) plus 30–60 µs spikes that snap back.

**FLL16M in the stock image (V, read):** device `fll16m` (`0x0E085108`), Nordic's driver with two options at `0x0E0864A8`: {20000 ppm, open loop} and
{30 ppm, bypass from HFXO}. Its mode is set through LRCCONF010 (`0x5301E000`, CLKCTRL[0].SRC at +0x444: 0 open loop, 2 bypass; TASKS_CLKSTART[0]); for
bypass the work handler first requests HFXO. **Nothing in the image requests fll16m** (one literal, in the device list), so it stays in open loop.
H: the read timer (global slow domain, `0x5F9A2000`) counts that 16 MHz; ±20000 ppm rated, ~2000 ppm and wandering seen.

**The command (V in emulation against stubbed driver entries):** GET 0x96 `0xEB` calls the driver's `request` (api +0x1C) on fll16m with a spec
{frequency 0, accuracy 30 ppm, precision 0} at STATS + 128 and a fresh spin-wait onoff client at STATS + 112 (the option resolver at `0x0E0818EC` maps
30 ppm to option 1, bypass); `0xEA` calls `cancel_or_release` (api +0x24) with the same spec and client; `0xEC` reads the state, the client's flags and
its result. Not at boot: only the command runs it; the code (WXTL) is appended in the tail, as the click build's. `ko1 cfg plockclk xtal|fll|status`.
HFXO stays on while it is held (battery). U: what the driver does on the mouse (the request path, the work handler, the HFXO hand-over) is not emulated;
a refused request is reported (`refused (err)`).

Expected if H holds: after `plockclk xtal` the trim drifts to ~0 over a second and the measure trace is flat apart from the spikes.

## 10. Sixth run (2026-11-05): the crystal fixes it; automatic request and deadband 8

`plockclk xtal`: trim −10.84 → −0.03 / +0.03 ticks (±8 ppm); measure trace flat within ±1 µs between discrete steps (+31 → −47, −48 → −60, −60 → −54 µs,
each held until the next) and single spikes. **The read timer counts FLL16M, and open loop was the 2000+ ppm (V).** In entry mode the phase holds at
−13 ± 1–2 µs; the ~40 clears/s that remained came from the 4 µs deadband: learned offset −14, readings −13 with 2–3 µs entry jitter, so −10/−11 hit it.

* **Deadband 8 µs.** The PI trim keeps the phase centred through the period; the clear is left for steps and agreeing spikes.
* **Automatic xtal.** The start-up sequence's one call of the radio's HFXO request (`0x0E06CDFA` → `0x0E06CBD8`) goes to WXON (the request, then fll16m
  at 30 ppm); the power-down path's one call of the HFXO release (`0x0E06B8FC` → `0x0E06CC24`) goes to WXOF (fll16m back first, then the release, as a tail
  call). HFXO is on for the same span as stock. The code is in the tail (`plockclk xtal` ran from there on the mouse). `plockclk` still switches it.
  Checked: the two sites call WXON / WXOF, against stubs (HFXO request / release called once, the driver request / release, P_XTL, return values kept);
  mutations `xacc`, `xauto`.

## 11. The clock fix on its own: mouse module `xtal`, dongle feature `xtal` (2026-11-05)

* **Mouse:** the automatic request moved out of plock into the module `xtal` (out/modbuild.py `Xtal`): WXON / WXOF at the start-up / power-down crystal
  calls, WXCO from plock when plock is in the build, its own otherwise. Its code is all in the tail, so alone it retires no sensor scripts. plock keeps
  `plockclk` (WXTL). Checked: `check_xtal_hooks` (both sites, stubs, the request's device / spec / client), mutations `xauto`, `xacc`.
* **Dongle:** the radio core has the same fll16m driver, never requested (one literal, the device list), and the same HFXO request function (the same 20
  bytes as the mouse's, `0x0E0B1F74`, one call at `0x0E0B20B6`); there is **no HFXO release** in the image (V). MAIN power-on (LRCCONF +0x490 bit 0) is
  requested only by the fll16m driver (`0x0E0B897A`), so nothing would clear it (V). Without RAM for a request record (dongle_ram.md), `out/xtal_patch.py`
  redirects the one call to a 54-byte stub behind the image end: the HFXO request, then (only on 0) POWERON |= 1, CLKCTRL[0].SRC = bypass,
  TASKS_CLKSTART[0] — the driver's own writes. Found by pattern; works on the stock core and every RX build (checked on stock, RXSERVO, RXFINE);
  refuses a core that already has it. `ko1 install dongle --dongle-features=...,xtal`.
* H to test: the dongle's SOF-sync timer counts the same open-loop clock, so the servo work in R3 (fine servo never held, ~9 level jumps/s) measured
  with a ruler ~0.2 % off and wandering.
