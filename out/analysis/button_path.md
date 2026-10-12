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
