# Clocks and sync points, sensor to host (working document, first pass 2026-10-27)

**Superseded in part (2026-10-31): `sof_servo.md` decodes the servo with an emulation proof.** Wrong below: the servo is not active at every rate (started only for a link at 8 kHz); the correction only delays the grid, `200 - d` lands on d = 75 (mod 125); the dongle's grid is re-anchored by a timer clear at each ADDRESS, not stepped ~19 us; the slot period at 4 kHz is 125 us with 2 slots per report.

Labels: V = read in the code or measured, H = inferred, U = unknown. Complements `pipeline_model.md` (stage times) and `abs_position.md` (radio details). Goal behind it (user): the
whole chain SENSOR READ > MCU PROCESSING > RADIO TX > DONGLE PROCESSING > USB POLL running in phase, with dynamic phase wherever a stage can drift.

## The clocks

| # | Clock | Owner | Period / rate | Who corrects it | Label |
|---|---|---|---|---|---|
| 1 | Sensor frame (PAW3950 internal) | sensor | 75 us at 13.3k fps | nobody; the read sees the last finished frame, age 0..75 us | H |
| 2 | Read (report) timer, `0x5F9A2000` | mouse | one read per polling tick (500 us at 2 kHz), 1 us ticks | the phase lock and idle tracking retime CC0 against the radio slot capture | V |
| 3 | Mouse radio slot grid, Timer020 `0x53028000` | mouse | CC3 = period (`0x2300A962`), 250 us at 2 kHz | **nothing**: not retimed from anything the mouse receives | V |
| 4 | Dongle radio slot timer, `0x53028000` (same peripheral as the mouse's Timer020) | dongle | nominal period in a RAM halfword (`0x2300801A`), CC3 = period, CC2 = CC3 - 20 | **retimed from the received frame**: the slot state machine (`0x0E0C5700..0x0E0C5FFF`) reads a capture of the timer taken at the radio event (CC4 `+0x550`, and CC5 `+0x554` after a software capture `+0x54`), measures the phase against the nominal period and writes a corrected CC3/CC2 for the next slot, then restores the nominal one (see below) | V (code), H (which event feeds CC4) |
| 5 | Dongle SOF timer, `0x5F9A3000` | dongle | 32-bit, 1 MHz (BITMODE 3, PRESCALER 4); compare CC3 + clear-on-compare (SHORTS 8) | a per-SOF state machine at `0x0E0C5624` captures the timer at each USB SOF (CC0 via TASKS_CAPTURE `+0x40`), counts 0x40 SOFs, then measures the SOF interval: 123..127 us sets CC3 = 250 (high speed), 998..1002 us sets CC3 = 1000 (full speed) | V |
| 6 | Host USB frames | host | 125 us microframes (high speed) | the host controller; the dongle only observes it | V |
| 7 | Mouse and dongle crystals | both | differ by about 1.1..1.3 permille between read timer and radio grid (idle slots) | feed-forward trim idea, not built | V (figure from radiolog) |

Pairs that are tied today: read timer <-> mouse radio grid (the lock, mouse only). Pairs that are not tied: sensor frame <-> read timer; mouse grid <-> dongle grid (dongle follows by receiving; the
mouse never listens for timing); dongle SOF timer <-> dongle radio grid (U, see open question 1); dongle submit <-> host poll (nothing, H).

## What the dongle code shows (V, `0x0E0B4xxx..0x0E0C5xxx`)

* The channel hop list is built the same way as in the mouse: a value from `0x0E0BD63C` is taken modulo **39** (`udiv #0x27` at `0x0E0B4B5C`; a second entry from the value + 0x14, and with a flag set further entries at + 0x0A and + 0x1E, all modulo 39) and looked up in a byte table
  (`0x0E0B4B64`, literal), so the dongle also uses a 39-entry table, not 60 channels (U: whether 39 is the full
  set the radio supports; the nRF 2.4 GHz radio itself can tune far more, the limit may be this firmware's table).
* The SOF-interval state machine runs per SOF, so the dongle has the host's phase available in a hardware timer capture. Whether anything uses that phase to place the radio receive window or the USB submit is open question 2.
* Several handlers (`0x0E0B4A74`, `0x0E0B4ACC`) are reached only through pointers (no `bl` caller), so a pure call-graph search misses them.

## Result 1: how the dongle's grid follows the mouse (V from the disassembly, 2026-10-27)

* The dongle runs the same kind of slot timer as the mouse (`0x53028000`), with the slot state in `0x23006E18 + 0x189` (= `0x23006FA1`; states 1, 6 and 8 are handled, the mouse has 4 / 6 / 8 at `0x2300B394`).
* In state 6 (`0x0E0C577E`) it reads the capture CC4 (`+0x550`), keeps it in `0x23008006`, and compares it with the nominal period in `0x2300801A`. If the capture is earlier than the nominal period it writes CC3 = (nominal or the alternate period
  in `0x23008018`) - 19 and CC2 = CC3 - 20: the next slot is shortened by about 19 us so the dongle's grid lands on the mouse's frame again. If the capture is later, a second branch captures CC5 and either restores the
  nominal period or keeps waiting. States 1 and 6 elsewhere (`0x0E0C5F6A`, `0x0E0C5F9E`) restore CC3 = nominal and CC2 = CC3 - 20 once the phase is back in range (`CC5 >= nominal - 10`), and state 1 uses a long period of 2000 us (`0x7D0`) while
  searching.
* So the dongle does **retime from what it hears**, one bounded step per slot (about 19 us), and falls back to the nominal period. The mouse does not do the mirror image. The mouse transmits on a free grid, the dongle chases it.
  This confirms "the dongle follows the mouse" and shows how: a phase measurement per received frame, a one-slot period correction, a restore.
* H: CC4 is captured by a DPPI channel from a radio event (frame address or end). Not verified; the capture set-up is in `0x0E0C4D54` (writes CC0..CC6 and the compare events).

## Result 2: a host-SOF servo already exists in stock, dongle -> mouse (V for the chain, H for the units, 2026-10-27)

The chain, each link read in the code:

1. **Dongle measures.** The SOF-synchronous timer (`0x5F9A3000`, 250 us period, see the clock table) is captured twice: at each USB SOF by the per-SOF routine (`0x0E0C5624`, low byte kept in `0x230083C1`, previous one in `0x230083C0`), and when
   a mouse frame is processed in the slot-end code, in SOF state 3 (`0x0E0C5B0A..0x0E0C5B18`, low byte kept in `0x230083BF`). The byte values are phases within the 250 us timer, so both wrap with a 6 correction (256 - 250).
   The servo (`0x0E0C5E76..0x0E0C5F06`) then does:
   * the last two SOF captures must be 120..130 apart (one microframe), otherwise the SOF capture is marked invalid (0xFF);
   * `d` = frame-arrival phase minus SOF phase (mod 250, so 0..124 is the part of the 250 us window after a SOF);
   * `d` > 124: invalid; `d` <= 74: **in band**, the flag is cleared and nothing is sent; 75 <= `d` <= 94: after two consecutive hits the correction byte is `200 - d` (106..125) and the flag is set; 95 <= `d` <= 124: after two hits the byte is 0x28 (40) and the flag is set;
     no valid SOF capture (0xFF): byte 0x32 (50) and the flag is set at once.
   H: the target is "frames arrive 0..74 us after a SOF", i.e. inside a window the host's next poll can pick up with a small, bounded wait. The sign and the units of the correction still need the mouse side worked through with a model.
2. **Dongle sends.** The downlink builder (`0x0E0C52E0`) puts `{0xAA, [0x2300841B]}` into the next ACK payload when the flag is set (a data frame, or the `0xA8` keep-alive otherwise).
3. **Mouse applies.** The ACK handler (`0x0E087FEA..0x0E08803E`, RAM-resident code, so absent from `stock.asm`) sees `0xAA` at payload byte 0, flips a duplicate-filter parity (`0x2300B203`) and sets the slot timer: **CC3 = [0x2300A962] (the nominal slot period) + the byte**,
   CC2 = CC3 - 0x11, CC1 = CC3 - 0x10, CC0 = CC4 = 0, CC5 = CC3 - 0x2f, CC6 = CC3 - 0xa. A flag (`0x2300B173`) records that the grid was moved.
4. **Loop closes.** The mouse's grid moves relative to the host's USB frames, the dongle's SOF-phase measurement changes, and the correction stops once inside the bounds.

What this changes:

* "The mouse never retimes its grid from what it hears" (`abs_position.md`, `pipeline_model.md`, `plan/05`) is **wrong** for this firmware. It never retimes on an ordinary ACK, but a dedicated correction frame exists and moves the whole slot grid. The earlier radiolog
  result (no retiming in steady state) fits a locked loop that stays inside its bounds.
* The "host as master clock" idea in piece 5 is not a new design: the stock firmware already has a coarse version (dongle -> mouse correction toward the host's microframe). The overhaul has to start from how well this loop locks (how often it fires, how large the
  steps are, what the final offset is), and either refine it or leave it alone.
* The stock loop moves the mouse's slot grid, but the mouse's **read timer** is not part of it. Our phase lock then retimes the read timer against the moved grid, so the two servos are in series: dongle -> grid, grid -> read timer. A grid step lands as a phase step for the read lock.
* H: the 106..125 values suggest the correction is "shift toward the next microframe boundary" (125 us = one microframe); the 0x28 / 0x32 cases are small steps. The units and the bounds still need the full logic of `0x0E0C5B88..0x0E0C5F06` to be decoded.

## Measurement: `ko1 cfg syncstat` (diagnostic build ABLODLOCKDBTRACKCLICKSYNC[RX], 2026-10-27)

The SYNC diagnostic builds (not the main click build, which was rolled back to the set-down build at the user's request) count the dongle's `0xAA` correction frames as the mouse accepts them (after the duplicate filter): a hook at `0x0E087FF6` in the RAM-resident ACK handler calls `WSYN` (tail), which keeps six 16-bit counters at STATS+16: total, byte 0x28, byte 0x32,
byte >= 100, other, last byte. `ko1 cfg syncstat [--seconds S] [--reset]` reads them twice, S seconds apart (GET 0x96, request length 4, handled by `WSYC` in the tail). Checked in emulation: the 12 displaced bytes behave exactly like stock (registers, memory) for every byte value,
the counters match a model, the read/reset command answers, and a deliberately wrong build fails.
Reading it: no corrections in steady state = the stock host-SOF loop is locked and piece 5 should not fight it; many corrections = the loop is hunting (and our read lock sees the grid steps). Move the mouse as you normally play during the window.
Placement rule: `WSYN` is tail code and first runs on the first accepted `0xAA` frame, not on a user action. It relies on the tail being executable on the mouse, which the click build's edge hook already needs on the first click.

## Caveat found by tracing the USB path (2026-10-27, `dongle_flow.md`, "USB event path")

The routine at `0x0E0C5624` that this note calls the "per-SOF routine" is the HID class `sof` callback, and it runs in the thread `usbd` after a queue hop from the USB interrupt. Its timer capture is therefore the time the thread processed the SOF event, not the SOF edge. The servo's reference phase includes interrupt-to-thread latency and its sanity check (consecutive captures 120..130 us apart) fails when an event is late or lost. The 4 kHz value-50 corrections measured with `syncstat` fit that (H, not proven).

## Open questions, in the order they unlock work

1. **How well does the stock host-SOF loop lock?** How often the dongle sends `0xAA`, the step sizes, the final offset between a frame's arrival and the SOF. Needs a counter / log (the dongle timing log, piece 3 step 1, plus a count of `0xAA` frames received on the mouse). Decoding the bounds in the dongle routine (static) comes first.
2. **Which radio event feeds CC4 / CC5?** (DPPI set-up at `0x0E0C4D54` and the radio init near `0x0E0B3C..`). It tells whether the dongle's phase measure is taken at the frame address or at the end.
3. **Report-done to submit:** measure, with the timing log (piece 3 step 1), the wait between a frame arriving and the host collecting it.
4. **Sensor frame boundary:** is there a register or interrupt that marks the end of a sensor frame (motion pin, motion sync)?
5. **Energy detect:** does either radio driver already use EDSAMPLE, and how long does a sample take? (piece 4)

## User's design points, mapped (2026-10-27)

| Point | Where it lands | Note |
|---|---|---|
| keep all stages in phase, dynamic phase on each | pieces 3 + 5 | needs questions 1 and 2 first; the mouse-only lock is already one servo |
| wake the radio early, quick channel check, retime, TX, back-up TX, sleep | piece 6 | the dongle has one radio: a back-up is a second slot on another channel (time diversity), not a parallel send |
| full deep channel scan when the mouse is switched on | piece 4 | has to run on the dongle (it sits where the interference is); the mouse's boot is the trigger |
| keep the best healthy channels for the whole run, rotate through known-good ones | piece 4 stages A and B | stage A (best 4 of 39 via the existing hop list) is the safe first step |
| 60 channels | U | both images use a 39-entry table; check the radio driver before assuming more |
