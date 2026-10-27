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
