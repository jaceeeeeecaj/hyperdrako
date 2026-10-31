# Mouse (Cpurad) interrupt and ownership map, traced with work/flow_map.py (2026-10-27)

Labels: V = read in the code, H = inferred, U = unknown. Mouse image `54H_mouse_Cpurad_App_v01.09.02.05.hex`; RAM-resident code: RAM = flash + 0x14F7A1A4 (`0x0E086AB4 -> 0x23000C58`, length 0x2BCC; `README_stats` / `stats_patch.py`).
The dongle's equivalent, with the same Zephyr layout, is in `dongle_flow.md`. Both images share the SDK and the software ISR table layout (471 entries), so the interrupt numbers below are the same peripherals on both ends (IRQ = base >> 12 & 0xFF).

## Interrupts (V)

| IRQ | Peripheral | Priority | Handler (flash) | Notes |
|---|---|---|---|---|
| 37 | EGU020 `0x53025000` | 2 (dongle: 3) | `0x0E0781EC` static, connected at `0x0E06ACEA` | |
| 40 | Timer020 `0x53028000` (radio slot timer) | 0 | `0x0E079CFC` static, connected at `0x0E071E5C` | The slot grid. Slot-end handler `0x0E08908C` is installed by driver glue at `0x0E07257C`. |
| 44 | RADIO `0x5302C000` | ? | connected at `0x0E071F58` (not read) | The ACK handler `0x0E087CB4` is installed by glue at `0x0E072538`. |
| 134 | USBHS | 1 | `0x0E075FE4`, arg `0x0E0854F0` | Wired mode only. Reaches 74 functions in the static graph. |
| 96 | other | 1 | `0x0E0778F0` | not identified |
| 105, 109, 386, 420 | other (shim ISR `0x0E0822A0` + function in the arg) | 1 | `0x0E078C58`, `0x0E078E74` (touches `0x5F99C000`, GRTC-like), `0x0E0799C0` (touches `0x5F982000`), `0x0E07919C` | not identified |
| 454 | other | 1 | `0x0E085360` | not identified |

The connect helper is `0x0E073814(irq, prio, ...)` (dongle: `0x0E0B5B88`).
The read tick (`0x5F9A2000`, global timer) is not among the connected IRQs listed above; how that timer's compare event reaches the CPU (H: through one of the shim ISRs, or DPPI plus an EGU) is not traced. The tick operation `0x0E07CC84` and the decode operation `0x0E07CA04` are held only as data words in a sensor-driver ops table at `0x0E085E5E` (the "ops_tick" / "ops_decode" slots that `stats_patch.py` hooks), so the static graph cannot show who calls them.

## Holders of the key functions (V; "word" = address stored in data, "ptr" = loaded as a literal)

| Stage | Function | Held by |
|---|---|---|
| tick op (read, SPI start) | `0x0E07CC84` | data word in the ops table (`0x0E085E5E`) |
| burst read | `0x0E06BF3C` | called by the tick op |
| decode op | `0x0E07CA04` | data word in the ops table |
| motion callback | `0x0E0705F8` | pointers at `0x0E07080A`, `0x0E070946` (sensor-driver glue) |
| frame builder | `0x0E088A20` | called from `0x0E088B6C` |
| send | `0x0E084EA0` | called from 6 places including the motion callback |
| slot-end handler | `0x0E08908C` | pointer at `0x0E07257C` |
| ACK handler | `0x0E087CB4` | pointer at `0x0E072538` |
| click edge | `0x0E086C6C` | called from 4 places, pointers at `0x0E068BC6`, `0x0E068CAA` |

## Read tick to motion callback (V, traced 2026-10-27)

| # | Stage | Where | Context |
|---|---|---|---|
| 1 | Read timer `0x5F9A2000` (32 bit, 1 MHz after prescaler 4, COMPARE0 clears it, CC0 = period: 1000 us by default, retimed by the phase lock) raises IRQ 418 | setup `0x0E06C138` | hardware |
| 2 | **Read timer ISR** (direct vector entry, `0x0E06C0A8`): clears the compare event, calls `0x0E0709B4` | IRQ 418 | interrupt (priority passed as -4 to the priority helper; the value's meaning is U) |
| 3 | `0x0E0709B4`: counts ticks against the report divider (`0x2300AE8A`; 1 at 1 kHz and up), then **tail-calls the backend's tick op** from the driver object (`[0x23009D24 + 4] + 0x40`, i.e. `0x0E07CC84`) | IRQ 418 | interrupt |
| 4 | **Tick op** `0x0E07CC84`: sensor-state gate, then `0x0E06BF3C(0x16, 6)`: the **6-byte SPI burst read, synchronous, inside the interrupt** | IRQ 418 | interrupt |
| 5 | **Decode op** `0x0E07CA04`: copies the motion flags, dx and dy into `0x2300A966` (flags, ?, dx, dy) and tail-calls `k_sem_give(0x23005C34)` | IRQ 418 | interrupt |
| 6 | Thread **"PAW3950 Poll done Thread"** (entry `0x0E07C9D8`, **priority 6, preemptible**): `loop { k_sem_take(0x23005C34, forever); call [0x2300A868](0x2300A966) }`. `[0x2300A868]` is the registered motion callback `0x0E0705F8`. **It does nothing else** (the open question of plan 07). | thread | thread |
| 7 | Motion callback `0x0E0705F8` (508 bytes): sums, abs totals, state checks, `send` (`0x0E084EA0`) into the radio queue | thread | thread |

So the stages are interrupt (steps 1 to 5: timer, SPI read, decode, semaphore give) then one thread hop (step 6 to 7). The tick, decode and semaphore give happen back to back in one interrupt; the semaphore give makes the priority-6 thread ready and Zephyr switches to it when the interrupt returns, unless something of higher priority is ready.

## Correction (2026-10-31, from the FWIR lift, `README_fwir.md`): the SPI read is asynchronous
Steps 4 and 5 above were written as if the tick op's burst read and the decode op both ran inside the read-timer interrupt ("synchronous"). The lifted code says otherwise: `spi_burst` (`0x0E06BF3C`) programs the SPIM's EasyDMA (RXD/TXD pointer and length) with `basepri` raised, starts the transfer and **returns without waiting** (no loop); `spi_abort` (`0x0E06BC70`, linked through `[0x2300A864]`) is the error-recovery path that `paw_tick_op` takes only after two consecutive refused starts (earlier called `spi_start`, wrongly). The **decode op `0x0E07CA04` is called from the SPI end interrupt**, vector-table slot 437 (IRQ 421, handler `0x0E06BA8C`), which clears the end event (`+0x108`) and calls `[[0x23009D28]+0x44]`; the decode op then gives the semaphore. Still true: IRQ 418 runs the tick; the poll thread then runs the motion callback. The "A" stage of the LAT build (tick to decode, about 30 us median) is therefore DMA time plus the latency of a second interrupt, not an SPI transaction executed in the CPU. **Priorities (decoded from every `irq_connect` call, `README_fwir.md`):** IRQ 418 (read timer) and IRQ 421 (SPI end) are both hardware level 7, the lowest, so they cannot preempt each other and the slot timer (IRQ 40, level 0), radio (IRQ 44, level 1) and others can run on top of either. `spi_abort` (recovery only) waits up to about 100 us for the peripheral's STOPPED event.

## Mouse threads (V from the creation sites; priorities in Zephyr numbering, lower number = higher priority, negative = cooperative)

| Thread | Entry | Priority |
|---|---|---|
| `usbd_app` | `0x0E070C1C` | -16 |
| `usbd` | `0x0E075028` | -8 (USB, wired mode) |
| (unnamed) | `0x0E081008` | -8 |
| system work queue | `0x0E07B498` | 0 |
| `Button event Main Thread` | `0x0E069F78` | 2 |
| **`PAW3950 Poll done Thread`** | `0x0E07C9D8` | **6** (read directly from `0x0E07CAB8` `movs r3, #6`; the table extractor showed 7) |
| `macro Main Thread` | `0x0E06E21C` | 6 |
| `PAW3950 Main Thread` (the sensor message worker) | `0x0E07CEAC` | 7 |
| `RF_RX_RECV_Thread` | `0x0E088570` | 8 |
| `SPI_Prepare_Thread`, `rf_voice_ctrl cmd process Thread`, `system mode Thread` | | 9 |
| `Protocol cmd process Thread`, `RF_RX_DECODE_Thread`, `Sleep Wakeup check Thread` | | 10 |
| `LED effect process Thread`, `battery_adc_thread`, `Keep CPU alive Thread` | | 11, 12, 14 |
| `Button liftoff Thread`, `RF_test_Thread` | `0x0E068A00`, `0x0E0702C4` | not extracted |

What can delay the motion thread (step 6 to 7) beyond its own work: the interrupts (the slot timer at priority 0, which preempts everything, the radio interrupt, the button interrupt), and, as threads, the system work queue (0: the per-button debounce timers run there) and the button event thread (2). The macro thread (6) is its equal.
The 70 to 95 us from the read to the entry being queued (measured by the lead sweep) is therefore the sum of: SPI read and decode in the interrupt (a guess of 10 to 20 us, not measured), the switch to the thread, the callback's own work, and any slot interrupt or other work that lands in between. Which part dominates is not known; `ko1 cfg radiolog` already measures the read-to-frame timing.

## What a shorter path needs (not built; plan 07 A)

Calling the motion callback directly from step 5 (instead of `k_sem_give`) removes the thread switch and the exposure to the work queue and the button thread. It is only safe if the callback and everything it calls never block or take a thread-only primitive: its nine callees are `0x0E068B64`, `0x0E068B9C`, `0x0E06B964`, `0x0E06C2F8`, `0x0E06E448`, `0x0E07D932`, `0x0E07D938`, `0x0E084E98` and `send` `0x0E084EA0` (a veneer into RAM code). **Checked (2026-10-27): none of the nine can block.** The only blocking path in this kernel is the pend primitive `0x0E07BB90` (`k_sem_take` branches to it only when the count is 0 and the timeout is not zero). The static graph reaches it from two callees, both false alarms when read: `0x0E068B64` (the lift-off notification) only ends in `k_sem_give(0x23005BD4)` (my function-boundary guess had lumped it with the lift-off thread's loop), and `0x0E06C2F8` is a message post (allocate 24 bytes with `0x0E07C688` -> `0x0E0832C8`, a heap allocation under a `basepri` interrupt mask with no wait; copy; `k_queue_append`-style `0x0E082C3C` onto `0x23005CC4`), the same shape as the dongle's `PUSH_MSG`. The other seven (`0x0E068B9C`, `0x0E06B964`, `0x0E06E448`, `0x0E07D932`, `0x0E07D938`, `0x0E084E98` -> `0x0E088690`, and send `0x0E084EA0` -> `0x0E088718`) have no path to the pend primitive.
Limits (U): the static graph does not follow table-driven calls, and the callback has a **wired-mode branch** (transport mode 1, USB) that is not in the reached set and must stay on the stock path. Another effect: the semaphore currently lets the thread fall behind (the count grows while the single sample at `0x2300A966` is overwritten), whereas a direct call would process each sample exactly once.

**Gate before building it:** there is no measurement of where the 70..95 us go. `radiolog` measures the slot grid against the read timer, not the read-to-queue time. A diagnostic that timestamps the read tick (the existing `burst_call` hook at `0x0E07CCF2`, in the interrupt) and the moment the motion entry is queued (the existing send hook `WSND` at `0x0E0706B6`) and keeps a histogram would show whether the thread hop is the big part.

## The direct path in the main click build: `ko1 cfg set path thread|direct` (built 2026-10-27; thread unless the settings block is fresh: then direct, since 2026-10-29)

Measured with the LAT build (below) on a mouse, 7 s windows, 10 us bins, wireless: the read tick to callback done (T) was a mean of 65.3 us with 19.8 % of samples at 90 us or more on the thread path, and a mean of 46.3 us with 99.6 % in 30..59 us (0.03 % at 90 us or more) on the direct path; the thread hop (B) alone averaged 15.9 us (p99 80 us), and the callback's own work (C) fell from a mean of 13.4 us (p99 60) to 10.2 us (p99 20). The SPI read and decode in the interrupt (A, about 30 us median) is now the largest fixed part.
The main click build now has the switch as a saved setting, with no logging:
* `WPTH` (tail, 78 bytes) is the target of the decode op's `b.w k_sem_give` (`0x0E07CA50`). With HD_FLAGS bit 5 (`HD_F_PATH`), a registered motion callback and the transport state 1 (`0x0E06E448`), it calls the callback itself with the decoded sample and returns, without giving the semaphore; in every other case (switch off, no callback, wired or any other transport) it gives the semaphore with r0 and lr as they were: exactly the stock path.
* The saved flag byte had no free bit except bit 5, which the status reply used as the build marker through `flags + 0x20` (a carry from bit 5 would have hit bit 6). The marker is now `flags | 0x20`.
* To make room in the full GET-handler cave, the flag commands moved into the tail function `WFLG`: 0xE7 asks the path, 0xE8 / 0xE9 set thread / direct, 0xEA / 0xEB set-down stock / reduced, 0xEC / 0xED abs on / off (the codes and replies of abs and set-down are unchanged, so older and newer tools agree). `WFLG` updates the bit and continues in WGET's own save code (`lhd`, found from its first bytes).
* `click-reset` (0xEF) clears the flags and so resets the path to thread.
Checks: the abs and set-down command tests (exact RAM, block writes and replies) now run through `WFLG` and are unchanged; new rows for 0xE7..0xE9; the status marker for every flag combination; `WPTH` in Unicorn (241 cases: direct call with the callback argument and no semaphore give; the three fallbacks end at the stock give with r0 and lr intact; registers kept); a build that tests the wrong flag bit must fail; the main build leaves the read-timer interrupt site and the thread loop stock.
Not verified on hardware in this form: the path setting itself (the LAT build exercised the same direct-call logic with a RAM-only switch), and the saved-bit round trip through the settings block.

## Diagnostic build LAT (`ABLODLOCKDBTRACKCLICKLAT[RX]`, 2026-10-27): measure the path, and A/B the direct call

Diagnostic only. Not in the main click build, which has the same direct call as a saved setting (above) but no logging; this build's own switch (`latpath`, RAM only) is independent of `set path`. Three hooks and 400 bytes in the flash tail:
* `0x0E06C0C2` (the read-timer interrupt's `bl 0x0E0709B4`) -> `WLT0`: a software capture of the read timer into CC2 (`0x5F9A2048` task, `0x5F9A2548` value; CC1..CC3 are initialised by the timer's setup code and otherwise unused, CC3 by the phase lock) = **t0**, then the original call.
* `0x0E07CA50` (the decode op's `b.w k_sem_give`) -> `WLD`: **tD**, bin A; then the stock semaphore give, or, when the path switch is `direct`, the motion callback is registered and `0x0E06E448` (the transport state) is 1 (wireless): the callback is called right there (**t1**, **t2**, bins C and T) and the semaphore is **not** given.
* `0x0E07C9EE` (the thread's `mov r0, r4; ldr r3, [r5]; blx r3`) -> `WLTH`: **t1**, bin B, the same call, **t2**, bins C and T.
The histograms (4 x 12 u16 at STATS+28), the timestamps (STATS+128..135) and the path switch (STATS+136, RAM only, 0 after power-up) use bytes that the click build does not use. `GET 0x96` of request length 5 reads a bin (k = 0..47), zeroes the histograms (48), reads or sets the switch (49, 50, 51).
Checks: the four functions run in Unicorn with a scripted timer (wrap-around, 0..999 us deltas, the overflow bin), the three direct-path fallbacks (switch 0, no callback, wired or other transport) end at the stock semaphore give with `r0` and `lr` intact, the cfg replies, the main build leaves all three sites stock, and five deliberately wrong builds must fail the suite.
Cost of measuring: about 1 us per stage of timer captures and bin updates in the interrupt and the thread. Use it at 4 kHz or below (at 8 kHz the period is shorter than the longest delays and the stage timestamps can overlap), and never judge feel with the diagnostic running.
Protocol: `ko1 cfg latstat --seconds 30 --path thread` while moving, then `ko1 cfg latstat --seconds 30 --path direct`, the same movement and the same polling rate. Compare **T** (and where the difference comes from: **B** disappears, **A** and **C** stay). If **B** is small, the direct call is not worth it.

## Corrections and open items

* The static graph cannot see table- and event-driven calls, so it shows ownership but not the ISR-versus-thread context of each stage. Context has to come from the connect calls above (interrupt priorities) and from the thread creations (`k_thread_create` wrapper `0x0E0BC1D0` on the dongle; the mouse's equivalent not located).
* Resolved above ("Read tick to motion callback").
* Open: the RADIO interrupt handler on both ends (it is the first stage of every receive and transmit).
