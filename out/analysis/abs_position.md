# Absolute position: where it would go (stage 1 notes, in progress)

V = read in the disassembly, not yet exercised in emulation; H = inferred; U = unknown.
Receiver Cpurad image `54H_dongle_Cpurad_App_v01.09.02.05.hex`, read with `work/dongle_dis.py`.

## Receiver radio-core RX dispatcher `0x0E0C49F0` (V)

* `0x0E0C53E4` pops one received frame from the radio FIFO into the stack (`sp+0x10`): `[0]` length, `[1]` header, `[2..]` payload.
* Header byte (same layout the mouse fragmenter builds): `type = hdr & 7`, `last = (hdr >> 3) & 1`, `seq = hdr >> 4`.
  Types 2..6 are dispatched through a `tbb` at `0x0E0C4A1E`: 2 -> `0x0E0C4A28`, 3 -> `0x0E0C4A92`, 4 -> `0x0E0C4AE2`,
  5 -> `0x0E0C4B14`, 6 -> `0x0E0C4B52`. Anything else is ignored.
* **Type 2 is the motion frame** (V): it builds an 8-byte entry on the stack and queues it with `0x0E0C44BC(2, entry, 8)` (queue 2,
  the one the USB forwarding thread drains):
  * `entry[0]` = `frame[2] & 0x1f` (button bits)
  * `entry[1]` = `0xFF` (or `0xFE`, or the mode value `r2`, by `frame[2] >> 6`)
  * `entry[2..3]` = halfword at `frame[3..4]` = **dx, 16 bit**
  * `entry[4..5]` = halfword at `frame[5..6]` = **dy, 16 bit**
  * a frame of length 1 carries buttons only (no dx/dy)
* Types 3, 4, 5, 6 reassemble multi-frame messages into per-type buffers and queue them with `0x0E0C4508` (type 4 = the status feed
  of `status_packet.md`).

## What this means for absolute coordinates (H)

* **The air frame already has 16-bit dx and dy, and the queue entry keeps them 16-bit.** An absolute running total (mod 65536) fits the
  same two fields with no frame-size change, so the number of bytes on the air does not grow.
* **The natural place for `delta = new - baseline`** is where the entry is built (`0x0E0C4A60..0x0E0C4A6C`, the two `ldrh/strh` that copy
  dx and dy): subtract the baseline, store the new total as the baseline, push the difference. Everything after it (queue 2, forwarding
  thread, `hid_device_submit_report`) stays stock.
* A repeated frame then gives delta 0 by itself. An out-of-order frame needs the sequence nibble (`hdr >> 4`, 4 bits): U whether the
  lower layer already drops duplicates before this function (it must, for retries, see below).
* Mouse side: the motion payload is built by `sensor_motion_callback` (`CRDRAKO_54H_mouse_firmware_arch_analysis_en.md`, "accum_dx") and
  `radio_build_motion_hid_frame`. U: the exact address in the v01.09.02.05 mouse image and whether the accumulators are cleared only on ACK.

## Not found yet (needed before any build)

1. Where retries / duplicates are dropped (the ACK path, `0x0E0C53E4` and below).
2. The mouse's frame builder address and the accumulator clear.
3. Frame airtime and the slot budget per rate (decides what 2x sends fit at 4 and 8 kHz).
4. The dongle's hop logic and how the mouse learns the dongle's slot clock without ACKs.

## Mouse motion callback `0x0E0705F8` (V, read in `stock.asm`)

* Per sensor sample (`r0` = sample; `[r0]` = has-motion flag, `[r0+2]` = dx, `[r0+4]` = dy): `0x2300A94E += dx` and `0x2300A94C += dy`
  (16-bit accumulators, `ldrh/add/strh`).
* If the link-state getter `0x0E084E98` returns 7, both accumulators are zeroed and nothing is sent (motion in that state is dropped).
  Otherwise, if `dx | dy` is non-zero, the sum goes out with `0x0E084EA0(9, {dx at sp+8, dy at sp+0xA})`, and **the accumulators are
  cleared when that call succeeds** (`0x0E070704`: `strh 0` to both). When it fails (the 8-deep radio queue is full) they keep
  growing, "merged into the next packet" (`README_stats.md`).
* So "ACKed" at this level means "accepted into the radio queue", not "acknowledged on the air". The air-level retry (frame stays at
  the head of the queue and is resent in the next slot) is a separate mechanism in the slot-end code.

## Consequences for the design (H)

1. A **running total** is a two-line change here: stop zeroing `0x2300A94C/E` on success (and in state 7), and send the total instead of the
   sum. The accumulators are already 16-bit and already wrap, which is exactly the modulo-65536 arithmetic the dongle's
   `delta = new - baseline` needs.
2. **The real latency gain is at the slot-end frame build, not here.** A retried frame today carries the data it was queued with.
   With totals, the (re)send can overwrite the dx/dy fields from the live totals just before the frame goes out, so a retry is never
   stale. That is an edit in the slot-end handler (`0x23002D10`), where the lock already hooks in. U: how the queued entry is copied
   into the radio buffer.
3. **State 7 drops motion today.** With totals nothing is lost in any state: the dongle's rule decides whether to catch up or resync.
4. **Buttons:** the same frame carries the button bits in `frame[2] & 0x1f`; an edge counter for short clicks would need a free field
   (U: whether `frame[2]` bits 5..7 are free; the dongle reads bits 6..7 as a mode, `0xFF/0xFE` markers).

## Mouse TX path in detail (V, read in `stock.asm`)

**Enqueue** `0x0E088718(type, buf)` (the `0x0E084EA0` thunk lands here, RAM `0x230028BD`): it feeds three small radio queues through
`0x0E0892B4(queue, data, len)`: type 7 -> queue 0, 1 byte (`buf[2]`, buttons; only when it differs from the last one in `0x2300B20A`),
type 8 -> queue 1, 1 byte (`buf[3]`, wheel), **type 9 -> queue 2, 4 bytes (`buf[4..7]` = dx, dy)**. Types 4 and 5 go through the
fragmenter `0x0E0886A8` (5 data bytes per frame; status messages).

**Frame builder** `0x0E088A20(buf = 0x2300B174)`, called from the slot-end handler `0x0E088B6C` in state 8 when no frame is pending
(`0x2300B1F4 == 0`):
* pops queue 0 (buttons -> `0x2300B20D`, `& 0x1f`), queue 1 (wheel byte -> `0x2300B20C`), queue 2 (dx, dy as two signed halfwords) with
  `0x0E089328(queue, dst, len)`;
* if all three are empty it returns 0 (no frame; idle slots use the `0xA8/0xA9` keep-alive frames instead);
* the motion frame it writes: `buf[0] = 7` (length), `buf[2] = 2` (header: type 2), **`buf[3]` = flags**, `buf[4..5]` = dx, `buf[6..7]` = dy.
  Flags: bits 0..4 = button bits (queue 0 OR the remembered state), bit 5 = `~wheel bit 7`, bits 6..7 = `wheel magnitude & 3`.
  The dongle's `frame[2]` is this `buf[3]` (one byte of radio header in front), so all of it matches section 1.

Findings for the design:
1. **There is no spare bit in the flags byte** (5 buttons + 3 wheel bits). A button edge counter needs another byte. The frame has room:
   the radio payload length is a byte, and the dongle copies only what it reads. U: the maximum payload per frame and the airtime cost.
2. **A pending frame is resent as it stands.** The builder only runs when the previous frame was acknowledged (`0x2300B1F4 == 0`). While a
   frame waits for its ACK, `0x2300B174` is transmitted again unchanged, so a retry carries stale dx/dy. The place to refresh them is the
   slot-end wrapper just before the radio start: rewrite `buf[4..7]` from the live totals (`0x2300A94E/A94C` if they stop being cleared).
3. Buttons are carried as queued states (every press and release becomes its own queue entry), so stock never loses a button edge as long
   as the ACK/retry works. Without ACKs a lost frame would lose an edge: the design needs the repeat or the edge counter for buttons.

## Dongle -> mouse direction (partly read, V for what is listed)

* The dongle's ACK/downlink frame is built at `0x0E0C52E0(buf)`: with a flag set it sends `{len 3, hdr 0xAA, one state byte}`;
  otherwise, if the dongle's downlink queue 1 has data, it sends 5 bytes of it (`0x0E0C6268`), else the keep-alive `0xA8` (len 1).
  So the dongle already puts a small payload in every ACK slot. That is the carrier a "sync / quality" message would use.
* The software queue at `0x23006E18` (state of the radio thread) is read by `0x0E0C53E4`; the writers are in the radio ISR code
  (`0x0E0B4940..0x0E0B4D24`) and in the RAM-resident part (`0x0E0C4DB0..0x0E0C5280`). **Where retried frames are recognised
  as duplicates has not been found yet** (the sequence nibble `hdr >> 4` is available to the dispatcher, but no compare was seen in it).

## ACK dependency map (what the mouse uses a received ACK for)

The question behind the design: with absolute totals, which of these still need an ACK, and which do not?
Labels: V = read in the code or in `README_stats.md`; U = not yet found.

| # | Consumer of the ACK | What it does today | Needed with absolute totals? |
|---|---|---|---|
| 1 | **Pending frame release** (`0x2300B1F4`, builder `0x0E088A20`) | The next frame is built only after the previous one was acknowledged; until then the same buffer is resent | **No for position** (the next frame carries the newest total; a lost one is covered). **Yes for button edges** until they are repeated or counted |
| 2 | **Hop counter** (`0x23009E90` against limit `0x23009E8C`, then `0x0E087B04` picks the next channel from the table `0x2300B3A0`) | 4 slots in a row without an exchange, idle slots included, -> hop | **Yes, unless replaced**: this is the only way the mouse learns a channel went bad. A no-ACK scheme needs the dongle to report misses in the ACK slot that is still listened to now and then |
| 3 | **Connected flag** (`0x2300B20F`) and state 7/8 (`0x0E084E98`) | Link up/down; state 7 drops motion; status messages only go out when the state is 8 | **Yes** (keeps pairing, reconnect and the dock feed as stock) |
| 4 | **Link quality** (`0x2300B395`, filter `0x0E088872`) | Feeds the status byte 6 and the dock's signal number | Optional, but the dock bars need some input |
| 5 | **Slot timing / clock sync** | The mouse's slots follow the dongle's clock (`README_latency.md`, stage 4) | **Yes, but not every slot.** Where exactly the timer is corrected after a receive is **U**; it decides how often the radio must listen |
| 6 | **Downlink data** (settings from the host, `0xAA` frames) | The dongle puts it into the ACK slot | **Yes**, on a slower schedule (any listen window) |

So the ACK is not needed for the position data once totals are used (row 1). The links that do need a listen are 2, 3, 5 and 6, and none of them has
to happen every slot. That points to "send on most slots without listening, listen on every Nth slot" as the shape of the scheme, with N
limited by clock drift (row 5) and the miss detection delay (row 2).

## Numbers that decide N and the repeat count (measure on the mouse, `ko1 cfg stats`)

* `no_ack / tx_attempts` per rate in normal use: how often the ACK path matters at all (the repository's earlier runs: 0.1 to 1.3 % of sends).
* `max_miss_run`: how long a loss burst lasts, which sets how many packets a repeat has to cover.
* `hops` per minute: how often the channel changes.

## Slot timing: what was read (partly H)

* The radio timer ISR (`0x23003231`, flash `0x0E08908C`) dispatches on compare events: CC at `+0x158` runs the slot-end handler `0x0E088B6C`,
  CC at `+0x14C` runs `0x0E0887B0` (the other half of the state machine), `+0x150` and `+0x154` run two callbacks from a table.
  The disassembler marks this block as data (RAM code); read with `work/dongle_dis.py`.
* The slot-end handler arms the next slot's compares from constants (`0x2300A962` = slot length, minus 0x29 and 0x3f for the TX and RX
  window compares): the slot grid itself is not recomputed from the ACK.
* **H:** the correction happens where a received frame is time-stamped. At `0x0E0891A0..0x0E0891C4` a capture register (`+0x55c`) is compared
  with a stored halfword (`diff - 0x0A` against `0x55`) before the receive window is closed: a phase check of the incoming frame
  against the local grid. Not confirmed as the resync. **U:** whether it moves the grid, and how fast.

Decision (with the user): build one firmware that does both the totals and the gated listening, with a handshake so a mouse with this
firmware falls back to stock behaviour on a stock dongle (and the reverse). The listening interval N and the repeat count come from the
stats numbers; the sync question is settled by a short diagnostic build if reading the code does not settle it.

## Result: the mouse's slot grid is not retimed from anything it receives (V from the code, consistent with `ko1 cfg radiolog`)

> **Correction (2026-10-27):** this holds for ordinary ACKs only. The ACK handler also accepts a dedicated correction frame (`0xAA` in the payload, handler `0x0E087FEA`, RAM-resident code that `stock.asm` marks as data) that rewrites the slot timer's CC3 and the other compare values; the dongle sends it from its host-SOF phase measurement. See `sync_map.md`, result 2. README_latency's "slots follow the receiver" was closer to the truth than this section.


* The slot grid is Timer020 (`0x53028000`): CC3 (`+0x54C`) is the period (from `0x2300A962`), CC0..CC2 and CC4..CC6 are offsets in it.
  Every write to `+0x540..+0x558` in the RAM-code block was listed (`0x0E087B66..7E`, `0x0E087DB8..DC0`, `0x0E087E44..4C`,
  `0x0E088006..36`, `0x0E08808C`, `0x0E08817C..84`, `0x0E08841C..50`, `0x0E0884E8..504`, `0x0E0888xx`, `0x0E088E30..34`): they belong to
  the setup after a link loss / channel change (`0x0E087B20`, `0x0E087B98`), a rate change (`0x0E0887B0`, `0x0E0888xx`) and the
  initialisation. **None is in the steady-state ACK path.**
* The ACK/receive handler is `0x0E087CB4` (RADIO events, `tbh` on the slot state `S-1`). In S=4 (frame sent, waiting) it goes to
  `0x0E087E90`: if the "valid ACK received" flag is set it clears bit `0x20000` of the radio register at `+0x400`, sets **S = 8** and
  clears the flag; otherwise it sets **S = 6**. No timer register is written. The timestamp check in `0x0E0891A0` (capture `+0x55C` against
  the expected time, window 0x55) only accepts or rejects the frame.
* Consequence: in steady state the mouse transmits on a fixed period of its own clock; the **dongle** has to follow the mouse. The statement in
  `README_latency.md` that "the radio slots follow the receiver's clock" was a hypothesis and is not supported. The mouse can stop listening
  without losing timing, because it never used what it heard for timing. What an ACK still does on the mouse:
  1. S 4 -> 8 vs S 6 (resend of the same buffer `0x2300B174` instead of building a new frame),
  2. the miss counters that decide a channel hop (`0x2300B396/B398`, `0x2300B1FF/B397`, `0x2300B39D`) and the link-up/down state,
  3. link quality, and the downlink data in the ACK slot.
* A gating patch therefore needs: (a) S forced to 8 on a slot where the ACK is not expected (set before the slot-end ISR runs), (b) the RX
  window switched off in those slots (the DPPI channels set up around `0x0E088D4C..78` and `0x0E087D2A..40`: not mapped yet), (c) a listen
  slot every N slots that feeds the miss counters. (b) is the part that needs care.
* Measured on the mouse (`radiolog`, 2 and 4 kHz): no timing steps above 8 us in 66k and 200k slots; unacknowledged sends were 2.3 % (2 kHz)
  and 3.5 % (4 kHz) of the sends in those runs.

## Plan (agreed with the user)

1. Running totals on the mouse + `delta = new - baseline` on the dongle, with a handshake so each side falls back to stock behaviour with a stock partner.
   Button edges need an extra byte (no spare bit in the flags byte); retried frames get their dx/dy refreshed from the live totals at the slot end.
2. Gated listening: ACK forced to "received" on skip slots, receive window off in those slots, a listen slot every N slots to feed the hop and
   link counters. The mouse's own timing does not need what it hears (see the result above).
3. Repeat send / backup channel.
4. Dynamic phase redesign, including: settable min/max lead (the user found 84..96 us works best and 76 us does not), and a
   **feed-forward trim of the read period** (a measured constant drift of about 1.1 to 1.3 permille between the read timer and the radio grid,
   from the idle-only `radiolog` figures; the busy-slot figures are biased 2-3x for a reason not yet known) so that retimes only handle the
   residual. Needs a long idle-only drift measurement per rate first. With running totals, retiming during motion can be bolder too.
Space for all of this: ripple control and angle snap may go; some sensor fps presets may be reduced.

## Dongle side: where the subtraction goes and where the baseline can live (Cpurad `54H_dongle_Cpurad_App_v01.09.02.05`, V from the disassembly)

* **Receive chain:** radio ISR -> software ring queue 0 (`0x23006FC4`, struct below) -> `0x0E0C49F0` (the dispatcher, thread context) pops
  one frame with `0x0E0C53E4` -> motion (type 2) is rebuilt as the 8-byte entry `{flags&0x1f, 0xFF, dx, dy}` and handed on with
  `0x0E0C44BC(2, entry, 8)` (allocates a 0x18-byte message, FIFO) -> the protocol thread `0x0E0C46B4` -> ... -> USB. The dx/dy are copied by the two
  `ldrh/strh` pairs at `0x0E0C4A60..6C`.
* **Ring queue struct** (`0x280` bytes each, `0x23006FC4 + 0x280*q`, built by `0x0E0B2214`; put `0x0E0C61F4`, pop `0x0E0C6294`):
  `+0` full flag, `+1` empty flag, `+2` write index, `+3` read index, `+4` capacity (0x19), `+5` entry size (0x19), entries from `+0x0C`,
  25 bytes each: one length byte, then up to 24 data bytes. A pop only advances the read index; the entry stays in memory until 25 later puts
  overwrite it.
* **(REFUTED, see below) A baseline with no new dongle RAM:** the previous motion frame is still in the ring of queue 0 when the dispatcher handles the current one
  (entry `read index - 2` after the pop), and with running totals its dx/dy ARE the previous absolute totals (the dispatcher never rewrites the
  stored frame). So `delta = new - previous entry's totals` needs only a read of the ring. Status/keep-alive frames can sit between two motion
  frames, so the code looks back a few entries for the last type-2 frame; none found (first frame after a pairing/long gap) -> delta 0 (resync).
  Cost: no proof of free RAM is needed. Risks: the entry layout must be checked in emulation against the real put/pop, and a flood of >24 frames
  between two motion frames loses the baseline (-> resync, harmless).
* **Free RAM, for reference:** the image's interrupt stack top (vector table SP) is `0x23013E80`; nothing above it was shown to be unclaimed (other
  cores/shared memory), so no static RAM is used.
* **Code space and safety:** the Cpurad has never been functionally patched (only the canary). A crash before USB is up has no recovery from the
  host; SWD on demand brings it back (plan/48). The hook sits in the dispatcher, after USB is up; it must be proven in emulation (the dispatcher against the real queue code) before
  any flash, and the first flash should be a hook that does nothing (a counter-free pass-through) to prove the mechanism on the dongle.

### Correction: the ring is not a durable baseline (found while building the harness)

* The mouse also sends idle / keep-alive frames (`0xA8`, `0xA9`), and the radio ISR puts every received frame into queue 0, which the dispatcher
  then ignores by type. At 8 kHz the 25 entries are overwritten by idle frames within about 3 ms, at 4 kHz about 6 ms. A motion that starts after a pause
  would find no previous motion frame, so its first delta would be thrown away. That loses counts that stock never loses. **The ring cannot be the
  baseline store; the dongle needs a few durable bytes** (x total, y total, a valid flag).
* Candidate places, none proven yet: (a) the unused queue structs (the dongle has seven `0x280`-byte ring queues at `0x23006FC4`; queue 0 is the
  receive queue, the transmit queue to the mouse is another; which of the rest are never touched is not yet proven from the callers),
  (b) the 3 spare bytes at the end of each queue struct (`0x0C + 25*25 = 0x27D` of `0x280`; too small for 5 bytes in one struct),
  (c) a retention register of the SoC (unproven), (d) the Cpuapp image's RAM (wrong core).
* **Code space for the hook is also open.** The hook needs about 100 bytes in the dongle Cpurad flash (same-size patches only). No padding run,
  `nop` field or provably dead function was found yet (a linear scan finds 81 unreferenced functions, but several are the RAM-resident thread entries
  referenced only at run time, so the scan is not a proof).

### Harness (`out/dongle_emu.py`, V)

* Loads the dongle Cpurad image into Unicorn, builds queue 0 with the real layout (base `0x23006FC4`, header `full, empty, write idx, read idx, capacity 0x19,
  entry size 0x19`, entries from `+0x0C`: length byte then data), and runs the real dispatcher `0x0E0C49F0` with the real queue code
  (`0x0E0B4D50`, `0x0E0C3076`). It needs `0x23006E18` = 1 (ready word) with byte `+4` = 1, and `0x23008152` = 1 (link up, else motion is not handed on).
  The only stub is `0x0E0C44BC`, which records the 8-byte entry `{flags & 0x1f, mode, dx, dy, 0, 0}`.
* A motion frame `[7, 0x02, flags, dx, dy]` comes out as `01 00 34 12 78 56 00 00` for `dx = 0x1234`, `dy = 0x5678`: the entry layout of this note is right.
* The header byte of a stock motion frame is always `0x02` and the dispatcher ignores bits 3..7 of it for type 2, so a mouse can mark "absolute totals" with
  bit 3 (`hdr = 0x0A`) without a stock dongle misreading the frame's type; a stock dongle would still read the totals as deltas, so the mouse feature stays
  off until the dongle is patched.

### Which dongle ring queues are used (static, V from the disassembly)

* Only seven functions reference the queue array literal `0x23006FC4` (init `0x0E0B2220` and the variant at `0x0E0B4D2C`, get `0x0E0B4D50`, and the RAM-block
  put/peek/pop/count/flag functions `0x0E0C610C`, `0x0E0C616C`, `0x0E0C61F4`, `0x0E0C6268`, `0x0E0C6298`, `0x0E0C62D4`, `0x0E0C6308`). Their callers pass the queue index as a
  constant: **0** (the receive queue: get at `0x0E0C53FE`, flag read at `0x0E0C5BFC`, put at `0x0E0C4B92` with `r0 = 0`) and **1** (the downlink queue: put at `0x0E0C5388`, peek in the
  ACK builder `0x0E0C5310`, pop at `0x0E0C5BC8`). The init loop `0x0E0BD522..` creates queues 0..6. No call site uses 2..6, so **queues 2..6 (5 x 0x280 bytes) are
  initialised and never used by the Cpurad**. Queue 6 is at `0x23006FC4 + 6*0x280 = 0x23007EC4`; the baseline would live in its unused entry area (e.g. `0x23007EE4..0x23007EE8`).
  Not a proof against a computed index; the checker would also guard every write of the patch code to that region and the emulation can fail any stock write into it.

### Limits of extending the image past its end (B)

* The flasher's `erase` takes no address or length: it erases the whole MCU slot, so there is no host-side range. Our `ko1 fw` refuses images over twice the stock size
  without `--force`; that is our own check. The panel's program command carries an absolute address for every 32-byte packet.
* Unknown (U): (1) whether the bootloader accepts program addresses beyond the stock end, (2) whether the SoC's memory protection lets the radio core read/execute there, (3) what lies beyond
  the end (another partition, or free MRAM). The Cpurad image ends 4 bytes into a 4 KiB page (`0x0E0C8004`), so the rest of that page (`0x0E0C8004..0x0E0C8FFF`, 4092 bytes) is
  very likely already inside whatever region the image occupies.
* Safe probes, in order: (1) read-only `dump --start 0x0E0C8000 --length 0x1000` on the receiver Cpurad; (2) flash the stock Cpurad with 16 extra bytes appended and `verify`;
  (3) the first code beyond the end is only executed on a motion frame, so a crash there is recoverable by switching the mouse off before plugging the dongle and re-flashing stock.

### Probe result and the hook (2026-10-23)

* `dump --mcu rad --start 0x0E0C8000 --length 0x1000` on the user's receiver: the first 4 bytes are the image's last bytes (`15e0 15e0`), the other **4092 bytes read `0xFF`** (erased). The
  bootloader reads beyond the stock end. Writes and execution there are not yet shown (`RXHOOK0` is the test).
* Built: `out/rx_abs_patch.py` (profiles `RXHOOK0`, `RXABS`), `README_rx_abs.md`. The hook is at `0x0E0C4A60`, the function at `0x0E0C8010` (18 / 112 bytes), the baseline at `0x23007EE4`.

### Mouse side built (2026-10-23)

* Click build (`ABLODLOCKDBTRACKCLICK[RX]`), setting `abs` (flags bit 6, commands `0xEC` / `0xED`), default off. Hooks: `WTOT` replaces the 20 bytes of the two `sum += sample` accumulations
  (`0x0E070604`), `WSND` the `bl 0x0E084EA0` of the motion send (`0x0E0706B6`), `WHDR` the 16 bytes at `0x0E088B04` (RAM code) that write the motion frame header; totals at STATS+8 / STATS+10.
  The RX status functions (`XS`, `PD`) now sit behind the radio wrapper in the copy3 body, because copy1 is full.
* Checks: `stats_patch.abs_cases` (700 cases against stock, mutation-checked) and `out/abs_e2e.py` (mouse callback -> frame -> receiver dispatcher, losses and refused sends).
