# 57 -- the wireless path: every stage's latency and spread, explained and then removed (2026-12-10)

The user, 2026-12-10: "I don't care about cable. What I need is to eliminate and understand all latency characteristics of the main path,
which is wireless." This file is the budget: one row per stage from the sensor's photons to the host taking the report. For each stage:
the mechanism, what sets its median, what sets its spread, the number (V measured / H / U), the instrument, and the lever. Rules:
plan/53, plan/55 (each lever is a hot-path change: its own switch, interleaved A / B, one at a time), plan/56 (the processor model).

Config under study: the user's daily config. Mouse: `--phase-lock 32 --grid125 --pll --slot16 --status-yield --fps 13.3k`, click-core
fast 400/400, `--clock 128`, `--irq-level 3` (the panel's). Receiver: fixed channel 2478, `--clock 256`, PLL target 115, usb_direct.
Measured in link mode: the radio carries the motion, the cable only powers and carries the debug channel. The battery case is checked
separately: rdlat over the receiver; same code.

## The stages

| # | Stage | Mechanism | Median set by | Spread set by | Known | Instrument | Lever |
|---|---|---|---|---|---|---|---|
| 0 | motion -> sensor frame | the PAW3950 integrates over a frame (13.3k fps: 75 us) | half a frame | the frame clock | H: 0..75 us, uniform | plan/51 (LED probe: the frame clock) | fps, frame-synchronous reads |
| 1 | frame ready -> read starts | the read timer (TIMER130) fires on its own period, locked to the radio slot, not to the sensor's frame | the phase of the read in the frame | the two clocks beat against each other: 0..75 us | U: the sensor's frame clock is not seen by the firmware | plan/51; trace TR_READ against the LED probe | read on the sensor's MOTION / frame edge (onset), or fps = an integer multiple of the read rate |
| 2 | read event -> read_isr runs | interrupt latency at level 3: entry plus anything masking it | entry, ~0.75 us | the idle loop's policy under BASEPRI (fixed by idle-WFI), other kernel locks | V: p50 0.75, p99 2.25..3.0, >5 us 0.002..0.14 % (plan/56) | rdlat | idle-WFI (measured), find the rest (irqscope v2) |
| 3 | read_isr -> burst -> SPI end -> decode | the SPI DMA (6 bytes), then the SPI-end interrupt | DMA time | SPI-end interrupt latency (same masking as 2) | V 2026-12-01: read -> queued 32 us | mouse trace | SPI clock, the burst's set-up (spi_fast) |
| 4 | decode -> motion queued | path direct (no thread hop) | fixed code | preemption by the slot / radio interrupts (level 0 / 1) | in the 32 us above | mouse trace | |
| 5 | queued -> frame built | waits for the slot's end (TIMER020, level 0, zero latency); phase lock 32 us lead | the lead | the lock's error, the read's position | V: built 4 us after the boundary, 20 us after queued (4 kHz) | mouse trace TR_FRAME, TR_PLPH | the lead (slack ~12 us) |
| 6 | built -> on air -> received | radio ramp-up, the packet, the receiver's RX end | ramp-up mode, packet length | resends (link quality, 2478) | V: ramp ~19 us, air ~20 us; resends ~1 per 10 min (plan/50) | traces, link stats | fast ramp-up |
| 7 | received -> report armed | receiver: radio IRQ -> EGU IRQ 37 (level 6) -> dispatcher; usb_direct arms in the interrupt | code | USB IRQ (level 4) above IRQ 37; kernel locks | V: 34 us stock, 2.5 us with usb_direct | receiver trace D_FRAME -> D_UDARM | |
| 8 | armed -> taken | the host polls every microframe (125 us), 10.2 us after its SOF; the PLL places the frame before the poll | the PLL target (115 us after SOF) | the PLL's lock, the mouse clock vs the host's | V: 11 us at target 115 (4 kHz) | e2e_age | the target (120 missed polls once) |
| 9 | the host | xHCI, the driver, the game | | interrupt moderation | out of scope; same for every build | usbmon (jitter_ab) | |

Measured whole (plan/37, 4 kHz, PLL target 115): stages 2..8 = **116 us median, 112..117 us**. Stage 0 + 1 are not in it: the gauge
starts at the read. The biggest unknown spread left is there: the read samples a sensor frame whose age is anywhere in 0..75 us.

## Order

1. **The baseline on today's config:** e2e_age (mouse `--trace --usb-isr-debug`, receiver `--trace`), plus rdlat and the idle-WFI switch
   in the same mouse build, link mode, 8 kHz. Every stage's median and spread in one run, idle-WFI alternated. beta.5 against dev the same
   way (the mouse only differs).
2. **Stage 2's remaining tail:** irqscope v2 (all vectors), wireless only.
3. **Stages 0 + 1:** the sensor's frame clock against the read (plan/51's probe, the LED on A0), then the lever: reads locked to the frame,
   or the fps chosen so frames and reads do not beat.
4. Each lever as its own switch, interleaved A / B on its stage and on the whole age.

## Status

* 2026-12-10: written. Step 1 started.
* 2026-12-10: **the receiver's PLL had a static 98 us target** left in its store by the store test (pll_auto 0): 13 of 18 reports missed
  the host's poll, age 217 us. Back on auto (target 100): age 127 us, no poll missed. e2e_age's SOF fit made robust to stale stamps.
* 2026-12-10, quick e2e (3 captures each, a pulse every 8 reads): read -> SPI end 20.6 us median with stock's idle policy (130 of 211 reads
  over 20 us: the SPI-end interrupt lands in the policy's masked window), 15.5 us with idle-WFI (p99 16.0). read -> frame p90 91.5 ->
  85.5 us. One frame a slot late (read -> frame 207.6 us, a new frame not a resend): its SPI end held 31 us (46.3 vs 15.5), the motion
  queued after the slot's build. 1 of 214 reads; cause U (USB at level 3 in the --usb-isr-debug build, a radio handler, a kernel lock).
* **Default from 2026-12-10: idle-WFI on** (`ko1 install --no-idle-wfi` leaves it out), **the keep-awake spin kept** (runtime 'K'
  removes it; to measure over many reads before it goes).
* Next: the phase lock's lead (now ~15 us of slack between queued and the frame build) and the PLL target, each swept with e2e.
* 2026-12-10, **phase-lock lead** (runtime 'G', e2e 4 captures, pulses every 8 reads; idle-WFI on): read -> frame median / p90 / max:
  32: 86.8 / 92.5 / 212.6 (1 frame of 26 a slot late); 28: 83.2 / 84.3 / 86.7; **26: 79.2 / 80.8 / 83.5 (0 of 35)**; 24: 79.4 / 80.1 /
  89.3; 22: >10 % a slot late; 20 and below: every frame a slot late. read -> frame moves in steps (24 is no faster than 26). **Set to 26**
  (the user's install, the panel's tune preset). The slot's deadline is near read + lead - 1..+2 us; 26 leaves ~4 us over the motion's
  queue time (22.3 us with WFI).
* SPI130 (the sensor's SPIM) is in the slow global domain: ~1 us an access, 8 MHz top. The fast SPIM120/121 have dedicated pins and the
  sensor is not on them (board). Left: fewer accesses (spi_fast: 3 per read) and the DPPI start (the read timer's compare -> SPI130 START,
  chip select by a GPIOTE task on an earlier compare): next, after the user reads the timer findings.
* 2026-12-10, **irqscope v2** (the trace with every interrupt's entry / exit): late SPI ends (33 / 33 / 47 us) in trace builds: the radio's
  interrupts (levels 0..1) preempting read_isr before its SPI start (start at 23.5 us instead of 7.9), or the SPI-end handler right as the
  slot's frame build began after a PLL grid step (the lock at +9 us). With --usb-isr-debug also USB at the read's level ahead of the SPI end.
  The trace's own points stretch read_isr (~17 us vs ~8): in builds without it, **no SPI end at or over 24 us in 540k reads**.
* **Early SPI start** (read_isr's first instructions; A / B by the runtime 'E', 270k SPI ends each, link mode, synthetic motion): SPI end
  after the read event p50 13 -> 12, p90 15 -> 12, p99 17 -> 14, p99.9 19 -> 15, max 21 -> 17 us. **On by default** (`--no-early-spi`).
* The hardware-triggered start (TIMER130 -> DPPIC133 -> SPI130 START) is not possible: DPPIC133 is not assigned to the radio core
  (plan/58); changing that is not safe on the only mouse.
* 2026-12-10, **the read tail lowered** (`KO1_MOUSE_RTAIL=1`, runtime 'R'; off by default): the phase lock's step moved out of read_isr into
  rt_isr (IRQ 39, pended, one level below the read), so the SPI end is not held behind it. IRQ 39 is EGU021's line: stock's peripheral
  off-switch (0x0E0781C4) disables it when the link starts, so the line is re-enabled at every pend, and a tail still pending at the next
  read runs inline (`rt_miss`, 0 in the A / B). A / B, 270k SPI ends each, link mode, synthetic motion: p50 12 -> 11, p90 13 -> 12, p99
  14 -> 13, p99.9 15 -> 15, max 20 -> 19 us. The rest of read_isr stays (the driver's flags must precede the SPI end; the wheel and the click
  core share state with the motion path: to analyse before they move).
* 2026-12-10, **the tail extended: click-core's steps and the wheel too** (same switch). Shared-state analysis (plan/53 R1) first: the wheel's
  state is its own (0x2300AE85..87, A920..A9CC); its steps go out as click reports (stock 0x230016AC: an atomic mask, a plain halfword already
  written from levels 3 and 4, the button queue), never into the motion report; click-core's sends use their own queues (type 7 queue 0,
  type 8 queue 1, motion type 9 queue 2), each put under the kernel's lock (q_put's irq_lock), and its 0x2300B20A is not the motion path's.
  Moving both to level 4 makes them equal-level with the 1 ms tick and the button edges, which call the same click report: fewer preemption
  pairs, not more. A / B (270k SPI ends each): the bulk 12 -> 11 us; >= 14 us 3838 -> 2380, >= 15 us 1005 -> 698, >= 17 us 6 -> 1. rt_miss 0.
* 2026-12-10, **receiver PLL target at 8 kHz** (e2e, link mode, today's defaults on both ends, trace builds): the edge is between 100 and 105,
  not near 115 as at 4 kHz. armed -> taken comes in three modes (~2 us: taken by the same microframe's poll; ~17.7; ~130: a missed poll).
  Coarse: auto (100) 104.5 / 0 of 26 missed; 105 83.4 / 2 of 24; 110..125 every poll missed (~205..215 us). Fine: 101 99.3 / 3 of 50;
  102 99.1 / 3 of 61; 103 99.4 / 0 of 48; 104 83.9 / 2 of 63. Interleaved (2 rounds of 6 captures): **auto 123.6..123.8 us median (its
  placement re-derived at each lock: 104.5 an hour earlier), 103 99.3..99.4 (p90 ~100), 0 of 122 missed**; 104 83.9 median, p90 99.4, mixed
  modes, ~1.5 % missed over all runs (each +125 us). **Set: static 103** (`ko1 cfg --via receiver pll --target 103`, in the receiver's store).
  Open: why the automatic target lands ~20 us later from one lock to the next; a firmware default of 103 at the 125 us grid.
* 2026-12-10, **the phase lock around grid steps** (item 2): in trace builds the first read after a receiver grid step was 8..9 us off in 3
  of 6 cases and 74 of 4213 reads sat at +3..+11 us; the lock corrects 2..8 us at a tick (62.5 ns) a read. Halving the error a read instead
  (runtime 'J') was tried: in a **normal build** (lock error histogram rl_p, 335k reads each, link mode, synthetic motion) the old law holds
  |e| > 2 us on 111 reads (0.033 %), > 3 us on 1; halving 1071 (0.32 %) / 9: it chases the measurement's noise. **The old law stays.** The
  excursions were the trace builds' own (their points stretch the read path). Lesson (plan/55 T10): diagnose with the instrument, but judge
  a fix in the build that ships.
* 2026-12-10, **stage 0 + 1 measured** (the Teensy: a phototransistor under the lens on pin 14, the sensor's NCS through 1 k on pin 18,
  sampled together, `frx`, work/frx.py; 718 reads at 13.3k): **the frame's age at the read is uniform over one frame period: min 0.3,
  p10 5, median 34, p90 65, max 75 us**; frames per read 3 (2/3) or 4 (1/3). The sensor's clock runs on its own (13,331..13,398 Hz
  measured against the Teensy). The largest spread left in the chain. **Motion Sync (bank 0x0D 0x48 = 0xFD, poked live) changes nothing**,
  fixed or variable fps: the frames run free. Variable 13-20k (it chose ~16.7k on the desk): median 30, spread 47 us. Fixed 20k could not
  be verified: with the probe in front of the lens the sensor's exposure stretched frames to ~61 us (16.4k). The lever today: a shorter
  frame (the age scales with it), within what the surface's exposure allows; the real fix, frames aligned to the reads (a frame lock: the
  sensor's frame period nudged by its fps registers in 2.5 us steps to hold the phase), is a research item: it needs the frame's phase in
  the firmware (the MOTION pin, or plan/51's per-frame register route).
* 2026-12-10, **XBAB's SensorLock** (https://xbabtech.com/blog/sensorlock/, read with its scope captures): the PAW3950 / 3955's frames
  phase-locked to the USB polls (8k fps, one frame per report), mechanism withheld ("controls sensor frame timing beyond setting a
  framerate", tekkusai); frame capture -> USB 37 us wired (XA25), **80 us wireless (Kunai)**, 285 us Viper V4 Pro (Frame Sync). Their
  "LED" trace is electrical (a sharp dip at each capture). Motion Sync: buffering, not alignment, ~one poll of latency (matches ours).
  Ours, frame capture -> host: the frame's age (0..75 us, median ~34) + read -> host (~99 us) = ~100..175 us, median ~133.
* 2026-12-10, **the frame period is steerable live** (Teensy probe, `ko1 cfg poke`): frame = 1.25 us x P x D, P = bank 0x07 reg 0x42,
  D = bank 0x06 regs 0x53 / 0x62 (from src/sensor_values.json's fps rows mapped through the sensor scripts). Poked P 20 -> 21 -> 24 -> 20
  at D 3: 74.82 -> 78.60 -> 89.91 -> 74.92 us, at once. **A frame lock is feasible:** at 16k-b (D 1, P 50 = 62.5 us, 4 frames a 250 us
  read) a step of P is 1.25 us a frame; hold P +-1 for a frame or two to move the flash. Needs the frame's phase in the firmware: the
  sensor's MOTION pin (onset.c's GPIOTE) timestamped on the read timer; the register write between bursts (the read tail); care at mode /
  surface / lift changes (XBAB's early stalls). Next: verify MOTION's timing against the flash (Teensy pin 16 on sensor pin 9), then a
  prototype behind a switch, judged by frx (the frame's age at the read) and e2e.
* 2026-12-10, **the frame lock prototype** (`KO1_MOUSE_FLOCK=1`, 16k-b; work/flock.py; measured by frx --motion-only, the Teensy on
  MOTION + NCS, the newest frame's data at each read = (read - MOTION) mod 62.5 us). v1 (a step on every edge): chased the edge
  interrupt's latency, 5190 steers in 8536 edges, no lock. v2 (the earliest of 4 edges, one decision a window, 5 us a step): 12 % of
  edges steered; target 6 us before the read wrapped (jitter +-5 us put the data after the read: the previous frame, ~60 us); target
  12.5 us: **locked in some captures (data 11..20 us before the read, spread 9 us vs 55..60 free-running)**, lost in others: MOTION fires
  only on frames with motion, so in pauses the lock is blind while the sensor's clock (~0.2 % off) drifts, and the pull-in (5 us a window
  of 4 edges) is slower than a burst of motion. Next: a PLL with frequency tracking (the sensor clock's offset learnt from the phase's
  drift, corrected on schedule while idle) and proportional pull-in (P +-1 held for as many reads as the error needs).
* 2026-12-10, **the sensor's registers studied for the lock** (out/analysis/paw3950_datasheet_notes.md, the register map and the fast
  sampler): no frame counter; **bank 0x01 reg 0x53 takes a new value every frame, with the mouse still too**: a frame-boundary probe for the
  lock's idle gaps (MOTION fires only with motion). Lock v3 design: MOTION's edges while moving; in pauses, a probe every N reads (0x01:53
  read a few us apart over one frame, the change's time = the boundary), and frequency tracking between both, so the phase holds through
  pauses; proportional pull-in.

## Frame lock v3 and --frame-lock (2026-12-10, V: Teensy frxe / fs_phase / flock_wait, the user's mouse)

* 16k-b's 64.6..67.5 us frames were the light probe's doing (the lens covered: the exposure's floor); on a surface P 50 = 62.50 us. The
  user keeps frame rates <= 13.3k (tracking stability): the lock runs 12k, 3 frames a 250 us read (P 67, D 1), `ko1 install --frame-lock`
  (`--fps 12k-lock`), on from the first radio read.
* Lock: MOTION's edge (IRQ 105 at level 2 while locked: within 10 us 79 -> 86 %), the data ready 18 us before the read (6 us crossed the
  read at 12k: 14..67 % of reads took the previous frame), one P step near the target, up to 4 far, a learned rate between edges.
* Data's wait at the read while moving (Teensy stamps, no mouse-side latency): locked 12k mean 22.4 / p90 29.2 / max 46.0 us vs free
  75 us frames 37.3 / 66.6 / 74.8 us. Re-lock after a pause: cold 8 ms, short pauses median ~6 ms.
* Pauses: the learned rate alone drifts 0.1..0.5 us a read (the steer's effect varies): the phase is lost within ~100 ms without edges.
  Option B (0x01:53 read twice a read in pauses) would hold it: at 12k 0x01:53 changes ~23..27 us after the flash start (82 % of 101
  windows; at 14.8k: 38.6 us, 93 %).
* Rest: plugged in (auto and link mode) the sensor stayed at 12k and the reads at 4 kHz for 60 s still: no rest mode seen.
* Wake (Teensy `wake`, work/wake.py; on battery needs Teensy GND -> TP6): on battery and on cable the reads keep running at 4 kHz through
  pauses up to 18 s: the first motion waits only for the next read, 43..240 us (0..250 by phase; 6 starts). No wake-up delay seen.
  Link mode while plugged in is different: its reads stop ~2 s after motion and motion does not bring the link back (test-only mode).
* Option B prototype (mode bit 4, off by default; fw/motion/mouse_motion.c fl_pause / fl_probe): runs (~90 % of probes find the change,
  no SPI refusals after waiting for the burst), but the phase does not settle: the error stays +6..+13 us late with the rate pinned at its
  maximum. H: the probe's own bank switch and register reads delay the frames it measures. To decide with the light probe (cable + link
  mode + synthetic motion, `work/flock_hold.py` probe on vs off).
* Parked: reads at 20.0 ms seen twice on battery shortly after unplugging. pl_step rounds the read period to whole radio slots with a
  minimum of one slot; a slow slot timer (H: the link's search after unplugging) would carry the reads with it. Not reproduced settled
  (slot 125 us, reads 250 us, lens covered or not).
