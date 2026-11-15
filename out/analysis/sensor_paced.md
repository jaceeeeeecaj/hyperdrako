# Sensor-paced reads ("option 3") and eager-wake-busy: static checks (2026-11-15)

Idea: read the sensor on every frame that has motion (P0.09 = MOTION, active low; confirmed by the strobe run, eager_wake.md section 13) and let the
frame build take whatever has been summed, instead of one timed read a `lead` before the build. Labels as elsewhere: V code, M measured, H inferred, U unknown.

## Model (H, `work/read_age_model.py`): age of the newest motion at the 4 kHz frame build

| scheme | read 10 us: mean / p99 | read 46 us (measured path): mean / p99 |
|---|---|---|
| now, lead 80 | 114 / 151 | 114 / 151 |
| blind reads every 36 us | 62 / 110 | 98 / 146 |
| pin polled by a timer every 20 / 10 us | 59 / 54, p99 103 / 96 | 95 / 90, p99 139 / 132 |
| pin busy-polled in idle | 49 / 91 | 85 / 126 |

`python3 work/read_age_model.py [READ_US]`. The read is the time from the read start until the sample is in the sums; 46 us is the measured read tick to
callback done on the direct path (M, mouse_flow.md), which includes the callback's queue send that `live-delta` shortens. The floor is half a sensor
frame (36) plus the read, so shortening the read path pays in every scheme.

## Check 1: several reads per report (V) -- stock: NO; needs a mouse-side accumulator

* The motion callback `0x0E0705F8` adds each sample into `0x2300A94E/A94C` and, when the sum is non-zero, puts it into radio queue 2 (8 deep) with
  `0x0E084EA0(9, ...)`, clearing the sums when the put succeeds (abs_position.md).
* The frame builder `0x0E088A20` pops ONE queue-2 entry per frame (`bl 0x0E089328` with r0 = 2, dx/dy from the entry at `0x0E088B00..B10`).
* So with ~3.4 reads per report the queue would fill and every frame would carry an entry several reads old: worse, not better.
* `abs` already solves this (queue 2 holds one token; the builder reads the live sums at the build), but sends running totals and the user rated abs's
  feel as bad (state_review_20261111.md: dropouts delivered as jumps). Needed instead: the same two edits with deltas ("live delta"): the send puts a
  token only when queue 2 is empty; the builder takes the sums and zeroes them at the build. The builder runs in the priority-0 slot interrupt and the
  read chain (level 3/4) cannot preempt it, so take-and-zero is atomic. A retry resends the frame as built (as stock). Receiver unchanged (header 2).
  It is useful on its own: every frame carries motion as of its build.

**Built 2026-11-15:** `live-delta` (out/live_delta_patch.py, modbuild module). The builder does not zero the sums (the callback's `sum += d` is a
load/add/store the slot interrupt can land inside, which would count motion twice); it sends `sums - BASE` and sets `BASE = sums` instead, one writer
per word. Checked with the builder landing at every instruction of a callback run. Frame build -1, motion send -5 on the daily selection.

## Check 2: the idle site (V)

* Zephyr idle loop `0x0E07AFC8`: `basepri_max 0x60`, `bl 0x0E0830E4` (next timeout), then if `[0x2300BD1D] == 0` (the PM path is never taken,
  plan/11) `bl 0x0E07E770` at **`0x0E07AFE6`**, and loop.
* `0x0E07E770` = arch_cpu_idle: `cpsid i; basepri 0; isb; dsb; wfi; cpsie i; isb; bx lr`.
* Other callers of `0x0E07E770`: `0x0E07274E` (a fatal-error spin, never in normal running) and `0x0E074196` (a PM-state helper). The other WFIs
  (`0x0E07333C`, `0x0E0740xx..76`) are the fatal halt and PM states.
* So one 4-byte `bl` at `0x0E07AFE6` can become `bl spin`. The idle thread is the lowest priority; any thread made ready by an interrupt switches in
  at that interrupt's exit (PendSV), so a spin there cannot starve anything. Spin: while moving (motion seen in the last N ms), read P0 IN bit 9; on low,
  start a read (pend the read vector) and wait for it to clear; otherwise, or when the gate times out, fall through to the stock WFI.
* Cost: the core does not sleep while the gate is open (current U, battery). Detection waits while any other code runs.

**Built 2026-11-15:** `eager-busy` (out/eager_busy_patch.py). WEBY replaces the `bl` at 0x0E07AFE6. While MOVE (STATS + 138) is nonzero and the transport is radio, it spins inside itself, because each idle-loop pass reprograms the system timer (0x0E0830E4). On MOTION low with the SPI flag clear it calls the tick op at BASEPRI 0x60. The tick op's read branch makes no scheduler call: an atomic store and spi_burst. Otherwise it runs the stock arch_cpu_idle. WEBI in the direct path sets MOVE = window on a read with motion and counts it down on empty ones; 0 after power-up = still.

## Check 3: priorities (V)

* Slot timer level 0 and radio level 1 sit above the read chain (3 or 4 with `--irq-level`) and preempt it: extra reads cannot delay them.
* `spi_burst` masks with `basepri_max 0x60` (level 3) only, so it does not mask the radio either. Same for every irq_lock in the image (113 of 118
  sites 0x60; plan/13).
* What extra reads do delay: thread-level work (RF_RX_RECV 8, decode 10, buttons 2) and the level 4..6 interrupts when the chain is at 3. CPU budget
  at ~13.7k reads/s with ~10..12 us of CPU per read: roughly 15 % of the radio core (H; the read/callback time is M on the direct path, 256 MHz).
* Open: the 2 ms loss cycle (plan/17 L1 blocks) is still unexplained; any build here should be measured against it, not on top of it.

## Order

1. `live-delta` (mouse): the two queue/builder edits with deltas. Production candidate, useful alone (fresher frames), testable on the real code.
2. eager-wake-busy: the idle spin + read start, gated on motion, on top of 1.
3. Fallback if the idle site misbehaves: a TIMER021 compare every 10..20 us that samples P0.09.
