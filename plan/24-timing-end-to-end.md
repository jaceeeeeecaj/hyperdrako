# plan/24 -- the motion pipeline end to end: same age for every sample, as small as possible (2026-11-21)

Why: the timing pieces were built one clock at a time (xtal, path, plock, rlock, eager-wake retime / request, live-delta, abs, the dongle's
sof / servo / fine / ruler / coalesce). Each lowers one stage's average; several only make sense together, some across the two devices, and
the user's feel judged the combinations: retime (immediate, choppy) over request + live-delta; abs and live-delta disliked in most tests;
fine servo alone disliked. This plan replaces the pieces with one design.

## 1. What went wrong, as far as the code explains it

* **Content coupled to phase.** Stock maps one read -> one radio frame -> one USB report: each report holds exactly one read interval of
  motion; a read's timing only moves *when* its report leaves. live-delta and abs send "everything since the last frame" at build time, so
  *what* a report holds depends on where the reads fell against the builds. With reads not locked to the builds (no plock; retime
  re-randomising the phase after every pause) a read just before a build and one just after share a frame and the next frame is empty: the
  host sees doubled and missing reports. Average latency down, consistency gone.
* **Stock's weakness is the opposite:** after a lost or late frame its queue holds a backlog and every later report stays a period old until
  motion stops (eager_wake.md 16b).
* **A clock moved without the next stage following** puts reads / frames on a boundary, where they flip slots: retime (read grid jumps
  against the radio slots), the fine servo without the mouse following (the grid moves under unlocked reads), reads at irq level 7 (jitter).
  Measured as off-grid reports at 4 kHz (`ko1 e2e`), felt as chop.

## 2. The principle

Every sample reaches the host with the **same age**; that age is as small as possible. Consistency first, latency second.

1. **One read per report period, at a fixed phase:** the read completes a fixed lead before the radio frame build that carries it (the lead
   = the measured tail of the mouse's read -> queue path, plock's measurement: 64 us missed 19 % of builds, 80 us 0.9 %, 96 us 0.5 %).
2. **1:1:** each read goes into exactly one frame and one report. Merging only to recover a backlog after a loss (one frame catches up),
   never in normal flow.
3. **Wake read replaces the next scheduled read:** after a pause the MOTION edge requests a read at once; it goes into the next frame, and the
   regular read that would have filled that frame is skipped. First sample as early as possible, mapping stays 1:1, the grid never moves.
4. **The dongle delivers per sample at a fixed time before the poll:** each received frame becomes the report for the next poll, armed a
   fixed margin before it (no ring, no coalescing); at 4 kHz the poll in between gets nothing, so the host sees an even cadence. A frame late
   by a retry goes into the next report (the rare merge). Optional: 8 kHz radio, 4 kHz host (`bInterval = 2`), two reads per report.
5. **One servo, owned by the dongle:** frame arrival a fixed margin before the poll, steering the mouse's grid (the stock `0xAA` channel);
   the mouse's reads follow the grid because the read lock is anchored to the frame build, not to its own timer.
6. **The sensor frame period divides the read period:** frame = 0x0653 (= 0x0662) x 0x0742 x 1.25 us (user); then the newest frame's age in
   each read is the same apart from the sensor oscillator's slow drift (~1 %). Which split (exposure vs count) tracks best is to be tried.

## 3. Components (by concern, not by name)

| Device | Concern | Mechanism | From today | Retired |
|---|---|---|---|---|
| mouse | when to read | S-READ, the single read owner: phase lock to the frame build, lead from the measured tail, follows grid moves | S-READ (C), plock's measurement, xtal | rlock, retime, pin-poll, plock as a module |
| mouse | wake | part of S-READ: request read at the edge, replaces the next read | request mode | eager-wake as a module |
| mouse | read -> radio | shortest path, 1:1 entry, backlog merge | path | live-delta, abs |
| mouse | sensor frame | period dividing the read period, by register | fps-fixed's script edit | the presets in timing profiles |
| mouse | buttons | the button service (plan/23), anti-slam inside | buttons | click-core, click-irq, clicklog, btn-resync |
| dongle | radio -> USB | owned in C: per-sample report, armed a fixed margin before the poll | the reading of the radio / USB path (dongle_flow.md, usb_submit_phase_design.md) | the ring for mouse reports, coalesce |
| dongle | host phase | one servo in C: SOF capture, hardware arrival stamps, set point from the measured processing time | sof, ruler, fine's estimator | stock servo, servo (4 kHz enable), fine as a toggle |
| both | pairing | one timing profile for both devices, recorded in both manifests, mismatches refused by `ko1 install` | manifests | - |

Kept as they are: the sensor settings (fix-a, fix-b, lod, sds, ce-static), chanset, xtal (dongle), the screen, the diagnostics.

## 4. Verification

* Emulation, per service, end to end: the composed images driven through their real sites; invariants: one read per period, the read's
  lead within its band, 1:1 read -> frame -> report, a wake read replacing exactly one regular read, the arm time a fixed margin before the
  poll, a retry merging into exactly the next report.
* Hardware, at each step: `ko1 e2e` (several runs, the rebuilt Nov 18 build B as the reference), the user's feel, and the phase counters
  (read lead, arrival vs SOF) read back.

## 5. Steps (user, 2026-11-21: ownership first, then the whole chain in simulation, then hardware)

A piece that touches the read, the radio or the USB path is designed and judged in a simulation of the whole chain first; it reaches the
mouse / dongle only after it passes there. The simulation runs our code, so the code on the path is ours before the simulation is built.

0. **Ownership.** One resource map for both devices (extends plan/21 section 3, which covers the mouse only in part and the dongle hardly):
   every timer and compare channel, interrupt and its level, DPPI / PPIB channel, the radio interrupt and slot handlers, the SPI, the
   GPIOTE, the USB arm / complete path, the RAM each part holds; who owns it today (stock, a module, nobody). Then the motion path itself
   moves into our C on both devices, behind the same entry points, equal to stock where stock is kept (differential tests against the stock
   code, as plan/22 did for the read interrupt):
   * mouse: the read interrupt (S-READ, done), the SPI-end handler (decode, motion callback, the radio send), the slot handlers' frame build
     and resend, the ACK handler's grid correction;
   * dongle: the radio interrupt's frame receive and ACK build, the dispatcher's motion entry, the report path to the USB endpoint (arm,
     complete), the SOF capture and the grid servo.
1. **The chain simulator.** Both real images in the emulator together, on one event clock, with modelled hardware: the sensor's frames (the
   frame period from 0x0653 / 0x0662 x 0x0742 x 1.25 us, oscillator drift), the read timer, both slot timers, the air (loss, retry, the ACK
   and its `0xAA` correction), the dongle's SOF and the host's polls (with jitter, and missed polls). Each image's time from its executed
   instructions (cycle model calibrated against the hardware ledger and chainstat). Output: every stage's p50 / p99, and each sample's
   age at the host (sensor frame -> host collection). The current builds and the rebuilt build B run in it first: the simulator must
   reproduce what the user's hardware shows (off-grid share, chainstat's stages) before it is trusted.
2. **Measurement on the hardware, matching the simulator's stages** (also the simulator's calibration):
   * dongle: `chainstat` with histograms fine enough to gate on (4 us bins over the useful range, a tail bucket);
   * mouse: a chain stat on the same terms (read timer fired -> read started, read -> SPI done, SPI done -> queued, queued -> frame build,
     frame build -> acknowledged, resends; the read's phase against the build), stamps from the cycle counter (DWT CYCCNT) and the slot
     timer; needs RAM proven free on the mouse (plan/19 T0b).
   * baselines: the current build and the rebuilt build B, several runs each, alongside `ko1 e2e`.
3. **The design, in the simulator:** the read owner (phase lock anchored to the frame build, the replacing wake read, 1:1 entry with
   backlog merge, the frame period), the dongle's per-sample delivery before the poll and its servo. **Gate:** its own stage's p50 / p99
   improve, no other stage's p99 worsens, the end-to-end p50 / p99 improve, in the simulator; then on the hardware with the chain stats,
   `ko1 e2e` and the user's feel. A piece that fails is not kept.
4. Timing profile + pairing in ko1 and the manifests; retire the absorbed modules (old options mapped or refused with a pointer).
