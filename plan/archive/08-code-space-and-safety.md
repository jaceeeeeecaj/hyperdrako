# 8. Code space, dead code, flashing rules, recovery

## Space today
| Place | Used | Free | Notes |
|---|---|---|---|
| Mouse cave copy1 (`0x0E084324..0x0E08464C`) | 804 | 4 | GET 0x96 wrapper + send hook |
| Mouse cave copy3 (`0x0E084978..0x0E084CA4`) | 686 (+70 RX status functions) | ~56 | radio wrapper, debounce getters |
| Mouse cave CE script D (`0x0E083F4E..0x0E084324`) | 952 | 30 | click core and hooks, totals hooks |
| **Mouse tail** (`0x0E08BCE0..0x0E08C000`, inside the page the image ends in) | 146 | ~654 | the probe read 4908 bytes of 0xFF after the image end (to `0x0E08D000`); only the first page's worth is used so far |
| **Dongle tail** (`0x0E0C8010..0x0E0C9000`) | up to 112 | ~3900 | flashed and executed (RXHOOK0, RXABS) |
| Dongle RAM | 6 bytes at `0x23007EE4` | entry 18 of the 32-entry link table `0x23007E04` (not proven unused; entry 31 was tried and rolled back) | see `out/analysis/dongle_ram.md` |

## Rules
* Boot-time code (start-up hooks, the tick poll, the totals hooks, the settings loader) stays inside the stock image. Tail code only runs on a user action until the tail is proven executable on that device. (Dongle tail: proven.)
* `apply_patch.py` / `verify_patch.py` take `"appended"` in a spec (0xFF fill, 16-byte records, before the EOF record). The mouse flasher refuses images over twice the stock size without `--force`; no per-range limit exists on the host side (erase has no address).
* ~~Unknown: how far past the page the bootloader and the memory protection allow code~~ **Proven 2026-11-14 (M):** a `ko1 fw dump` survey read erased flash
  `0x0E08C000..0x0E100000` (464 KiB). The `spaceprobe` build placed markers at 0x0E08C000, 0x0E08D000, 0x0E090000 and 0x0E09F000; the bootloader wrote all
  four and all four ran when called. Region `sp.EXT` = 0x0E08C000..0x0E09F000 is now the placer's last resort for every module function. Beyond
  0x0E09F020 is not yet proven (the flasher's 2x-size check allows to about 0x0E0B0A00).
* `--irq-level` on an image that runs past the tail page: its 8-byte stub goes into the page's last 8 erased bytes (irq_level_patch.tail_cave).
* Harness note: `work/hotpath_ledger.py` copied ".data" as everything from 0x0E08967C to the image end; it now stops at the stock end 0x0E08BCD4.

## Dead code
An automatic scan of the mouse image (854 functions) finds 4 unreferenced functions, 1202 bytes: `0x0E087776` (446), `0x0E087934` (388), `0x0E086D9A` (282, likely a false positive next to the debounce timer handler), `0x0E087692` (86). The radio-message handlers among them can be
started through pointers the scan cannot see. To prove one dead: a tripwire build (counter in the first instruction) and a long session. The dongle scan (81 candidates) was not reliable at all (RAM-resident thread entries). Do not remove anything on the scan alone.

## Recovery
* Dongle: backup `receiver_backup_app.hex` / `receiver_backup_rad.hex` (byte-identical to the official files). A crash in tail code on a motion frame is recoverable with the mouse switched off. A crash before USB is up has no recovery from the host; SWD on demand brings it back (the Teensy, `rxbl yes`, plan/48).
* Mouse: keep the previous working hex and the stock file; a fault on a click can be recovered by flashing without clicking.
* Stock restore (Windows): `.\ko1 fw --device receiver flash <stock Cpuapp> <stock Cpurad>` and `.\ko1 fw flash official-firmware\54H_mouse_Cpurad_App_v01.09.02.05.hex`.
