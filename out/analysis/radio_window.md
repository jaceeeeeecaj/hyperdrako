# Mouse radio slot and receive window: the DPPI wiring (2026-10-28, read from v01.09.02.05; V = read in the code, H = inferred)

## Peripherals (the IRQ number is base >> 12 & 0x1FF)
* `0x53028000` Timer020 (IRQ 40): the slot grid. Compare events publish to DPPI. CC registers at `+0x540..+0x558`, `PUBLISH_COMPARE[n]` at `+0x1C0 + 4n`, INTEN at `+0x300`, INTENCLR `+0x308`.
* `0x5302C000` RADIO (IRQ 44).
* `0x53022000` DPPIC020 (IRQ 34): `CHENSET` `+0x504`, `CHENCLR` `+0x508` (bit n = channel n).

## Channel map, set up once by the function at `0x0E0720D0` (V: the stores; H: the task names)
Value written is `0x80000000 | channel` (publish or subscribe enabled).

| DPPI ch | Published by | Subscribed by (RADIO register) | Reading (H) |
|---|---|---|---|
| 0 | Timer020 COMPARE[2] (`+0x1C8`) | RADIO `+0x10C` | slot timing step |
| 1 | Timer020 COMPARE[3] (`+0x1CC`) | RADIO `+0x108` | slot timing step |
| 2 | Timer020 COMPARE[1] (`+0x1C4`) | RADIO `+0x100` | slot timing step (likely TXEN) |
| 3 | Timer020 COMPARE[0] (`+0x1C0`) | RADIO `+0x110` | slot timing step |
| 4 | RADIO `+0x31C` (an event) | RADIO `+0x104` | the radio's own event starts its own task: very likely "TX finished -> RXEN", i.e. **the receive window** |

All five channels are cleared by `0x0E0720A8` / `0x0E071EA4` (init, teardown). The RADIO subscribe offsets `0x100..0x110` are the five TASKS the H20 layout subscribes (which is which: U until the register map is available).

## Who switches channels (masks: 1 = ch0, 2 = ch1, 4 = ch2, 8 = ch3, 0x10 = ch4)
* `0x0E088B6C` (the slot-start / TX function, large) **enables channel 4 (`CHENSET 0x10`) at `0x0E088BA4`, `0x0E088CB4`, `0x0E088EBE`, `0x0E088F70`**, together with channel 2 (`0x4`), and clears channel 3 (`0x8`). The block at `0x0E088D4E` (after the slot state is set to 4 = sent / waiting) sets ch0 and ch2, clears ch3, clears RADIO `+0x400` bit 2 and masks Timer020 interrupt 20. `0x0E088364` (`0x0E088456`) also sets `0x8` and `0x10`.
* `0x0E087CB4` (the ACK / slot-end handler, a switch) sets or clears the other masks in its cases; `0x0E087D26..44` (state 6, radio event `+0x20C` = 1) clears RADIO `+0x400` bit 2, clears ch3, sets ch0 and ch2.

## The ACK decision (V): `0x0E087E90`, case state 4
```
ldrb r3, [0x2300B208]           ; the valid-ACK flag
cbz  r3, noack
RADIO+0x400 &= ~0x20000         ; closes the receive window bit
state [r4 + 0x186] = 8          ; acked
flag = 0
...
noack: state = 6 (resend next slot); if [0x2300B399] == 2: CHENSET 8 (ch3)
```
## What this gives for gated listening (design, not built)
1. **Force ACK on a skip slot**: make the flag read as 1 at `0x0E087E92` (`ldrb r3, [r2]` -> a short call that returns 1 on a skip slot, the flag otherwise). Then the state goes to 8 and the next slot builds a new frame, the miss counters stay quiet. One site, 2 bytes plus a cave function.
2. **Switch the receive window off on a skip slot**: do not enable channel 4: the `CHENSET 0x10` stores at the four sites above get value 0 (or are skipped) on a skip slot. Then the radio disables after TX and does not listen. Needs the slot decision to run before them (the TX function `0x0E088B6C` itself) -- H that the decision can be made there.
3. **Rule for skip slots**: no skip while a button change is waiting for its ACK (plan/02 item 3); a listening slot at least every N slots (N settable); never right after a hop or while the link is searching.
4. **Experiment first** (plan/06 step 5): a diagnostic build that forces the ACK flag on every Nth slot but keeps listening, with counters in the stats block, to see what the dongle and the hop logic do with the ACK status lying. Then the same with channel 4 left off.

Unknowns before building: which RADIO task each subscribe register is (needs the register map), whether the stock ACK payload data (downlink: the dongle's grid correction `0xAA`, settings) is lost on skip slots (yes by design: it needs the listen slots), what the dongle's own receive window does when the mouse's packet arrives with no ACK expected (the dongle sends the ACK regardless: H).
