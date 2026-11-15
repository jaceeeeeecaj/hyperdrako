# RXTIMELOG: the dongle timing log (deliverable D, 2026-10-31)

Labels: **V** read in the code or run in emulation; **D** datasheet / SVD; **H** inferred; **U** unknown. **Not flashed by the author.** How to run it: `README_rxlog.md`.

`patched_RXTIMELOG_RAD.hex`, profile `RXTIMELOG`, is RXABSSOF (the current main radio core) plus seven timestamps, in the page behind the stock image: 674 bytes at `0x0E0C809C`, so `0x0E0C8010..0x0E0C833E` in all, inside the page already proven executable (RXHOOK0, RXABS). Pair: `patched_RXLAYOUT_APP.hex`.

## The channel (the task's open problem): found

A **SET feature report** of 64 bytes to the receiver's `hid_2` interface reaches `cfg_set_report` `0x0E0B230C`, which copies it to `0x23006D08` and gives a semaphore; `protocol_cmd` (`0x0E0B2D94`, prio 10) wakes. Byte 2 = target: 2 relays over the radio to the mouse, anything else is handled locally by byte 4 (group 0, 5 or 6; else `0xA3`). The reply is built in place and a GET feature report copies the buffer back (`0x0E0B234C`). `ko1_cfg.py` already uses this: `pkt(target=0, ...)` for the receiver's firmware version. All V; the mouse is not involved, so the log can be read with the mouse off.

The log uses **group 6**, whose stock handler `0x0E0B29B0` knows cmds `0x00` and `0x80` and answers `0xA3` to the rest (V). Our hook takes `0x60..0x64` only.

## Hooks, and why each cannot change behaviour

All edits are over the RXABSSOF image; old bytes are checked before writing. The RAM-resident block is copied from flash at start-up, so a flash edit there is a RAM edit. RAM cannot reach the tail by `bl` (too far), so the RAM sites go through a pointer.

| Event | Site | Edit | First run |
|---|---|---|---|
| SOF | `0x0E0B80CE` (RXABSSOF's `bl`) | retarget | USB up, tail already runs there in RXABSSOF |
| RX | `0x23000FEC` egu_trigger, 12 bytes | `ldr.w pc, [pc, #4]`, literal -> tail; tail does the EGU write | motion frame |
| DISP | `0x0E0C4A60` (dispatcher hook) | retarget | motion frame |
| SUBMIT | literal `0x230026BC` of the veneer | 4 data bytes | motion frame |
| ARM | `0x0E0C1682` `bl dwc2_xfer_next` | retarget, tail-jumps on | USB traffic |
| COLLECT | `0x0E0B817C`, two 2-byte loads, not a branch target | `bl` to tail, which does them | USB traffic |
| DONE | literal `0x0E0C31BC` of the veneer | 4 data bytes | USB traffic |
| command | `0x0E0B2E2A` `bl cfg_group6` | retarget | user command |

**This breaks the letter of the rule that tail code runs first on a user action or a motion frame:** ARM, COLLECT and DONE fire on any USB transfer, so also during enumeration. Plan/08 allows it where the tail is proven on that device (the rule reads "Dongle tail: proven"), and RXABSSOF's SOF hook already runs from the same page at every microframe. Stated so the decision is yours: a fault in these three hooks before USB is up is the case with no host recovery. In emulation they pass with the log off and on; on hardware they are **unverified**.

## The RAM: the question that matters most

The brief says to use the ring-queue area. **That was not done**: `dongle_ram.md` says not to place a ring there, because the array overlaps kernel data, and a 6-byte move inside that neighbourhood was felt on the user's dongle.

Block: `0x23028000..0x2302C000`, 16 KiB. Evidence, all static:

* The firmware's MPU set-up registers RAM `0x23000000..0x23030000` (`f0e0b5ee0(..., 0x23000000, 0x23030000)`, V).
* Reset MSP is `0x23013E80`, thread stacks lie below that (V).
* The highest static objects in rodata and the data image are the `usbd` queue buffer `0x230162BC..0x23016EBC` and four records at `0x23016F3C`, `0x2301933C`, `0x2301B73C`, `0x2301DB3C` with stride `0x2400`, so ending near `0x2301FF3C` (V for the pointers, H for the last size).
* No code path names an address between `0x23020000` and `0x23030000` (scan of FWIR's resolved addresses plus aligned words in rodata and the data image, V; raw byte hits elsewhere are instruction noise, H).

**Not proven free**: a heap or a run-time computed pointer could reach it (U). So `probe` comes first: read-only, a sum and OR of the block. Two equal sums a minute apart, with the mouse moving and USB busy, show nothing writes there. Reading is safe if the MPU region is what it appears to be (H); a fault there happens on a command, after USB is up, so power cycling recovers it.

Boot content is random, so the hooks trust only a 32-bit magic word, written last by `start` (a false match is 1 in 2^32). With the magic absent, a hook costs about a dozen instructions.

## Timing the timer

* **TIMER131 only runs in stock at 8 kHz** (`sof_servo.md`). `start` checks `sof_state`: if 3, it leaves the timer alone (250 tick wrap); else it clears and starts it free-running, and `stop` stops it. Same two writes as stock's `sof_sm_start`. Nothing else reads it in that state (V). So the log leaves the 8 kHz servo untouched.
* **Wrong, found on the first hardware run:** TIMER131 has **6** capture registers (`TIMER131_CC_NUM_SIZE 6`, `nrf54h20_radiocore_peripherals.h`). The SVD's 8 belongs to TIMER020, which TIMER131 is derived from. CC6 and CC7 read 0, so DISP, SUBMIT, ARM and DONE carry no time; RX and COLLECT are good. The emulator treats peripherals as memory, so it could not see this. See `rxlog_results_20261031.md`.
* Stock uses CC0 and CC3, RXABSSOF CC1 and CC2. Log: CC4 USB interrupt, CC5 radio interrupt, CC6 IRQ 37, CC7 the cooperative threads. One context per register, so a capture/read pair cannot be split by another user of that register; the checker enforces it per event.
* A record is one 32-bit store; the index is claimed with LDREX/STREX, since the levels preempt each other.

## Cost

Log off: a dozen instructions per event. Log on: about 40 instructions per event, about 6 events per frame, on hot paths, including one at level 1 and two at level 4. **So the log itself disturbs what it measures, a little** (H: tens of cycles each; unmeasured). Comparing `--slow` with full logging shows the size.

## Checks

`python3 out/rx_timelog_patch.py check STOCK patched_RXTIMELOG_RAD.hex --mutations` (needs no assembler: bytes and labels come from the spec), and `tests/test_usb_phase.py`.

* Bytes equal RXABSSOF outside the eight sites; gap erased; tail equals the generator's; branches stay in the tail or go to listed targets.
* Log off, with garbage in the block: no write outside stack, EGU and RXABSSOF's own, block unchanged, for every event.
* Register preservation at each hook, log on and off, including the displaced instructions' exit values.
* 60 random event streams against the reference model, under a write guard (block, stack, EGU, the event's own capture task).
* Bound: never past the block; a read past the end answers `0xA3`.
* Probe is read only; other group 6 cmds reach the stock handler; `start`/`stop` leave the SOF state machine's timer alone and own the stopped one.
* Mutations: wrong capture register, wrong phase sign, bound, clobbered argument, missing magic check, dropped displaced load. All caught.

Not exercised in emulation: the hooks reached from the real USB interrupt and threads (each is entered at its label or veneer; the `bl` and literal bytes are compared separately), real preemption between contexts, the real timer, the real USB transfer of the commands. Real peripherals are memory there. **Nothing has run on hardware.**
