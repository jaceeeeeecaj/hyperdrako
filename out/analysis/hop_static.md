# Hop protocol: static reads for plan/20 (2026-11-16)

Labels as in `link_telemetry.md`. Disassembly of the RAM-resident blocks at their RUN address (dongle RAM = flash + 0x14F3C2E4, mouse RAM = flash
+ 0x14F7A1A4; `work/ram_dis.py` for the mouse).

## S1. Where the dongle's 5 link channels come from (V)

* **Generator `0x23000E90`** (flash `0x0E0C4BAC`), called at link start (`0x0E0B4B90`) and when a pairing / connect request is answered
  (`0x23001B92`). For k = 0..4 it picks **one channel from sub-band table k** at flash `0x0E0C421D + 21*k` (byte 0 = count, then the channels):

  | k | candidates (MHz) |
  |---|---|
  | 0 | 2414 2415 2419 2420 2424 2425 |
  | 1 | 2445 2454 2455 2459 2460 2464 2465 |
  | 2 | 2469 2470 2474 2475 2476 2477 2478 |
  | 3 | 2404 2405 2406 2407 2408 2409 2410 |
  | 4 | 2429 2434 2435 2439 2440 2444 2449 |

  The pick uses the Park-Miller generator (16807, 127773, 2836 = `0x41A7`, `0x1F31D`, `0xB14`), with rejection sampling on a bit mask. A pick
  within 2 MHz of either of the two search channels (`0x23002EA7`, from the 39-entry table) is rejected. It writes `hop_table[k]` at
  `0x230083C6`.
* **The seed is the link address.** `0x23006DB4` = `[rf_cb_table + 0xC]` (= `0x23006DE8`) at link start (`0x0E0B4B84`). The radio ISR fills
  that word from bytes 0x4C..0x4F of the mouse's connect request (`0x23001B3E..`, `0x23001F58`). The address is fixed per pairing, so the set
  is **the same at every link-up and after every replug**. That explains run 2 (M). Run 2's set 2424 / 2459 / 2474 / 2404 / 2444 is one
  channel from each of k = 0..4, in table order.
* The sequence therefore steps through the sub-bands in the order 2414..2425 -> 2445..2465 -> 2469..2478 -> 2404..2410 -> 2429..2449.
  Neighbours are at least ~10 MHz apart, but not 22 MHz: 2424 -> 2459 is fine, 2404 -> 2429..2449 can be 25 MHz, 2429 -> 2414..2425 can be
  4 MHz. **Each sub-band overlaps Wi-Fi channel 1, 6 or 11** except parts of k = 2 (2474..2478 are above channel 11's 2472 MHz edge).
* **The set reaches the mouse in the dongle's `0xAD` reply** to a connect request (`[r4+0x48] & 0xFFFF00 == 0xDA0A00` or `0xDA0300`):
  `0x23001B96..0x23001BBA` copies the 5 bytes into the reply frame. The mouse copies them to `0x2300B3A0` (`0x0E087DD2`).
* **Consequence for H2 / a static set:** the set is decided in one dongle function at every link-up, and the mouse takes whatever arrives. Any
  5-channel set (static or scanned) is a **dongle-only** change: replace `hop_table[0..4]` after `0x23000E90` returns, or replace the function.
  One constraint applies: keep the set more than 2 MHz away from the two search channels (the stock rule; the reason is **H**: the search mode
  must not sit on a link channel).

## S2. The downlink (dongle -> mouse in the ACK) (V)

`ack_payload_build` `0x230015C4(buf)`: `buf[0]` = length, `buf[1]` = header (written elsewhere). Then one of:
* grid correction pending (`0x2300841C`): `buf[2..3] = 0xAA, [0x2300841B]`, length 3;
* otherwise a queued message, if queue 1 has one (`0x230025B8`): 5 bytes popped into `buf[2..6]`, length 6. Messages are queued by
  `0x23001614(type, data, len)`, which splits them into 4-byte chunks with a header byte `seq << 4 | last << 3 | type` (the settings / protocol
  downlink);
* otherwise the keep-alive `0xA8`, length 2.

So there is one downlink slot per ACK, of at most 5 payload bytes in stock use (PCNF1 MAXLEN is 64, so the radio allows more, **U** whether
the mouse's receive buffer does).

## S4. What a stock mouse does with a downlink byte it does not know (V)

The mouse's ACK handler (`0x2300218E`, flash `0x0E087FEA`) checks the header's sequence bit (bit 1 of `+0x147`) against `0x2300B203` (a
duplicate filter), then branches on payload byte 0 (`+0x148`):
* `0xAA`: flip the filter, CC3 = period + byte (the grid correction, sof_servo.md);
* `0xA8`: nothing;
* **anything else**: unless `0x2300369C` says busy, flip the filter, copy the 5 bytes to `0x2300B1B5` (length 5 at `0x2300B1B4`) and call the
  message callback `[0x23009E20 + 0x44]`.

**A new downlink code such as `0xAB` is not ignored by a stock mouse.** It is handed to the message layer as a fragment (header `0xAB` = type 3,
last chunk, seq 10). Therefore:
* the hop dongle may send `0xAB` / `0xAC` **only to a mouse that has announced the feature** (an uplink capability mark; where to carry it is
  a read still to do, **S4b**: a spare byte of the connect request `0xDA..` frame is the first candidate);
* the new codes share the single sequence bit with `0xAA` and the messages. One downlink item is in flight at a time, and the hop items need a
  priority rule against the grid correction (grid first, it is time-critical).

## S7 / S8. The dongle's hop rule (V)

Slot timer ISR `0x230010D8` (IRQ 40), switch on the slot state `[0x23006E18 + 0x189]`:
* States 4 and 5 (waiting for a frame) at the slot end: re-arm RX (state 6). Then the miss count `0x23006FA8` += 1 if the flag `0x23008418` is
  set (the flag is then cleared), else += 2. At `>= 0x23006FA4`: count = 0, index `[0x2300800A]` = (index + 1) mod 5, channel =
  `hop_table[index]` -> `0x23008423` -> `set_freq` (`0x23000FD0`: FREQUENCY, then a task at `+0x7C`).
* State 3 (`0x2300117E`): += 1 up to the threshold, then the same hop.
* States 1 and 3 with `[r1+8]` set: the search mode, alternating the two search channels `0x23002EAB[i & 1]`.
* **The threshold depends on the polling rate** (`0x23001700`, a switch on the rate code): 12, 8, 6, 4, 4 ... slots (with a slot divisor
  `0x2300841E` = 8, 4, 2, 2 ...). In the radio ISR, a received frame with `count + 1 >= threshold` takes 1 off the count and increments
  `0x23008418` (`0x230020D0..`). So frames slow the walk to the next hop, but they do not reset it.
* FREQUENCY is written in three places: the slot ISR (hop and search), the radio ISR (`0x23001D2C`: after a connect, channel `0x23008423`), and
  `rf_rx_recv` (`0x23001244`, the receive-thread arming). `0x0E0B3CA0` belongs to the rf_test thread. In hop mode, all three link sites must
  follow `ch(SN)`.

Still open: S3 (the mouse's grid while idle / asleep), S5 (does every slot re-ramp), S6 (the dongle's slot timeline), the mouse side of S7, S4b.

## S5 / S6. Re-tuning and the slot timeline (V for the code and the DPPI wiring, D for the task offsets, U where noted)

* **Task offsets (D, radio-core SVD):** TXEN `+0x00`, RXEN `+0x04`, START `+0x08`, STOP `+0x0C`, DISABLE `+0x10`; SUBSCRIBE_x at `+0x100 + same`;
  PUBLISH_ADDRESS `+0x30C`, PUBLISH_PHYEND `+0x31C`. `+0x70C` and `+0x7C` (written by `set_freq` after FREQUENCY) are **not in the SVD**. An
  undocumented strobe right after a FREQUENCY write reads as "re-tune now" (**H**).
* **Mouse (radio_window.md wiring, task names now resolved):** CC0 -> DISABLE, CC1 -> TXEN, CC2 -> STOP, CC3 -> START, PHYEND -> RXEN (the ACK
  window). **The mouse ramps up from DISABLED in every slot**, so a FREQUENCY written before CC1 costs nothing. A per-slot channel on the mouse
  is free.
* **Dongle (`0x0E0B4814`):** TIMER020 CC2 -> RADIO STOP, CC3 (the slot boundary, clear-on-compare) -> START; RADIO ADDRESS published on DPPI
  ch 2 (the capture). Its receiver **stays enabled across slots** and is restarted with START at each boundary, with no ramp. On a received frame
  the radio ISR ramps to TX for the ACK (`0x230020A2`: SHORTS READY_START, TXEN) and back to RX (`0x23001D10` / `0x23001D6E`: RXEN).
  * After every exchange, the next RX begins with an RXEN ramp. A FREQUENCY written before it is **free**.
  * On empty slots there is no ramp. A change there goes through `set_freq`'s `+0x7C` re-tune, which stock already uses for every hop. Its
    settling time is **U**. The tracer measures it as frames in the slot right after an empty-slot hop.
* **Free time per slot on the dongle (H, from sof_servo.md):** the frame's ADDRESS arrives about 17..21 us after the boundary (CC4). Frame + ACK
  with ramps end about 100 us in. STOP is at CC3 - 20. So **~110 us are free at 4 kHz (250 us slots) and close to nothing at 8 kHz (125 us)**.
  * Consequence for plan/20 §5: the slot-tail RSSI check of candidates fits at 4 kHz and below.
  * At 8 kHz candidates are checked only in empty slots after a run of empties, at most 1 in 8. A wake frame that lands on such a slot is
    retried in the next slot (+125 us once).

## S3 / S7 (mouse). The idle slot and the mouse's hops (V, FWIR blocks of the slot-start function `0x23002D10`, IRQ 40)

* While the link is up, the mouse runs its slot every period. In state 8 (last frame acked), `frame_builder` makes the next frame. With nothing
  to send there are two outcomes:
  * a **silent slot** (`0x23002F62` .. `0x23002F9C`: RADIO DISABLE, no TX). It counts `0x23009E90` toward `hop_counter`, then
    `hop_idx = (i + 1) mod 5` and `set_freq` (`0x23001CA8`);
  * a **keep-alive** `0xA8` (`0x23002D04`, sent from `0x23003060`) on conditions at `0x23002E2A..`: the counters `0x2300B39C` / `0x2300B39D`,
    and the flag `0x2300B200`, which is set when a grid correction was applied. **H:** a periodic keep-alive every `[0x2300B39D]` idle slots.
* A slot with a frame that gets no ACK (state 4 -> 6, a resend) also counts toward the hop (`0x23002D64` / `0x23002D74`).
* `set_freq` callers on the mouse: the two above, the link-down / search path (`0x2300316A..`: it walks `hop_table + 5` = the search channels)
  and the radio_ack sites (link_telemetry.md 3).
* So the mouse and the dongle both hop after a count of slots without an exchange. Idle slots count on both ends. That confirms the
  "silence is the shared clock" reading in plan/20 §2. The mouse's grid keeps running while the link is up, idle or not. **Still U:** whether a
  deep sleep (long idle, the power path) stops the grid. That matters only for the wake path, and the anchor rule (§4.4) covers it either way.
