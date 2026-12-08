# 39 -- the chain's timing windows, end to end (2026-12-03)

One place for every stage from the sensor to the host: its clock, what sets its phase, the window it has to hit, what is measured, whether
the measurement is valid, what is unknown. Numbers are 4 kHz reads on the 125 us radio grid (grid125), the build of 2026-12-03 (--slot16,
--pll, usbdirect), host = the user's PC. Each window lists its owner (the setting that moves it). "H:" = hypothesis, not yet shown.

## Clocks

| Domain | Timer | Tick | Reference |
|---|---|---|---|
| Mouse slot grid | TIMER020 | 62.5 ns (--slot16; 1 us stock) | the receiver's radio timing (link sync) + the PLL's steps |
| Mouse read | TIMER130 | 62.5 ns (--slot16) | phase-locked to the slot grid (pl_step), same crystal as the slot timer |
| Sensor | its own frame clock | -- | MOTION is tied to the reads (plan/38) |
| Receiver | TIMER021 | 62.5 ns | its own crystal; host SOF vs receiver measured 18 ppm |
| Host | USB SOF, 8 kHz microframes | 125 us | the host controller; mouse slot vs host -17.9 ppm |

The PLL ties the mouse's slot grid to the host's SOF through the receiver: it measures each motion frame's END (TIMER021 capture) against the
SOF grid (built from usbdirect's SOF capture at the USB interrupt's entry) and steps the mouse grid (0xAC, 1/16 us).

## Stages and windows (one report, in order)

| # | Stage | Phase set by | Window it must hit | Measured | Valid? |
|---|---|---|---|---|---|
| M1 | Sensor frame -> MOTION | the read (tied, plan/38) | -- | sensor_clock.py | yes |
| M2 | Read (TIMER130 CC0, SPI burst, decode, motion_cb, queue put) | pl_step: read at CC6 - PL_LEAD (45 us) | done before CC6 (frame build) of its slot | TR_READ / TR_PLOCK, TR_QPUT | yes (trace) |
| M3 | Frame build + TX (slot timer CC6 = p - 10 us; CC2 p - 17, CC5 p - 47, CC0 p - 100) | the slot grid | the slot; a queued status chunk can take it (--status-yield) | TR_TX, TR_GRID | yes |
| M3b | Isolated frame (first after a gap): sent at once from the read, not on the slot boundary | the read | -- | receiver: ~3.6 us earlier than stream frames | H (fits; not traced on the mouse) |
| A1 | Air: ADDRESS -> END | radio | -- | 21 us (receiver trace) | yes |
| R1 | Receiver END -> ACK payload -> dispatch (EGU) -> usbdirect arm on arrival | radio ISR, EGU ISR | -- | from the END event (median): +5.4 ACK payload, +13.1 dispatch, **+15.7 ud arm** (14.9..32.8); air ADDRESS -> END 20.8 | yes (trace, 1334 frames) |
| R2 | PLL: END held at SOF + target | pll.c (target, default 100 since 2026-12-03; was 115) | puts R1's arm at **~target + 16 us after the receiver's SOF event** (100 -> 115.0, 105 -> 119.5, 110 -> 126.6) | `ko1 cfg pll` error, -1..-0.3 us locked | yes |
| R3 | usbdirect timed arm (leftovers, queued buttons) | SOF + 118 us (ud_off, TIMER021 CC0 -> IRQ 41) | -- | -- | -- |
| U1 | Host poll (IN token) | host controller | the report must be in the endpoint **m us before** it | poll probe: SOF capture + 8.9 .. 28.4 us, mean 12.1 (107 polls) | yes, but 1 in 16 arms and only for reports still in the endpoint at R3 |
| U2 | Host driver -> evdev | host | -- | report_counts.py (userspace times: coarse) | coarse |

**The window that matters now (R1 + R2 vs U1):** arm at ~target + 16 us after the SOF (i.e. ~target - 109 us before the next); the host takes it at its next poll if the
arm is at least m before it, else one microframe (125 us) later.

| Target | Arm vs next SOF | Host-side odd reports / 20 s | Probe: reports still waiting at R3 | Reading |
|---|---|---|---|---|
| 95 | -10 | 0 | 42 (taken at SOF +17..18) | on time (the arm is before R3: waits for the poll; normal) |
| 100 | -5 | 0 | 45 (taken at SOF +14..15) | on time |
| 105 | 0 | 0..2 | 0 | on time (the arm is after R3) |
| 110 | +5 | 179..184 (0.23 %) | 36 | **at the edge: some reports make the poll, some miss** |
| 112 | +7 | 88 | -- | at the edge |
| 115 (default) | +10 | 1..4 | 60, all taken at the next microframe's SOF +9 | H: **most miss, steadily: +125 us of age, invisible to the odd count** |
| 117..120 | +12..15 | 1 | -- | H: all miss, steady |

**Confirmed 2026-12-03 (poll probe joined with the arm times, 16 captures per target):** a report still in the endpoint at the next
microframe's timed arm (R3) is one that missed its poll; the probe then times arm -> take:

| Target | Arm vs ud SOF event (median) | Probed reports, arm -> take | Late |
|---|---|---|---|
| 100 | 115.0 | ~20 us | 0 / 35 (these waited at R3 for the poll: on time) |
| 105 | 119.5 | -- (none waiting a microframe) | 0 |
| 108 | 123.2 | 120..130 us | 11 / 11 |
| 110 | 126.6 | 90..130 us | 34 / 34 |
| 112 | 128.5 | 100..130 us | 41 / 41 |
| 115 | 130.9 | 120..130 us | 45 / 45 |

So the default 115 makes most reports a microframe (125 us) late, steadily. **m ~ 11..14 us**: the arm has to be in the endpoint at least
that long before the host's IN token (arm at 119.5 vs ud SOF: none late; at 123.2: late from time to time; the poll is at SOF capture +9 in
these runs). Pooled probe (46117 polls): the host polls at SOF capture +5.7 .. 71.9 us, mean 11.2.

Set point from it: arm = SOF + target + ~16 must be <= next poll (SOF + 125 + ~9) - m (~12) - safety (5) -> target <= ~101.
Target 100 (runtime) leaves ~5 us beyond the measured edge, 5 us of age more than 105.

## Measurements that were wrong or blind (do not reuse)

* **`ud collected` (receiver trace event 14) is not the host's take**: written when the next arm attempt finds the endpoint empty
  (usbdirect.c arm_locked). "Arm -> collected" is the time to the next arm attempt.
* **e2e_age.py's "taken" is inferred**: the first SOF after the arm + a fixed poll offset (--poll-us 10.2). It cannot see a missed poll: the
  plan/38 "age 115.7 us at target 115" is that assumption, not a measurement.
* **report_counts.py's odd count sees only flips**: a delay that is the same for every report keeps the gaps even.
* **The chain simulator** polled at SOF + 7.5 +-0.6 us, took a report however late it was armed, and timed the receiver's code at 256 MHz
  (the user's builds run 128). Calibrated 2026-12-03 (chain2.HW_2026_12: clock 128, fifo_m 12 us, poll SOF + 9 + |N(0, 1.5)|): END -> arm
  13.3 us (hardware 15.7 from the END event, which is itself an interrupt entry late), and the target sweep reproduces the hardware's edge:

  | Target | sim m 12: late | hardware |
  |---|---|---|
  | 103, 105 | 0 / 529 | 105: 0 (probe) |
  | 107 | 380 / 529 | -- |
  | 108 | 492 / 529 | late from time to time |
  | 110, 115 | all, arm -> take ~125 us | most |

  Regression test: tests/test_usbdirect.py test_arm_window_default_target_makes_the_next_poll (100: every report at the next poll; 110:
  > 90 % a microframe late). Residual: R1 2.4 us short in the sim (radio / EGU interrupt costs, H).
* The simulator's IT-block guard missed RAM code past stock's block (fixed 2026-12-03).

## What is missing to decide by measurement, not by sweep

1. **The host's take, per report**: the IN transfer's completion time against the SOF. Options:
   a. a trace event at XFERCOMPL in the receiver's USB interrupt (exact, every report) -- the USB interrupt runs from enumeration: the
      receiver's start-up path (recovery: SWD on demand, plan/48): needs the boot emulator or the user's explicit go;
   b. the poll probe on every arm, also on arrival (busy-waits up to 120 us: a diagnostic build only);
   c. host side: usbmon completion times (kernel us) -- no microframe number, so only relative timing.
2. **m**: ~12 us from the sim fit to the hardware's edge; a direct measurement still wants 1a.
3. **R1's spread** at each target (have: trace) and **U1's spread** (have: 107 probe samples; want the full distribution).
4. **The mouse side of M3b**: which path sends the isolated frame and its offset (TR_TX on the mouse).

## The design this points to

* The PLL's set point should not be a hand-picked "END at SOF + 115". The constraint is: arm (= END + R1) at least m + safety before the
  host's poll. The receiver can measure the poll (U1) and R1 itself, so the set point can be derived: target = poll_min - m - safety - R1
  (+ the SOF-capture offset), re-derived when the host's poll moves (another PC, another controller).
* The timed arm (R3, SOF + 118) and the arrival arm must not fight the same window: R3 only for leftovers.
* Each window above gets a chain-sim regression check once the sim is calibrated against the hardware traces (R1, U1, m).

## Status

* Target 100: the receiver's default now.
* PL_TARGET 100 in pll.c (flashed 2026-12-03). The derived set point (poll measured live) is the next design step.

## Results, 2026-12-03 evening (stream mode: continuous synthetic motion, every take observed)

The age is the sensor read -> the host's take (work/e2e_age.py --period 0; the take from usbdirect's SOF records, receiver time).

| Build / setting | Age median | p99 | Reports a poll late |
|---|---|---|---|
| PLL target 115 (the old default) | 230.2 us | 234.5 | 88 / 90 |
| Stock servo (PLL off) | 202.5 | 209.0 | 1 / 112 |
| PLL target 100, lead 45 | 123.8 | 128.6 | 0 / 93 |
| + burst first, SPI set-up skipped (bf17dca), lead 45 | 123.7 | 252.7 (one late) | 1 / 90 |
| **+ `--phase-lock 40`** | **117.9** | **121.6** | **0 / 136** |

* e2e_age's old pulse mode measured isolated frames (one motion read in 16): the mouse sends those at once from the read, ~24 us after the
  receiver's SOF, nowhere near the PLL's grid. Its old "taken" was assumed (the first poll after the arm). Both fixed.

### The mouse's read path (TR_STEP points, hardware, us after the read interrupt's TR_READ)

| Point | Before | After bf17dca |
|---|---|---|
| paw_tick entry | 1.7 | 1.7 |
| spi_burst entry / chip select down | 2.7 / 3.9 | 2.7 / 3.9 |
| TX buffer filled | 10.8 | -- (skipped when unchanged) |
| SPI started | 15.3 | 6.4 |
| SPI end | 23.5 | 18.2 |
| queue put (median / p99 / max) | 31.5 / 35.3 / 39.3 | 27.6 / 32.9 / 37.6 |

* The SPIM's DMA buffers are in the global domain's RAM (0x2FC0E800); from the radio core every access there or to the SPIM costs ~1 us,
  posted writes drain at that rate whatever their width: what counts is the number of accesses. The motion burst's TX buffer and DMA
  pointers repeat from read to read: skipped while nothing else used the SPIM (MOD_SPIFAST; stock's other SPI paths wrapped to clear it).
* click-core's per-read work ran before the burst: now after its start (CK_BURST_FIRST), overlapping the transfer.
* The read is placed `--phase-lock` us before the slot's frame build. Queue put -> frame sent: min 11.4 us at lead 40 (17.8 at 45). The
  frame build reads the queue a few us before "frame sent". 40 is the recommendation now.
* The chain sim's mouse read path was 5.1 us from the read timer to the burst start against ~12+ on the hardware: global-domain RAM
  (0x2F..) cost nothing, its peripherals 0.35 us, the SPI burst 30 us (assumed). Calibrated: glob_us {"mouse": 1.1} (RAM and peripherals of
  the global domain), spi_us 11.8 (measured) in HW_2026_12. The whole chain then: sim age 119.2 / 114.2 us at lead 45 / 40 (from the
  SPI start; + ~6.4 to the hardware's read point: ~125.6 / 120.6) against the hardware's 123.7 / 117.9. Regression test:
  test_chain_age_as_on_the_hardware. The receiver's USB core is a stub model: timing its accesses broke its sequence, so glob_us is per device
  and the receiver's is not set (its END -> arm 13.3 sim vs 15.7 hardware stays the residual).

### The receiver: inline arm (MOD_ARMRX) -- a hazard, off

Arming the report in the radio interrupt (not through the EGU's dispatch) cut END -> arm from 13.3 to 8.2 us in the sim, but on the
hardware it wedged usbdirect's endpoint at some targets: EPENA set, PKTCNT 2, the TX FIFO empty, every IN token NAKed, no reports at all
until the receiver was reflashed. The sim does not model the USB core's FIFO / PKTCNT. H: the earlier arrival arm now lands just before
the timed arm (SOF + 118). Not to be turned on again without a USB-core model or a trace of the wedge's start.

### Remaining levers (not done)

* The cores' clock: the user's builds run 128 MHz (`--clock 128`, the user's choice). The CPU part of the receiver's END -> arm (~15 us)
  and of the mouse's read path (~15 us) would roughly halve at 256: an estimated 10..15 us of age. The user's call.
* The PLL target: 100 leaves ~15 us between the arm and the host's earliest poll seen (SOF + 5.7) against m ~12. Not tighter.
* The SPI clock (the transfer is ~12 us) and the radio slot geometry (frame build -> END ~43 us): stock design, not touched.

### Buttons and the read (2026-12-03, NVIC read on the device)

* The button edge interrupt is IRQ 105 (GPIOTE130 group 5; 308 is not enabled on this mouse), priority byte 0x80; the read chain (418, 421)
  is at 0x60, higher. A read preempts a click's handler; a click cannot delay a read. Nothing to change. Click-core's per-read work runs
  inside the read interrupt, overlapped with the SPI transfer since bf17dca. On the radio, buttons, wheel and motion share one frame per
  slot; on the receiver, a button change splits a report only while motion is still waiting for a poll (rare at target 100).

## 8 kHz against 4 kHz: what the hot path does differently (2026-12-04, hardware, stream mode, 2 x 12 captures each)

| Per read | 4 kHz median / p99 | 8 kHz median / p99 |
|---|---|---|
| read interrupt -> SPI burst start | 10.9 / 11.0 us | **16.3 / 16.6** |
| SPI burst -> its end interrupt | 8.8 / 10.2 | 8.7 / **22.3** |
| read -> queue put | 29.3 / 34.7 | 34.6 / **61.3** |
| queue puts refused (0x2: the read missed its frame build) | 0 / 1199 | **24 / 1220** |
| frames resent (TR_TX kind 2) | 3 | 3 |

* **The radio interrupt preempts the read at 8 kHz** (V): 1198 of 1200 reads at 4 kHz ran read -> SPI start with no radio event; at 8 kHz
  only 45 of 1220 did, the rest had one or two radio interrupts in it (~2.7 us each at 128 MHz). Radio 44 is at level 1, the read chain at
  level 3 (--irq-level 4): the radio always wins. At 8 kHz the exchange fills the slot and the next read (phase lock 40) lands on its end.
* The five radio interrupts of one exchange (TR_RADIO's argument since this date: the pending events and the link state), us after TX:
  +15 event 20C in state 4 (the handler does nothing in that state), +35 21C (sent; state -> 6), +50 208 (only DPPI_CLR 0x10), **+75 20C in
  state 6 (mode 1: DPPI and slot-timer switching) and +85 21C (ack_linked)**: the read at ~+75 meets the last two.
* **Most of the 8 kHz tail is reads pushed past the frame build, not radio loss** (V): 24 refused puts against 3 resends. Some of those reads
  also show 10..21 us gaps with no traced event inside one interrupt chain (decode -> motion_cb, median 3 us): an untraced preemption, H the
  mouse's own USB interrupt (on its cable for the trace; --usb-isr-debug puts the debug channel in it). Next: a trace point there (USB
  interrupt = start-up path: the emulated boot first), and the same run with the debug channel quiet.
* Levers, not built: the clock at 256 MHz (every handler and the read path ~half: the 2.7 us interrupts, the 5.4 us before the burst);
  the radio's +75 / +85 work deferred below the read chain (it has until the next frame build, ~+115, to finish: H, needs the chain
  simulator's interrupt model to show the link keeps); the read placed between +50 and +75 (costs ~20 us of lead: worse).
