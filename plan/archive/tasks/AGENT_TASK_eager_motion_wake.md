# AGENT TASK: eager motion wake (first report after a pause), mouse and dongle

Read first: `plan/AGENT_BRIEF.md`, `plan/15-hot-path-rules.md`, `plan/08-code-space-and-safety.md`, `plan/09-tooling-and-tests.md`, `FEATURES.md`, `out/modbuild.py`,
`AGENT_TASKS_NEXT.md` (the receiver safety gate, paired builds), `out/analysis/sensor_phase.md`, `out/analysis/mouse_flow.md`, `out/analysis/radio_window.md`,
`out/lock_v2_report.md` (L1: the radio while still), `out/analysis/lean_lock.md`, `out/analysis/dongle_flow.md`, `out/analysis/sof_servo.md`,
`out/analysis/abs_position.md`, `out/analysis/xhci_clock_sync.md`, `out/analysis/paw3950_datasheet_notes.md`.
Labels as everywhere: **V** verified in code or on hardware, **M** measured, **D** datasheet, **H** inferred (say why), **U** unknown. You never flash; the user does.

## What the user wants

When the mouse starts moving after a pause (a flick from rest, start-stop aiming), the first count should reach the host as early as possible.
Today the first motion waits for the next read tick (up to one read period, 250 us at 4 kHz), then for the lock's lead to the radio slot,
then for the slot. The request: read on the sensor's MOTION signal instead of the tick, **send at once, off the slot grid if that is what it
takes**, and fall back into the normal phase-locked schedule.

**Decision (user, 2026-11-07): a full-stack change (mouse and dongle) is in scope if the mouse alone cannot deliver the gain.** It is built
as a matched pair under the receiver safety gate.

Rules that are not up for discussion:

* **No synthetic motion.** The PAW3950 only exposes Delta_X/Y for completed frames; there is no half frame to read (D). No interpolation,
  no prediction, no splitting of counts. The sum of reported motion equals the sum read from the sensor.
* **No grid moves.** An eager read or an eager frame must not move the mouse's read timer, the mouse's slot grid or the dongle's slot grid.
  After the transition the next regular read and the next regular frame land exactly where they would have without the eager one.
* **Steady state unchanged.** Once motion is flowing, nothing here runs (with Motion Sync off the pin stays low while moving, so there are no
  further edges).
* **Fallback both ways.** A new mouse with a stock (or older) dongle never sends off-grid. A new dongle with a stock mouse behaves as stock.

## What already exists (start here, do not re-invent)

### Mouse

* **The read path (V, `mouse_flow.md`).** Read timer `0x5F9A2000` (1 MHz, IRQ 418, hardware level 7) -> `paw_tick_op` `0x0E07CC84` ->
  `spi_burst` `0x0E06BF3C` (EasyDMA, starts and returns) -> SPI end IRQ 421 (level 7) -> decode op `0x0E07CA04` (sample at `0x2300A966`)
  -> motion callback `0x0E0705F8` -> `send` `0x0E084EA0` into radio TX queue 2 (`0x2300B73D`, `+1` = empty flag). With `path direct` the
  decode op calls the callback itself (`WPTH`); on the thread path a second decode before the thread runs **overwrites the single sample**
  (counts can be lost). Read + decode is about 30 us median (M, LAT build, stage A); read tick to callback done 46 us mean on the direct
  path (M).
* **The schedule (V).** The lean lock (`plock`) puts the read period on CC1 and the read on CC0 = period - lead; it tracks while idle. The
  slot grid (Timer020 `0x53028000`, IRQ 40, level 0) follows the dongle. Frames are built at the slot (`0x0E088B6C` -> builder
  `0x0E088A20`); TXEN and the receive window come from Timer020 compares through DPPI channels 0..4 (`radio_window.md`). **Today the mouse
  transmits only in its slot.** At 4 kHz the slot is 125 us with 2 slots per report; the second slot's meaning (retry) is H (`sof_servo.md`).
* **While still (V, `lock_v2_report.md` L1).** Slots keep running, the read timer keeps reading, the link keeps hopping (4 slots without an
  exchange, idle slots included). In slot state 8 with the TX-pending byte `0x2300B172` set, the counters `0x2300B1FE/B1FF/B396..B39D`
  pace the next transmission (H: keep-alive / retry pacing). **Whether that pacing delays the first motion frame after a pause is U.**
* **Sensor rest (V by `ko1 cfg peek 0x40` = `0x83`, meaning D).** Rest disabled, no sensor wake-up delay. Only re-check that every mode
  script (and `fix-a`/`fix-b`) keeps bit 7 set.
* **The MOTION pin (U, `sensor_phase.md` 2A).** No stock code path uses it. The one candidate is **P2.03** (button record 4, on a GPIOTE
  channel, no entry in the button table): H, from elimination only. The test needs no new firmware (`ABLODLOCKDBPINLOG`,
  `ko1 cfg pinlog`). With Motion Sync off the pin is low whenever the delta registers are non-zero and clears on the read (D); one count
  pulls it. There is no threshold register. Register 0x5C bit 7 is its polarity.
* **The button GPIOTE (V, `button_path.md`).** Edge handlers `0x23001058` / `0x23001130`, GPIOTE `0x5F930000`, IRQ 308 (H). A MOTION
  edge on P2.03 would share that interrupt with the buttons.

### Dongle (radio core, `Cpurad`)

* **Receive path (V, `dongle_flow.md`).** RADIO end -> radio interrupt -> EGU020 triggered in software -> IRQ 37 `rx_put_isr` (`0x0E0C4B88`)
  -> dispatcher `0x0E0C49F0` (header: `type = hdr & 7`, bit 3 = totals in the abs build, sequence nibble `hdr >> 4`) -> `hid_msg_consumer`
  -> `report_submit`. When USB is idle the report is submitted as soon as it is built; the dwc2 thread arms the endpoint. **There is no
  `phi_usb_commit` gate** (`xhci_clock_sync.md`: proposed, rejected). An early frame is therefore passed on at once; the USB side needs no
  fast path.
* **The dongle grid is anchored on every frame (V, `sof_servo.md`).** The radio interrupt **clears TIMER020 at the ADDRESS event** and runs
  the next slot as `period - 19`. The SOF servo measures `t = CC4 + CC5` (slot boundary to frame end) for its phase `d`. **An off-grid
  frame handled like a regular one would re-anchor the dongle's grid to it and feed a false `d` to the servo.** It must be recognised and
  kept out of both.
* **Duplicates (U, `abs_position.md`).** No compare on the sequence nibble was found in the dispatcher; where retries are dropped is U.
* **Absolute positions (`abs` module, dongle `abs`).** With totals a repeated frame gives delta 0 and a lost frame is covered by the next
  one. Layer B does not depend on it: the dongle's copy-drop rule (design item 4) keeps deltas exact.
* **Space.** The dongle tail behind the image end (`0x0E0C8010..`, proven executable by RXHOOK0/RXABS) has about 4 KiB, partly used by
  `abs`, `sof`, `servo`, `fine`. Never put new dongle RAM in the ring-queue area.

## The design, in two layers

**Layer A, mouse only: the eager read.** The MOTION edge starts the read at once; the frame goes out in the next slot. This can only help
when the edge lands just after a read tick and the eager read still makes the slot that tick fed. The window is about the lead minus
the eager read's time, a fraction of the read period (H, the model decides). It is also the base layer B builds on.

**Layer B, both ends: the eager frame.** It is the full saving: up to the whole wait for the slot.

1. **Dongle listens between slots.** While the link is up and the dongle's slot has no exchange in progress, its radio stays in RX on the
   **current** channel instead of being disabled between slots. The dongle runs on USB power, so this costs no battery (H). Whether the
   stock dongle already listens there, and how its receive window is opened (DPPI, shortcuts), is U and is the first thing to map.
2. **Mouse sends at once.** When the eager read is done, the mouse transmits the motion frame at once on the current channel (CPU-started
   TXEN, fast ramp-up), **without ACK**, unless the next regular slot is closer than a guard time (then the slot carries it as usual).
   Never while the link is searching, hopping or not connected, and never inside the dongle's own slot exchange window.
3. **Marked frame.** The dongle clears TIMER020 at EVENTS_ADDRESS, before any payload byte exists (V, `out/analysis/eager_wake.md`
   section 3), so a payload bit is too late. The mark is a **second logical radio address**: the mouse sends the eager frame on it, and
   the dongle tests RXMATCH first thing at ADDRESS (H: valid at ADDRESS on the 54H20 still needs a hardware test). On a marked frame the
   dongle **skips the capture, the TIMER020 clear, the CC3 write, the servo's `t`/`d` evaluation, the link and miss counters and the ACK**,
   and dispatches the motion as normal.
4. **Count conservation.** The frame stays pending on the mouse (`B1F4`): the next regular slot sends the same buffer again. The dongle
   drops the first regular frame after a marked one if it is byte-identical. That is exact because the mouse always sends that copy next,
   so **layer B does not need `abs`** (stage 1 finding). With `abs` the copy gives delta 0 anyway; check both selections.
5. **Capability.** The new dongle advertises the feature (a bit in the ACK payload or the status the mouse already reads). The mouse sends
   off-grid only after seeing it on the current link, and forgets it on any reconnect.

The rival explanation, the stock keep-alive pacing after a pause, is **ruled out** (stage 1, V and emulation): a frame built at a state-8
slot start goes out in that slot unless all three TX queues stay backlogged. The first-count delay is the read tick plus the lead.

**Stage 1 status (2026-11-07):** `out/analysis/eager_wake.md`, `work/eager_wake_model.py`, `tests/test_eager_wake.py`. At 4 kHz the model
gives stock 205 us mean (data ready to TXEN), layer A 111, layer B 81 with a 90 us guard and no gain over A with a guard of 125 us or more.
**E0 result (2026-11-09, pin scan, M): MOTION is P0.09** (`out/analysis/eager_wake.md` section 10: 255+ changes in every moving run, 0 when
idle; the stock sleep/wake check at `0x0E06B6C0` reads it active-low). Gate E0 passed; layer A is unblocked. **Stage 2 built (2026-11-09):** module `eager-wake` in `out/modbuild.py`, checks and mutations pass
(`out/analysis/eager_wake.md` sections 11, 12); next is stage 4 on hardware.
Earlier (2026-11-07, pinlog, M): MOTION is not on P2.03 nor on any of the 12 button-record pins. The pin path (layer A, and the
layer B built on it) is blocked unless a PCB trace finds the pin. Pinless alternative F (`out/analysis/eager_wake.md` section 8): read the
sensor once per slot while idle, 4 kHz 205 -> 142 us mean in the model, mouse only. Still open: the lock and the "other" slot, the guard
time, RXMATCH at ADDRESS, the dongle's state between idle slots.

## Hard rules

1. Never flash, never open a device. The user flashes and measures.
2. **Receiver safety gate** (`AGENT_TASKS_NEXT.md`): backup with `dump`, the pair `patched_RXLAYOUT_APP.hex` + the patched Cpurad, a
   proven recovery path. Mouse and dongle builds are versioned as a pair. Dongle thread priorities do not change.
3. Hot path (plan/15): nothing new on the read tick, SPI end, slot end or radio paths in steady motion, at either end. Cost is allowed on
   the rest -> motion transition and on the dongle's handling of a marked frame, stated in `MODULES[...].cost` and held by ledger gates
   (`work/hotpath_ledger.py`, with new rows: idle -> motion on the mouse, marked frame on the dongle). The dongle's check of the mark
   is the one test added to every received frame: count it and keep it to a few instructions.
4. Modules in `out/modbuild.py` (mouse) and the dongle feature set, independent of other modules except the stated `needs` (`path` if the
   module relies on the direct call). Default off until the user has judged it on feel.
5. Wired USB mode stays stock at both ends. Radio limits stay stock: same channels, same TX power.
6. Start-up code in the stock caves; code first run on motion or on a marked frame may go in the tail.
7. Use branches, not IT blocks, in patch code. Every tail branch lands on a label (Keystone `cbz`).
8. Must not interfere with lift-off, `anti-slam` or the button edges that share the GPIOTE interrupt.

## Stages and gates

### Stage 0: hardware facts (user, no new firmware)

* The P2.03 test from `sensor_phase.md` (pinlog while moving, then still).
* A `stats` run while still and on the first motion (`idle_slots`, `tx_attempts`, `acked`): does the first frame after a pause go out in
  the first slot after it is queued?
* Receiver gate status: backup present, recovery shown.

**Gate E0:** the MOTION pin is known (V). If it is not, stop both layers and report; the pacing question continues on its own.

### Stage 1: read-only analysis and model

Notes in `out/analysis/eager_wake.md`, model in `work/eager_wake_model.py`, symbols in `work/fwir_symbols_*.txt`.

Mouse:
* Decode the keep-alive pacing in state 8 (`0x0E088910..0x0E08896C` and its counters): slots between a queued first frame and its
  transmission after a pause, per rate. Reference model, checked against the real code in emulation.
* P2.03's GPIOTE channel today, and how to give it a falling-edge event without touching the button channels.
* The radio between slots: its state (disabled, RX, TX idle), what the DPPI channels 0..4 do there, how the CPU can start a TX outside
  the Timer020 path without leaving the slot state machine (`0x0E088B6C`, `0x0E087CB4`) in a wrong state, the ramp-up mode in use, and
  where the current channel is held.

Dongle:
* The radio interrupt and the receive window: when RX is open, what disables it, whether a frame between slots is received today.
* The ADDRESS-event path that clears TIMER020 and the servo's `t` capture: the exact instructions a marked frame must skip.
* Where retries and duplicates are dropped (closes the U above), and which link and miss counters a frame updates.
* A free header bit or type for the mark that a stock dongle ignores, and a free bit for the capability in the ACK or status payload.
* The hop state while idle: how both ends agree on the current channel between slots.

Model: onset uniform over the read period, sensor frame time, read and callback times (M values), lead, slot layout per rate, mouse TX
ramp and air time, dongle dispatch, the 125 us host poll. Mean and p99 delay of the first count for: stock; the pacing fix; layer A;
layer B; 8 kHz without either. Also layer B with the eager frame lost (it falls back to the slot).

**Gate E1:** the user picks from the model: the pacing fix, layer A, layer B (A + B), or nothing. Layer B needs a written answer for every
U in the dongle list above; any one left U blocks it.

### Stage 2: mouse layer A, module `eager-wake`

* **Arming.** After an idle window (`eager-wake.idle=N` read periods with a (0,0) sample, flash-time option, default 8), arm a falling-edge
  event on the MOTION pin. Disarm on the first edge. The periodic reads never stop, so a missed or late edge costs only the gain.
* **On the edge.** Start the same `spi_burst` through the same decode op and the direct-path callback. One read in flight at a time: the
  edge handler and `paw_tick_op` agree through one flag or the SPIM's own state. `paw_tick_op` aborts after **two** refused starts
  (`spi_abort`, up to 100 us busy-wait, V): an eager read must never cause a refused start, or must not count toward that limit. Prove it.
* **Phase.** The read timer and Timer020 are not touched. If the eager read is still in flight at the next tick, that tick behaves as a
  refused start (counts stay in the sensor, D).
* **Thread path.** Either `needs` `path` (direct call) or the module handles the decode itself. Decide in writing.

### Stage 3: layer B, the pair (only if E1 chose it)

* Dongle: the mark test at the earliest point of the radio interrupt; the skip of the grid clear, the servo capture and the counters; the
  receive window kept open between slots; the capability bit; the copy-drop rule. A module of the dongle feature set.
* Mouse: `eager-wake.offgrid` (flash-time option of the module): the capability check, the guard time to the next slot,
  the CPU-started TX of the marked frame on the second address without ACK, the frame left pending for its slot.

### Checks (plan/09), for every stage that is built

On the real code in Unicorn, against a reference model:

* **Conservation:** random motion traces and edge times, gap lengths from 0 to several read periods: the dongle's reported sum equals the
  sensor's sum, per axis. For layer B also with the eager frame lost, duplicated and arriving after the regular frame.
* **Races (mouse):** the edge before, during and after a regular read's SPI transfer; the edge interrupt preempted by the slot timer and
  radio interrupts (`emu_harness.py` injection). No write to queue 2 except through `send`; no lost or doubled sample.
* **Grids:** the mouse's read timer CC0/CC1 and Timer020 registers, and the dongle's TIMER020 and servo state (`d`, CC4/CC5, the
  correction byte), are bit-identical with and without the eager frame across the transition. A regular frame after the eager one
  re-anchors the dongle exactly as stock.
* **Fallbacks:** new mouse + stock dongle: no off-grid TX ever (layer A only). Stock mouse + new dongle: every frame handled as stock.
  New pair with the link searching, hopping or reconnecting: no off-grid TX.
* **Steady state:** zero added instructions per read, per slot end and per regular received frame beyond the counted mark test (ledger).
* **Lift-off and buttons:** the button edge handlers see the same calls with and without the module (`anti_slam_probe.py` pattern).
* Mutations, each caught by a check, not a crash: a doubled sample; two reads in flight; the read timer retimed from the eager read; the
  dongle grid cleared on a marked frame; the servo fed by a marked frame; off-grid TX without the capability bit.
* The two-ended link where the harness supports it (`out/dongle_emu.py`, `out/rx_e2e.py`): eager frame, then regular frames, with
  random loss.
* Registry and catalogue: `MODULES`, `ko1_features.MOUSE` and the dongle list, `feature_catalog.py` (status experimental, cost, options,
  needs, notes), `tests/test_modbuild.py` (alone, with `plock`, `path`, `abs`, the full selection), then
  `python feature_catalog.py --write`.

**Gate E2:** all checks pass; the ledger shows +0 in steady motion at both ends apart from the stated mark test.

### Stage 4: hardware (user)

One change per flash, from the user's current selection: layer A alone first; then the pair. At least three runs a side, order swapped,
same surface, port, rate and battery range (plan/15).

* `ko1 e2e`, `ko1 cfg link` and the servo status (`fine watch` / `rxservo`) in steady motion must not change.
* While still with the pair: the dongle's grid and the servo's `d` must not move on eager frames.
* First-motion latency needs a common clock (plan/15): the user's camera or sensor rig with a reference mouse, on flicks from rest. Feel
  decides before numbers. Report counts and rig figures, not impressions.

## Out of scope

* Interpolation, prediction or any sub-frame count splitting.
* Motion Sync, the sensor frame rate (`fps-fixed`), the lock's lead, the read rate, the slot period.
* Channel set and TX power changes, and any change to the hop strategy (`AGENT_TASK_wireless_link.md` owns it).

## Definition of done

* E0 and E1 answered with evidence labels; the model and its tests in `work/` and `tests/`.
* For what was built: the modules, their checks, mutations and ledger gates pass; `tests/test_modbuild.py` and
  `tests/test_feature_catalog.py` pass.
* The report says what was verified, what was not, which pair to flash, and what the user must measure next. Do not claim a latency gain:
  emulation cannot show one.
