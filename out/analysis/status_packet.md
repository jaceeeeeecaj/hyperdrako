# Mouse -> dock status message and the dock's use of it (Gate L2, protocol v2)

V = read in the disassembly and exercised end to end in Unicorn (`out/rx_e2e.py`); H = inferred; U = unknown.
Receiver Cpurad code at `0x0E0C44AC..0x0E0C63CC` and mouse code at `0x0E086AB4..` are RAM-resident copies: calls
inside such a region keep their flash-view offsets, calls out of it go through `ldr pc` thunks.

## Path

| Stage | Where |
|---|---|
| Builder | mouse `0x0E06E608(9)`; `tbh` `0x0E06E62A`, id 9 -> `0x0E06E776`. 8-byte entry in the ring at `0x2300AE8C` (+8*(idx+2)): id + 7 status bytes |
| Send | `0x0E06E7FA..0x0E06E82C`: if `0x2300AE83 == 1` and `0x0E084E98() == 8` (link up) -> `0x0E084EA0(4, {len, pad, payload})` -> `0x0E0886A8` |
| Fragmenter | `0x0E0886A8(type, buf, len)`: ceil(len/5) frames `[hdr, <=5 data]`, `hdr = type \| last << 3 \| seq << 4`. 8 bytes -> 2 frames, 11 -> 3 |
| Trigger | dirty flag `0x2300AACE`, polled by `0x0E06BFFC` (k_timer expiry; pointer `0x0E08B974`) every 500 calls; cleared even when the link is down. Set by 14 settings handlers, the connect handler `0x0E0885B6` and the quality filter `0x0E088872` (drop > 25). Report `0x19` goes out every 2000 calls from `0x0E06C07A` |
| Dock RX | `0x0E0C49F0`: per type a reassembly buffer; **type 4: counter `0x23008360`, buffer `0x230083A5`, data `0x230083A6..0x230083B0` (11 bytes), next buffer at `0x230083B1`; no bounds check**. On the last frame `0x0E0C4508(4, buf, total)` queues an item (`[4]` = length, `[5]` = cmd, `[6..]` = up to 16 bytes, zero-filled first) |
| Dock thread | `0x0E0C46B4`: cmd 4, `item[6] == 9` -> `0x2F0BFC00 = 0x0C`, then `item[7..17]` -> block bytes 1..11 (byte k = payload[k]), cache flush |
| Dock app core | `0x0E03C26C`: invalidates 12 bytes, unpacks bytes 1..7 into the state struct `0x2F001BB2`, sets redraw bits in `0x2F001BB0` |

## Status bytes (payload index = block index)

| Byte | Content |
|---|---|
| 1 | profile << 6 \| stage count << 3 \| active stage |
| 2 | bit 7 = flag, bits 6..0 battery % |
| 3,4 | DPI, big-endian |
| 5 | polling code |
| 6 | link quality 0..100 (`0x2300B395`, H: filtered RSSI percent) |
| 7 | bit 0 CE, bit 1 motion sync, bits 3..2 speed click, bits 7..4 a nibble |
| 8..10 | **v2 extension** (below). A stock mouse sends 8 bytes; bytes 8..11 of the block are then 0 |

Why the bars were "not used": byte 6 is real, but report 9 only goes out on changes, on connect (quality still ~0) and
on a drop > 25, so the dock never saw the quality rise.

## Protocol v2 extension (bytes 8..10, message length 11 = the receiver's type-4 capacity)

| Byte | Content |
|---|---|
| 8 | `0xC5`: magic and version. Any other value (a stock mouse: 0) = no extension |
| 9 | phase lock lead in us, 0 = lock OFF: `0x2300677F * 4` (0 = default 80) while `0x2300677E` bit 1 (lock OFF) is clear. Lead is at most 252 (`ko1 cfg lock-lead`), so it fits a byte |
| 10 | radio channel index `0x2300A95C` (carried, not displayed yet) |

Rules: bytes 1..7 are never redefined; a receiver treats an unknown magic like none; a new version gets a new magic.
Dock behaviour: extension present -> PHASE LOCK shows OFF for 0, else the lead in us as a number; absent -> OFF (a stock
mouse has no lock). SIGNAL shows byte 6 as a number (raw, updated on every change). CE bit ignored. A 12th byte would overrun into the next buffer (shown by `rx_e2e.py`), so v3 needs a different carrier.

## Not found / not done

* The radio channel (byte 10) is carried but not drawn. The dock gets two number fields (`0x1B`, `0x1C`) for lock lead
  and quality; a third would be the same recipe (widen the id check, one more geometry entry in the 6-entry table).
* Timer period of `0x0E06BFFC` in ms: U (H: 1 ms).
* Radio TX queue behaviour when a 3-fragment message meets a full queue (the fragmenter stops at the first refused
  frame, so the dock would never see the last frame): H, same exposure as stock's 2 frames, one more frame.
