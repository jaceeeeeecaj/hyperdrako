# 29 -- The first count at low polling rates as fast as at 8 kHz

**Goal (2026-11-27):** after a pause, the first count reaches the host about as fast at 1, 2 and 4 kHz as at 8 kHz; in steady motion the rate stays the
chosen one.

**Why it can:** the host polls the endpoint every 125 us at every rate (high speed, `bInterval 1`, lsusb); "polling rate" is firmware pacing only.
The dongle does not hold a report (hardware trace, 4 and 8 kHz: frame -> submit 9 us, submit -> host collection 74 us median at both; nothing read
0x2300841E in 30 ms of 4 kHz in the chain simulator). With the motion queue at one entry (plan/28) stock's every-B39D-slots pacing never applies
(the queue is empty after each build: "send at once"), so in steady motion frames follow the reads.

**What each rate sets (the images' own rate functions, chain simulator):**

| rate | mouse slot | B39D | dongle PERIOD / WINDOW | 841E |
|---|---|---|---|---|
| 8 kHz 0x80 | 125 | 1 | 125 / 250 | 1 |
| 4 kHz 0x40 | 125 | 2 | 125 / 250 | 2 |
| 2 kHz 0x20 | 250 | 2 | 250 / 500 | 2 |
| 1 kHz 0x10 | 500 | 2 | 500 / 1000 | 2 |

## Three parts

1. **The 125 us radio grid at every rate** (done, `--grid125`, mouse and dongle together): 2 and 1 kHz get 4 kHz's radio set-up on both sides; reads
   stay at the rate. What the rate functions set differs between 4, 2 and 1 kHz only in radio and link values (emulated, every RAM byte: mouse slot
   0x2300A962, link-loss limits A954 / A956, idle counts B397 / B39B, B398, listen mode B399; dongle PERIOD / WINDOW, 0x2300800E / 8010). The mouse
   wraps its rate function (0x230023D0: the code at 0x2300B39A is 0x40 during the call, the true one before and after; the other readers of B39A
   test bit 7 only); the dongle maps the code it hands its rate function at the connect frame (fw/motion/dongle_motion.c RATE_RADIO), keeping
   the true code at 0x2300841D (read back by a getter, 0x0E0B4D10: what the host is told). Not mouse-only: the dongle takes the rate from the
   mouse's connect frame, and a mouse sending 0x40 would make the dongle report 4 kHz. Both must be flashed together: one side alone loses the
   link at 2 and 1 kHz.
2. **The onset read** (done, `--onset-read`, fw/motion/onset.c): after ON_IDLE (4) reads without motion the sensor's MOTION pin (P0.09) falling edge
   is armed, one shot; the edge pends one extra read (vector 418) unless a read is in flight (then that read's motion_cb pends it if it had no
   motion), the next regular read is under ON_GUARD (30 us) away, or the read timer does not count (asleep: eager-wake's request-mode freeze of
   2026-11-19). The extra read is the tick op alone: the grid, the divider, the wheel and the phase lock untouched; click-core's poll skips it
   (click-core.mark). Not retime: the read timer and the lock are not moved.
3. **The dongle** (nothing to do, above).

## Measured: chain simulator (one channel, flicks of 2 ms after 7.2 ms pauses, motion start -> the first report with it at the host)

| reads (radio) | stock path, mean / p99 us | + onset read |
|---|---|---|
| 8 kHz | 298..335 / 364..390 | the same |
| 4 kHz | 368..408 / 514..562 | 301..335 / 391..487 |
| 2 kHz (125 grid) | 484 / 799 | 298..334 / 390..422 |
| 1 kHz (125 grid) | 724 / 1220 | 292..335 / 362..390 |

The 2 and 1 kHz rows again with `--grid125` itself (the true rate code, the wrapper, the mapping; chain2 calls them as the images do): the same.
Stock's own 2 / 1 kHz radio (250 / 500 us slots) does not run in the chain simulator (the link is lost at 15 ms: its start state is 125 us's).
Hardware, 4 kHz, one flick each (2026-11-28): MOTION edge -> frame on the air 86 us with the onset read, 231 us without.

Two seeds each; all motion delivered. With five channels, the first frame after a pause can land on a channel the dongle left (the two sides
hop during idle on their own counts; stock, every rate): a retry or three later. One channel (the user's dongle, chanset single mode) has none.

## Measuring on the hardware

The trace's onset probe (trace version 2): every MOTION falling edge while the trace records, `TR_ONSET` (arg 1 | why << 4 when it was armed:
1 read pended, 2 the next read close, 3 deferred to the read in flight, 4 timer stopped). `work/mouse_trace.py`: per pause (>= 3 ms) onset -> read,
SPI end, motion put, the frame build taking it, the radio after it. Not seen: the sensor's own time from the hand's motion to the edge.

**Correction (2026-11-28, the hardware):** stock's rate codes are two sets: 0x80 / 0x40 / 0x20 / 0x10 and 0x08 / 0x04 / 0x02 / 0x01 (emulated:
0x01 slot 500 = 1 kHz, the code the user's 1 kHz setting sends; 0x02 500 Hz, 0x04 250 Hz, 0x08 125 Hz, slot 1000; 0x10 slot 500 too). The first
`--grid125` mapped 0x20 and 0x10 only: on the hardware 2 kHz ran on the 125 us grid (slot period 125, onset -> radio 117 us) and 1 kHz did not (slot
500). Now every code below 4 kHz maps to 0x40.

**Fix (2026-11-28): the code the dongle is told.** The rate function also stores the code at 0x2300B39B, which connect_msg sends to the dongle
(its only reader). The first `--grid125` wrapped the rate function with the code 0x40 during the call, so the mouse told the dongle "4 kHz" at
every low rate (the dongle would report 4 kHz to the host). The rate function is now ours (fw/motion rate_set) with the grid inside it: the radio
values of 0x40, 0x2300B39B the true code; the dongle maps it itself (fw/motion/dongle_motion.c far_rate). The wrapper is gone.

## The slot wait is the host's poll (2026-11-28, chain simulator): sending the onset frame at once does not help

Tried: the onset frame sent when it is ready instead of at the next slot. The mouse started its TX ramp at the MOTION edge (40 us, in parallel
with the read), cut the slot short when the onset read's motion was queued (build and wrap 14..18 us later, the slot's compares restored at the
wrap), and the dongle took a frame after an idle stretch as on its grid (its rx_window accepts a motion frame only within ~12 us of the grid's
place, first half, or ending by 170 us, the retry half; only 3-byte click frames anywhere). Result: the frames all arrived (after the dongle
change), the onset -> host mean unchanged (1 kHz 292 -> 310 us, 4 kHz 301 -> 313, 8 kHz 298 -> 316) and every later count slower (age p50
177 -> 251 us: the reads' phase lock had to catch the moved grid).

Why: the dongle's SOF servo holds the radio grid at the host's 125 us polls, so a frame on the grid is ready just before a poll (report armed
-> host collection p50 13.5 us); an early frame lands at a random place between polls and waits for the next (p50 73.6 us). The 0..125 us
"slot wait" of a first count is the host's poll interval, which firmware cannot shorten. With the onset read, the first count's path is at its
floor: edge -> read 3 us, read 29, the wait for the next poll-aligned slot (mean ~62), radio + dongle + USB fixed. Not committed (code removed).
