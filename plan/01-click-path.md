# 1. Click path

> **Priority (user, 2026-10-23): the dedicated work on this piece, including the ghost press, comes after the main pieces (2 to 7 in `PLAN.md`).** The click code is not frozen: it may be changed whenever another piece needs it
> (it shares the core, the hooks and the tail space with the abs work), and anything learned about the ghost press in the meantime goes into "Open problems" below.

## Goal
Clicks as fast as the switch allows, with the two-contact (SPDT) logic, no ghost events, no timers in the way. Today the stock debounce engine still runs for every edge and its report is dropped by a hook;
our own logic reports instead.

## Hardware (measured with the pin logger) V
Left: NC P0.08 (low at rest, rises when the leaf leaves the top), NO P0.05 (high at rest). Right: NC P2.10, NO P2.09. NC to NO travel 0.25 to 2 ms (up to 3 ms slow). The stock engine acts on the **NO** pin
(its press report came ~0.5 ms after NO closed); the NC pin raises no interrupt that the engine uses.

## What is built (see `README_click.md`)
* Modes per button: stock, fast (state follows NC after a ~300 us filter), safe (latch: NC open and NO closed = pressed, NC closed and NO open = released).
* Tick poll (once per read tick, 500 us at 2 kHz) and, new, an **edge hook** at the start of the stock edge handler: a press in safe mode is reported from the NO interrupt. Releases still come from the poll.
* A try-lock keeps the poll and the interrupt from reporting the same click twice; the report hook drops the stock engine's own report for buttons 2 and 3 in fast and safe mode.

## Open problems
1. **Ghost delayed mouse down on safe mode when double-clicking repeatedly** (user report, build with the edge hook). Not reproduced in emulation: 60 random fast double-click traces with the user's settings
   (all debounce times 0) give exactly one press and one release per click. Suspects, in order:
   * the stock **speed click** (on in the user's config) and the stock timer-driven press path: a table at `0x2300A9CD` (7 entries of 12 bytes) is walked by `0x0E06A6E0`, which sends a *delayed press* through the **flash copy** of the
     report function (`0x0E06A604`), which our report hook (`0x230016AC` only) does not cover;
   * a stock report that passes while our injection flag is set (poll interrupted by the edge interrupt);
   * the exclusive monitor clearing on an interrupt (a skipped evaluation, delay only, not a ghost).
   Tests for the user: `set speed-click off`; `abs off`; `click-mode both stock` and `fast`. If those do not settle it: a **click log** in the tail space (ring of reported presses/releases with source
   poll / edge / leaked stock report, contact levels and a timestamp; `ko1 cfg clicklog show`).
2. Release latency is still tick-bound (no interrupt on NC). Options: arm a GPIOTE channel or SENSE on the NC pins (needs the GPIOTE channel map), or evaluate the release from the radio slot ISR (250 us at 2 kHz).
3. Fast mode only gains when the NO edge arrives first; its NC-leaves-top detection is still the poll. Same fix as 2.

## Next steps
* Collect the A/B results above; if needed build the click log (tail, ~150 bytes, user-triggered code only).
* Decide on the defer engine: with all debounce times at 0 it does little, but its GPIOTE re-arm logic must keep running (it returns the polarity to re-arm). "Dropping" it for buttons 2 and 3 means returning the same value the engine would,
  without its timers and work items. Gain: a little less jitter around clicks; no latency gain. Low priority.
* NC interrupts (2 and 3): map the GPIOTE channel allocation (the init allocates a channel for every record, the engine ignores the inactive set) and check whether NC edges already reach the handler.

## Tests that exist
`click_cases`, `click_hook_cases`, `click_chain` (real stock engine + hook + edge + poll; models every edge), `click_edge_cases` (600 cases, mutation-checked), `hd_load_cases`. The chain test uses debounce 4/10 ms defaults; add the all-zero set and speed click.

## Clicks do not work with Speed Click off (investigation, 2026-10-29; not solved)
User report: with Speed Click off, clicks do not work; with it on they do. Stock firmware has it off and clicks work, so this is specific to our builds. What the stock code shows (RAM code read at its RAM addresses; the branches in the RAM block are relative to RAM, so a flash-address disassembly has wrong call targets, and calls to flash go through `ldr pc` thunks: `0x230036d8` -> `0x0E07D6E2` flag read, `0x230037E0` -> `0x0E07B788` the work-item reschedule, `0x23003718` -> `0x0E067D88` 64-bit divide):
* The timer start `0x23000C60(button, delay)`: with the Speed Click flag on (`0x230083C8` / `C4`) and the button's record matching, it tail-calls the alternate starter in `0x230083D0` / `CC` (`0x0E068685` / `0x0E0686BD`), which reschedules the per-slot work items `0x23006960` / `0x23006990`; with it off it reschedules the stock items `0x230069C0` / `0x230069F0`. The same kernel call, but different work items, so a different handler (the stock debounce state machine `0x23000F3C` for the stock items; separate per-slot handlers for Speed Click).
* If the flag is on and the starter pointer is 0, the function returns without starting any timer.
* All six callers of the timer start (edge handler and timer handler) take their delay from the four debounce getters, which the fine-debounce patch turns into microseconds, and all nine ms-to-tick conversions (five in the stock-item path, four in the alternate path) are rewritten consistently to `ceil(us / 32)`; checked by comparing stock and patched bytes. The lift-off caller goes through `WLIFT`. No unpatched ms caller was found.
* The chain test (`click_chain`) exercises the stock-item path only, with the timer start replaced by a stub that reads the delay as whole ms; it never runs the real conversions, never uses the per-slot Speed Click handlers, and uses debounce 4/10 ms, not the user's pre 0 / post 2 / plock 0 / relock 10.
Not yet known: whether the fault is in the debounce defaults (pre 0 and plock 0 mean `reschedule(item, 0)`), in our edge/report hooks on the stock-item path, or in the contact/pin setup. Quick hardware tests, no flashing: with Speed Click off, (a) `set click-mode stock`, (b) `set debounce stock`, (c) `set debounce 5 5 20 20`. If (a) works, the click modes are involved; if (b) or (c) works, it is the debounce values. A logged run (PINLOG build, `pinlog start/show`) would show whether the pins move and whether a report follows.

**Update (user test, 2026-10-29): with Speed Click off, `click-mode stock` clicks work; fast and safe do not.** So the stock engine and the debounce values are fine and the fault is in the fast/safe path. Those modes read the switch pins straight from the GPIO `IN` registers (WCKR), so the likely cause is the pin setup that Speed Click changes: enabling it (`0x0E069AAC` -> `0x0E069228` / `0x0E06912C`) disables the interrupt of the alternate record's pin, waits 500 ms, reads the pin, registers a new callback and installs the alternate starter; disabling it (`0x0E0691E8` / `0x0E0690EC`) removes that callback and reconfigures the pin's interrupt. A pin left with its input buffer disconnected (PIN_CNF bit 1) would read as constant in `IN`. Unconfirmed: needs the 12 PIN_CNF words with Speed Click on and off (`ko1 cfg pinlog cfg` in the PINLOG build). Until then `ko1 cfg` warns about the combination.

**Decision (user, 2026-10-29):** leave the firmware as it is (Speed Click on by default) and couple the settings in `ko1 cfg`: Speed Click off sets click-mode stock; a fast or safe click mode turns Speed Click on. The cause (suspected: a contact pin's input buffer disconnected with Speed Click off) stays open; the PIN_CNF measurement above would settle it.
