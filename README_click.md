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
| `fast` | NC has been open for `click-irq.fast-us` (default 300 us, timed from the NC edge by TIMER021; **0 = no filter**: at the first opening). Without click-irq: 300 us rounded up to whole report ticks (3 ticks at 8 kHz, 2 at 4 kHz, 1 at 2 kHz and below) | at the NC edge for a press that reached NO; otherwise NC closed for (ticks per ms / 4) + 1 ticks (with `fastguard` also for a shallow press) |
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
  with the edge flag set, executes the 8 displaced bytes and continues in the stock handler.
  **Correction (2026-11-17, measured):** the pins the stock engine arms are the **NC** contacts (GPIOTE CONFIG[4] = P0.08, CONFIG[3] = P2.10, rising edge, event mode; the NO
  contacts have no channel). So this hook runs when the leaf leaves or reaches the top contact: a safe **release** (NC closed, NO open) is reported from the interrupt, but a safe
  **press** cannot be (NO is not closed yet when NC opens); it waited for the next read tick. The module `click-irq` (below) adds the NO edges. In **fast** mode an edge acts
  like safe (it reports only when both contacts agree), so the fast filter still rejects a short lift of the top contact; the poll does the rest. A try-lock keeps the poll and the interrupt from
  reporting the same click twice. Stock mode is unchanged.
* **Where the code lives.** `WEDG` and `WDSP` (the report hook) are appended behind the stock image end, at `0x0E08BCE0` (146 bytes; the probe of the user's mouse read 4908 bytes of `0xFF`
  after the image). They first run on a click, never at start-up, so a mouse whose tail turned out not to be executable would fault on the first click, not at boot. The tick poll, the core, the
  totals hooks and everything that runs at start-up stay in the caves in the stock image. `apply_patch.py` and `verify_patch.py` understand `"appended"` in a spec.
* **Checks.** `click_edge_cases` (600 cases: registers and RAM at the end of the displaced bytes equal the stock handler's; the core's work equals the model; the lock and the edge flag are released),
  mutation-checked; the click chain test runs the real stock engine with the edge hook and models every edge.
* **First flash.** Click once with the mouse in `stock` mode and once in `safe` mode. If the mouse faults on the first click, flash the previous build or the stock file without clicking.

## Clicks from the button interrupt: module `click-irq` (2026-11-17; emulation only, not yet run on a mouse)

**Hardware basis (measured on the user's mouse, stock + probe build):** GPIOTE130's interrupt on the radio core is **IRQ 105** (NVIC ISER3 bit 9 set, priority byte
0x80). With IRQ 105 masked, one left click set EVENTS_IN[4] and ISPR3 bit 9, so interrupt group 5 drives IRQ 105. IRQ 308, the line `eager-wake` and `motion-edge` hooked,
is not enabled and ignores writes: those modules never received an interrupt (out/analysis/eager_wake.md, correction at the end).

**What it does** (`out/click_irq_patch.py`, needs click-core):
* `WCIQ` sits in front of the stock GPIOTE handler (software ISR table entry 105's argument word; the shim `bx r0` calls it, and it tail-calls the stock shim with r4..r11 and lr intact).
* At the first button interrupt after boot, `WCIA` takes one channel per fast / safe button from the stock nrfx allocator for its **NO** contact (P0.05, P2.09; event mode,
  both edges, interrupt group 5). On every GPIOTE interrupt, `WCIQ` clears its own channels' events, and if one was set it runs the click core with the edge flag (the safe rule,
  as WEDG does): **a safe press is reported at the NO edge**, not at the next read tick (up to 250 us earlier at 4 kHz, 1 ms at 1 kHz).
* **Fast mode, timed** (only with a fast button): TIMER021 runs free at 1 us. `WCIQ` sees the stock NC channel's event before the stock handler clears it. For a fast button at
  rest whose NC is open, it (re)starts a compare at now + `click-irq.fast-us` (default 300); NC closed cancels it. At the compare, `WCTQ` (software ISR entry 41) runs the core
  with edge value 2 + button, and the fast branch follows NC for that button. So a fast press comes exactly fast-us after the last NC edge (300 us, not 500..750 us at 4 kHz in
  whole read ticks); the 250 us NC lifts at rest are still rejected.
* Releases already came from the NC edge (above). The read-tick poll and its filter stay as the fallback. Every decision reads the contact levels, so a lost or misattributed
  edge costs only latency.

| Mode, 4 kHz | press reported (before) | press reported (click-irq) | release |
|---|---|---|---|
| safe | next read tick after NO closes (0..250 us late) | at the NO edge | at the NC edge (unchanged) |
| fast | NC open for 2 ticks, seen at a tick (500..750 us) | NC open for fast-us (300 us), or the safe press if NO closes first | at the NC edge (unchanged) |

**Costs:** every GPIOTE interrupt +~25 instructions before the stock handler (+~20 per fast button whose NC edge it sees); an NO edge runs the core once; read, slot and
radio paths +0 (ledger). RAM STATS + 86..90. Code in the extension behind the image (0x0E08C000.., proven executable by spaceprobe).

**Checks** (`click_irq_patch.check`, run by `modbuild.py check` and `ko1 features build`): arming against a model (allocator results, the stock CONFIG words, every GPIOTE /
TIMER021 / NVIC write); 1500 interrupts (events, timer start / cancel, core run, the chain, registers kept); the timer interrupt; the real core for edge values 1..3; 60 two-contact
traces end to end (NC and NO bounce, NC lifts at rest, partial presses, slow and fast travel) against the latch / fast-us model; mutations noclr, nochain, noedge, nopend, rising,
nocap, nosave, nocancel all caught.

**First hardware test:** `ko1 install mouse --mouse-features=...,click-irq` (safe buttons first). Click normally; then put the mouse to sleep and wake it with a click. If a click
does nothing at all, flash the previous build. The fallback is the poll, so a click that works but feels unchanged means the NO channel is not firing (the allocator handed out a
channel this core cannot use); `--mouse-features=...,probe` and `ko1 cfg probe r 0x5F934354` (INTENSET5) show which channels are armed.

## Stuck and lost clicks: module `btn-resync` and option `click-core.relfb` (2026-11-17; emulation only)

**The radio-side bug (V, stock image; the power-on case reproduced by the user).** The press path (`0x230016AC`) and the release path (button thread,
`0x0E069FEC`) update the button mask (`0x23009D40 | 0x23009C70`) and call `send(7, mask)` only while the link is connected (state `7 + B20F`), and ignore
its result. Every frame repeats the last button byte popped from queue 0 (`B20D`). The link-lost handler `0x23001D64` keeps `B20A` / `B20D`; only the full
re-init `0x0E072360` clears them. So:
* a **release during a link dropout** is never sent: after the link is back every frame says pressed (the host holds the button), and the next press is
  dropped by send's dedupe (mask == `B20A`);
* a **press during a dropout**, or a button **held at power-on**, is never seen by the host.

**`btn-resync`** (module, `out/btn_resync_patch.py`): once per read tick, if wireless, `B20E` and `B20F` set, and `(u8)(0x23009D40 | 0x23009C70)` differs
from `B20A`, it calls the stock `send(7, byte)`. Nothing is invented (the byte is the stock firmware's own); a race with the button thread can queue a
duplicate or a stale byte, which the next tick corrects (send's enqueue masks the read tick, so the queue itself is safe). Read tick +~14 instructions.
Test: power on with the left button held: the click tester shows it held shortly after the link comes up, and releases with the button.

**`click-core.relfb=MS`** (safe buttons): a reported press whose two contacts have **both** been open for MS ms of read ticks is released. That is the
latch's failure mode: if the top contact does not register on the way back (dirt, oxide; an MCU pull-up passes far less than a contact's wetting
current), the latch holds the press until the next click. Normal releases reach NC within 0.25..3 ms (pin logger), so 4..5 ms never fires on a working
switch. Edges do not count; any other contact state resets the count. Fast mode has no fallback: a press held with the leaf between the contacts is a
real hold there. Checked against a tick model (`rf_check`, anti-slam's model too); mutations `relthr`, `relkeep`.

### Fast mode: `click-core.fastguard` and `click-core.relfbf` (2026-11-17; emulation only)

**The instant release in fast mode (user report: click and hold, sometimes it releases at once).** In fast mode every contact interrupt applied the latch
rule at once: top contact closed and bottom open = released. For a fast press that has not reached the bottom contact yet (a slow press, or a hold with
the leaf between the contacts), one brief touch of the top contact (tremor, lighter pressure, chatter) released it immediately; the read-tick path would
have needed the top contact closed for 2 ticks.
* **`click-core.fastguard=on`**: each fast press remembers whether it reached the bottom contact (bit 7 of `STATS + 93 + button`). From an interrupt, a
  press that did is released at once (a real release, as before); one that did not is released only by the read-tick filter, so a brief touch does nothing.
  With click-irq the bit is cleared at every core run while released, so a timed press never inherits it from the previous click.
* **`click-core.relfbf=MS`** (1..7): the release fallback for fast buttons, only for a press that reached the bottom contact (a shallow hold is a real hold
  in fast mode); after it, a hold-off (bit 6) blocks the fast rule from re-pressing until a contact closes.
Checked by `rf_check` (the real core, edges through the real WEDG hook, explicit hover-and-touch traces) and anti-slam's / click-irq's models; mutations
`gedge`, `gstale`, `fthr`, `fseen`, `fnohold`, `fhold`.

**Test speed:** `modbuild.py check --mutations` (and the test suite) stops each mutation at its first failure, runs the mutated module's own check first,
and runs mutations in parallel (`--jobs`, default every CPU): the production selection's full check plus 48 mutations takes ~36 s (it was 20..30 min).

## Fast-click tuner: module `clicklog` + `ko1 cfg clicklog record / tune` (2026-11-17)

Instead of a sweep (reflash, click, judge by feel, repeat), **record once and simulate every setting offline**:
1. Flash a build with `clicklog` (needs click-core + click-irq; excludes plock, rlock, probe, motion-edge, pin-poll). It logs every change of the four
   contacts with a TIMER021 microsecond stamp, from the button interrupt and every read tick, into a 19-entry ring (STATS + 0..80).
2. `ko1 cfg --via wired clicklog record clicks.json`: three guided phases: real clicks (both buttons, singles, doubles, spam, slow presses, holds);
   light touches **without** clicking; lifts and slams **without** clicking. The host drains the ring over the cable (GET 0x96 request length 10,
   0.43 ms per read on the user's mouse: ~7000 changes/s) and reports any change it lost.
3. `ko1 cfg clicklog tune clicks.json`: replays the recording through the click core's reference model (`modbuild.fast_model`: the tick filter, the
   timed press, fastguard) for fast-us 100..1500 us at three read-tick phases, and counts per setting what it adds **over safe mode**: ghost presses
   (touch / lift phases), extra presses and missed clicks; plus the mean time a press comes before the bottom contact. It recommends the lowest clean
   value plus a 100 us margin. Presses safe mode makes too (a slam that closes the bottom contact) are anti-slam's job and not counted.

**Found while building it (fixed):** with click-irq, fast mode had two press paths, the timer (fast-us) and the old tick filter (fixed ~2 ticks, 250..500
us at 4 kHz). The tick filter fired on light touches whatever fast-us was, so fast-us above ~500 us bought no protection. The filter now follows
fast-us: `(ticks per ms * fast-us >> 10) + 2` ticks (always >= fast-us), so the timer decides and the tick only backs it up.

**First real recording (user, 2026-11-18, 4 kHz):** light touches held the top contact open for up to 650 us without clicking; release bounce reopened
it for up to ~300 us (doubles below fast-us 550); travel from leaving the top contact to the bottom contact averaged ~1.2 ms; slams in the lift phase
closed the bottom contact for 1.6..2.8 ms (safe presses too: anti-slam's job). Clean from fast-us 700; recommended and flashed: **800** (presses ~420 us
before safe on average). A contact still open when the log ends (or whose close was lost to a full ring) is now cut, not counted as a press.
