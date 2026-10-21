# Saved settings image (v01.09.02.05) and the 6 free bytes used by the DB builds

Labels: **V** verified in the binary or in emulation of the stock code, **H** hypothesis.

| Item | Finding | Label |
|---|---|---|
| RAM copy | `0x230064F0`, `0x290` = 656 bytes | V |
| Layout | `0x00` length (`0x290`), `0x04` active profile, `0x05` profile count; profile records of `0xD6` bytes at `0x06`, `0xDC`, `0x1B2`; CRC16 at `0x288`; **`0x28A..0x28F` unused** | V (default image `0x0E085890`, code offsets) |
| CRC | CRC16-CCITT (`0x0E07DA14`) over the first `0xA2` bytes only | V |
| Save | `0x0E071008`: sets the length and CRC, writes all 656 bytes to flash `0x1A7000` (`0x0E070F88`). Scheduled through `0x0E0711A4(8, …)` → `0x0E070F58` (work item `0x23007690`), the call every panel setter makes. | V |
| Boot load | `0x0E071220`: reads all 656 bytes from `0x1A7000`. If the length or the CRC is wrong, it copies the factory image `0x0E085890`. | V |
| Factory reset | group 0 cmd `0x00`, [6]=`0xC0`, [7]=1 (`0x0E06FDD6`): copies the factory image, schedules the save, the save restarts the mouse; the tail becomes 0. ([6]=`0xB0` in the same handler enters the bootloader.) Profile reset: group 0 cmd `0x0D`, [6]=profile: that record only, the tail stays. Both run in emulation. | V |

## Why `0x28A..0x28F` are free

* **Address scan:** every load/store with an immediate offset from `0x230064F0`, or from a profile pointer built
  with the `× 0xD6` multiply, stays at or below `0x289`. Only the CRC code touches `0x288/0x289`. **V**
* **Computed-offset accesses:**
  * the panel's button-binding write `0x0E06F710` reaches at most `0x287` with the sub-index the panel uses
    (0/1). A malformed packet with a larger sub-index would overrun even in stock firmware.
  * the per-profile reset `0x0E06FEA6` stays inside its record.

  **V** (code read) / **H** (panel never sends a larger sub-index)
* **Whole-image copies** (save, load, factory reset, CRC over `0xA2` bytes) carry the tail along. **V**

## How the DB builds use them

`0x2300677A..0x2300677F` = image `0x28A..0x28F`:

| Byte | Meaning | Encoding |
|---|---|---|
| `0x28A..0x28D` | pre, post, plock, relock | 0 = build default, 1..101 = ms + 1, 102..254 = 0.1 ms steps below 17 ms, read with a 1 ms floor (ABLODDB / ABLODLOCKDB; ABLODSTATSDB reads them as ms + 1, clamped to 100 ms), 255 = stock |
| `0x28E` | flags | bit 0 frame-rate override on, bit 1 phase lock **off**, bits 2–7 frame-rate preset index |
| `0x28F` | lock lead | lead / 4 µs, 0 = default 80 µs |

* **Writing:** the length-3 debounce/hyper-fps commands and the lock commands write the byte, then call
  `0x0E0711A4(8, 0)` exactly like a panel setter, so the firmware does the flash write itself.
* **Reading:** everything is read from RAM. In the radio interrupt that is the same single byte read as before,
  plus one `movw/movt` pair.
* **ABLODSTATSDB:** the lock stays in the live RAM block, because there is no cave room for the persistent lock
  commands. Debounce and hyper-fps are saved.
* **Checked by `debounce_patch.py check`:** the real save routine wrote the tail to flash, and the real boot
  loader read it back. A corrupted CRC gave the factory image (tail 0 = build defaults).
