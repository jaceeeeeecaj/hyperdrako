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

## Bursts of one-slot waits, ~72 ms apart — V seen, cause V: lost frames on the one channel

* Bursts lasting ~1..1.5 s in which a motion report waits one slot (sometimes two to four) every 64..80 ms (16 ms windows: ~72 ms). They come and
  go (one capture 96 windows over 100 us, the next 2), with and without --status-yield, not affected by the polls. Not a status chunk (H: the
  yield would move it). Next: an event capture triggered in a burst, with each frame's type traced (the keep-alive / listen frames of
  slot_boundary's mode 1 are a candidate, H).
* Resolved (2026-12-02, TR_TX, `mouse_trace --wait-resend`, work/tx_kinds.py): every motion wait over 100 us in 4 triggered captures had only
  resends in its slots (18 resends; one wait 1.39 ms behind 11). All frames on channel 78; the mouse's hop table (0x2300B3A0) is 78 x 5, the
  receiver's chanset default (src/dongle.py channels=(2478,)): a busy 2478 MHz cannot be escaped. Options: a quieter single channel
  (`ko1 link channels`, live, no reflash) or real hopping.

## The sensor's frame clock — U (the MOTION-edge method does not measure it)

* Which script runs: 0x2300BD2B = 4 (Hyper), 0x2300BD2A = 1 (mode_b), in wired and in `link wireless` alike (read 2026-12-02; the
  profile's "hyper" flag read off). V.
* The frame registers in that state, read through the sensor thread (`ko1 cfg --via wired peek 0x07:0x42`, lod's register read): with
  fps-fixed=16k-b, 06:53 = 06:62 = 1, 06:6D/6E = 0x8F/0x70, 07:42 = 50: the preset is in effect (62.5 us nominal). V.
* work/sensor_clock.py folds the MOTION edges for a period. Retracted: its 13.3k (75.0 us), 16k (60.9 us) and 16k-b (61.0 us) results.
  The edges come at fixed delays after our read (43-44, 68-69, 112-113, 138 us, the same in every capture), not on a grid that drifts
  against the reads, so the fold finds a period that lines up those clusters (16k and 16k-b gave the same number). V.
* So the sensor's MOTION timing is tied to our burst read: it restarts / aligns its frame on the read, or MOTION is not a frame marker.
  H either way. Next: an independent clock (a frame counter register, if this sensor has one, read twice seconds apart through the same
  register read), or change the read period by a known step and see whether the edge delays move with it.
* 16k-b (src/sensor_values.json) stays: it is applied as set; whether it changes anything for the chain is not shown.
* No frame counter (work/sensor_regs.py, 2026-12-02): two sweeps of pages 0..0x1F (page 0's motion registers skipped) and 25 timed samples
  of every changing register: all are analog / image values (noise around a level, or jumps with the image; 0x0B / 0x0C still when the
  mouse is), none counts with time. V for pages 0..0x1F through lod's register read.
* For the edges being tied to the read: the floor of "edge after read" is ~43 us with 13.3k-b (75 us frames) and with 16k-b (62.5 us), and
  the clusters are 25 us apart in both: not the frame set in 07:42. H: MOTION is paced by an internal 25 us step, not by the frame.
* The read period changed by a known step (2026-12-02, wireless, 16k-b, real motion): reads every 500 us (2 kHz) and 250 us (4 kHz) give the
  same "edge after read" peaks, 40-49 us (33 / 62 edges) and 65-74 us (29 / 43), and at 2 kHz almost nothing after ~170 us. A free-running
  frame would spread the edges evenly over the first frame after each read. So the sensor's MOTION timing is set by our read: it starts or
  aligns its frame on the burst read (H, strong; no datasheet). The sensor -> read link is in step by the sensor itself; the per-read count
  alternation at slow speed is the sensor's fractional carry (1, 2, 1, 2), not a frame beat.

## The receiver PLL at movement starts (2026-12-02) — V

Synthetic pulses 25 ms apart (`e2e_age.py --period 100`, past the PLL's 20 ms pause: it restarts its lock at every pulse), 30 captures each,
PLL on and off live (`ko1 cfg --via receiver pll --on/--off`); work/pause_starts.py.

| | PLL on | PLL off |
|---|---|---|
| age median / p90 | 115.9 / 116.5 us | 209.0 / 224.0 us |
| age min .. max | 110.9 .. 240.9 (1 of 38 missed its poll) | 168.6 .. 227.3 |
| read -> frame | 104.6 (99.8 .. 113.9) | 99.8 (86.2 .. 105.6) |
| armed -> taken | 6.8 (4.9 .. 122.8) | 105.2 (63.1 .. 124.1) |
| read intervals, 8 reads after a pulse, p1 .. p99 | 245.4 .. 255.5 | 244.2 .. 257.1 |
| of those off by more than 3 us | 9 of 284, no position favoured | 10 of 264 |
| grid corrections | 17 PLL steps, all 1 us | none |

* The feared 8 us lock-in steps do not happen: after 25 ms the error is small, the restart locks with 1 us steps. Movement starts get no
  extra sampling jitter from the PLL (same as off).
* The real effect: the first frame after a pause arrives later and wider (read -> frame 104.6 median, up to 113.9; continuous motion 101,
  up to 106) and target 115 leaves ~5..7 us between the arm and the poll: one report in 38 missed its poll (+125 us). H: the mouse's idle
  slot logic (slot_timer's B39C / B39D skip) delays the first frame after a pause. Next: target 110 (age +5 us, margin ~10 us), or send the
  first frame after a pause without the idle wait.
* Cause found (traces on both sides): the mouse sends the first frame after a pause exactly as in steady motion (read -> transmit 53.7 us
  either way, the radio's events at the same times). The receiver ran its PLL (error, step, ACK payload) between the radio's END and the
  frame's dispatch: 14.75 us without a step, ~20 with one, and after a pause it steps in 35 % of frames (8 % steady). Not the mouse's idle
  slots (that guess was wrong).
* Fixed in the receiver (869093d): pl_frame runs after the frame's dispatch; its step is parked and goes out with the next frame's ACK.
  Same pause test, target 115, new receiver: END -> dispatch 14.3 us (12.3 .. 16.7; was 18.3, up to 26.7), read -> frame 100.9 (97.1 .. 102.4;
  was 104.6, up to 113.9), armed -> taken 9.9 (8.6 .. 13.2; was 6.8, down to 4.9), age 115.7 us (111.4 .. 116.6), no poll missed in 36 (was
  1 in 38). Target 110 (old receiver) also had no miss, at +5 us of age (120.4); not needed now.

## Single channels compared (2026-12-02 evening, work/chan_compare.py, the receiver's linkstat counters, 30 s each, synthetic motion at 4 kHz)

| MHz | good frames / s above the 4000 reports | CRC errors / s | RSSI of good frames |
|---|---|---|---|
| 2456 | 19.4 | 1.15 | -38.9 dBm |
| 2478 (the built-in) | 20.6 | 0.03 | -36.5 dBm |
| 2474 | 20.9 | 0.79 | -39.7 dBm |
| 2428 | 20.5 | 1.71 | -40.7 dBm |
| 2450 | 23.9 | 2.77 | -39.9 dBm |
| 2444 | 21.6 | 5.41 | -40.4 dBm |
| 2404 | 26.1 | 0.99 | -39.3 dBm |
| 2414 | 36.0 | 1.09 | -39.9 dBm |

* A quiet evening: the ~20 / s above the report rate on every channel is a floor (H: the non-motion frames: status, buttons), not losses;
  2478 has the fewest CRC errors and the strongest signal. No channel is better than 2478 now; the bursts were not happening.
* A single channel cannot escape a burst when it comes. The resend path hops (slot_timer: hop_step before a resend), so with distinct
  channels in the table a lost frame's resend goes out on another frequency at once (H: the 11-resend wait would become 1..2). The slot
  timing does not change with the channel.
* Why one channel (the user, 2026-12-02): stock's wireless hopping was horrible, a fixed channel better. H for why: its hops are
  event-driven (the mouse steps its table on its own idle / resend slots, the receiver on its own count); a frame received but its ACK
  lost makes the two count differently, they part, and the link falls back to search: outages. Kept: fixed 2478 is the default. If an
  escape is wanted later: hops by the shared slot count (in every frame header: cannot desync) over measured-good channels, or a fallback
  channel only after a long run of losses; first measure stock's hopping with TR_TX / linkstat / the age gauge to confirm the desync.


## --slot16: the slot and read timers at 16 MHz (2026-12-03)

* Why: the receiver's PLL steps the mouse's slot grid in whole microseconds (0xAB + signed us), and the phase lock moves the read by a
  whole microsecond (1 tick of TIMER130 at 1 MHz). ~17 ppm of clock offset meant ~17 one-microsecond corrections a second, each one a
  report interval 1 us long or short. At 16 MHz a correction is 62.5 ns.
* Mouse (`ko1 install mouse --from-source --pll --slot16`, MOD_SLOT16, fw/motion/timeunit.h SU()):
  - TIMER020 (slot) PRESCALER 5 -> 1 (32 MHz / 2), a byte patch of stock's slot timer init (0x0E071E76); every slot time in fw/motion in
    ticks (SU(): link_start, send_now, slot_boundary, grid_tail, grid_shift, grid_fine, the TMR() sites). 16-bit BITMODE stays: 1 ms is
    16000 ticks.
  - TIMER130 (read) PRESCALER 4 -> 0 (16 MHz) and its start's CC0 1000 -> 16000, a byte patch of stock's read timer start (0x0E06C190);
    set-period is fw/motion's rd_period (stock 0x0E06C240 in ticks; only rate_apply called it, so stock's is unlinked).
  - pl_step works in ticks (PL_LEAD, PL_DB, PL_JUMP, PL_STEP scaled; the anchor's drift step is one tick); TR_PLOCK stays in us.
  - onset.c's ON_GUARD and ON_BUSY_MAX scaled. Settings page 7 reports the read timer raw (ticks).
  - The connect message's capability byte 0xC6 (0xC5 without --slot16); the fine step 0xAC + signed ticks (grid_fine16).
  - Not with eager-wake / click-irq (they time the read timer in us): the build refuses.
* Receiver (fw/dongle/pll.c, always built in with --pll): capability 0xC6 -> fine mode: a step of half the filtered error in ticks (at most
  1 us locked, 8 us acquiring), dead band 8 ticks (0.5 us), code 0xAC. A 0xC5 mouse gets 0xAB steps as before.
* Simulator (out/chain2.py): the timers' tick from PRESCALER (slot 32 MHz, read 16 MHz base). Fixed on the way: the IT-block guard covered
  only stock's RAM-code block (to 0x23003824), our RAM code past it was unguarded: a preemption inside pl_step's `ite` ran both arms
  (v = e = 0: the read timer's period 0, reads stopped) -- an emulator artifact, in every build, seen first with --slot16 at 500 ppm.
* Chain sim, 60 ms, 500 ppm (tests/test_usbdirect.py test_pll_fine_steps_with_slot16): locked by 20 ms, after it the frame error
  0.625 .. 0.94 us (0.31 us spread; with 1 us steps 0.875 .. 2.0, 1.1 us), every report delivered, the read period 2000 +-1 tick.
* Start-up path: yes (the slot timer's and the read timer's set-up run from boot); a prescaler / compare value cannot fault, but it was
  not run on an emulated boot. The receiver's change is in the connect path only.
