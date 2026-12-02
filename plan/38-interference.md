# 38 — what gets in the way of motion (2026-12-02)

Measured on the mouse (source build, --trace, radio, synthetic motion at 4 kHz), with the sampler (work/mouse_trace.py --sampler: one record per
64 reads) and event captures. V = measured, H = inferred, U = unknown.

## The link-quality report every 2.048 s — V, fixed by --status-yield

* Stock's 1.024 ms tick (0x0E06BFFC) sends status 25 (link quality %, 0x2300B395) every 2000 ticks, over the radio as two chunks (queue 4).
* frame_build sends a pending chunk before queued motion: every 2.048 s one motion report waits one or two extra slots (141 / 269 us
  instead of ~19 us). Counts are kept: the next entry carries them (63 puts in a 64-read window).
* `ko1 install mouse --from-source ... --status-yield` (MOD_YIELD): motion and buttons first, a chunk waits at most 16 slots. On the mouse the
  2.048 s pattern is gone (4 captures). Its first version tested the queues with q_count, which reads a full depth-1 queue as 0, and made
  things worse; it now tests their not-empty flags (tests/test_motion_c.py::test_status_yield covers depth 1).

## Read-interval jumps of 10..50 us — V, the measurement's own

* Every phase-lock jump in 120 event captures was the first read after the capture was armed; the sampler's jumps vanish without its
  progress polls (1 in 1536 windows, at the arm, against 24 with polls). In --usb-isr-debug builds a host request runs in the USB interrupt,
  above the reads. Normal use (no requests, the USB interrupt at stock's level): none.
* Use `mouse_trace.py --sampler --no-poll` for clean timing.
* TR_GRID (the dongle's 0xAA shift, the PLL's 0xAB step, the period put back): 60 captures saw only PLL steps of 0 / +1 us.

## Bursts of one-slot waits, ~72 ms apart — V seen, cause U

* Bursts lasting ~1..1.5 s in which a motion report waits one slot (sometimes two to four) every 64..80 ms (16 ms windows: ~72 ms). They come and
  go (one capture 96 windows over 100 us, the next 2), with and without --status-yield, not affected by the polls. Not a status chunk (H: the
  yield would move it). Next: an event capture triggered in a burst, with each frame's type traced (the keep-alive / listen frames of
  slot_boundary's mode 1 are a candidate, H).

## The sensor's frame clock — U, tool ready

* The trace build records every MOTION edge; with real motion they sit on the sensor's frame grid. work/sensor_clock.py folds them: frame
  period, ppm, the edge's delay after the read, the beat. Needs a hand on the mouse (synthetic motion does not reach the sensor):
  `python3 work/mouse_trace.py --via wired --captures 20 --json run.json` while moving it, then `python3 work/sensor_clock.py run.json`.
