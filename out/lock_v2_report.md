# Lock v2 report (plan/archive/tasks/AGENT_TASK_lock_v2.md)

| Gate | Status |
|---|---|
| L1 | **Partly.** Idle slot pattern read from the code (below); keep-alive cadence and the dongle's behaviour while idle stay H until a `stats` run on the mouse (`idle_slots`, `tx_attempts`, `acked` while still). |
| L2 | **Done** (below). |
| L3 | **Passed in emulation** (`ABLODLOCKDBTRACK`): 8751 reference-model cases (existing lock cases unchanged, idle cases added; found and fixed one signed-compare bug), closed loop with pauses of 4000-8000 slots at +-60..80 ppm, `ko1 patch` checks. Interrupt-injection timeline (test framework stage 3) still to do. |
| L4 | Measurement procedure below; not run. |

## L1: what the radio does while the mouse is still (V = code, H = inferred)

Radio slot state machine: RAM `0x23002950` (flash `0x0E0887AC`), slot-end handler `0x23002D10` (stats hook point).
`RSTATE = 0x2300B20E`: `+1` connected, `+2` radio active, `+0x186` slot state (4 frame sent / waiting, 8 acked / idle).

* **Slots keep running while idle (V):** the radio timer (`0x53028000`) ticks every slot (R/2 at every rate) as long as the
  link is up; `stats` counts these as `slot_ends`/`idle_slots`. Nothing in the state machine stops the timer when the
  queue is empty.
* **State 8 with nothing queued (V, `0x0E088910..0x0E08896C`):** if the TX-pending byte `0x2300B172` is 0 the handler
  returns at once: no frame, no exchange. With it set, counters `0x2300B1FE/B1FF/B396..B39D` (thresholds read from
  `0x2300B397/B398/B39D`) pace the next transmission; that is the keep-alive / retry pacing (H: the thresholds are the
  per-rate "window" values in `README_e2e_polling.md`'s table).
* **The 4-miss hop rule (V):** hops come from the same counters (`A954/A956/A958`, `0x0E0887D4..0x0E088824`).
* **Link quality (V):** the same function turns the window counters into the 0..100 figure at `0x2300B395` with float
  code (`0x0E0889B8` region), and sets the dirty flag `0x2300AACE` when it drops by more than 25.
* **Read timer while still (V, `README_latency.md`):** keeps ticking every R and reading the sensor; the lock does not
  touch it because it retimes only at a slot end where a frame was just built after a completed exchange
  (`stats_patch._lock_block`: `tst r6,#0x400` motion queued, state 8 -> 4).

**Consequence:** while still, no slot end has an exchange, so the current lock has no reference point and the read phase
drifts at (mouse clock - dongle clock) ppm until the next motion frame retimes it. The **radio timer itself is the
reference**: its slot ends follow the dongle's schedule (V: the mouse radio follows the receiver), they just are not
used.

## L2/L3: idle tracking, built as `ABLODLOCKDBTRACK` (V = emulation unless noted)

* **Rule** (`stats_patch._idle_block`): at a slot end with no motion queued, state 8 before and after (nothing sent), and
  the motion rule not applicable, take `rem = CC0 - c` (time to the pending read) and `t = (rem + lead) mod R/2`. A slot
  end should sit `lead` after a read, so the pending read is `t` too late (`t <= R/4`: shorten this period by `t`) or
  `R/2 - t` too early (lengthen). Dead band 4 us, nothing when a read is due within 16 us, nothing when `lead >= R/2`.
  One period only; the next is R again (existing restore rule). All previous safety rules stay (link up, fresh
  capture, rescue, no compare at or behind the count). The motion rule is untouched and still wins when a frame was
  just built.
* **Switch:** live byte `STATS+177`, `0` after power-up (so a fresh flash behaves exactly like `ABLODLOCKDB`):
  `ko1 cfg lock-track on|off`, `set lock-track on|off`, `get lock-track`; GET `0x96` `[7]` = `0xF9`/`0xF8` set, `0xF7`
  query. Idle retimes are counted in `STATS+126` (byte, wraps) for the checkers. Not saved: the saved-settings flag byte
  is full (bit 0 hyper-fps, bits 2..7 the frame-rate preset index).
* **RAM:** only bytes inside the proven stats block (`STATS+126`, `+177`); the checker's write guard enforces it.
* **Cave:** 698 of 808 bytes (copy1 body) and 698 of 812 (copy3 body); the other `ABLODLOCKDB` bytes are identical
  (the spec regenerates `ABLODLOCKDB` byte for byte). The dock-status patch `ABLODLOCKDBRX` puts its two functions in
  the copy3 tail, which this build now uses: the two cannot be combined yet (move them to the copy1 tail, 110 bytes free).
* **Radio-interrupt budget** (`work/scenarios/lock_budget.py`, instructions of the wrapper, stock ISR stubbed):

  | Situation | Instructions |
  |---|---|
  | link down | 44 |
  | lock off | 14 |
  | lock on, idle, track off (`ABLODLOCKDB`) | 93 |
  | motion retime (stock lock rule) | 113 |
  | track, idle, in phase / retime / retime with a 3-poll capture / read due < 16 us | 125 / 135 / 150 / 103 |

  So idle tracking adds about 40-55 instructions (well under 1 us) to every idle slot end, and only while the switch is
  on.
* **Closed loop** (`stats_patch.track_sim`): motion 600 slots, pause 4000-8000 slots (1-2 s), motion resumes. First
  frame after the pause, read->frame: lock-only 245 / 209 / 141 / 426 us (the clocks drifted), track 81 / 79 / 81 /
  46 us for leads 80 / 80 / 80 / 48. With `lead >= R/2` the lock stays off, as before.

**Not yet:** the interrupt-injection timeline and the hardware test (below).

## L4: test for the human

1. Flash `patched_ABLODLOCKDBTRACK.hex`; `ko1 cfg lock-status` (on, 80 us), `ko1 cfg lock-track` (off).
2. `ko1 cfg stats` needs the STATS build, which cannot be combined (no cave room); use `ko1 cfg link --rate 4000`
   (`README_e2e_polling.md`) while moving the mouse, stopping for 2-5 s, moving again, 50 times, with
   `lock-track off` and again with `lock-track on`.
3. Compare the late/bunched frames in the first 20 ms after each pause between the two runs. Expect fewer with `on`.
4. If anything misbehaves (cursor stalls after a pause, link drops), `ko1 cfg lock-track off` or a power cycle returns
   to `ABLODLOCKDB` behaviour.

## Dynamic lead: dropped

An adaptive lead (raise it when frames miss their slot, lower it slowly) was built and checked in emulation, then removed to make room
for the two-contact click modes (`README_click.md`). Its design, if it is ever wanted again, was: late frames show as
`c >= lead + R/4` at a motion build; two in a row raise the lead by 4 us, a trial every 2048 retimes lowers it. It is in git history
(`ABLODLOCKDBTRACKAUTO`), not in the tree.
