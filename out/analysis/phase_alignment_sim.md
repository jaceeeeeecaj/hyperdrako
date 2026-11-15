# Phase alignment, Part 1: closed-loop simulation with the measured values (2026-10-31)

Deliverable 1A of `AGENT_TASK_phase_alignment.md`. Labels: **V** code, **M** measured on the user's hardware, **D** datasheet, **H** inferred (reason given), **U** unknown. **Every wait, miss and hold figure below is a simulation, not a measurement. No gain is claimed.**

```
python3 work/usb_phase_sim.py sawtooth | measured | sensitivity      # results: phase_alignment_sim_results.txt
```

## The first hardware run failed, and what that changes

RXFINE v1 at set point 22, 4 kHz, 30 s of motion (M): `d` 0..74, median 59, `age` median 212, max 249, 8.0 corrections/s. `ko1 e2e smoke`: late 0.50 % against 0.22 % for the coarse servo, worst p99.9 503 us against about 380.

**Diagnosis (H):** stock refreshes `arrival` only for frames with `t <= 51` (V). `age` should be a few ticks on a fresh capture. So most evaluations at 4 kHz used an old arrival, and the frames probably take the second-slot path at `0x230020FC` (H: no log shows `t`). This simulation and the v1 checker both assumed every frame on time, which `sof_servo.md` had listed as U. **So all the hold figures below assume a true `d`, which v2 supplies by its own capture; they say nothing of stock's coarse servo at 4 kHz, whose true behaviour is now open too.** The model with stale arrival does degrade (at 2 % of frames refreshed: phase median 66, large moves 0.5/s) but gives 19 corrections/s, not 8, so it does not fully reproduce the run. `stale_pct` in `fine watch` is the test.

**v2:** `rf_eval` replaces `arrival` with a capture taken at the evaluation, on every frame, while the fine servo is active. That capture sits in the same interrupt as RX, so d is close to RX phase and the 10-against-34 question below matters far less. The limits follow: 15..50. The coarse-servo A/B at 4 kHz (M, late 0.94 -> 0.22 %, p99 375 -> 255 us, 2 runs a side, fast motion only) stands as a host-side measurement; why it works is no longer explained by this model.

## Second hardware run: the capture works, the hold is thrown off

RXFINE v2, set point 30 (M, three runs): `stale_pct` 97.7..99, so the diagnosis holds. `age` 4..5 on frames stock captured (max 10), so stock's arrival lies 4..10 ticks before this capture and the 34 us reading is dead. `d` still 10..74, median 59..70, 20..26 corrections/s; smoke late 2.64 %, p99 379 us, the same as the miss curve at RX 75.

The trace (`fine30.json`, 25 samples/s) shows the servo reaching and holding 28..30 for about 100 ms, then jumping, about 9 jumps/s, with 329 of 738 samples at 70..74. **165 of 281 jumps fit one blind +50 plus stock's follow-up (H): 30 -> 80 -> 75, 72 -> 122 -> 37, 58 -> 108 -> 23. 116 do not**, for example 35 -> 59. `last_d` only updates inside the band, so moves above 74 are invisible. Why `usbd` handles no SOF across a 250 us report is U. v3 skips the blind +50 while active and counts it.

## Third hardware run: the blind +50 is not the cause

RXFINE v3, set point 30 (M, `fine30v3.json`): blind skipped 21.7/s, in bursts; corrections 0.07/s; `d` 11..74, median 60, still 9.4 jumps/s, the same as v2 (9.36/s), through the same closed cycle of levels near 74 -> 36 -> 60 -> 29 -> 74. Smoke late 2.86 %, p99 378 us. So neither the fine servo nor the blind +50 drives the jumps, and the 59 % fit above was coincidence. Left: stock's late and target moves, or `d` itself being wrong at 4 kHz (the cycle closes, which a real grid walk need not do; the capture is read right after its task on a slow-domain timer, which README_latency warns about, and no emulation can show it). **The fine servo has never held on hardware. All hold figures here remain simulation.** A build that reads `d` with every move suppressed would separate the two.

## What the raw logs say, against the results note

`rxlog_results_20261031.md` stays the source of the data. Recomputing from the four JSON logs changes four of its readings.

| Note | Recomputed | Label |
|---|---|---|
| Miss 7 % at 65, 6 % at 75 | True +125 us misses: 0 at 65, 3 % at 75. Both logs together: **0 of 205 frames at RX 60..69**, 2/122 at 70, 4/87 at 75, 3/50 at 80, 15/32 at 85, 32/34 at 90. The 7 % frames are not misses: they waited 76 us with `collect_phase` 3, so the SOF hook itself ran about 12 us late | M. Cause of the late hook: U |
| Sawtooth "plus smaller steps (+18..+35), six jumps" | A fit of each tooth leaves four jumps, floor 34.0..35.2, top 78.7..80.4, jump 44.5. The small steps are single jittery samples (residual sd 2.8..3.4 us, +7/-16) | M |
| Drift 18 ppm "same direction" at 8 kHz | 4 kHz: 17.7..18.7 us/s, from the log's own timer (M). 8 kHz: -0.25 us per logged frame; with a wrap of 250 ticks the log cannot give the spacing, so us/s is not known | M / U |
| "The sawtooth ... RX about 34 us after the arrival capture" | 236 instructions lie between the capture at `0x23001DF2` and `egu_trigger`, 68 of them in MRAM (V, counted in emulation). 34 us would be 144 ns each. Not credible | V count, H time |

## The sawtooth is not what it was taken for

The earlier reading: `d` falls through 0, wraps to 124, `late` sends +40. That leaves two things unexplained: the 4.5 us by which the jump exceeds the byte, and the 34 us offset.

**The reading the simulation supports (H):** at 8 kHz a frame comes every 125 us and every evaluation clears `cur`. When the frame's phase falls below the `usbd` thread's latency, the frame beats `hid_sof_cb`, finds `cur == 0xFF` and takes the **blind +50**. That lands in the target branch, and `200 - d` puts it on **d = 75**, the set point written into the arithmetic. Then the phase falls again.

| | floor | top | jump |
|---|---|---|---|
| Measured | 34.0..35.2 | 78.7..80.4 | 44.5 |
| Blind reading: offset 10, thread latency 10 (both fitted) | 34.5 | 77.9 | 43.5 |
| Old reading: offset 34.5 | 48.1 | 96.1 | 48.0 |
| Old reading plus 4.5 us of overhead | 47.7 | 99.8 | 52.2 |

The old rows also take the blind path in the model, because it exists in the code. So **RX phase = d + about 10 (H)**, and the floor is a thread latency, not `d = 0`. Two free parameters fit three numbers: this is good evidence, not proof.

What follows if it holds:
* The top is pinned by d = 75, so its nearness to the cliff at RX 85 is that set point, not chance.
* **The 35 -> 79 sawtooth does not exist at 4 kHz.** Two SOFs fall between evaluations, so the blind path cannot fire. The coarse servo at 4 kHz should saw through d 39 -> 0, about **RX 13..58**, mean wait 93 (simulated). The old reading gives RX 38..82, mean 70. `rxlog` excludes the servo, so this has never been observed.
* The chains of 114..125 us moves at the top of each tooth are invisible in a phase log (they are nearly 125). "No ~123 us moves" in the results note cannot be read from RX phases. `syncstat` would show them.

## Why this bounds the firmware

The set point lives in `d`, the cliff in RX phase. The same `d` is safe under one reading and on the cliff under the other:

| Firmware set point | Offset 10 | Offset 34.5 |
|---|---|---|
| d 50 | RX 60: miss 0.01 %, mean 68 | RX 84.5: **miss 33 %** |
| d 30 | RX 40: miss 0, mean 88 | RX 64.5: safe |

For RXFINE v1 the code's limit was **d <= 30**, safe under both. v2's fresh capture sits next to RX, so its limit is **d <= 50**. There is a bottom too, **d >= 15**: at d 10 the servo fails to hold (RX 12..58, large moves 0.4/s), since 3 us of noise wraps samples near 0 to 124 and stock's +40 fires. d 15 holds. Changing the limit is a one-constant rebuild (`sof_servo_model.FINE_SP_MAX`).

## Results: measured parameters, 4 kHz, drift -18 ppm, offset 10

Wait from RX to collected, us. Fine rows count frames after lock. 6 runs of 8 s, about 280 000 frames. The hold figure includes the 3 us rms injected jitter, so most of it is that jitter, not the servo.

| | mean | p1 | p99 | spread | miss % | moves/s | large/s | RX p1..p99 |
|---|---|---|---|---|---|---|---|---|
| Free run | 103.7 | 40.8 | 168.5 | 127.8 | 33.2 | 0 | 0 | 5.7..127.5 |
| Coarse, shift 0 | 94.3 | 71.2 | 116.1 | 44.9 | 0 | 0.4 | 0.4 | 13.2..57.6 |
| Fine, RX 20 (d 10) under limit: **does not hold** | 95.7 | 70.4 | 117.3 | 46.9 | 0 | 3.3 | 0.4 | 12.0..58.4 |
| Fine, RX 25 (d 15, bottom limit) | 103.8 | 96.4 | 111.3 | 14.9 | 0 | 17.7 | 0 | 18.1..32.3 |
| Fine, RX 40 (d 30) | 88.3 | 80.9 | 95.8 | 14.8 | 0 | 18.2 | 0 | 33.6..47.7 |
| Fine, RX 50 (d 40) | 78.4 | 71.0 | 85.8 | 14.8 | 0 | 18.6 | 0 | 43.5..57.7 |
| Fine, RX 60 (d 50, **top limit**) | 68.4 | 61.0 | 75.8 | 14.8 | 0.01 | 18.6 | 0 | 53.5..67.6 |
| Fine, RX 65 (d 55) over limit | 63.8 | 56.0 | 71.3 | 15.3 | 0.30 | 18.6 | 0 | 58.5..72.6 |
| Fine, RX 70 (d 60) over limit | 60.5 | 51.1 | 180.9 | 129.8 | 1.65 | 18.5 | 0 | 63.5..77.6 |
| Fine, RX 75 (d 65) over limit | 58.0 | 46.3 | 179.2 | 132.9 | 3.68 | 18.5 | 0 | 68.5..82.6 |

Free run counts a "miss" against the poll in this table's sense; its 33 % is the sweep through the cliff, and the wait stays one poll or less.

Read in the project's order, tail first:
* **The knee is RX 60..65.** At 70 the p99 jumps by a whole poll. The task's "near 60..65" holds, in RX terms.
* **The gain against the coarse servo at 4 kHz is mainly spread**, 45 -> 15 us, plus large moves 0.4/s -> 0, in exchange for 18 moves/s of 1 us. Against free run the mean falls about 35 us at RX 60. Under offset 34.5 the coarse servo's mean is 70, so the fine servo's mean gain at RX 60 would be 2 us, not 26.
* **Moves:** 18/s is one 1 us stretch per 55 ms, as predicted. Each costs the read lock one report with +1 us (H).
* **Acquisition is the weak spot.** From below the loop pulls in within milliseconds. From above it can only wait for the drift: up to 3.1 s at low set points, starting from stock's landing on d = 75. During that time misses are as in a free sweep.

## Sensitivity (fine at firmware d 50, full table in the results file)

| Change | Effect on the hold | Note |
|---|---|---|
| Drift 0..-60 ppm | Mean 67.4..69.1, spread 14.8, moves/s = |ppm| | The sigma-delta follows it; offset from the set point under 1 us |
| Mouse slow +6 / +18 / +60 ppm | Moves/s 4.9 / 15.0 / 48.0 against coarse 3.0 / 17.1 / 50.7; miss 6.4 / 9.4 / 13.5 % against 4.2 / 10.7 / 14.0 | **Falls back to stock's regime, no hunting.** The "locked" count in those rows only means it passed through the set point. It holds nothing there, and stock's d = 75 regime is poor: this is stock's behaviour, not a fix |
| Jitter 1 / 6 us | Spread 6.8 / 28.8, miss 0 / 0.2 % | The noise in d is a first-order input. U at 4 kHz with the servo on |
| Note's curve (upper bound) | Miss 0.72 % | |
| Tail x3 | Miss 0.03 % | Little effect: tail mass matters less than its position |
| Processing +5 / +10 us | Miss 0.31 / 1.67 %, p99 75 -> 191 at +10 | **A slower dongle stage moves the knee 1:1** |
| Late hook 3 % | p99 81 | No misses, some tail |
| Offset 34.5 / 20 | Miss 33 / 1.7 % at d 50 | The reason for the limit |
| Stretch overhead 4.5 us | 3.6 moves/s, spread 16.6 | Survives; `corrections/s` shows it directly |
| 50 % gaps, 2 % lost | No change | The ACK-driven correction is exactly-once by the sequence bit (V) |
| Timer 5 ppm against 1800 | No change | |

## Unmeasured parameters

RX-to-d offset (U, 10 is a fit; `age` bounds it from below). Thread latency (fit). Jitter of `d` as the firmware sees it, taken from RX phase jitter (H). The whole miss curve at 4 kHz rests on 15..34 frames per bin in one session. Poll stability across port and host (U). Whether the mouse sends frames while still, so whether the phase survives a pause or needs reacquiring (U; each reacquire from above costs seconds of sweep). Effect of 18 moves/s on the read lock (H, never run). The model has no idle periods.

## 1D: why `rxlog`'s stage timing was not repaired

The condition was "only if 1A shows that the processing tail drives the set point". It does set the top of the range, but only through its total, which the miss curve already measures. Knowing how the total splits into dispatch, submit and arm changes no set point; it would only guide work to shorten the tail. The gaps that do matter are the RX offset and the fact that `rxlog` cannot run with the servo (RX and COLLECT take CC5 and CC4, which hold the servo's setting and state). A repair of the split fixes neither. The first matters less with v2's capture. The second remains: see `README_rxfine.md`.
