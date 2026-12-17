# 76 -- The onset read on the frame-lock build (acq_v9on)

**Goal (2026-12-17):** the first motion read after a pause taken at the MOTION edge, not at the next read tick, on the current frame-lock build
(acq_v8: `--frame-lock --phase-lock 26 --grid125 --pll --slot16 --status-yield --ota`, fast clicks 400/400, `--irq-level 3 --clock 320`).

## Why (out/rig/onset_acq_v8*.json, work/onset_shape.py, 72 servo trials each, 6400 DPI)

The re-lock is no longer the onset's cost: from read 2 the lock's ages are near steady. The wait from the first MOTION edge to the read that
takes it is: at 4 kHz the read grid's 0..250 us.

| acq_v8 | edge -> read 1, mean / p50 / p90 / p99 us | age read 1 | reads 2-6 mean / p90 | reads 7-40 mean / p99 |
|---|---|---|---|---|
| 4 kHz (83.3 us frames) | 113.9 / 108.4 / 219.7 / 248.8 | 43.3 | 23.3 / 27.7 | 18.3 / 30.3 |
| 8 kHz (125 us frames, nf 1) | 60.8 / 67.4 / 114.6 / 125.9 | 59.1 | 39.0 / 109.3 | 21.7 / 111.4 |

8 kHz halves the wait but its read 1 is older (125 us frames), its re-lock is slower (reads 2-6 p90 109 us: a frame late) and its steady p99
is a frame; the radio and the reads at twice the rate. The onset read takes the wait to the interrupt's few us at 4 kHz's cost.

## Design (what changed from plan/29's onset read)

plan/29's onset read predates the lock and the early SPI start (plan/57); the build excluded early SPI with `--onset-read`. Now:

1. **Early SPI with it.** read_pro's `es_try` only when the read timer's compare fired or `on_req` is set (the onset's pend): never a burst
   no tick op takes (es_started left standing would make the next tick's spi_burst skip its own burst). The onset's read starts its burst
   at the interrupt's first instructions too. `src/mouse_build.py` no longer drops early SPI with onset. HWSTART / HWREAD stay excluded.
2. **The lock untouched by the extra read.** `on_xr` (set before the extra read's tick op, cleared if no burst started) makes that burst's SPI
   end skip `fl_apply`: the lock's pending write (and the jump's) goes out at the grid's next read, as before. The extra read does not
   count in rt_n, the tail, the divider, the wheel or the phase lock (as in plan/29).
3. **One level.** With the lock, vector 105 (MOTION), 418 (read) and 421 (SPI end) all run at level 3: they never preempt each other, so
   the edge sees a read either not started or in flight (why 3, deferred to its motion_cb), never half-way.
4. **A run-time switch:** `on_off` (1 = never armed) for A / B on one image; counters `on_xn` (extra reads started), `on_why[1..4]`.

All new variables .bss. Start-up path: none of it runs before the first motion reads (on_count from motion_cb, the read path).

## Results (builds/hs/mouse_acq_v9on, 4 kHz, 6400 DPI; out/rig/onset_acq_v9on_ab.json, 72 trials per arm, shuffled; work/onset_ab.py)

| | on | off |
|---|---|---|
| edge -> read 1, p50 us | 18.7 | 116.8 |
| age read 1, mean / p50 | 26.7 / 17.2 | 45.9 / 45.7 |
| reads 2-6 mean / p90 | 24.4 / 29.3 | 22.4 / 27.4 |
| reads 7-40 mean / p99 | 19.4 / 28.9 | 18.8 / 26.8 |
| host t10 (ms) | unchanged (servo-dominated) | |

The "on" arm looked bimodal (24 / 72 at 170..250 us): an analysis artefact. relock.ages_after_onset grouped NCS falls within 100 us of the
last as one read (to fold the lock's 0x7F / 0x42 / 0x7F writes into their read); an onset read landing 45..90 us after a regular read, just
after its writes, was folded into it. Shown by a diagnostic build (acq_v9on_dbg: on_lg, every first edge after >= 20 ms quiet): every such
trial's edge was armed and fired (why 1) at a read-timer count of 45..90 us; and by raw captures (scratchpad raw_ncs.json: the extra read at
+15 us in 6 / 6). Fixed: relock.read_starts (a following triple of falls 5..26 us apart within 75 us = the writes), `split=True`.
Counters over the run: 9044 extra reads (sparse counts in slow motion re-arm after 4 idle reads: each a small onset), why 2 (the next read
under 30 us) 3380, why 3 23, why 4 0.

## Bench: current vs acq_v8 vs beta.5 (2026-12-17; out/rig/onset_acq_v9on.json, 72 onsets, onset on, the corrected read detection;
acq_v8 and beta.5 the earlier runs, not remeasured; work/onset_report.py)

| us | current (acq_v9on) | acq_v8 | beta.5 |
|---|---|---|---|
| edge -> read 1, mean / p50 / p90 / p99 | 24.1 / 15.8 / 24.9 / 250.9 | 113.9 / 108.4 / 219.7 / 248.8 | 122.0 / 118.7 / 216.4 / 248.4 |
| age read 1, mean / p50 / p90 | 18.3 / 15.7 / 24.9 | 43.3 / 44.4 / 78.1 | 33.3 / 28.0 / 65.1 |
| reads 2-6, mean / p90 | 22.4 / 28.6 | 23.3 / 27.7 | 35.4 / 66.6 |
| reads 7-40, mean / p99 | 18.7 / 29.5 | 18.3 / 30.3 | 36.1 / 74.2 |

2 / 72 still waited a full read (~250 us): not explained yet (the first-edge record did not settle it). Host shape (t10 / t50 / t90) the
servo's, the same for all three.

## The open items (2026-12-17, acq_v9on_dbg2: on_lg with the deferred outcome and the GRTC)

**1. The 2 / 72 full-read waits: not reproduced.** 120 onsets with the Teensy's raw edges kept (onset_shape.py --raw, out/rig/onset_v9on_raw.json,
work/onset_raw.py): edge -> first read mean 18.4, p50 16.6, p90 25.5, p99 31.8, max 49.2 us; 0 waits near a read period. The one 49 us case:
armed, why 1 at a count of 218 us, yet neither the extra read nor the regular read due at +36 us started until +49 -- the core held ~45 us
by something above level 3 (not identified; 1 / 120). The bench's two are left as unexplained (one possible chance: 0 / 120 after 2 / 72
is p ~ 0.03 if nothing changed; the build differs only by the record).

**2. Slow, sparse motion (work/onset_cost.py, out/rig/onset_cost.jsonl; 3 rounds x 4 patterns, on / off alternated, 8 s each):**

| pattern | extra reads / s (on) | lock writes / read on / off | data age p99 on / off | reports / s on / off | glitches, restarts, deferred |
|---|---|---|---|---|---|
| crawl | 101 (2.5 % of reads) | 0.39 / 0.41 | 52 / 64 | 311 / 309 | 0 |
| slow | 8 | 0.49 / 0.49 | 28 / 28 | 2352 / 2352 | 0 |
| micro adjust | 64 | 0.31 / 0.32 | 35 / 44 | 268 / 262 | 0 |
| stop-go | 12 | 0.27 / 0.28 | 28 / 29 | 1304 / 1293 | 0 |

The cost is at most ~2.5 % more SPI reads and ~2 % more radio frames (crawl, micro adjust: counts that go out a slot earlier, not new data:
the same counts delivered); the lock is the same (ages, write rate); nothing failed. **Closed: keep as is.**

**3. The phase at the onset** (the raw edges: the first fall's place after the grid's last read): uniform over 0..250 us (10..17 per 25 us
bin of 120) -- the phase is gone at every pause tested (0.6..3.6 s). With the slot model (a read >= 26 us before a slot makes it): edge ->
slot mean 106.9 / p90 161 us with the onset read, 149.6 / 257 for the regular read from the same edges; a held phase (one frame end at
slot - 44) would give 86 mean / 128 max. So holding the phase is worth ~21 us mean on the first count only (read 2 on: the jump), and plan/75
Next 4 showed the clock's wander spreads it by 0.5 s anyway. **Closed: not worth the restart risk.**

**4. The lock's writes at the onset:** P is held at rest (fl_phold), so no write was running at any of the 120 first edges (the edge never
waited for one). In motion they are 0.27..0.49 a read here. The P 64 level (plan/75 Next 2) would cut those ~7x; nothing measured shows
a cost from them (latency, glitches, restarts all 0 / equal). **Closed unless power is measured** (each write holds level 3 ~13 us).
