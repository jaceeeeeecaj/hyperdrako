# plan/78 — The testers' "worst gap" / "stutters" on alpha.9: the onset read's double report (2026-12-17)

V = verified on the rig, H = hypothesis.

## The report

* The community's report-interval tester (Windows Raw Input; screenshots from the user): alpha.5 (mouse + receiver) 9.9 / 10, worst gap
  0.505 ms, 3 stutters, on-target 94 %; alpha.9 (a user's run) 9.8 / 10, worst gap 0.947 ms, 18 stutters, longest delivery gap 3.13 ms,
  "17 late (a burst followed)".
* The tester's classes: a gap is "slow movement" (nothing to send) unless a burst follows it; then it is "late". Worst gap = the longest late
  one. work/tester_metrics.py computes the same from a host capture (gap > 1.5 T, a burst < 0.5 T within the next two reports).
* Also reported: 1..2 s dropouts with the frame lock; "0.5 s of reports grouped up" even without it (the device at the time still ran the
  onset-read build: its manifest said `--onset-read`).

## Measured (V; servo, 6400 DPI, 4 kHz, radio with the cable port off, 90 s fast / medium sweeps; work/stall_hunt.py)

| build (alpha.5 receiver) | late / 10k | worst late, ms | on-target % |
|---|---|---|---|
| alpha.5 mouse | 85 / 10 | 1.50 / 0.67 | 94.6 / 97.8 |
| alpha.9, onset read on | 15 / 15 | **2.88 / 2.63** | 96.5 / 97.9 |
| alpha.9, onset read off | 11 / 11 | 0.63 / 0.50 | 96.4 / 97.7 |
| alpha.9 + on_regrid | 10 / 11 | 1.25 / 0.88 | 97.0 / 98.3 |

* The long late gaps on the onset build are pauses in slow motion followed by two reports < 125 us apart (2 counts in all): the onset's
  extra read runs off the read grid at the MOTION edge, its report goes out on the next slot, and the grid's own read follows < 1 slot later.
  Nothing is held back; the pause is read as a late report because a burst follows.
* Steady motion was never the problem: 90 s sweeps, 0 gaps > 8 ms on any build; continuous / stop-go / 3..8 s rests all clean; counters
  (pl_lateapply, rt_miss, pm_rs, sb_*) 0.

## The fix (fw/motion/mouse_motion.c on_regrid; builds with the onset read, without the frame lock or the hardware read start)

The extra read becomes the grid's read: the read timer (TIMER130) restarts at it with CC0 = x + base, x = the time to the ideal read point
(frame build CC6 - the lead) of the slot this read's report catches, base = the read period in whole slots; pl_set takes the value so
pl_step does not see a new nominal. The reports then go out exactly a read period apart and the phase lock finds no error. A compare that
landed before the restart: the grid's own read (read_tick) instead. `on_nogrid` (SWD) = 1: the old behaviour; `on_rg`: the restarts.

* A plain TASKS_CLEAR (first try) left the phase anywhere; the lock's pull-back crossed a slot: 246 / 124 us pairs again (worst 2.6 ms).
* Same binary, beta.5 receiver, 60 s fast sweeps x 2 per arm: regrid 12.6 / 9.9 late per 10k, worst 1.26 / 2.63 ms; off 15.0 / 13.8,
  2.89 / 2.88 ms. What is left at > 1 ms: a report one slot late two reports on (radio slot slips), a retransmission (4.1 ms, 99 counts):
  on every build.
* Onset latency unchanged (onset_shape.py --var on_nogrid, 64 shuffled trials): first read 7..11 us, reads 2..6 9..30 us in both arms.

## Not with the frame lock (V, open)

* The lock times MOTION edges (fl_t) and its P-write guard on the read timer, in ticks after the read, modulo the frame. The restart moves
  that origin; the onset's own edge was captured before it.
* With the regrid on the lock build: frame stops (the sensor's ~2.5 s reset, pm_rs) 2 in 10 min of servo flicks (`loop 85 95 50 0`) vs
  0 in 10 min with on_nogrid = 1, interleaved 2 min blocks; 1 in an 8 min mixed soak. Without it: 0 in 20 min (10 mixed, 10 flicks).
  The released lock build's 1..2 s dropouts are this mechanism (a P write near a frame end), just rarer: not reproduced in those 20 min.
* Moving fl_t with the restart (fl_t = (fl_t - c) mod rd) **crashed the mouse** within a minute of servo motion, twice in a row each time
  (fault record: BusFault, PRECISERR, BFAR 0xB774, PC in sys_dlist_remove from unready_thread, ~3.9 s after boot -> the bootloader;
  reproduced on a reflash; the regrid build without it ran the same sequence clean). Mechanism not found (H: the lock's jump / guard
  driven by the moved edge -> frame stops -> the sensor thread's restart, whose init retry sleeps under its irq lock).
* So `--frame-lock` builds are unchanged (byte-identical to alpha.9's image). Next for the lock: re-time the lock's state at the regrid
  properly (fl_t, the jump's reference read, the guard) or move the onset's report rather than the grid; and a restart timestamp in pm_rs.

## Tools

work/stall_hunt.py, work/tester_metrics.py, work/fl_soak.py (--pats), onset_shape.py --var. Data: out/rig/stall_hunt.jsonl,
stall_raw_*.json (ab_a5_*, ab_a9on_rx5_*, ab_a9noon_rx5_*, ab_a9rg2_rx5_*, ab_a9flrg2_rx5_*, ab_a9flnogrid_*, final_*), fl_soak_*.json.
