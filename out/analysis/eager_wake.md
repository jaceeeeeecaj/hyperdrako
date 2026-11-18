# Eager motion wake, stage 1: what the stock code does, and what each layer would gain (2026-11-07)

Stage 1 of `AGENT_TASK_eager_motion_wake.md`. Read-only: nothing here changes behaviour. Labels: **V** read in the code (and, where marked,
run on the real code in Unicorn), **M** measured on hardware, **D** datasheet, **H** inferred, **U** unknown.
Tools: `work/eager_wake_model.py` (delay model), `tests/test_eager_wake.py` (model checks plus the stock facts below on the real code).

## Summary

| Question | Answer | Label |
|---|---|---|
| Does the stock keep-alive pacing hold back the first motion frame after a pause? | **No.** A frame built at a state-8 slot start goes out in that slot unless all three TX queues are still backlogged | V (code, emulation) |
| Where does the first-count delay come from, then? | The read tick (up to one read period) plus the lock's lead, both on the mouse | V (structure), model |
| Layer A (eager read, normal slot), 4 kHz | mean 205 -> 111 us, p99 328 -> 177 us, data ready to TXEN | H (model) |
| Layer B (eager frame, off-grid), 4 kHz | 111 -> 81 us mean with a 90 us guard; **no gain at 4 or 8 kHz if the guard is 125 us or more** | H (model; the guard is U) |
| Can the dongle tell an eager frame from a regular one before it re-anchors its grid? | **Not from the payload.** It clears its slot timer at EVENTS_ADDRESS, before any payload byte exists. A second logical radio address (RXMATCH) is the candidate | V (clear, emulation), H (RXMATCH) |
| What happens to the dongle's grid if an unmarked off-grid frame arrives? | Its timer is cleared at the address and the next slot is set to `2 x period - 19` (`period - 19` only when the address came at CC4 17..21) | V (emulation) |
| MOTION pin | **Not P2.03, and none of the 12 button-record pins** (pinlog on the user's mouse, 2026-11-07: 5.7 s of motion, no clicks, zero changes; P2.03 steady high, so its input is connected) | M |
| Without a pin | Poll the sensor once per slot while idle (section 8): 4 kHz 205 -> 142 us mean, p99 328 -> 204 | H (model) |

**Recommendation:** layer A carries most of the gain at the user's rate (4 kHz) and is mouse-only. Build it after the P2.03 test (gate E0).
Decide on layer B after layer A has been felt on hardware and the guard time is known. At 4 kHz, B adds at most ~30 us mean over A, for
a protocol change at both ends. At 1 and 2 kHz B is worth much more (below).

## 1. The stock pacing does not delay the first frame (V)

Slot start / TX function `0x0E088B6C` (runs in RAM at `0x23002D10`), state 8 branch `0x0E088C38`:

1. `B39C` (`0x2300B39C`) counts slots since the last transmission.
2. If no frame is pending (`B1F4 = 0`), the builder `0x0E088A20` builds one from the TX queues. If it built one (returns 1): `B1F4 = 1`, then
   `count(q)` (`0x0E0893E8`, queue `0x2300B4E9 + q * 0x12A`, queue 2 = `0x2300B73D`) for q = 0, 1, 2: **if any count is 0, `B1F5 = 1`**.
3. The frame is held back (`0x0E088C86..0x0E088CA2`) only while `B39C < B39D` **and** `B1F5 = 0` **and** `B200 = 0`. Otherwise the pending frame
   goes out now (`0x0E088CA6`: DPPI CHENSET channels 1 and 4, PACKETPTR, state 4).

So the first motion frame after a pause leaves in the slot where it is built. Only when all three queues stay backlogged after a build is a
frame paced to every `B39D` slots: a congestion rule, not an idle one. With no frame, the idle path (`0x0E088DBE`) disables the radio
(RADIO `+0x10`), clears DPPI channels 0, 2, 3 and sets `B172 = 1`. That is the `B172` the slot-end handler then paces keep-alives with
(`0x0E088910..`).
Emulation (`test_first_frame_goes_in_its_slot`, `test_backlog_is_paced`, `test_no_frame_no_tx`): real slot start, builder stubbed to
"built" / "nothing"; every queue combination with an empty queue sends at once; all backlogged waits until `B39C` reaches `B39D`.

**Consequence:** the "rival explanation" of the task is ruled out. Between a pause and the first frame there is nothing but the read tick
and the lead. The lead exists to cover the read path (tick -> callback done 30..59 us, M).

## 2. Model (`work/eager_wake_model.py`)

Data ready (sensor frame complete; MOTION falls at the same moment, D) to the TXEN of the frame that carries it. Everything after TXEN is
the same for all three cases. Reads every R, slots every S (rate table in `sof_servo.md`, V), slot boundaries at `lead + k * S` on the read
grid (plock CC0 = period - lead, lead 80 us default, capped at R/2 - 8, V). A queued entry leaves at the first slot start after it is queued
(section 1). P = read start to queued, triangular 30..62 us, mean 46 (M range, H shape). A: read at the edge + 2 us. B: TX at once (+3 us)
unless the next slot is within the guard (ramp + air + margin, U).

`python3 work/eager_wake_model.py` (200k onsets, guard 90 us), us, mean / p50 / p99:

| Rate | R | S | lead | stock | A eager read | B eager frame | B off-grid |
|---|---|---|---|---|---|---|---|
| 1000 | 1000 | 500 | 80 | 580 / 580 / 1070 | 298 / 299 / 544 | 58 / 53 / 134 | 82 % |
| 2000 | 500 | 250 | 80 | 330 / 330 / 575 | 173 / 173 / 298 | 66 / 55 / 139 | 64 % |
| 4000 | 250 | 125 | 80 | 205 / 205 / 328 | 111 / 110 / 177 | 81 / 75 / 142 | 28 % |
| 8000 | 125 | 125 | 54 | 131 / 125 / 292 | 110 / 110 / 177 | 81 / 75 / 142 | 28 % |

At 4 kHz, guard 50 us: B 60 / 55 / 102. Guard 125 us or more: B = A (never off-grid). **The guard decides B at 4 and 8 kHz.** It needs
the radio's ramp-up mode and time on the 54H20, the frame's air time and the dongle's turnaround (U).

Why A gains so much at 4 kHz: there are two slots per read (S = R/2, V), and a queued entry takes the next one, so an eager read waits at
most one slot instead of one read period plus the lead. At 8 kHz S = R, and A only removes the lead's excess over P.

What the model does not see: feel; position age after the first count (unchanged: steady motion is untouched); the host poll (adds the same
0..125 us to every case); the lock's behaviour when a frame leaves in the "other" slot (check below).

## 3. Dongle: the grid is cleared at the address (V)

Radio interrupt `0x230019D8` (flash `0x0E0C56F4`), state `[0x23006E18 + 0x189]`:

* **EVENTS_ADDRESS (`RADIO + 0x20C`) in state 6:** TIMER020 `TASKS_CAPTURE[4]` (`+0x50`), then **`TASKS_CLEAR` (`+0x0C`)** at
  `0x23001A66..68`, unconditionally. Then CC4 (time since the previous clear) decides: if CC4 < period, CC3 = (CC4 in 17..21 ? period :
  2 x period) - 19 and CC2 = CC3 - 20. If CC4 >= period (second slot), a late path (`0x23001A9C..`) that can STOP and restart the
  receive.
* Period and 2 x period are `0x2300801A` / `0x23008018` (u16, set by `link_set_rate` `0x23001700`, V).
* Emulated (`test_dongle_clears_its_grid_at_address`): CC4 = 16, 17, 20, 21, 22, 60, 124. Capture and clear come first every time; CC3
  as above.

**Consequences for layer B:**
1. Any frame whose address the dongle hears in state 6 re-anchors its grid, and an off-time one pushes the next expected boundary to
   2 x period - 19. An unmarked eager frame would therefore move the dongle's grid. It would also feed the servo a `t` measured from
   the eager frame (the regular frame after it too: two bad samples in a row trip the two-hit hysteresis, and the correction byte moves the
   **mouse's** grid; H from `sof_servo.md`).
2. **The mark must be known at EVENTS_ADDRESS.** A payload bit is read only at END, after the clear. The candidate is a **second logical
   address**: the radio reports which address matched in RXMATCH (D, nRF RADIO), and the dongle already compares RXMATCH with an
   expected value at END (`0x23001AEC`, against `0x23008417`, V). The eager frame goes out on TXADDRESS = the second address; the dongle
   enables it in RXADDRESSES and tests RXMATCH first thing at ADDRESS, skipping the capture, the clear and the CC3 write. Whether RXMATCH
   is valid at ADDRESS on this radio is H (D for earlier nRF radios); emulation cannot show it.
3. The dongle answers a received frame with an ACK carrying its downlink (the `0xAA` correction, which repeats until taken, and queued
   data, which may not, U). The mouse does not listen after an eager frame, so the dongle must not ACK it, or must ACK with an empty
   payload.
4. Whether the dongle is in state 6 (receiving) between slots while the mouse is idle is still U. The CC4 >= period path shows the receive
   window can span more than one slot (V), which points to yes (H).

## 4. Mouse radio between slots (V, partial)

In an idle slot (no frame) the slot start disables the radio (`RADIO + 0x10` = 1, `0x0E088E12`), clears DPPI channels 0, 2, 3 and sets
CC0 / CC4 for the next slot (`0x0E088DF8..0x0E088E38`). So between idle slots the radio is disabled and the slot's DPPI paths are off. A
CPU-started TX there does not collide with an armed DPPI task, as long as it ends before the next slot's channels are set (H). Not done
yet: the ramp-up mode in use (RADIO `MODECNF0`), the time from TXEN to READY, how the slot code's state (`RSTATE + 0x186`, `B1F4`) must look
after an eager TX, and where the current channel is held.

## 5. Count conservation

* **Layer A (V for the mechanism, D for the sensor):** the eager read and the next regular read both go through the same `spi_burst` and
  decode. The sensor clears its deltas on each read, so the two samples sum to the motion. The thread path can overwrite the single sample
  `0x2300A966` (`mouse_flow.md`), so layer A must run on the direct path (`path`) or handle its own decode.
* **Layer B, without `abs`:** the eager frame and the slot's copy of it are byte-identical (same buffer: the slot sends the pending frame
  `B1F4`). A dongle rule "drop the first regular frame after a marked one if it is byte-identical" is exact, because the mouse always sends
  that copy next. It does not depend on the dongle's retry filter (still U). **So layer B does not need `abs`**, which the task file assumed.
  With `abs`, a repeat gives delta 0 by itself.

## 6. Open items before stage 2 (layer A)

* **P2.03 test (user, gate E0).** Nothing else blocks layer A.
* **The lock and the "other" slot.** At 4 kHz an eager entry can leave in the slot the regular read does not feed. Check that `plock` (and
  the legacy `lock`, which retimes after a motion frame) does not take that frame as a phase reference. Emulate with `plock_patch.py`'s
  closed loop and an inserted eager frame.
* **GPIOTE on P2.03:** channel, polarity and what its edges reach today (generic handlers `0x23001058` / `0x23001130`).

## 7. Open items before layer B

Guard time (radio ramp mode, air time, dongle turnaround); RXMATCH at ADDRESS on the 54H20 (needs a hardware test: a diagnostic dongle build
that logs RXMATCH at ADDRESS); dongle state between slots while idle; the dongle's ACK after a marked frame; the capability bit in the ACK
or status payload; channel agreement between slots.

## Side finding

`out/emu_images/dock_rad.json` maps the dongle RAM code from `0x0E0C44AC`, while `dongle_flow.md`, `sof_servo.md`, the usb-submit task and
the disassembly here agree on `0x0E0C44BC` (RAM = flash + `0x14F3C2E4`): a 16-byte shift. `out/rx_e2e.py` (its user) runs the code at
flash addresses, which may be why it has not shown. `tests/test_eager_wake.py` uses the documented mapping with length `0x3B48`. Not changed.

## 8. Pinlog result and the pinless option (2026-11-07)

**Measured (M):** `ABLODLOCKDBPINLOG` at 4 kHz, mouse moved (flick and slow drag) for 5.7 s with no button touched: **no change on any of the
12 logged pins.** With Motion Sync off the pin is low whenever the deltas are non-zero (D), and a 75 us frame completes inside every 250 us
tick while moving, so MOTION would have toggled at almost every tick. P2.03 read 1 throughout (a disconnected input reads 0). So MOTION
is not among the button-record pins. The stock firmware configures no other input (sensor_phase.md 2A, V), and an nRF pin left at reset
has its input buffer disconnected, so a wider scan would have to connect buffers on unknown pins (low risk, not zero). The pin may also
not be routed at all (U). The only certain way left is the PCB: continuity from the PAW3950's MOTION pad to the MCU.

**Pinless option F (model, `--poll-div`):** while idle, read the sensor more often; a read that finds motion is queued like any other, and
steady motion goes back to one read per R. An idle read is cheap: the burst stops after byte 0 when the motion bit is 0 (D).

| 4 kHz, us | mean | p99 |
|---|---|---|
| stock | 205 | 328 |
| F, one read per slot (period S, at the lock's lead) | 142 | 204 |
| F, 8 reads per read period | 122 | 202 |
| A (pin) | 111 | 176 |

Only reads that land at least P before a slot help, so "one read per slot at the lead" carries most of F, and it keeps the locked phase:
it is the read timer at period S instead of R while idle, with CC0 = S - lead (plock's layout; S divides R at every rate, and the lead stays
under R/2 - 8 = S - 8 at 1..4 kHz). At 8 kHz S = R and F gains nothing over stock beyond the read-path variance (124 vs 130).
To check before building: how plock's phase step (TASKS_CLEAR once per 65 interrupts) behaves when the period changes on the fly;
that the read-divider count (`0x2300AE8A`, `0x0E0709B4`) and the stock reports-per-ms byte stay consistent; the idle SPI and current cost;
the switch back to period R at the first motion read without a short or doubled read. Conservation is as for A (every read clears the
sensor, D); the thread path's single sample needs `path direct` here too.

## 9. Pin scan build (2026-11-07)

`ABLODLOCKDBPINSCAN` (`README_pinscan.md`, `tests/test_pinscan.py`): per-pin change counters on every pin of P0, P1, P2, P6, with the input
buffer of untouched pins connected for the run (optionally with a pull-up). The user's protocol: runs labelled moving / idle / moving, then
`ko1 cfg pinscan diff`; a pin that changes in every moving run and never when idle is MOTION. Emulation only; nothing measured yet.

## 10. MOTION is P0.09 (2026-11-09)

**Measured (M):** `ABLODLOCKDBPINSCAN`, pull-up mode, 4 kHz, no clicks: P0.09 changed 255+ times (the counter's ceiling) in both moving
runs (10.5 s, 13.5 s) and **0 times** in the idle run (7.5 s). In the two earlier sessions P0.09 also counted while "idle", but those idle runs
had left-button changes (P0.05/P0.08): a click moves the sensor. P0.09 was not among the pins the scan connected, so the firmware already
configures it as an input. Its level at the end of every run was 1 (released while still), as for an active-low output.

**Code (V):** the only stock read of P0 bit 9 is `0x0E06B6C0`: if `[0x2300AE7E] == 0`, it calls `0x0E069518`, reads P0 IN (`0x5F938000 + 0xC`),
and when bit 9 is **low** sets the flag `0x230084B8` (atomic set `0x0E07D82C`); the rest of the function polls flags `0x230084A4..B8` and
calls `0x0E06B664`. Reading (H): the sleep/wake check uses MOTION to notice motion while asleep. Nothing ties it to the read timer, which
agrees with `sensor_phase.md` 2A (no MOTION use in the read path).

Repeat idle run (2026-11-09, pull-up mode, 13.0 s, no clicks): **P0.09 0 changes** again; only P1.00 (8, floating) and P6.00 / P6.01
(255+) moved. So P0.09 is quiet in two clean idle runs (20.5 s together) and saturates in every moving run.

Other pins: P6.00, P6.01 change at 255+ in every run, idle included (not motion: a bus or PWM); P1.00 is a floating unconfigured pin
(a few changes per run, with or without pull-up). P0.07 changed once in one idle run.

**Consequence:** layer A (eager read on the MOTION edge) is possible again: 4 kHz model 205 -> 111 us mean, p99 328 -> 177 (section 2).
Before stage 2: how P0.09 is configured (PIN_CNF, which GPIOTE instance and channel are free for P0, or the port's SENSE/DETECT path),
and that the sleep/wake check keeps working when the eager path also watches the pin (it only reads the level).

## 11. Stage 2 design: module `eager-wake` (layer A), read before any code (2026-11-09)

All addresses V (read in the stock image) unless marked.

**How P0.09 can interrupt.** The stock firmware never takes an edge on it: its only use is the level read in the sleep/wake check
(`0x0E06B6C0`; `0x0E069518` before it reads the set-B button pins P0.01 / P2.11 the same way, and either one sets the wake flag
`0x230084B8`). The buttons use GPIOTE130 (`0x5F934000`, IRQ 308): the init `0x0E069B04` takes one channel per button record from the
nrfx allocator `0x0E078B30(instance 0x23003B44 = {0x5F934000, 1}, &ch)`, a free-bit mask (`0x230042E8`, 0xFF at boot = 8 channels) that
hands out the highest free bit first (`0x0E07810C`): the five records with a channel take 7..3. One more allocator caller exists
(`0x0E0777C6`, H: the Zephyr GPIO layer). This core's interrupt line uses INTEN group 5 (`INTENSET5 +0x354`, `INTENCLR5 +0x358`; driver
table `0x0E086344` entry 1 byte 8 = 5, jump table at `0x0E0783BE`). Events at `+0x100 + 4n`, CONFIG at `+0x510 + 4n`. The vector of
IRQ 308 (`0x0E067510`, flash; nothing writes VTOR) is a 3-instruction shim `0x0E078C58`: r0 = GPIOTE base, r1 = driver data `0x2300A508`,
then the generic handler `0x0E07839C`, which only looks at channels whose INTEN bit is set and dispatches by pin to registered handlers.

**Design.**
1. *Channel:* taken at the first arming through the same allocator (atomic, no boot hook), so no other user can get it later. CONFIG =
   `0x00020901` (event mode, P0.09, falling edge). The channel number is kept in RAM (`STATS + 113`, 0 = not yet allocated, else ch + 1).
   If the allocator has nothing left, the module stays inert (counted).
2. *Edge interrupt:* the vector word of IRQ 308 points to a wrapper `WEWV` in the copy1 cave (it can run at start-up: button edges). If
   our INTEN bit and our event are set: clear the event, INTENCLR our bit (one shot), and when no transfer is in flight (`0x2300AAC7 == 0`,
   so the tick op never counts a refused start toward `spi_abort`) call the driver's tick op (`[[0x23009D24] + 4] + 0x40`, no arguments,
   the same call `0x0E0709B4` makes). Then, always, branch to the stock shim `0x0E078C59`, so the buttons are served as before. Our
   channel's INTEN bit is clear before the stock handler runs, so it never dispatches pin 9 (no handler registered for it).
3. *Arming (per read):* inside `path`'s `WPTH` (so `needs=("path",)`), after the direct callback: if the sample (`0x2300A966`) has no
   motion, `idle += 1` (saturating); at `idle == eager-wake.idle` (flash-time option, default 8 reads) clear our event and INTENSET our
   bit. A sample with motion sets `idle = 0`. Steady motion: one load, test and store per read. Wired: `WPTH` keeps the thread path and
   nothing arms.
4. *Why it is safe against races:* IRQ 308 and the read chain (418, 421) are connected at the same hardware level (7 stock, 3 with
   `--irq-level 3`, which raises all three together), so the wrapper, the read tick and the SPI-end decode never preempt one another. The
   eager read is the tick op's own path: same SPI burst, same decode, same direct callback, so a sample is counted once (the sensor clears
   on read, D). The read timer and Timer020 are never touched.
5. *Diagnostics:* `STATS + 114..117`: eager reads started (u16), edges skipped because a transfer was in flight (u16); read with the
   existing stats read commands.

**Costs (to be measured with the ledger):** every GPIOTE interrupt (button edges) +~8 instructions before the stock shim; every read
+3..4 in `WPTH`; an eager read itself is one tick op.

**Open before code:** (a) what the stock handler does when it finds our event set while our INTEN bit is clear (expected: ignored, since
it masks with INTEN); (b) whether the lean lock (`plock`) uses frame builds or slot ends as its reference, i.e. whether a frame sent in
the "other" slot can move the read phase (H: it does not; plock retimes from the radio timer); (c) sleep: whether the sensor or the read
timer is stopped while the mouse sleeps, and whether an eager tick op is harmless then (the tick op's own gates `0x2300BD2D`, `0x2300BD2C`
and `0x2300A8F4` should refuse, H); (d) the pin count of 12 per port and the CONFIG port field are H, but P0.09 needs neither.

## 12. Built: module `eager-wake` (2026-11-09; emulation only, not flashed)

`out/modbuild.py` (`EagerWake`, `ew_check`, models `ew_model_vec` / `ew_model_arm`), needs `path`, option `eager-wake.idle` (1..200, default 8).
As designed in section 11, with three changes found while building:
* **All three functions are in the tail** (`WEWV` the IRQ 308 wrapper, `WEWA` the channel allocation and arming, `WEWI` the per-read idle count).
  The stock caves are full with plock + click-core (+ anti-slam); the tail already runs code at start-up on the user's mouse (irq-level stub, xtal).
* **`path`'s WPTH has a compact form with eager-wake:** it keeps the callback pointer in r4 instead of loading it twice, then `bl WEWI`.
  Same behaviour (path's own check passes), 4 bytes smaller net.
* **No diagnostic counters** (no command reads them yet); RAM is `STATS + 112` (idle count) and `+113` (channel + 1; 0 none yet, 0xFF none free).

Checks: 492 cases on the real code (every channel state x enable bit x event x busy flag x driver ops for the wrapper, which always ends in the
stock shim with r4..r11 and lr intact; 300 random arming cases with the allocator stubbed ok / full). Mutations caught: noguard, noclr, nozero,
rising, noalloc. Ledger: every read +8..10 in the direct path (SPI end and sample-to-queue rows, gate +12), every other row +0; the wrapper
costs 7 (no channel yet), 13 (allocated, not armed), 17 (armed, another channel's edge) instructions per GPIOTE interrupt before the stock shim.
Passes with path alone, plock + path, plock + path + click-core (+ anti-slam).
**Shrunk 2026-11-09** after the user's selection (fix-a, fix-b, lod, sds, debounce-fixed, click-core, anti-slam, path, fps-fixed, xtal, eager-wake,
`--irq-level 4`) left 4 bytes for the 8-byte stub: RAM addresses near the stats block are now offsets from it, GPIOTE is loaded once, the nrfx
result is tested on its low 16 bits. WEWV 114, WEWA 112, WEWI 48 bytes (274 before 304); that selection now leaves 32 tail bytes and its full
check (eager-wake 492, click-core 1824, anti-slam 3223 ...) and every mutation pass; the install dry run builds `..._G128_Q4`. `ko1 install mouse --mouse-features=...,path,eager-wake --clock 128
--irq-level 3` builds (dry run).

Not verified: anything on hardware; the race where an edge lands in the 3 instructions between the wrapper's test and the stock handler's INTEN
read (reading of the code: the stock handler then clears the event and dispatches to an unregistered pin, nothing is called; H); sleep (H: the
tick op's own gates refuse while the sensor is off).

## 13. The CONFIG value was wrong: no build before 2026-11-14 watched P0.09 (M + V, 2026-11-14)

`motion-edge` (plan/17 WP6) re-armed the edge on every read for 20 s (80012 reads counted on the mouse) and received **0 edge interrupts** while moving.
The stock nrfx config (`0x0E07881A`: `movw r0, #0x1ff0; and.w r0, r0, r6, lsl #4; orr.w r0, r0, sb, lsl #16`; mode `orr #1` separately) puts the
absolute pin number (port * 32 + pin) in bits 4..12 and the polarity in 16..17. Section 11 assumed PSEL in bits 8..12: `0x00020901` is pin 16 of port 4.
Correct for P0.09, falling edge: **`0x00020091`**. Consequence: `eager-wake` never did anything on hardware in any build; whatever was felt with it was
not the eager read. The emulation checks could not see this (the checker used the same constant); `tests/test_motion_edge.py` now ties the value to the
stock code's layout. Not yet measured with the corrected value.

### Run with the corrected CONFIG (M, 2026-11-15, build 3fcfce2f with ce-static)

Channel 2, CONFIG `0x00020091` (P0.09, falling, event) as written; the MOTION level sampled at each read: low 29512, high 50609 in 20 s (the pin
toggles); EVENTS_IN of our channel 1 (GPIOTE sees the edges); **0 entries into the IRQ 308 wrapper** in 20 s. So the edge reaches GPIOTE and the
interrupt never reaches IRQ 308's vector. (The "our INTEN bit clear" of that run was read after the stop command, which clears it: no evidence.) Open:
is IRQ 308 enabled and pending in the NVIC, does GPIOTE's INTPEND (group 5, +0x35C) show our channel, do button clicks enter the wrapper at all.
Next build (fe5994d7): GET 0x96 code 0xD6 reads ISER / ISPR of IRQ 308, its priority and INTPEND; the host reads everything while still armed.

### IRQ 308 is off while awake (M + V, 2026-11-15)

Readout while armed (build fe5994d7): our INTENSET bit set, CONFIG right, **NVIC: IRQ 308 not enabled, not pending, priority byte 0x00**; 0 wrapper
entries. Stock code: `0x0E0699CC` sets 308's priority (`0x0E073814(0x134, 4, 0)`) and enables it (`0x0E0737D0`, ISER); `0x0E0697EC` disables it
(`0x0E0737EC`, ICER). Priority 0 means the enabling function had not run since power-up: stock uses the GPIOTE interrupt only around sleep (H: the
wake path); awake, the buttons are not interrupt-driven. **So eager-wake's design (a hook on IRQ 308 while awake) can never fire as built.**
motion-edge now enables 308 itself for the run only (0xD8: priority = IRQ 418's byte, ISER; 0xD9: ICER), build 834562af. Side effect while on: the
button channels (3, 4) have their INTEN bits set, so a click runs the stock GPIOTE handler as it does around sleep. Not for production until the
registered button callbacks are read.

### IRQ 308 is not a connected line on this core (M, 2026-11-15, build 680e5af8, marker 0x92)

The start command wrote IRQ 308's priority byte (= IRQ 418's) and its ISER bit; read back while armed: **not enabled, priority 0x00**. The NVIC
ignores both writes (RAZ/WI): IRQ 308 is not connected on the radio core, so no GPIOTE130 interrupt can reach this core while it runs (stock's
enable / disable calls around sleep write to a line that does nothing here, or another core takes the wake). **eager-wake cannot work in any
interrupt form; drop it from the daily build** (+10 instructions per read for nothing). The edge interrupt for WP6 is impossible the same way.

Replacement for WP6: **strobe mode** (marker 0x93, build f7f43ed8; GET 0x96 0xDA starts it). Each read samples the MOTION level right after its own
transfer (in WEWI); low = a frame with motion ended in the short window since the transfer released the pin. 544 bits per snapshot; the analyser
fits the frame period on the contrast of low samples against all samples (low share x F = the window width; previous runs: about 35 %, so ~26 us
at 75 us frames). At a read period of a whole number of frames (16k at 4 kHz) the sign of the period error cannot be told; 13.3k's 3-read pattern
tells it.

### First strobe run (M, 2026-11-15, f7f43ed8, fps-fixed=13.3k-b + ce-static, 4 kHz)

31552 reads in 58 snapshots, MOTION low after 35.6 % of transfers (window ~26 us). Folded spectrum: one strong peak at 1704 Hz (x257 over the median),
so the frame rate is **~13704 fps (72.97 us), 2.7 % faster than the preset's nominal 75 us** (the other alias, 14296, is 7 % off). At 3.43 frames
per read the frame-to-read offset runs through a ~7-read pattern that comes round every ~0.1 s; the low share per snapshot does not swing (sd 2.0 %
against 2.1 % by chance). **So at this frame rate the frame phase cannot make multi-second latency blocks; the user's blocks come from elsewhere.**
The whole-run coherent contrast is low (0.12, against 0.61 for a stable synthetic period): the period wanders over seconds (being measured:
`motion_phase.py run.json --fps auto`, period per 8-snapshot window).
Wander (same run, `--fps auto`): whole-run period 72.989 us; per window of 8 snapshots (~3 s each): +95 -283 +47 -154 +223 -223 -728 ppm, range
**~950 ppm** (window resolution ~67 ppm), and the contrast inside each window is only 0.22..0.33 (0.61 for a stable period): the sensor's frame
clock wanders by several hundred ppm within seconds. **Q12 answered for this preset:** the frame phase against the read is effectively uniform over
0..73 us and moves every ~0.1 s; it adds 0..73 us (mean ~36) of latency, as fast jitter, never as multi-second blocks.

### Tier A closed (M, 2026-11-15, `ko1 cfg edgeprobe`, runs 1..7 on the probe build)

* GPIOTE130 channel latches P0.09 (20 / 20 windows); this core may publish it on DPPIC130 channel 5 and enable that channel (read back).
* IPCT links IPCT130 0 -> radio 0 and 2 -> radio 2 exist after a full restart (hand-made TASKS_SEND reaches the radio IPCT's EVENTS_RECEIVE); they were
  gone in runs where the global domain had been through a radio-core reset or a sleep (stock uses P0.09 through GPIOTE itself: CONFIG 0x90 left behind).
* Our IPCT130 SUBSCRIBE_SEND on DPPIC130 channel 5 carried **nothing** (runs 1, 6: the radio side received in 0 of 40 windows on both links).
* Publishing the edge on DPPIC130 channel 0 / 2 itself (a fixed wiring, if any): the radio side received in **0 of 20** on both.
* The radio IPCT's PUBLISH_RECEIVE -> DPPIC020 channel 10 -> TIMER021 CAPTURE[3] lost every hand-made send while the same channel and capture, fed by
  TIMER020 COMPARE[6], captured (control, run 7).
* DPPIC130's channel-group registers reset the mouse on access (not this core's).
So no path exists from the MOTION edge to a radio-domain timer for this core. With IRQ 308 not connected, **no edge timing of any kind is possible
on the mouse's radio core; eager-wake is closed for good.** The frame measurement stands on the strobe (polling) alone.

## 14. Correction: the GPIOTE interrupt is IRQ 105, not 308 (M + D + V, 2026-11-17)

Section 13 concluded "no edge timing of any kind is possible on the mouse's radio core". That was the wrong interrupt line.
* **D:** Zephyr's `nrf54h20_cpurad.dtsi` gives `gpiote130` `interrupts = <105 ...>`; the MDK's radio-core header has `GPIOTE130_0_IRQn = 104`, `GPIOTE130_1_IRQn = 105`.
* **V:** the stock software ISR table (`0x0E08A6A0`, copied to `0x23004844`) has entry 105 = {`0x0E078C59` (the GPIOTE shim), `0x0E0822A1` (`bx r0`)}; entry 308 holds
  the spurious handler. The nrfx init `0x0E078A48` enables IRQ 105 (`ite ne; movs r0, #0x69; movs r0, #0x27; bl irq_enable`; FWIR resolved only the second arm, 0x27).
  The 308 that `0x0E0699CC` enables, and the shim in hardware vector 308, are dead on this core.
* **M (stock + probe build, wired):** ISER3 = 0x2201 (IRQ 105 enabled), priority byte 0x80; ISER9 bit 20 (308) clear. INTENSET5 = 0x00200018 (channels 3, 4); CONFIG[4] =
  P0.08 and CONFIG[3] = P2.10, rising, event mode (the two NC contacts). With IRQ 105 masked by ICER3, a left click set EVENTS_IN[4] and **ISPR3 bit 9**: group 5 drives IRQ 105.
  Reading INTENSET0 (0x5F934304) reset the mouse (the application core's group); do not touch groups 0 and 1.
* **Consequence:** `eager-wake` (and `motion-edge`'s edge) hooked vector 308 and never ran. An edge interrupt on P0.09 is possible after all, through the software ISR entry 105
  (as `click-irq` does for the buttons). Before re-targeting eager-wake: GPIOTE's level (0x80 = 4) against the read chain's level (`--irq-level`), because WEWV starts a sensor
  read from that interrupt; at different levels the read tick and an eager read can interleave. Until then, `eager-wake` in a build is +10 instructions per read for nothing.

## 15. Re-wired to IRQ 105 (2026-11-18, emulation only)

Until now the wrapper WEWV sat on vector 308 and never ran. Consequence in the field: the arming (in the direct path, after `eager-wake.idle` empty
reads) still enabled the MOTION channel in group 5, i.e. on the live IRQ 105, and since only WEWV disarms it, it stayed armed: every MOTION edge
raised IRQ 105 and the stock nrfx handler just cleared it (no eager read, only interrupt load).
Now WEWV is in front of the stock shim in software ISR entry 105 (alone), or chained behind click-irq's WCIQ (WCIQ -> WEWV -> shim). WEWV starts a
read through the tick op from IRQ 105 (hardware level 4), so `ko1 install` refuses eager-wake unless `--irq-level 4` puts the read chain on the
same level: equal levels cannot preempt each other, so an eager read and a read tick never interleave. Checks: ew_check (the wrapper and arming
models), click-irq's checks with WCIQ's tail = WEWV, all mutations caught. Not yet run on the mouse.

## 16. What a correct "direct" eager read looks like (research, 2026-11-18)

**Reference pattern (D: upstream Zephyr `drivers/input/input_pmw3610.c`).** The MOTION GPIO callback does no SPI at all: it only submits a
work item (`input_work_submit(&data->motion_work)`); the work handler, in thread context, does the burst read. One context owns the sensor
and its bus; the interrupt only *asks* it to read. (Some ZMK drivers also mask the MOTION interrupt while handling and re-enable it ~1 ms
later.) No driver found calls its read path from the MOTION interrupt itself.

**Who owns the sensor here (V, stock code).** The read-timer ISR (IRQ 418, `0x0E06C0A8`) -> dispatcher `0x0E0709B4` -> the driver's tick op
`0x0E07CC84`, gated by four state bytes: enabled `0x2300BD2D`, in-flight `0x2300A8F4`, request-pending `0x2300BD2C`, and the OBS copy
`0x2300BD22`. When OBS is not healthy (`& 0xF7 != 0xB7`), every 4th tick the tick op sets pending = 1, drives the GPIO at `0x2300A8F8`
low, posts message 10 to the sensor thread's queue `0x2300A86C` (`0x0E07CC54`: put with no wait; on a full queue it **purges the queue and
retries**), and **clears enabled** (`0x0E07CCE0`): no read runs again until the sensor thread has re-checked the sensor and set it back.

**H: how the direct call can freeze the mouse with the CPU idle.** A second, unsynchronised caller (IRQ 105) starts bursts at arbitrary
moments relative to the owner's rhythm. A burst that reads back a bad status makes OBS look unhealthy -> the driver disables its own reads
and hands recovery to the sensor thread; if that message is lost (the purge drops whatever else was queued, e.g. a message the thread is
waiting on) or the recovery does not complete, `enabled` stays 0: no reads, no motion, CPU idle, no fault and no busy CPU, so neither the
crash catcher nor the hang catcher sees it -- exactly the field symptom. **Test:** the direct-mode build (`eager-wake.mode=direct`) with
`crashlog`; when it freezes, `ko1 cfg eagerstat` (page 7: enabled / pending / OBS / in flight) or the left+right dump. `enabled 0, pending 1`
confirms it.

**A correct direct implementation for this firmware** therefore follows the reference pattern: the MOTION edge only *requests* a read from
the owner, which reads in its own context, through its own gates:
1. *Re-time* (built, the default): move TIMER130's next compare to now (+8 us, verified); the owner's own interrupt does the read. Cost: the
   read grid restarts at that moment (phase jump against the radio slots / USB).
2. *Requested extra read* (not built; no grid move): set a request flag and pend IRQ 418 in software (NVIC ISPR). The wrapper on vector 418
   sees the flag without a compare event, clears it, and calls the tick op itself (owner context, same gates, same priority as every read),
   then returns; TIMER130 is never touched, so the regular rhythm continues unchanged. If the compare event is also set, it just clears the
   flag and lets the stock ISR run (the regular read is happening anyway).
3. Either way, keep a spacing guard against the previous burst (the stock owner never reads closer than one period; PixArt specifies
   address-to-data and burst-exit waits, tSRAD / tBEXIT, whose PAW3950 values are not public): request only when the last read started >= ~50 us ago.

### 16b. Request mode and the radio queue (2026-11-18)

V (out/live_delta_patch.py notes): stock puts one entry into radio queue 2 per read with motion; the frame builder takes one per frame. Request mode's
first version added a read on top of the regular one at every motion start: two entries in one frame period, so the queue stayed one entry ahead for the
rest of the movement (every wireless report one period old, until the next empty read). Felt at touchdown after a lift. Fix: after an extra read the
wrapper on vector 418 skips the next regular read once (clears the compare event, runs the stock exit steps), so each period still makes one entry and the
grid does not move. Only at report divider 1 (1 kHz and above). Wired reports the sums directly and has no queue. With live-delta (frames take the sums,
the queue holds one token) the extra read would need no skip.
Built 2026-11-18: with live-delta selected, request mode omits the skip (WERT has no skip branch; the extra read only raises the sums, the next
frame carries them, every regular read stays). Mutations noskip / noskipclr are then n/a.
