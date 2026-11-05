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
