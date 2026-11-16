# Link telemetry: static facts for plan/19 (T1, 2026-11-15)

Labels: **V** read in the stock code, **D** vendor data (nrf54h20_radiocore.svd, hal_nordic master, fetched 2026-11-15), **H** inferred, **U** unknown.
Disassembly: the RAM-resident code blocks map as RAM = flash + 0x14F3C2E4 (dongle, 0x0E0C44BC -> 0x230007A0) and flash + 0x14F7A1A4 (mouse,
0x0E086AB4 -> 0x23000C58).

## 1. RADIO registers that matter (D)

| Register | Offset | Field |
|---|---|---|
| TASKS_RSSISTART | 0x014 | start one RSSI measurement |
| TASKS_EDSTART | 0x020 | energy detect |
| EVENTS_ADDRESS / END / PHYEND / DISABLED | 0x20C / 0x218 / 0x21C / 0x220 | |
| EVENTS_CRCOK / CRCERROR | 0x22C / 0x230 | |
| EVENTS_EDEND | 0x23C | |
| **SHORTS** | **0x400** | bit 0 READY_START, 2 DISABLED_TXEN, 3 DISABLED_RXEN, **4 ADDRESS_RSSISTART**, 5 END_START, 17 TXREADY_START, 18 RXREADY_START, 19 PHYEND_DISABLE, 20 PHYEND_START |
| INTENSET00 | 0x488 | 3 ADDRESS, 6 END, 7 PHYEND, 11 CRCOK, 12 CRCERROR, 15 EDEND |
| STATE | 0x520 | |
| EDCTRL / EDSAMPLE | 0x530 / 0x534 | EDCNT 0.., EDPERIOD 24..; EDLVL |
| FREQUENCY | 0x708 | |
| **RSSISAMPLE** | **0x718** | 7 bits, read as -dBm |
| CRCSTATUS / RXMATCH / RXCRC / PDUSTAT | 0xE0C / 0xE10 / 0xE14 / 0xE1C | |

Correction: the older notes (radio_window.md, the mouse's `RADIO+0x400 &= ~0x20000`) were reading SHORTS without the name; 0x200 is not SHORTS.

## 2. SHORTS writes: can ADDRESS_RSSISTART be added? (V)

Every SHORTS write in both images, by function (`fwir.py touch RADIO+0x400` + the stores read one by one):
* **Absolute 0, stop / teardown only.** Mouse `0x0E071334` (radio stop: SHORTS = 0, INTENCLR all, DISABLED cleared, TASKS_DISABLE) and `0x0E072150`
  (link teardown). Dongle `0x0E0B39CC` (rf_test thread's stop) and `0x23001014` (`str r2, [TIMER020 + 0x4000 + 0x400]` = RADIO SHORTS = 0, with the
  slot timer's CCs zeroed: the link stop, called from IRQ 40 and the protocol thread).
* **Read-modify-write everywhere else**, only `orr` / `bic` of other bits: mouse radio_ack (`bic #4`, `bic #0x20000`), slot_start_tx (`bic #4`),
  slot_end (`orr #4`), rf_rx_recv (`orr #4`, `orr #0x40000`), `0x23003344` (`orr #0x20000`, `bic #4`), the init helpers (`orr #1`, `#0x21`,
  `#0x80000`, a literal `orrs`); dongle radio_isr (`orr #1` twice), the slot timer (`bic #1`), rf_rx_recv (`bic #1`), rf_test (`orr #1`, `#0x21`,
  `#0x80000`).
* **Result:** bit 4 set once survives every running-time write and is cleared only when the link stops. A telemetry hook sets it (one `orr`) where
  the radio is armed for a receive, or (simpler, no SHORTS at all) writes TASKS_RSSISTART in the ADDRESS interrupt: the dongle's radio interrupt
  already runs at ADDRESS (it clears TIMER020 there, sof_servo.md), and the frame's payload is still on air for ~20 us after ADDRESS (H: 16 + 40 bits
  of preamble + address at 4 Mbps = 14 us before ADDRESS, ~32 us total). RSSISAMPLE is then read at END. **U** until measured: RSSI settling time on
  the H20 (the 54L pages give ~0.25 us, P).

## 3. Channel changes: who hops, and when (V)

* Both ends have the same leaf `set_freq(r0)`: FREQUENCY = r0, a bit cleared in 0x70C, a task at +0x7C. Mouse `0x23001CA8`, dongle `0x23000FD0`.
* **Mouse** callers: `0x23001FA2`, `0x23002026` (radio_ack), `0x23002D90`, `0x23002F8E` (slot_start_tx), `0x230031D4`. Rule (V, README_stats): hop
  after 4 slots in a row without an exchange (misses and idle slots both count); channel index `0x2300A95C`, table `0x2300B3A0` (5 entries, from the
  connect frame).
* **Dongle** (slot timer interrupt `0x230010D8`, a switch on the slot state `[0x23006E18 + 0x189]`): at a slot end in the waiting state, the miss
  count `[0x23006FA8]` grows by 1 if the flag `0x23008418` is set (then cleared), else by 2 (`0x2300117A`); at the threshold `[0x23006FA4]` (a run-time
  value, **U**) it resets and steps the index `[0x23008008 + 2]` to `(i + 1) mod 5`, reads the channel from the table `0x230083C6`, keeps it in
  `0x23008423` and calls set_freq (`0x23001168`, `0x230011BC`). A second path alternates two channels from `0x23002EAB` by `0x23008422 & 1`
  (`0x230011D4`): the search / pairing mode (**H**). The radio interrupt also calls set_freq (`0x23001D52`).
* **Consequence:** each end decides from its own miss count. A lost ACK is a miss for the mouse and a received frame for the dongle, so the two
  can hop in different slots and re-meet by searching (**H**). The tracers record each end's hops with its own count; a "hop desync" (one end
  hopped, the other did not) is a measured event, not an alignment anchor to rely on.

## 4. Sequence numbers (H)

No field on air counts frames: the frame is header, buttons / flags, wheel, dx, dy (plan/02; "no spare bit in the flags byte"). Joining the two ends'
records therefore uses hops (approximate, section 3), the loss pattern, and the dongle's slot re-anchoring at ADDRESS. An optional sequence byte
needs a frame change on both ends: a later option (plan/19 T4b), not a dependency.

## 5. The dongle's missed-slot detection (V)

The slot timer interrupt (`0x230010D8`) with the slot state 4 (waiting for a frame) at its slot end is a slot without a frame: it re-arms RX
(SHORTS `bic #1`, two tasks, ADDRESS / END cleared, state 6) and runs the miss count of section 3. That is the counter's "missed" site.
