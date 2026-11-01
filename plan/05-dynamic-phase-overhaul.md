# 5. Dynamic phase overhaul

> **Terminology (2026-10-31):** "dynamic phase" is retired; read it as *phase alignment* with *phase tracking* loops holding *static, measured set points*. An *adaptive set point* is a separate, optional idea. Definitions and the current analysis: `plan/14-dynamic-phase.md`.

## The question
"Dynamic phase" so far meant: retime the sensor read timer so a read lands `lead` microseconds before the radio frame build (phase lock), plus idle tracking, and a short-lived idea of an adaptive lead (dropped: it went down to 76 us, which
the user found worse than staying at 84..96 us on his PC). After absolute positions, the clock measurements and the pipeline model the concept itself needs a rethink. Settle it here before building.

## Facts
* The lead is a **latency budget**, not a phase: the mouse's software path from the read to the radio queue takes 70 to 95 us (lead 64 missed 19 % of frames at 2 kHz, 80 missed 0.9 %, 96 0.5 %). No phase trick shrinks it; only a shorter code path does (piece 7).
* The read timer and the radio grid differ by about **1.1 to 1.3 permille** (idle-only radiolog figures; busy slots are biased 2 to 3x for a reason not understood). Crystals would differ by tens of ppm. Both the lock and the idle tracker are chasing this constant drift with
  retimes; the idle tracker has a 4 us dead band, so the phase saw-tooths by a few us.
* The slot-end timestamp has about +-5 us of software jitter (radiolog), the same size as the 84 to 96 us sweet spot.
* The mouse does not retime its grid from ordinary ACKs, but the stock firmware has a dongle -> mouse correction frame (`0xAA` in the ACK payload) that moves the mouse's whole slot grid toward the host's USB microframe, and the dongle re-measures and nudges its own grid by about 19 us per slot from each received frame (`out/analysis/sync_map.md`, results 1 and 2; 2026-10-27). Treat "host as master clock" as refining that loop, not as a new one. There are at least four free-running clocks: sensor frame (75 us at 13.3k fps), read timer, mouse radio grid, host USB frames (plus the dongle's own).

## Ideas to evaluate
1. **Settable min / max lead** (user request): a floor and ceiling (e.g. 84 and 96); an adaptive lead moves only inside it, tracking a quantile of the measured software latency. Small, mouse-only, can be done early.
2. **Feed-forward trim of the read period**: measure the constant drift once (idle slots, per rate) and apply it as a permanent period trim (`CC0 = R - delta` every tick); the retimes then only handle the residual. Needs a long idle-only drift measurement per rate.
3. **Late binding of the frame**: with absolute positions a frame can be completed late (totals refreshed at transmit time, already done for resends). That removes the hard deadline "the entry must be queued before the build" and lets reads and slots be traded (read more often than the slot rate, let the last read before the slot win).
4. **Host as master clock**: dongle reports the phase between frame arrival and the USB poll (piece 3); the mouse grid is nudged from it in the listen slots (piece 6); the read lock follows the grid. Each stage gets one servo with a measured offset.
5. **Sensor frame phase**: a read right after a sensor frame completes has age ~0 instead of ~37 us on average. Needs a way to know the sensor's frame boundary (motion sync? register?). U.
6. **Objective**: minimise mean latency plus a weight on the tail, with the loss rate as a constraint. The tail is mostly retries (piece 4), not phase.

## Steps
1. Write the model with numbers once the dongle log (piece 3) and a long idle drift run exist.
2. Do (1) and (2); keep them behind settings with the current behaviour as default.
3. Revisit (3) to (5) after pieces 3, 4 and 6.
