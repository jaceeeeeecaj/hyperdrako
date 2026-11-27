# 28 -- 8 kHz end to end (chain sync, the project proper)

## Correction (2026-11-27): stock's 8 kHz radio link already carries a frame every 125 us

The first reading (below, struck) was wrong. The dongle's slot timer (TIMER020) clears at CC3 = WINDOW = 250 us, but each received frame's ADDRESS
restarts it: with a frame every 125 us its slot is 125 us; only a slot without a frame runs out to 250 (the second half: room for the mouse's retry).
The hardware dongle trace says the same once read this way: slot period min 123.7 / median 250 (most of the captures were slow hand motion: "slots
without a frame" are slots with nothing to send), frames as close as 124 us; the mouse trace's median queue wait was 20 us. The chain simulator, stock
dongle, our mouse at 8 kHz: a frame each 125 us, each acknowledged.

~~Stock's 8 kHz is 8 kHz on USB over a 4 kHz radio link.~~ `src/dongle.py` link8k (window = one slot) stays, off: it removes only the retry half, and
in the simulator it is worse under loss (age p99 642 -> 2016 us at 2 %).

## What did cost a slot: a standing entry in the motion queue (fixed: `--motion-queue 1`, the source build's default)

Chain simulator, event by event (frame_build, q_put / q_get, each frame's payload): the frame built at CC6 (115 us into the slot, on air at 125) carried
the motion queued one slot earlier, not the one queued 7 us before the build. Queue 2 (motion) had one entry waiting: with the phase lock a read
comes every slot and a frame takes one entry, so once two are queued (a lost frame, a resend, the lock settling) the second never drains while the hand
moves. Selection a's motion-queue is depth 2 (queue2); at depth 1 a motion the queue refuses stays in motion_cb's accumulators (X, Y) and rides
the next frame, conserved.

Chain simulator, 200 ms, our mouse (selection a, hot RAM, lock 45), stock dongle, SPI end -> dongle receive and the age (sensor -> host), us p50 / p99:

| rate | loss | depth 2 (queue2) | depth 1 |
|---|---|---|---|
| 8 kHz | 0 | 55 / 180, age 252 / 402 | 55 / 55, age 251 / 278 |
| 8 kHz | 2 % | 180 / 430, age 376 / 626 | 55 / 305, age 252 / 502 |
| 8 kHz | 5 % | 180 / 555, age 377 / 727 | 55 / 305, age 252 / 527 |
| 4 kHz | 0 / 2 % | equal (a read every second slot: no backlog) | |

Motion conserved and as many reports in every run. The old note "depth 1 loses ticks to late reads" (out/modbuild.py) was about stock's unlocked
115 us reads (two reads in one slot); the refused motion was never lost, it went one frame later.

Lead: 45 is right in the simulator (30 misses the build: +110 us; 60, 80 cost what they add).

## Next

1. Hardware: our mouse with `--motion-queue 1` at 8 kHz, mouse trace (queue wait p99, the frame's age) against `--motion-queue 2`; dongle trace
   (between received frames min / median under fast motion: 125).
2. The remaining fixed costs, sensor -> host ~250 us at 8 kHz: sensor frame -> read (~45, the sensor's own frame vs our read), read -> SPI end 30,
   SPI end -> frame on air 20, air + dongle 35, dongle -> USB 9, USB submit -> host collection ~75 (the host's poll phase: the SOF servo's).
