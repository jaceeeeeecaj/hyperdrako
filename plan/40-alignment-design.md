# 40 -- alignment, done properly: host-agnostic, lowest age, no disruption (2026-12-03, after 0.5.2-alpha.1)

What the chain has to align, what is wrong with the current loop, the set of approaches that are correct by construction, the ones that
are not, and the order to build and prove them. Measurements and the timing map: plan/39.

## The goal, as invariants (measured the same way in the chain sim and on the devices)

1. **Age**: sensor read -> host take, the minimum the hardware allows (now 117.9 us median in steady motion at 4 kHz).
2. **Every report at the poll after its read**: no missed poll, no merged or empty report (e2e_age `polls missed`, report_counts).
3. **Movement starts as steady motion**: the first report after any pause has the same age as the hundredth. Today it does not:
   isolated frames arrive at a random phase, ages 100..350 us, mostly ~200 (plan/39 pulse captures, 2026-12-03).
4. **No disruption**: every read interval one period +-1 timer tick (62.5 ns with --slot16); no slot-geometry change mid-stream; the ACK
   payload left to downlink messages (rare PLL traffic); no resend or hop timing changed.
5. **Host-agnostic**: no constant tuned to one PC. The receiver works out each value it needs from the host it is on.

## The values the alignment depends on

| Value | What it is | Now | Host-dependent? | Who can measure it |
|---|---|---|---|---|
| f_m - f_h | mouse slot clock vs the host's SOF | -17.9 ppm | the host's crystal: yes | receiver (`clocks_ppm`, long baseline) |
| theta_poll | the host's IN token after its SOF | 5.7..71.9 us, mostly ~9..12 | **yes** (controller, driver, load) | receiver (endpoint flags / the probe) |
| m | report in the endpoint before the token | ~12 us | the USB core (receiver) | receiver (late detection) |
| R1 | the frame's END -> armed | ~16 us | no (firmware, 128 MHz) | receiver (trace / capture) |
| L | read -> the frame's END | ~95 us at lead 40 | no | mouse + receiver |

The set point follows from them, not from tuning: **END at SOF + theta_low - m - safety - R1**, with theta_low a low quantile of the poll
phase (the poll's early edge). For this PC: 125 + 9 - 12 - 5 - 16 ~ 101 (the hand-found 100).

## What is wrong with the current loop (pl_frame, fw/dongle/pll.c)

* **One loop corrects two different errors.** The 17.9 ppm drift is a rate, but it is corrected only by phase steps reacting to measured
  error. So the loop re-learns the drift through noise, and steps only while motion frames come in.
* **It stops during pauses.** No motion frames, no steps. The mouse's grid then drifts 17.9 us a second against the host, and the first
  frame after a pause lands anywhere. That is invariant 3's failure, and the cause of the re-locks (each a burst of up to 8 us steps).
* **A dead band on a quantized actuator** (8 ticks, steps of half the error) is a limit cycle by construction: small, but a wobble.
* **The set point is a constant** (PL_TARGET 100) fitted to this host's poll.

## The correct set (each one standard in clock-discipline systems: GPSDO, PTP, audio clock recovery)

### A. Frequency feed-forward on the mouse, phase trim on top

* The receiver estimates f_m - f_h over a long baseline (it already does: microframe-counted, 3 ppm in emulation, plan/31) and sends it to
  the mouse **rarely** (at link-up, then only when it changes by more than ~0.2 ppm): one ACK message, not a step stream.
* The mouse applies it locally as a **fractional period**: a Bresenham accumulator adds or drops one 62.5 ns tick per slot when it
  overflows (17.9 ppm x 2000 ticks a slot = one tick every ~28 slots). Deterministic, evenly spaced, the finest tick there is, **and it runs
  through pauses**: the grid keeps its phase to the host with no motion at all.
* The read follows automatically (same crystal; pl_step locks it to the slot).
* The receiver's phase loop only trims what is left (a fraction of a ppm), at a very low bandwidth (~0.1 Hz): rare single-tick nudges, no
  dead band (an accumulator dithers between ticks instead).
* Result: invariant 3 (the grid is in phase when movement starts, so the first frame lands like any other), invariant 4 (no step stream,
  ACK traffic ~0), and no re-locks.

### B. The set point measured from the host, not configured

* **The poll's phase, measured with zero disruption**: usbdirect already reads the endpoint's NAK / IN-token-on-empty flags at every SOF
  (the per-microframe poll count, ud_sof). Add one sample point per microframe at a known offset x after the SOF (a TIMER021 compare,
  the same timer as the timed arm), clear-and-read the same flags: they say whether the token came before x. Sweeping x slowly over the
  microframe builds the poll phase's distribution (CDF) on this host, all the time, on empty microframes only, with no busy-wait (the
  existing probe busy-waits and samples 1 arm in 16: a diagnostic).
* **m and R1 measured, not assumed**: R1 from the END capture and the arm time (both on TIMER021). m from late detection: a report armed
  at t before a SOF and still in the endpoint at the next SOF, while the CDF says the poll came after t, missed it; the smallest
  arm-to-poll gap that never misses is m.
* **The set point is derived**: END target = theta_low - m - safety - R1, re-derived when the poll distribution changes (another PC,
  another port, driver load), with wide hysteresis, so it does not move in normal use. It is **placed once**, never hunted.
* Late detection is the alarm, not the controller: a miss moves the target earlier by one safety step and logs it. It never creeps back by
  itself (an edge-seeking loop would trade misses for age forever).

### C. Movement starts on the slot path

* With A holding the phase, the first frame after a pause should take the slot path (data at the frame build, the grid at the poll), not
  the mouse's send-now path (sent at once from the read, at whatever phase that is). Measure first; if send-now still fires, it is the
  thing to change: hold the first frame to the next slot when the grid is known to be in phase (a flag from A: "rate applied, phase
  trimmed within N us").

## Approaches that are not correct, and why

| Approach | Why not |
|---|---|
| Edge-seeking on misses (move later until a miss, back off, repeat) | trades misses for age forever; every hunt is a disruption |
| A wider dead band, or faster steps, to look calmer | quantized actuator + dead band = limit cycle; faster steps = noise into the grid |
| Arming in the receiver's radio interrupt (MOD_ARMRX) | wedged the USB endpoint on the hardware (plan/39); not without a USB-core model |
| Keeping the endpoint armed with the latest data, refreshed late | the core cannot rewrite an armed FIFO: what goes is older, not newer |
| Crystal trim alone (`xtal`) | temperature- and host-dependent, coarse; at most a complement that shrinks A's number |
| Per-PC constants in a preset | breaks invariant 5 on the next machine |

## Order of work (sim first, every step gated on the invariants)

1. **Chain sim, host models**: polls at SOF + 9, + 30, + 70 us and a spread one. Today's constant target must fail on some of them (it
   should: + 70 makes a 100 target ~60 us older than needed, a poll earlier than + 9 makes it miss). Regression baseline.
2. **B, measurement only**: the poll CDF sampler and R1 / m on the receiver, reported in `ko1 cfg pll` (no control yet). Sim, then
   hardware: the CDF must match the probe's 5.7..71.9 / ~11 on this PC.
3. **B, the derived set point** in the sim across the host models: on time on every model, age at the minimum for each.
4. **A**: the ppm message, the mouse's accumulator (slot16 only), the receiver's slow phase trim. Sim: phase held through 1..10 s pauses;
   the first report after a pause on time; no step stream. Hardware: e2e_age pulses (isolated frames) at the stream's age.
5. **C** if 4 shows send-now still taking first frames.
6. Then the receiver's start-up safety: everything above runs only once usbdirect is on (after enumeration), as today; nothing in the boot
   path.

Hardware gates for each step: report_counts (odd 0), e2e_age stream and pulse mode (polls missed 0, the age), `ko1 cfg pll` (steps per
second, ppm), and for A the read-interval spread from the mouse trace.

## Status, 2026-12-03 night: B done (host-agnostic set point)

* What changed from the plan above: timer samples of the host's token do not work. The receiver's USB interrupt runs the SOF pass for
  several us and the host polls inside it (this PC ~9 us after the SOF); a lower-priority sample cannot be on time there (and the old poll
  probe's numbers were skewed by the same shadow). Measured instead, directly and for any host: **probe arms**. While the mouse is idle
  the receiver arms empty reports (no motion, the buttons as they are) at chosen phases over the whole microframe; the SOF records say in
  how many microframes each went (0, 1, 2+). Per 2 us bin of arm phase, the counts; the best arm phase ("edge") is the clean bin that
  minimizes 125 * delay - phase (a microframe of wait against the phase), excluding the last 3 us (probes there race the SOF's interrupt).
  Target = edge - 5 us - R1 (15/16 quantile, the frame's CRCOK -> its arm) - penalty (sustained misses in use, never lowered by itself).
  First calibration ~0.3 s of idle (every 3rd microframe), then 1 probe in 256 microframes while idle. `ko1 cfg pll --poll` shows it all;
  `--auto off` stops the probes and the derived target; `--target` still overrides.
* Lessons: work added to the USB interrupt's SOF pass shifts what the host's tokens look like (a 63-bin scan per SOF made a valid
  microframe read as unpolled: now the scans run every 8th probe); a state block must be cleared by words if it can boot inside the ISR.
* Chain sim (tests/test_setpoint.py, the calibrated chain):

  | Host polls at | Edge | Target | Late | Age p50 | With the constant 100 |
  |---|---|---|---|---|---|
  | SOF + 9 (this PC) | 121 us | 100 | 0 | 114.1 | same |
  | SOF + 70 | 55 | 34 | 0 | 114.5 | 175 |
  | SOF + 4 | 113 | 92 | 0 | 116.5 | arms past the edge |
  | spread 8 + exp(6) | 117 | 98 | 0 | 118.2 | -- |
  | SOF + 30 | (inside the USB interrupt's shadow: no clean bin) | 100, the constant | 0 | 135 | same |

* Hardware (this PC): edge 121 us, derived target 100.0..100.7 us (the hand-found 100), stream age median 119.3 us p99 121.4, no missed
  poll in 92; host 80001 reports 0 odd in 20 s; misses in use 57 of 310733 (0.018 %, link-up included); penalty 0.
* Next: A (the mouse's frequency feed-forward, the grid in phase through pauses: movement starts).

## Status: A done (the grid in phase through pauses), C not needed

* **Slot clock trim** (0xAD, capability 0xC7: --slot16 mice of this tree): the receiver measures the mouse's slot clock against the host's
  microframes over long baselines (1 s first, then 4 s; separate from the status counters), sends the remainder as a trim in 1/4 ppm (at
  most 10 ppm change on the first update, 2 ppm after), the mouse spreads it as single 62.5 ns ticks on slot periods by an accumulator
  (fw/motion/mouse_motion.c slot_boundary). Hardware: 12 -> 16 -> 17.25 ppm in ~20 s; PLL steps from ~18/s to ~0.3/s; mouse vs host
  residual 0.0 ppm.
* **Keep-alives measured**: the trim alone left the phase wandering a few us per second while the mouse was idle (its accuracy, and no
  measurement: the loop measured motion frames only). The mouse's keep-alives go on the same slot with the same length (7), so the loop
  now measures them too: the phase stays locked through any pause.
* **Movement starts (hardware, e2e_age pulse mode, isolated frames, take observed)**:

  | Pulses every | Before (0.5.2-alpha.1) | Now: arm -> take | polls missed | age median |
  |---|---|---|---|---|
  | 4 ms | ages 100..350, median ~200 | 2..22 us | 0 / 44 | 121.3 us |
  | 10 ms | 5 / 18 missed a poll | 19..31 us | 0 / 18 | 123.5 us |
  | 25 ms | median 167, 103..219 | 17..25 us | 0 / 9 | 123.0 us |

  Steady motion: median 121.4 us, p99 122.8; misses in use 0.025 % (the host's own unpolled microframes are ~0.3 %); penalty 0.
* C (the first frame on the slot path): not needed: with the phase held, isolated frames go with the poll after their arm. The tail left
  (~17 % of isolated frames read -> frame +125 us) is the radio: the mouse sends the first frame after a gap on time (48 us after its
  read), the receiver logs nothing in that slot (no ADDRESS: it is not listening, not a CRC error; 15 of 85), the mouse resends a slot
  later and that is received. The receiver's slot state machine (stock's, fw/motion/dongle_motion.c slot_end / slot_next, states 4/6/8)
  does not listen in some slots while the link is idle. -> Resolved: not the slot logic. The receiver had fallen back to stock's channel
  hopping (5 channels; the user's single channel 2478 was built into earlier receiver builds and my rebuilds dropped `--channels`); after a
  gap the mouse and the receiver disagree about the channel for a slot (the desync plan/38 names). Rebuilt with `--channels 2478`
  (built in, survives reflashes): isolated frames 4 / 25 ms apart, read -> frame max 101 us (no resend in 53), age median 122.4 us.
* Tests: tests/test_setpoint.py (hosts at SOF + 4 / + 70; the trim through a pause; keep-alives with 25 ms pulses).
