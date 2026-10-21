# Lock v2 report (AGENT_TASK_lock_v2.md)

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

**Not yet:** dynamic lead (`auto`), the interrupt-injection timeline, and the hardware test (below).

## L4: test for the human

1. Flash `patched_ABLODLOCKDBTRACK.hex`; `ko1 cfg lock-status` (on, 80 us), `ko1 cfg lock-track` (off).
2. `ko1 cfg stats` needs the STATS build, which cannot be combined (no cave room); use `ko1 cfg link --rate 4000`
   (`README_e2e_polling.md`) while moving the mouse, stopping for 2-5 s, moving again, 50 times, with
   `lock-track off` and again with `lock-track on`.
3. Compare the late/bunched frames in the first 20 ms after each pause between the two runs. Expect fewer with `on`.
4. If anything misbehaves (cursor stalls after a pause, link drops), `ko1 cfg lock-track off` or a power cycle returns
   to `ABLODLOCKDB` behaviour.

## Dynamic lead, built as `ABLODLOCKDBTRACKAUTO` (V = emulation unless noted)

Track fixes *when* the read is retimed (idle slot ends). The dynamic lead fixes *what it aims at*. This build is the one
to flash: **idle tracking and the dynamic lead are both on after every power-up** (see "Persistence" below).

* **Problem:** the lead has to cover the read-to-queue path (about 70-95 us, H: measured on the mouse in the first lock
  runs). Too short and the read misses its slot end: the report is queued after the frame is built and goes out one slot
  later. Before this build the lead was one hand-tuned number.
* **Signal (no new counters):** at a motion build the lock already has `c`, the time since the last read. On time,
  `c` is about the lead. When the read missed, the frame is built one slot later and `c` is about `lead + R/2`
  (`c - lead >= R/4` counts as late).
* **Rule** (`stats_patch._auto_update`): two late builds in a row raise the lead by 4 us (up to 116 us, below R/2 =
  125 us at 4 kHz). On every 2048th motion retime (the lock's own adjust counter), an on-time build lowers it by 4 us
  (down to 32 us): a trial that costs two late frames if it went too low, and is then corrected. One late build alone
  (a resend, the first frame after a pause) changes nothing, so one lost ACK cannot ratchet the lead up.
* **Start:** the first lead lookup after power-up copies the saved lead (`ko1 cfg lock-lead`, 80 us by default) into the
  auto lead. From then on the auto lead is used by the motion retime and by the idle tracking; the saved lead is only the
  starting point (and what the dock shows).
* **Persistence:** both switches are saved with the other mouse settings, like the debounce times and the lead. They live in
  bits 6 (tracking off) and 7 (dynamic lead off) of the saved lead byte (`0x2300677F`, the lead/4 is in bits 0-5), written by
  the firmware's own settings save, so a fresh image has both on and a power cycle keeps what you set. `ko1 cfg lock-track
  on|off` and `ko1 cfg lock-auto on|off` save at once; `ko1 cfg lock-lead N` keeps the bits and restarts the dynamic lead from
  the new lead. GET `0x96` `[7]`: `0xF9/0xF8` tracking on/off (reply 1/0), `0xF6/0xF5` dynamic lead on/off (reply 1/0), `0xF4`
  lead in use (0 = off or not started), `0xFA` lock status: `[6]` lock on, `[7]` saved lead in us, `[8]` switches (bit 0
  tracking off, bit 1 dynamic lead off, bit 2 always set in this build, which is how `ko1 cfg` knows it).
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

**Not yet:** dynamic lead (`auto`), the interrupt-injection timeline, and the hardware test (below).

## L4: test for the human

1. Flash `patched_ABLODLOCKDBTRACK.hex`; `ko1 cfg lock-status` (on, 80 us), `ko1 cfg lock-track` (off).
2. `ko1 cfg stats` needs the STATS build, which cannot be combined (no cave room); use `ko1 cfg link --rate 4000`
   (`README_e2e_polling.md`) while moving the mouse, stopping for 2-5 s, moving again, 50 times, with
   `lock-track off` and again with `lock-track on`.
3. Compare the late/bunched frames in the first 20 ms after each pause between the two runs. Expect fewer with `on`.
4. If anything misbehaves (cursor stalls after a pause, link drops), `ko1 cfg lock-track off` or a power cycle returns
   to `ABLODLOCKDB` behaviour.

## Dynamic lead, built as `ABLODLOCKDBTRACKAUTO` (V = emulation unless noted)

Track fixes *when* the read is retimed (idle slot ends). The dynamic lead fixes *what it aims at*. This build is the one
to flash: **idle tracking and the dynamic lead are both on after every power-up** (see "Persistence" below).

* **Problem:** the lead has to cover the read-to-queue path (about 70-95 us, H: measured on the mouse in the first lock
  runs). Too short and the read misses its slot end: the report is queued after the frame is built and goes out one slot
  later. Before this build the lead was one hand-tuned number.
* **Signal (no new counters):** at a motion build the lock already has `c`, the time since the last read. On time,
  `c` is about the lead. When the read missed, the frame is built one slot later and `c` is about `lead + R/2`
  (`c - lead >= R/4` counts as late).
* **Rule** (`stats_patch._auto_update`): two late builds in a row raise the lead by 4 us (up to 116 us, below R/2 =
  125 us at 4 kHz). On every 2048th motion retime (the lock's own adjust counter), an on-time build lowers it by 4 us
  (down to 32 us): a trial that costs two late frames if it went too low, and is then corrected. One late build alone
  (a resend, the first frame after a pause) changes nothing, so one lost ACK cannot ratchet the lead up.
* **Start:** the first lead lookup after power-up copies the saved lead (`ko1 cfg lock-lead`, 80 us by default) into the
  auto lead. From then on the auto lead is used by the motion retime and by the idle tracking; the saved lead is only the
  starting point (and what the dock shows).
* **Persistence:** the saved settings have no free bit, so the build does not save the two switches. It starts with both
  on instead (the live bytes are "off" flags, 0 after power-up). Switch live: `ko1 cfg lock-track on|off`,
  `ko1 cfg lock-auto on|off` (off until the next power-up). `ko1 cfg lock-lead N` restarts auto from the new saved lead.
  GET `0x96` `[7]`: `0xF9/0xF8/0xF7` track on/off/query (reply 1 = on), `0xF6/0xF5/0xF4` auto on (re-seeds from the saved
  lead) / off / query (reply = lead in use, 0 = off). A saved off state needs a flag bit and about 60 more cave bytes.
* **RAM:** `STATS+125` late flag, `+127` lead (0 = not started). They sit in the counters region, which a DB build without
  telemetry does not use; the radio wrapper reaches them through `r7` (saved and restored), which keeps their accesses short.
  The write guard enforces the block.
* **Cave:** copy1 750 of 808 bytes, copy3 784 of 812 (`WLIFT`, 16 bytes, moved to balance them; track alone used 698 + 698).
  The dock-feed functions (`rx_link_patch`) fit in what is left: `XS` (52 bytes, with the lead mask) fills the end of the copy1
  body exactly, `PD` (18 bytes) goes after the copy3 body. Their addresses are computed from the build.
* **Checks** (`stats_patch check`): 8160 reference-model cases (3 rates x 2 saved leads x 8 lead/off states x flag x retime
  count x 11 phases x build/idle: CC0, lead, flag, counters; a deliberately wrong model is caught), command cases
  (track and auto on/off/query, setting the saved lead), the older lock and track cases run with auto off, and a closed
  loop of 7 timelines with a configurable read-to-queue delay:

  | Rate | Start | Path | Result |
  |---|---|---|---|
  | 1 kHz | 80 | 100 | climbs to 100, 0.1 % late in the last third |
  | 2 kHz | 80 | 90 | 92, 0.1 % late |
  | 4 kHz | 80 | 100 | 100, 0.1 % late |
  | 1 kHz | 48 | 70 | 72, 0.1 % late |
  | 2 kHz | 80 | 40 | steps down to 60 within the run, 0 % late |
  | 4 kHz | 80 | 60 | 60, 0.7 % late |
  | 1 kHz | 80 | 160 | stops at the ceiling 116, every frame late (a path this slow cannot be covered by a lead; the fixed lead is just as late) |

* **Not proven:** the real read-to-queue path on the mouse (H until `read->frame` is measured with auto on), how often a
  lost ACK or a retry produces two late builds in a row (the model loses 1 % of ACKs), and the interrupt cost
  (`work/scenarios/lock_budget.py` was not rerun for this build).
* **Hardware check:** `ko1 cfg link --rate 1000` (or 2000/4000) while moving with `lock-auto on`, then
  `ko1 cfg get lock-auto`: the lead should settle just above the path delay. Compare with `lock-auto off` (the saved lead)
  and with `lock-track off`.
