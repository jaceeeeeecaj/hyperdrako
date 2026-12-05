# Sensor read path vs the PAW3950 datasheet: audit and levers (2026-12-05)

The full datasheet (v1.1, 79 pages incl. the figure-only content: Motion Sync sample code p. 57, SPI timing figs 13-20, burst fig 17) set
against the live mouse (source build as flashed, read with `ko1 cfg peek` and `work/mouse_trace.py`). Labels: V verified (register read or
trace on the device), D the datasheet, H inferred, U unknown. Device left as found (link mode back to `auto`).

## 1. Sensor configuration: already at the datasheet's latency floor (V, live peeks)

| Reg | Live | Datasheet meaning | Verdict |
|---|---|---|---|
| 0x0D:0x48 | 0xFC | Motion Sync off (p. 56) | right: Sync needs a fixed poll +-2 % and two reads per MOTION (p. 57) |
| 0x0D:0x4F | 0x80 | Ripple off | right |
| 0x00:0x56 | 0x00 | Angle snap off | right |
| 0x00:0x40 | 0x83 | AWAKE=1 (rest off), corded bits | right: no 2 ms Rest1 wake (Table 11) |
| 0x00:0x02 | 0x24 | Reset_Flag 1, gaming, Run | healthy |
| 0x00:0x15 | 0xBF | Observation OK (0xB7/0xBF, p. 73) | healthy |
| 0x0C:0x4D | 0x02 | set-down smoothing reduced (sds) | right |
| 0x05:0x44 / 0x4E-0x52 | 0x45 / 0x0257 x2 | both DPI downshifts off | right |
| 06:53/62, 07:42 | 3/3, 0x14 | 75 us frame (13.3k) | see 4 |
| **0x05:0x78** | **0x80** | **Angle Tune EN=1** (at 0x05:0x77 = 0 deg) | see 5 |
| 0x18:0x7A | 0x8F | lift setting C | not latency |

* **Correction to plan/38's open question:** the read-tied MOTION timing is **not** datasheet Motion Sync: 0x0D:0x48 reads 0xFC (V).
* `paw_decode` already uses the datasheet's health bits: Reset_Flag (Motion bit 5) and Observation (0xB7/0xBF) gate the re-init.
* The sensor thread's register commands run with basepri raised and make `paw_tick` skip its read (0x2300A8F4), but nothing posts them
  periodically: READ7 is host-triggered only (`ko1 cfg watch`). No periodic read loss (V, fw/sensor/paw_main.c, settings_cmd.c).

## 2. The read path, measured (V, trace v3, mouse still, 250 us reads)

| Stage (median / p99 / max, us) | cable (stock thread path) | link mode (radio, `path` direct) |
|---|---|---|
| read IRQ -> burst start | 6.41 / 6.44 / 6.44 | **9.91 / 10.56 / 16.91** |
| burst -> SPI end (7 B at 8 MHz) | 7.53 / 10.16 / 11.38 | 7.97 / 15.97 / 17.13 |
| SPI end -> decode | 2.31 / 2.34 / 2.34 | 2.31 / 2.34 / 2.34 |
| decode -> motion callback | 7.56 / **56.97 / 76.75** | 3.81 / 3.88 / 3.94 |

Raw: scratchpad `base_trace.json` (cable), `link_trace.json` (link mode). Wire time is at its floor: 7 bytes at 8 MHz = 7 us (D: 16 MHz
max, but the global-domain SPIM's top is 8 MHz, plan/44).

## 3. Findings and levers, best first

### 3.1 The slot timer's CC5 lands in the read interrupt before the SPI start (V): +3.5 us on 96 % of reads

In link mode 134 of 139 reads have a `SLOT` event (slot timer, level 0) between `TR_READ` and `TR_BURST`, at +5.7 us; without it
read -> burst is 7.09 us (as on the cable), with it 10.6. The read sits at ~72.5 us in the slot (lock lead ~42 before the frame build at
115); CC5 = p - 47 = 78 us fires ~5.5 us later, inside the window before the burst starts. Every such read samples the sensor 3.5 us later
than the lock intends, and the lock's lead pays for it.

* **A. Hardware-started burst (best, removes the whole 7..17 us and its jitter):** TIMER130 COMPARE[0] -> DPPI -> SPIM TASKS_START; the
  motion burst's TX buffer and pointers already repeat (MOD_SPIFAST), so a start is the only per-read action. Chip select: the SPIM's own
  CSN (PSEL.CSN / CSNPOL, if this instance has it, U: read the SPIM's registers) or a GPIOTE task on P2.07 from the same channel (D: tNCS-SCLK
  >= 120 ns must hold; release from END -> GPIOTE SET; tBEXIT 300 ns). The read interrupt keeps the lock, the wheel and click-core, off the
  critical path; the sample instant (D p. 30: data latched after the last address bit) becomes the timer compare + ~1 us, exactly.
  Needs: unsubscribe before every other SPIM user (the wraps that clear `spi_fast` already mark the spots) and wait for a hardware-started
  transfer in flight; the four-bad-bursts restart gate moved to the SPI end. Hot path: removes work. Start-up path: the arm must be after
  the driver is up (first motion-path use), else emulated boot first.
* **B. Cheap interim (H, +0 code):** move the read off CC5: either the slot code's CC5 work later / earlier, or a lock lead that puts the read
  just after CC5 (read at ~82: lead ~33, leaves ~9 us after a ~24 us read -> callback; tighter than today's 11.4 us minimum: measure first).

### 3.2 The decode reads the DMA buffer byte by byte from global RAM (V code, H size): ~2..4 us

`spi_end_isr` posts three global writes (END clear, TASKS_STOP, CS high) and then `paw_decode` reads the global-RAM RX buffer six times
(`b[1]`, `b[0]` twice (volatile), `b+2` as an unaligned halfword across a word boundary (two accesses), `b+4`), each read waiting for the
posted writes to drain; trace builds add `TR_DECODE`'s and `TR_CNT`'s reads (three more). The TX side got this diet in plan/39 (TX buffer
as word/halfword/byte, skipped when unchanged); the RX side did not. Fix: copy the 8 RX bytes with two aligned word reads first, decode from
the copy, then issue the END clear / STOP / CS-high writes after the motion callback (D: NCS held low a few us longer is harmless; the next
read is >= 125 us away). Measured target: SPI end -> callback, today 2.31 + 3.81 = 6.1 us (link mode).

### 3.3 `--trace` in the daily build costs ~7..9 us per read (V count, H size)

Every read carries READ, BURST, SPIEND, DECODE, CNT, MCB_IN, MCB_OUT (+ QPUT with motion) before the queue put: 7..8 points x 0.72 us, plus
TR_CNT's extra global-RAM reads. The trace tool subtracts the point cost, so the table above hides it; the user's mouse pays it. Daily
build without `--trace` (trace builds for measurement sessions only), or the CNT point dropped: the user's call (they measure with it).

### 3.4 Wired: decode -> callback p99 57 us, max 77 (V)

The stock semaphore + thread hop. `path` direct is wireless-only, by the brief's rule "wired stays stock". Recorded, not proposed.

### 3.5 tSRAD is not met (D vs V code), and it works

D: >= 1 us from the address byte to the first data clock (p. 13, fig 15/17). The burst is one 7-byte DMA: byte 0 (Motion: MOT,
Lift_Stat, Reset_Flag) is clocked right after the address. Deltas and health bits read clean (no restarts in the traces), so the chip
tolerates it (H: the burst buffer is latched at the address end, p. 30). Margin over temperature / voltage is U. Not worth a split
transfer (+1 us and a second DMA) unless a counter of Observation / Reset_Flag faults ever shows hits.

## 3.6 Done and measured on the device (2026-12-05, V)

Flashed with verify, link mode with the cable in, trace v3, 4 kHz reads; link mode back to auto after each run, no crash records.

| Stage (median / p99, us) | before (PL40) | MOD_RXFAST, PL40 | MOD_RXFAST, PL32 (idle) | MOD_RXFAST, PL32 (synthetic motion) |
|---|---|---|---|---|
| read -> burst start | 9.91 / 10.56 | 9.88 / 16.88 | **6.41 / 6.44** | 6.41 / 6.44 |
| burst -> SPI end | 7.97 / 15.97 | 8.13 / 17.13 | 8.00 / 8.37 | 8.06 / 8.28 |
| SPI end -> decode | 2.31 / 2.34 | **1.19 / 1.22** | 1.19 / 1.22 | 1.19 / 1.22 |
| decode -> callback | 3.81 / 3.88 | **1.19 / 1.34** | 1.19 / 1.31 | 1.50 / 1.59 |
| read -> queue put | -- | -- | 20.50 (n 4) | **20.78 / 21.00, max 21.00** |
| queue put -> frame build takes it | -- | -- | 16.0 | 14.66, min 10.37 |
| read phase in slot | 72.5 | 72.2 | 81.7 | 81.7 (lock error -1..+4) |

* 3.2 (MOD_RXFAST, 39fce5d): SPI end -> callback 6.1 -> 2.4 us. 3.1 (lead 32): the read lands after CC5, read -> burst back to
  the cable's 6.4 us on every read; the burst stage's 16 us p99 (preemption) gone too. Sample (burst start) to frame build ~32.6 -> ~26.9 us.
  No refused puts; the margin before the frame build is >= 10.4 us.
* Images: mouse_rxfast_pl32.hex (flashed), mouse_rxfast_pl40.hex, rollback mouse_flashed_20261205_0838_pre_rxfast.hex (the 08:38 image).
  The daily install command takes `--phase-lock 32` from now on.

## 3.7 End to end, A/B (2026-12-05, V; scratchpad ab/, order B0 A C B1)

e2e_age stream mode (synthetic motion every read, 12 captures, sensor read -> the host's take on the SOF clock), the sampler
(`--no-poll`: 512 windows x 64 reads, no USB requests while it records), the receiver PLL before / after. Receiver unchanged (PLL target 99).

| Leg | age med / p90 / p99 (us) | slot slips (frames) | read -> queue (sampler) | queue wait max, quiet cable | PLL re-locks / far-off |
|---|---|---|---|---|---|
| A original, PL40 | 121.4 / 122.1 / 123.5 | 1 / 480 | 29.0 | 19.0 | 0 / 0 |
| C RXFAST, PL40 | 121.5 / 122.1 / 123.5 | 1 / 575 | 25.25 | 23.5 | 0 / 0 |
| B0 RXFAST, PL32 | **109.4 / 110.6 / 113.0** | 2 / 576 | 21.75 | 17.25 | 0 / 0 |
| B1 RXFAST, PL32 | **112.8 / 113.5** / 234.1 | 6 / 576 | 21.75 | 18.25 | 0 / 0 |

* Age comes from the lead alone (C = A): the frame build is fixed in the slot, RXFAST buys margin, the lead spends it.
* Every slip: no refused put, 2 with a resend (air), the rest a read whose read -> put took 38..61 us instead of ~21, the extra 10..20 us
  with **no traced event** inside (PLOCK -> SPI end, MCB_IN -> QPUT). H: the mouse's USB interrupt (level 3, above the reads, with
  `--usb-isr-debug`) answering e2e_age's ring reads over the cable. The sampler, recording with no USB requests, saw no slip in any leg
  (queue wait max <= 23.5 us over 32768 reads each). PL32 has ~18 us between put and send (PL40: 19.5 original, 23.2 RXFAST), so it absorbs
  a little less of such a preemption.
* Read regularity: windows with a read interval off by > 15 us: PL32 2 / 512, PL40 90..102 / 512.
* Kept: PL32 (+ RXFAST). Open: a slip count with the cable out (the receiver's trace alone), to turn the H above into V.

## 4. Sensor-side age: the largest term nothing measures (H)

Plan/38: MOTION's first edge comes ~43 us after each read at every read period and fps preset, i.e. the sensor's frame is anchored to
the read (not Motion Sync, 1 above). If the frames then run at the preset period T from that anchor, the newest frame at the next read
(period R) is (R - 43) mod T old: 4 kHz / 13.3k (75 us): 57 us; 4 kHz / 20k (50 us): 7 us; 8 kHz / 13.3k: 7 us. That would make the fps
preset a ~50 us age lever at 4 kHz with no consistency cost. Not shown: the 43/68/112/138 clusters do not fit one period (H: a 25 us
internal step). Test that separates it: a frame-period probe (onset read on each MOTION edge, re-armed: edge -> edge = T after the anchor),
then an fps sweep at 4 and 8 kHz; or a logic analyser on the sensor's NCS / MOTION (the Teensy, pulseview-teensy) for ground truth.

## 5. Angle Tune enabled at 0 deg (V live, U effect)

The REG77 command always writes 0x05:0x78 = 0x80 (enable) before the angle, also for 0 deg. D: EN=0 bypasses the rotation. Whether the
rotation stage adds latency or fractional-carry jitter at 0 deg is U. Zero-cost test: `ko1 cfg poke 0x05 0x78 0x00` (not stored) and
compare `mouse_trace` count evenness while moving (needs hands). If it matters: REG77 writes EN only for a non-zero angle (sensor thread,
also run at start-up: emulated boot first).

## 5b. Fixed vs variable frame rate (V live, D, H)

* Set only in the sensor: frame time between `06:62` (shortest) and `06:53` (longest), in units of `07:42` x 1.25 us (formula from a
  firmware developer, not the datasheet). Fixed = the two equal. The fps presets patch these values inside the stock mode scripts
  (src/sensor_values.json); the MCU has no frame timer in either mode.
* Live now: 06:53 = 3, 06:62 = 3, 07:42 = 20: fixed 75 us (13.3k). Stock Hyper (script B): 53 = 3, 62 = 2: 50..75 us variable.
* Both run off the sensor's internal oscillator (D p. 1 "no clock input needed"; its rest timers are given +-10 %). One estimate: ~13.7k
  measured against 13.3k nominal (~3 % fast, CHANGELOG, motion_rec). The reads run off the crystal (TIMER130, locked to the radio grid).
  So "fixed" drifts against the reads exactly like "variable": a fixed preset gives a steady beat (250 / 73 us = 3.4 frames per read:
  3, 3, 4, ...), variable gives a beat that changes with speed. What drives the variable choice is not documented (D: "self-adjusting").
* Open conflict: plan/38's read-anchored MOTION edges say the frame restarts at each read (no drift at all); the 3/4 frames-per-read ripple
  says it free-runs. One guided test separates them: steady movement, per-read counts, fixed (as is) then `poke 0x06 0x62 0x02`
  (variable, not stored), `mouse_trace --via wired` each.

## 6. Datasheet rules the firmware must keep (for any change)

* No single reads of 0x02..0x06 between bursts (p. 51, p. 65: a Motion read freezes the deltas; a second Motion read before the deltas
  loses them; a write to 0x02 clears them). `ko1 cfg peek 0x00:0x02` does exactly that: harmless while still, it drops counts while moving.
* tSWW 3 us / tSWR 2.5 us / tSRR 2.5 us for register commands; tBEXIT 300 ns after a burst; NCS framing every transaction (p. 27).
* Rest stays disabled (0x40 bit 7) on every mode script; shutdown (0x3B = 0xB6) needs a full re-init (60 ms) and must not be on a wake path.

## 3.8 Receiver PLL target (2026-12-05, V; 4 kHz wireless, e2e_age stream mode, 4 captures a run)

* Runtime A/B on the old receiver (12-04 10:05, before 81af67b), order 99 113 113 99: target 99 -> age 109.2 / 111.3 and 109.2 / 110.8 us,
  0 polls missed; 113 -> 220.6 / 221.7 and 219.8 / 220.6, 141 / 144 and 138 / 144 reports a poll late.
* Why the derived target sat at 113: after a restart the penalty is 0, so edge (9) - safety (5) - R1 (16 before measured) wraps to 113:
  the arm right at the host's poll edge, while R1 spans 14..49 us. The old build raised the penalty only above 1/64 misses (16 after ~450k
  missed polls), never lowered it.
* Receiver reflashed with 81af67b (built 10:52:56, all dongle checks pass, app + radio verify OK). From restart: 113 (penalty 0) -> 96.1
  (penalty 13) within the first ~1 min run, then 95.75 (penalty 15), 0.17 % misses after converging. Age 113.3 / 115.3 and 113.3 / 115.9
  (one 224.6). A target set by hand (`ko1 cfg --via receiver pll --target 99`) is ~4 us lower in age and is lost at a receiver restart.
