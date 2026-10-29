# Two-contact clicks: stock, fast and safe (`ABLODLOCKDBTRACKCLICK[RX]`)

**Status:** built and checked in emulation (reference models, the real debounce engine on two-contact traces, mutation checks).
**Not yet run on a mouse.** This is the single mouse firmware: it includes the phase lock, idle tracking, the debounce and frame-rate
settings, the dock status feed (`...CLICKRX`) and the click modes. CE mode is gone (see "What it costs").

## The hardware (measured with the pin logger, `README_pinlog.md`)

The left and right switches are SPDT with both contacts on MCU pins:

| Switch | NC (top, low at rest) | NO (bottom, high at rest) |
|---|---|---|
| Left | P0.08 | P0.05 |
| Right | P2.10 | P2.09 |

A press leaves NC first and reaches NO 0.25-2 ms later (slow presses up to 3 ms); a release is the mirror image. The stock firmware
reports a press about 0.5 ms after NO closes, and a release a few ms after NO opens (the debounce settings of this build).

## Modes (`ko1 cfg click-mode [left|right|both] stock|fast|safe`, saved on the mouse, chosen per button)

| Mode | Press is reported when | Release is reported when |
|---|---|---|
| `stock` (default) | exactly as before (stock engine and the DB build's debounce) | as before |
| `fast` | NC has been open for 300 us, rounded up to whole report ticks (3 ticks at 8 kHz, 2 at 4 kHz, 1 at 2 kHz and below) | NC has been closed for the same time |
| `safe` | NC is open **and** NO is closed | NC is closed **and** NO is open |

* `safe` is a latch: anything else keeps the state. A bounce on one contact cannot make a second click, a partial press that never
  reaches NO gives no click, and it needs no debounce timer (works with debounce 0).
* `fast` fires as the leaf leaves the top contact, 1-1.5 ms before `stock` or `safe` (emulated: 2250 us against 3500 us at 8 kHz on the
  reference click). The 300 us filter rejects the 250 us NC lift seen at rest. A real partial press (NC open for 2 ms, NO never
  reached) gives a click, which is what "fast" means. **At 1 kHz the filter is one tick (1 ms), so a lift that straddles a tick gives a
  1 ms click: use fast at 4 kHz or more.**
* Both modes work by polling at the report tick, so a click is reported up to one tick after the contact change (125 us at 8 kHz,
  250 us at 4 kHz, 1 ms at 1 kHz). They are not interrupt-driven; the stock interrupt path is left exactly as it is.

## How it works

1. **Reading:** the report tick (`0x0E07CCF2`, which starts the sensor burst; it also runs on the cable and while still) now calls
   `WCLK` first. It reads the input registers of P0 and P2, keeps a logical state and a filter count per button, and on a change
   reports through the firmware's own click report function `0x230016AC` with the arguments the debounce engine would use (the action
   byte and the binding pointer of the active profile at `0x2300AA21 + 7p + 16 idx`). Everything downstream (bindings, macros,
   the HID report) is unchanged.
2. **Suppressing the stock report:** the first 8 bytes of that function (RAM code, flash `0x0E087508`) jump to `WDSP`. In fast and safe
   mode a report for button 2 or 3 that does not come from `WCLK` is dropped. The stock engine and its GPIO interrupt re-arming keep
   running untouched; only its report for the two buttons disappears. Other buttons, the wheel, stock mode and the value 3 (which is not
   a mode) behave as stock.
3. **Switching back:** `WCLK` also releases a click that fast or safe left pressed when you set `stock` again.

## Settings and commands

**The click settings have their own storage.** They do not share the stock settings image any more (that cramped the lead; see below).
The build keeps one 16-byte block in MRAM, in the unused part of the page that holds the stock image (`0x1A7800`):

```
0 'H'  1 'D'  2 version 2  3 lead in us (0 = default 80)  4 flags  5..13 zero (room for more settings)  14..15 = sum of bytes 0..13 + 0x5A5A
flags: bit 0 idle tracking OFF, bits 1-2 left click mode, bits 3-4 right click mode (0 stock, 1 fast, 2 safe; 3 counts as stock)
```

* **The lead is 0..252 us, saved in whole microseconds**: every 1 us step from 0 to 127 (`ko1 cfg lock-lead 83`), steps of 4 above that (rounded down); 0 = the default 80. Block version 2 (a version-1 block from an earlier build is ignored once, settings fall back to defaults).
* **No run-time cost.** A boot hook (the one call of the firmware's settings load, `0x0E06CDFE`) copies a valid block into two RAM bytes;
  the radio wrapper, the click poller and the report hook read only those bytes, as they read any other variable. A blank, damaged or
  foreign block (wrong magic or version, bad checksum) leaves them zero = the defaults (lead 80, tracking on, stock clicks).
* **Writes** go through the firmware's own storage driver (`0x0E070F88`: 16-byte aligned, no erase; nothing in the firmware erases MRAM)
  at the moment you set something. A power cut during the 16-byte write can only damage this block, which then reads as defaults; the
  stock image, the profiles and the other settings are not touched.
* The stock `lock off` flag and the debounce / frame-rate settings stay where they were. A factory reset does not clear this block; use
  `ko1 cfg click-reset` (all defaults).

```
ko1 cfg click-mode                  # show both buttons
ko1 cfg click-mode fast             # both buttons
ko1 cfg click-mode left safe        # one button (left, right or both)
ko1 cfg set click-right fast        # the same through set / get: click-mode, click-left, click-right
ko1 cfg lock-track on|off           # idle tracking, saved
ko1 cfg lock-lead 83                # 0..252 us, 1 us steps up to 127 then 4 us steps, saved
ko1 cfg click-reset                 # lead 80, tracking on, stock clicks
ko1 cfg show                        # lists both click modes and tracking
```

GET `0x96` `[7]`: `0xF9`/`0xF8` tracking on/off (reply 1/0); click mode stock/fast/safe (reply the mode) of the left button `0xE0..0xE2`, the
right button `0xE4..0xE6`, both `0xF0..0xF2`; `0x00..0x7F` the lead in us (every microsecond), `0x80..0xBF` the lead in 4 us steps up to 252; `0xEF` all defaults; `0xFA` status: `[7]` lead us,
`[8]` = flags + `0x20` (bit 5 = this build, which is how `ko1 cfg` recognises it).

## What it costs

* **CE mode is removed.** Its sensor script (`0x0E083F4E..0x0E084324`, 982 bytes, called only from the mode dispatch) is a third spare
  code area now; the dispatch entry and the call site are retired the same way copy1/copy3 were, and its frame-rate presets go with it.
  Selecting CE in the panel does nothing.
* **The dynamic lead is gone** (`out/lock_v2_report.md`).
* **Nothing else.** The lead range and its step are unchanged.

## Checks (`ko1 patch` runs them; `stats_patch.py check`)

* **Poller:** 14400 ticks against a Python model for twelve left/right mode pairs (including the unused value 3) and the four report rates: the reports made (button, pressed,
  action byte, binding pointer), the state and filter counters, the injection flag, and that the sensor burst is still reached with its
  own arguments.
* **Hook:** 216 cases over nine mode pairs: stock mode, mode 3, other buttons, a button whose own mode is stock and our own reports run the
  function exactly as the stock image does (same calls, same writes, callee-saved registers kept); a stock report for a left or right
  button in fast or safe mode returns at once.
* **Whole chain:** 81 cases run the real debounce engine (every edge of both contacts), the hook and the poller on nine traces (clean and
  short clicks, NO bounce, NC bounce, lifts without NO, a slow press, a double click) at 8, 4 and 1 kHz: stock mode (even with the right button in another mode) equals the same build
  without the hook; fast and safe equal the model; presses and releases always pair up.
* **Settings block:** every command writes the exact 16 bytes (checked byte for byte, checksum included) and updates the two RAM bytes;
  the boot hook loads 5 valid blocks correctly and rejects 8 hand-made bad blocks, every single-bit flip of a good block and 100 random
  blocks; a block written by a command, loaded into a fresh emulator, gives the same RAM bytes.
* Mutation checks (a wrong mode compare, filter rounding, button range, latch, loader version check and checksum each fail the checks); commands, saved bits and status;
  the independent verifier (retired scripts skipped); the older builds still pass.

## First flash and hardware test

```
./ko1 patch ABLODLOCKDBTRACKCLICKRX official-firmware/54H_mouse_Cpurad_App_v01.09.02.05.hex
./ko1 patch RXLAYOUT official-firmware/54H_dongle_Cpuapp_App_v01.09.02.05.hex official-firmware/54H_dongle_Cpurad_App_v01.09.02.05.hex
sudo ./ko1 fw flash patched_ABLODLOCKDBTRACKCLICKRX.hex
sudo ./ko1 fw --device receiver flash patched_RXLAYOUT_APP.hex official-firmware/54H_dongle_Cpurad_App_v01.09.02.05.hex
sudo ./ko1 cfg click-mode left safe    # try safe first, then fast; each button on its own
```

Test plan: click normally in `safe` and `fast` for a while at 4 kHz or more; look for missed or double clicks (the main risks are an
untested interaction with sleep and wake, and fast mode on a switch that chatters). `ko1 cfg set click-mode stock` returns to the old
behaviour at once. If a button misbehaves, flash `patched_ABLODLOCKDBTRACKRX.hex` (no click modes).

## Absolute positions (setting `abs`)

**Defaults:** a mouse with no saved click-build settings (new, or after `ko1 cfg click-reset`) starts with absolute positions **on**, set-down smoothing **reduced** and the motion path **direct**; a mouse that already has saved settings keeps them. Absolute positions need the dongle on `RXABS`/`RXABSSOF` (`ko1 install` flashes the right pair); with a stock dongle the totals are read as movement, so `ko1 cfg set abs off` first.

The same firmware can send running totals of dx and dy instead of per-frame sums, so a lost frame costs no counts; it needs the receiver patched with `RXABS`. See `README_rx_abs.md`.
`ko1 cfg abs on|off` (command codes `0xEC` / `0xED`, flags bit 6 of the settings block; the status reply `0xFA` byte 8 shows it).

## Interrupt-driven press (button edge hook) and code behind the image end

* **Edge hook.** The first 8 bytes of the stock button edge handler (`0x0E086C6C`, RAM code `0x23000E10`) jump to `WEDG`, which runs the click core (`WCKR`, the same code as the tick poll)
  with the edge flag set, executes the 8 displaced bytes and continues in the stock handler. In **safe** mode a press is therefore reported from the interrupt of the pin the stock engine arms,
  not up to one read tick later (at 2 kHz: up to 500 us, 250 us on average). The release still comes from the tick poll (no interrupt is armed on the NC pin). In **fast** mode an edge acts
  like safe (it reports only when both contacts agree), so the fast filter still rejects a short lift of the top contact; the poll does the rest. A try-lock keeps the poll and the interrupt from
  reporting the same click twice. Stock mode is unchanged.
* **Where the code lives.** `WEDG` and `WDSP` (the report hook) are appended behind the stock image end, at `0x0E08BCE0` (146 bytes; the probe of the user's mouse read 4908 bytes of `0xFF`
  after the image). They first run on a click, never at start-up, so a mouse whose tail turned out not to be executable would fault on the first click, not at boot. The tick poll, the core, the
  totals hooks and everything that runs at start-up stay in the caves in the stock image. `apply_patch.py` and `verify_patch.py` understand `"appended"` in a spec.
* **Checks.** `click_edge_cases` (600 cases: registers and RAM at the end of the displaced bytes equal the stock handler's; the core's work equals the model; the lock and the edge flag are released),
  mutation-checked; the click chain test runs the real stock engine with the edge hook and models every edge.
* **First flash.** Click once with the mouse in `stock` mode and once in `safe` mode. If the mouse faults on the first click, flash the previous build or the stock file without clicking.
