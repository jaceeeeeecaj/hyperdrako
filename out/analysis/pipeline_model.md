# End-to-end pipeline model (working document)

Labels: V = read in the code or measured on the user's hardware, H = inferred, U = unknown. Config used for the numbers: 2 kHz polling (read tick 500 us, radio slots 250 us),
13.3k fps sensor (frame 75 us), motion sync off, phase lock on (lead 86 us), idle tracking on, clicks safe/safe, absolute positions on.

## Motion path

| # | Stage | What happens | Time | Label |
|---|---|---|---|---|
| 1 | Sensor frame | PAW3950 integrates motion in frames of 75 us; a read returns the last completed frame, so its age is spread over 0..75 us | avg ~37 us | H |
| 2 | Read tick | report timer (own clock), retimed by the lock / idle tracking; SPI burst of 6 bytes at 8 MHz | ~10 us | V |
| 3 | Mouse software | SPI done -> decode -> semaphore -> sensor thread -> motion callback -> radio queue. This is what the lead pays for (lead 64 missed 19 % of frames, 80 0.9 %, 96 0.5 %) | 70..95 us | V |
| 4 | Frame build | at the slot end, 10 us before the boundary; one motion frame per read, so one slot in two at 2 kHz | 10 us | V |
| 5 | Air + ACK | frame out, receive window for the ACK | unknown | U |
| 6 | Dongle | radio ISR -> ring queue -> dispatcher thread -> protocol thread -> forwarding thread -> USB submit (three thread hops) | 10..30 us | H |
| 7 | USB | host polls every 125 us (high speed, bInterval 1); the report waits for the next poll | avg ~62, 0..125 us | H |
| 8 | Retry tail | unacknowledged send is resent a slot later: 2.3 % of frames at 2 kHz, 3.5 % at 4 kHz | +1 slot | V |

Clocks: the read timer (own clock), the mouse radio grid (Timer020; not retimed by ordinary ACKs, but the dongle can send a correction frame, `0xAA` in the ACK payload, that moves it toward the host's USB microframe: `sync_map.md`), the host's USB frames. The measured drift read timer vs radio
grid is about 1.1..1.3 permille (idle slots). The lock aligns only the first two. Whether anything aligns the dongle's USB submit to the host's poll is still open (the dongle does measure the SOF phase and steers the mouse's grid with it).

## Click path (stock, with the safe/fast modes of this firmware)

Contacts -> stock GPIOTE edge handler -> stock debounce engine (timers, work items) -> report function (dropped by the hook for buttons 2/3 in fast/safe) ; in parallel our poll reads both contacts once per
read tick (<= 500 us after the contact change at 2 kHz, 250 us on average) and calls the report function itself. In stock eager mode (press defer 0) the report came out of the edge interrupt itself, so safe/fast
cost up to one read tick of click latency in exchange for the two-contact logic. Plan: drop the defer engine for the two main buttons and evaluate on the pin edges (interrupt), poll as the fallback.

## Levers, by what the model says (not by measurement)

1. USB wait (7): the dongle gets a callback when the host collects a report, so it can learn the poll phase itself and submit just before it. Gain: avg ~60 us and the 0..125 us spread.
2. Retries (8): a better channel set and redundancy; with absolute positions a retried frame can carry the newest totals (refresh), saving a slot on those frames.
3. Mouse software path (3): the only large fixed term the mouse can still shrink (ISR -> queue without the semaphore / thread hop). Riskiest.
4. Click path: interrupt-driven two-contact evaluation, no defer engine for the two main buttons.
5. Sensor age (1): fps choice, or motion sync (unknown cost).

## What "dynamic phase" has to mean after this (to be settled at the overhaul)

* It is not one offset. It is a chain of phases with different owners: sensor frame, read tick, software latency distribution, radio slot, dongle thread chain, USB poll. The lead we tune today is a latency
  BUDGET (the software path's tail), not a phase: below ~70 us it misses frames, and no phase trick can shrink it. Adaptive control should track a quantile of the software latency between a settable min and max.
* With absolute positions a frame can be completed late: the totals can be refreshed at transmit time. That removes the hard deadline "the entry must be in the queue before the build" and lets us trade
  reads against slots (read more often than slots, or let the last read before the slot win) instead of pinning one read to one slot.
* A single master clock (the host's USB frames) with a servo per stage is the clean model; it needs the dongle to report phases in the listen slots, and the mouse grid to be nudged from them
  (today the mouse's grid is moved only by the dongle's `0xAA` correction frame, see `sync_map.md`).
* The sensor frame phase is a fourth free-running clock. Choosing a frame rate whose period divides the read period does not help unless the sensor can be synchronised; a read timed right after a frame boundary has
  age ~0 instead of ~37 us on average.
* Objective: minimise mean latency plus a weight on the tail, with the loss rate as a constraint; the two knobs that change the tail are channel health and redundancy, not phase.

## Done so far against this model (2026-10-23)

* Click path: interrupt-driven press for the two main buttons (edge hook + shared core with try-lock), poll kept for releases and fast mode. Release latency is still tick-bound.
* Abs fixes: per-sample totals in motion frames, live totals for empty frames, refreshed dx/dy on a resent frame.
* New code space: 4908 bytes of erased flash behind the mouse image end (probe); 146 bytes used for the click-path code that first runs on a click.
