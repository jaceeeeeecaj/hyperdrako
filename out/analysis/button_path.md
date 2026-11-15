# Button path and debounce on v01.09.02.05 (Stage 1, G1)

Labels: **V** verified in the binary (address given; the Stage 3 emulation runs this code), **H** hypothesis,
**U** unknown. Run addresses for RAM code: the block `0x23000C58..0x23003820` is copied from flash
`0x0E086AB4` (flash address = run address − `0x23000C58` + `0x0E086AB4`).

## 1. Sampling

| Item | Finding | Label |
|---|---|---|
| Edge source | GPIOTE edge interrupts. Handlers `0x23001058` (falling-edge channels) and `0x23001130` (rising-edge channels) disable the channel's polarity (`CONFIG[n]` bits 16–17 at `+0x510`) and clear its interrupt, call the edge handler, then re-arm the polarity from its return value. A third path `0x23001208` handles port `SENSE`/`DETECT` pins: it toggles `PIN_CNF.SENSE` and calls the same edge handler with the level the sense setting implies. | V |
| Ports | `gpio@938000/938200/938400/938C00/939200` (`0x5F938000…`), PIN_CNF at `+0x80 + 4·pin` | V |
| Scan period | none: edge-driven; there is no periodic button scan | V |
| Active level | low (level 0 = pressed): the edge handler's `r1 = 0` path reports a press | V |
| Timer per button | a Zephyr delayable work item per button (`0x230069C0`, `0x230069F0`, `0x23006AE0`, `0x23006B10`, `0x23006B40`, work queue `0x23006880`). Started by `0x23000C60(btn, ms)` via `0x0E07B788`, which aborts a pending timeout before adding the new one (reschedule semantics). ms → ticks: `ceil(ms × 31.25)`. | V (start, conversion) / H (reschedule: inferred from the unconditional abort call `0x0E082C9C`) |
| Work handlers | `0x0E068D8C`, `0x0E068DD8`, `0x0E068FE4`, `0x0E06903C`, `0x0E069094`: read the pin level (`0x0E068664`, or a cached byte for two buttons), call the timer handler `0x23000F3C(btn, level)`, then call the edge handler again when the timer handler returns 3 (released) or 4 (pressed) | V |

## 2. Current debounce: one state machine per button

State: `0x2300A977 + 12·btn`: `[0]` armed (1 = idle, 0 = a press is pending or reported), `[1]` reported down,
`[0xA]` lockout running. Times (ms) from `0x2300AA96`, loaded from the active profile by `0x0E06A86C`
(`profile + 7 … + 0xC` → `AA96[1…6]`), read only through four getters:

| Value | RAM | Getter (flash) | Profile byte | Meaning |
|---|---|---|---|---|
| press defer | `AA96[1]` | `0x0E06A89C` | `+7` | 0 = report the press at the edge (eager); else report it after this long if the pin is still down; each new press edge restarts the wait |
| release defer | `AA96[2]` | `0x0E06A8B4` | `+8` | the same for the release |
| press lockout | `AA96[3]` | `0x0E06A8C0` | `+9` | after a reported press, edges are ignored this long; at its end the level is looked at again |
| release lockout | `AA96[4]` | `0x0E06A8CC` | `+0xA` | the same after a reported release |

Edge handler `0x23000E10(btn, level)` and timer handler `0x23000F3C(btn, level)` implement exactly the
algorithm in `out/debounce_patch.py: model()`. **V**: the Stage 3 checker runs the real stock code on 11
bounce traces with three sets of stock values and requires the reported events, with their timestamps, to equal
the model's.

Reported changes go to `0x230016AC` (binding dispatch) → `0x0E06A604`. A press is sent at once from there: it
sets the bit in `0x23009D40` and sends a type 7 short packet, or queues type 2. Everything is also posted to the
button event thread `0x0E069F78` (queue `0x230083E4`). **V**

**The panel's "debounce" is the press defer.** The setter is group 2 cmd `0x08` (`0x0E06FFC2`: profile
`+7` = `[7]`, then `0x0E06A86C` reloads AA96) and the getter is cmd `0x88` (`0x0E06FFF4`). No panel command writes
`+8 … +0xA`. **V**

So with any panel debounce above 0 every click is delayed by that many ms, and the release is reported
eagerly. **V**

**Lift:** the liftoff thread `0x0E068A00` sets `AA96[1]` = profile `+0x19` while the mouse is lifted (atomic
`0x230083C0` = 1), then reloads the profile values on landing. **V**

## 3. Other users

* `0x230012B6`, `0x23001582`, `0x23001604` also read the press defer, through the same getter (V)
* combo keys, macros and the DPI button act on the dispatched events, downstream of the debounce (V,
  `0x230016AC`)
* sleep/wake: not affected; the patch changes no GPIO configuration (V: no GPIO write in the patch)

## 4. Free space

* **Code:** the `copy1`/`copy3` caves already used by the lock/stats builds have room:
  * ABLODDB: 140 + 114 bytes used
  * ABLODLOCKDB: 264 + 490 bytes used
  * ABLODSTATSDB: 800 of 808 + 782 of 812 bytes used
* **RAM:** four bytes inside the proven block `0x2300B7A8..0x2300B866` (queue 2 entries 8–23). They are never
  touched by any build:
  * offsets 125–127: the upper bytes of the stats on/off word. Only byte 124 is ever read or written, and reset
    skips the word.
  * offset 177: byte 1 of the lock word. The lock uses byte 176 and the halfword at 178.

  `0x2300B867` (queue 3) is never written: the checker's write guard enforces it. **V**

## Open questions (cheapest resolution)

* **U: stock values of profile `+8 … +0xA`.** On the mouse: `ko1 cfg debounce-status` shows them as `stock`.
* **H: GPIOTE re-arm after a lockout ends with the pin unchanged.** The handlers do not re-arm in that case, and
  the re-arm path was not found. This is stock behaviour, used today, and the patch does not change it. Mouse
  test: click repeatedly at the shortest lockout and watch for missed clicks.
* **H: reschedule semantics of `0x0E07B788`.** If it is schedule-only instead, a defer measures from the first edge
  rather than the last. The behaviour stays the same up to a bounce at the exact expiry moment.

## 5. Input map (SPDT task, Stage 1) — read from the image and the emulated init

Labels as above. The `0x0E085B8C` "10-entry table" is **not** a pin table: it holds GPIO port base addresses (index = port number; `0x0E068664(port, pin)` reads `IN` of that port). Pins are carried as `port*32 + pin` everywhere.

**The input records (V).** The `.data` array at `0x2300452D` (flash `0x0E08967C + 0x0CD5`, copied at boot) has 12 records of 7 bytes:
`[0]` type, `[1]` port, `[2]` pin, `[3..4]` global pin (`port*32+pin`), `[5]` GPIOTE channel (`0xFF` = none: the pin is served by the port SENSE path), `[6]` button index (`0xFE` becomes index with bit 7 set at init). The init (`0x0E069B04`, run in the emulator) allocates a GPIOTE channel for every record whose `[5]` is 0 and registers its edge handler (`0x23001058` / `0x23001130`; the shared edge handler `0x23000E10` takes the index with bit 7 masked off and forwards the flagged value to the timer-start function `0x23000C60`).

| Rec | Type | Pin | `[5]` GPIOTE | Logical button (type → index via the table at `0x0E0858FC`) |
|---|---|---|---|---|
| 0 | 1 | P0.05 | channel | button 2 (set A) |
| 1 | 2 | P2.09 | channel | button 3 (set A) |
| 2 | 1 | P0.01 | none (SENSE) | button 2, flagged `0x80` (set B) |
| 3 | 2 | P2.11 | none (SENSE) | button 3, flagged `0x80` (set B) |
| 4 | 0 | P2.03 | channel | no table entry (type 0) |
| 5 | 1 | P0.08 | channel | button 2 (set C) |
| 6 | 2 | P2.10 | channel | button 3 (set C) |
| 7 | 3 | P2.05 | none (SENSE) | button 4 |
| 8 | 5 | P1.09 | none (SENSE) | button 6 |
| 9 | 4 | P1.07 | none (SENSE) | button 5 |
| 10 | 0x10 | P1.03 | none | button 0 (not debounced: read once at resume) |
| 11 | 0x11 | P1.02 | none | button 1 (same) |

Table `0x0E0858FC` (index, type): 0→0x10, 1→0x11, 2→1, 3→2, 4→3, 5→4, 6→5. The debounce thread keeps state and a work item for indices 2..6 (five buttons, `0x2300A977 + 12·idx`).

**What this says about the two contacts.**
* **One input per main button at a time (V).** Types 1 and 2 (buttons 2 and 3, **H:** left and right) each have **three** candidate pins in three *sets* (A, B, C above). The button thread (`0x0E068A38`) only acts on the records of the set picked by the variable `0x2300836C` (1 = set A, 2 = set B, 3 = set C); it is set at boot from the settings byte `0x23006780 + 0x19` through the table `0x0E0864D9` (`03 01 02`), default 0 → **mode 3 = set C: P0.08 and P2.10**. Who writes that settings byte (a factory step, a panel command, nothing) is **U**.
* No code path watches two pins for one button: the state machine of button *n* is fed edges from one pin. So the firmware has **no two-contact (fast/safe) logic today (V)**.
* The three sets could be three PCB/switch variants (**H**) or the three terminals of an SPDT switch (**H**, with a COM/NO/NC reading: sets A and C on GPIOTE channels, set B on SENSE). The binary cannot tell which. **Whether the normally-closed contact reaches an MCU pin is therefore U** — it needs the hardware check below.
* The set-B records are the only ones carrying the `0x80` flag, and the flag travels with the event to the timer-start function. What the flag does there is not mapped (**U**).

**Speed Click (V for what it touches, U for what it does).** The command handler at `0x0E07007A` (command id not mapped) writes profile `+0x12` and `+0x13` and mirrors them in `0x230083C8` / `0x230083C4`. When a flag is on (and the mode is 3), `0x0E069AAC` / `0x0E06996C` store the alternate timer-start functions `0x0E068685` / `0x0E0686BD` in `0x230083D0` / `0x230083CC`, and the timer-start function `0x23000C60` then calls them for the two buttons whose records are `[0x23008394]` / `[0x230083BC]` (button 2) and `[0x23008390]` / `[0x230083B8]` (button 3). The alternate starters schedule a debounce work item (`0x23006880`, `0x230068B0`) with a millisecond-to-tick conversion; how that differs from the stock path is not mapped. Nothing in this path reads a second pin, so Speed Click does not select a contact (V).

**Hardware check for the human (settles NC wiring).** With the mouse unpowered, use continuity (beep) from the **left switch's three terminals** to these MCU-side pads: P0.05, P0.08, P0.01 (and P2.09, P2.10, P2.11 for the right switch). Tell me, for each switch: which terminal is the common one (to ground) and which of the three pads each other terminal reaches. If two different terminals of one switch reach two pads of the same set group (e.g. P0.05 and P0.01), the second contact is wired. A photo of the PCB around the switch pads works as a start.
