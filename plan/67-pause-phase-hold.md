# plan/67 -- holding the frame phase through pauses with 0x01:53 (design, 2026-12-14)

Status: design. No code yet. Hot-path tier (plan/55): it runs in the SPI-end interrupt, so it's one release's single hot-path change, behind
its own gate, off by default.

## Why
The frame lock steers the sensor's frames from MOTION edges, and there are none while the mouse is still. The flywheel (v11: the learned
rate's long average, fl_ravg) holds the phase about 1 s at best. The frame clock moves ~3 % over hours (plan/66: 1.2189 vs 1.24888 us a P
step), and a few tenths of a percent within minutes. After a longer pause the first motion starts out of phase; the lock re-locks in ~6..8 ms.
The goal: the first motion after any pause starts in phase.

## The observable (V, plan/66)
* Sensor register 0x01:53 takes a new value once per frame. The change comes 45..48 us after the flash centroid, fixed in time rather than a
  fraction of the frame. Across runs, one P's change phase is pinned to within 0.2..0.3 us. SQUAL (0x00:07) changes ~2.2 us later.
* So per frame there's one instant, frame-locked, readable over SPI alone: no MOTION edge, no light.
* Read rules (V, plan/66): from the read chain's own slot only (the SPI-end interrupt, the burst done and decoded, the bus taken with
  SPI_TAKE, polled transfers, 421's END pend cleared before the bus is given back: sl_probe's pattern). Never from a thread without
  0x2300A8F4, never from the tail (a lost END deadlocks the sensor worker).
* Not to repeat: option B's (2026-12-10) premise "~23..27 us after the flash start" came from a capture with read coupling; the change is
  ~47 us after the flash centroid.

## Measured for the design (V, 2026-12-14, v11zb)
* **The only per-frame register found is 0x01:53.** On a still image, in bank 0: SQUAL (0x07) repeats in ~10 % of frames; 0x08 and 0x0A
  change only now and then; 0x09, 0x0B and 0x0C not at all (3 runs each, ~110 frames, out/rig/reg_00*_vs_light.json). So every probe pays
  two bank writes.
* **The slot's transfers, timed by their chip-select falls** (sl_probe, SPILOG flags bit 2, 17 probes): the slot starts 20.6..21.2 us after
  the read's fall. Bank write 12.8 us, the 0x53 read 18..19.7 us, each fall to the next. That's polled global-domain accesses (~1 us each,
  START / END poll / clear / STOP) plus fl_wr's ~5 us tSWW wait, not the SPI clock. The sensor's own minimum is ~4 us a read.

## The detector: one comparison, the sign over the whole frame
Two reads of 0x01:53 at t1 - L and t1 (t1 is the reference phase, any of the read's three instances of it). The value changes exactly once
per frame, so:
* the two values differ: the change is in (t1 - L, t1], so it comes early (e in (-L, 0]);
* the same: it comes late (e in (0, F - L)).

For any L in roughly [one read, F - 8 us], the loop "late -> shorten, early -> lengthen" has one stable point, the change at t1. The other
boundary (t1 - L) repels. So there's no window to search or widen and no "lost" state: from anywhere in the frame it walks to the lock.
* **Acquire (E_ref):** the same primitive, t1 halving the interval each probe (83 -> 41 -> 21 -> 10 -> 5 -> 2.6 -> 1.3 us: 7 probes, one per
  read, ~2 ms) at the start of a pause. The frames are still in phase from the motion before: the found t1 is E_ref.
* **Track:** one probe every N reads (N = 4..8: the learned rate leaves a slow residual drift only); each probe's sign steps P by one (as a
  MOTION edge's sign does) and nudges fl_r by FL_KI. The limit cycle is one P step's phase move (nf x 1.22 us a read while it's held).
* The two reads' own latch point inside a transfer is the same for both and for the acquisition, so it cancels.

## Mechanism
**A. In the slot (fl_apply, before its early return; sl_probe's pattern; the first version).** Bus taken, bank 1, read at t1 - L, read at
t1, bank 0, the burst's TX bytes, pointers and END pend restored, the bus given. t1 is the instance of E_ref that fits (the first read no
earlier than the bank write's end).
* Length: ~13 + L + 19 + 13 us, and it ends at t1 + ~32 us. With L = 20 and the instance after ~54 us: it ends 86..170 us after the read,
  i.e. a level-3 interrupt of 65..150 us on 1 read in N, in pauses only. It finishes >= 44 us before the next read (bounded: rd - 700 ticks).
  What it delays: the tail (level 4: fl_decide, ck_tail, the wheel) on probe reads. latrec measures it.
* Cheaper transfers first (no STOP after END, the TX bytes and pointers written once, the tSWW wait only where a write is followed by
  another transfer): H ~40 % off. Measured the same way (chip-select falls).

**B. Scheduled (if A's tail delay matters).** TIMER130 CC4 compare at t1 - L - margin on the read timer's own vector (418), the bank held
between two interrupts is not allowed (the worker thread could run in between and find bank 1), so B is one interrupt doing the same
sequence, without the busy wait before it. CC4/CC5 aren't used by our code (CC0 the read, CC1/CC2 captures, CC3 RDLAT): H, check on the
device. Cost: read_isr's entry has to tell CC4 from CC0 on every read (one global-domain load, ~1 us): a hot-path change of its own.

## The loop
* **Pause:** no MOTION edge for FL_PSETTLE reads (8, 2 ms), the lock on, not lab, 'Q' mode bit (new) set.
* **Acquire**, then **track**, as above. A probe refused (bus, worker flag, bank) is skipped, not waited for.
* **Leave:** the first MOTION edge. The edges take over; E_ref is dropped and taken anew at the next pause.

## Gates and failure paths (plan/53)
* One owner each: E_ref, the probe counters and the pause state belong to fl_apply's probe (level 3). fl_decide (the tail) only reads
  them.
* The bus: SPI_TAKE only. Not with R8(0x2300AAC7) (a burst), a_load(0x2300A8F4) == 1 (a worker command), paw_bank != 0 (a thread's bank
  sequence), !R8(0x2300AAC8) (the SPI off). A refused probe is counted and retried at the next read; it isn't waited for.
* Hardware start: hs_release() first if a burst armed in hardware could reach the probe's end (as fl_apply's writes do).
* Lab (fl_lab): no probe.
* The P writes: in the same slot. Write first, then probe. A write changes the frame it lands in by half the step (plan/66 sweep 2), so a
  probe's t1 is moved by that half step on a write read, or the probe skipped there.
* The sensor's own commands (DPI, performance mode) shift the frames: the worker flag drops the probe; on the next probe after a worker
  command, re-acquire (counted).

## Proof before the mouse
1. Emulated (out/chain2.py): the probe's transfers never overlap a burst (spi_overlap 0), the END pend never leaks into a decode, its run time
   bounded, the next read untouched; mutation checks (no pend clear, no flag check).
2. tests/: gate off = byte-identical to v11 (plan/55 T6); the probe's state reset at every MOTION edge.
3. Start-up path: none (fl_apply runs only with the lock on, after the link is up). State it with the flash.

## Validation on the mouse
1. **Bench, light probe under the sensor (mouse still, no servo).** A debug op sets E_ref directly: "hold this phase". Then the Teensy times
   flash-to-read over 10 minutes. Flywheel only (v11) vs the probe. Perturbation: the lab writes one off-P step; time to recover.
2. **Servo, probe out.** Pauses of 0.5 / 2 / 10 / 60 s between sweeps. The onset recorder (fl_olog) gives the phase error at the first
   motion: v11 vs the probe, plus the multi-boot run and a freeze count.
3. **latrec:** the tail's start and the SPI end's run time with the probe, against v11.

## Still to measure
* E while locked in motion: where the change falls after the read. With A it fixes the probe's length (its end at t1 + 32 us). It needs
  motion: the servo with the probe out, or sl_probe's log during motion (SPILOG flags bit 2 logs 0x01:53 every 32nd read with its time
  after the read; only the value changes, so a bracket needs many reads).
* ~~The cheaper transfers' timing~~ measured (below).

## The cheaper transfers (V, 2026-12-14, v11zc / v11zd; sl_probe with SPILOG flags 4 + 16)
fx_wr / fx_rd (fw/motion/mouse_motion.c): no STOP after END, no read-back of the END clear, the sensor's gaps (tSWW 5, tSRAD 2, tSRR 2 us)
counted in core cycles instead of register reads. The cycle loop measured ~6 cycles an iteration (sized for 2 it waited 3x as long: bank
write 18.6, read 22.2 us), now 64 iterations a us.
* Bank write 12.9 us (slow path 12.8), read 16.8 us (~19): ~5.5 us a 1-byte transfer stays (pointer writes, START, END polls through the
  global domain), not our code's waste.
* The values are right: two reads back to back agree in 79 % of 1299 probes at 16.8 us apart (one change in 81.5 us predicts 79 %),
  73 % at 22.2 us (predicts 73 %); one 0xFF in 2598 reads.
* For the pause probe the transfer length hardly matters: its length is the wait for t1. Kept as the probe's transfer code.

## E while locked in motion (V, 2026-12-14, v11zm, wireless, servo; the frame 83.34 us during the run)
sl_probe in fast mode (two reads of 0x01:53 16.8 us apart) on every 8th read, its start stepped 0..84 us; 271 pairs over 0.54 s of motion.
The share of pairs whose two values differ, against the first read's start after the read: ~0..12 % for starts 36..92 us, **50..82 % for
starts 96..120 us**, then 17..25 % to 128 us. So **the change comes ~113..117 us after the read** (and, a frame either side, ~31..34 and
~197..200 us). The first instance is ~2 us before the probe's first possible read (the slot at ~21 us + the bank write 12.9 us); the usable
one is ~115 us: mechanism A busy-waits to it and ends ~150 us after the read (~130 us in the interrupt on 1 read in N, pauses only); B (a
compare just before it) ~45 us.
* Every read in fast mode broke the lock (the logger's still flag stays set in link mode: 45..130 us per read before fl_apply's writes;
  the probe's pairs came out flat ~18 % changed, i.e. unlocked). Every 8th read: locked, data age mean 27.6 us (vs ~20 without it).

## What the phase does in a pause (V, 2026-12-14; the LED_P tap, work/pause_curve.py, out/rig/pause_curve_1.json)
The LED_P tap (sensor pin 15 -> 10 uF -> S8050 common emitter -> Teensy pin 14; work/sensor_lab.py SL_SIG=led, work/led_lock.py): each
~17 ms window's frame phase (mod read / 3, ~190 frames, the SPI humps masked: +-1..2 us for the window mean). 3 trials: servo 3 s, stop, 5 s.
* **Already 15..28 us off at the stop** (the deceleration: the edges thin out and the lock steers on them).
* **Then 60..80 us / s of drift, direction differing trial to trial** (+, -, both ways): a wander on a slow trend, not one rate error.
  Past +-20 us within ~0.2..0.4 s; anywhere in the frame by ~1 s.
* The flywheel steps P on ~every second read throughout (37..40 writes per 68 reads): the base ~1/2 step off the clock that boot.
* Caveat: windows 0.33 s apart (the Teensy's transfer); steps near 40 us between windows border on the unwrap's limit beyond ~0.5 s.
So: the flywheel holds ~0.2..0.3 s at best; longer pauses need a phase reference (the 0x01:53 probe above). First fix: freeze the rate
and the target when MOTION edges thin out (the deceleration), so the pause starts in phase.
* Correction (same day): the "15..28 us off at the stop" was the servo helper's ~0.8 s delay. Across the stop itself (one capture, the
  servo stopped in it): the phase holds within ~+-10 us for the first ~45 ms. With the stop timed right (pause_curve_512 / _4096.json, 8 s
  of motion first): +1..+7 us at the stop.
* **The pause phase wanders, it doesn't ramp**: +-20..40 us between windows 0.33 s apart, back and forth (e.g. -50 -> -8 -> +17 within a
  second). The flywheel's rate average over 512 or 4096 decisions makes no difference: not the rate estimate but the sensor's clock
  wandering (the same oscillator that moved ~3 % over hours, here at sub-second scale). An open-loop flywheel holds ~0.2..0.3 s; beyond
  that only a phase reference in the pause (the 0x01:53 probe) can hold it.

## The pause probe holds the phase (V, 2026-12-14; builds/hs/mouse_pp_v4.*, KO1_FL_PPROBE=1, 'Z' 10 every 4 reads, L 20 us)
pp_slot: 0x01:53 read at ref - 20 us and at ref (fx_rd, bank 1, in the SPI-end slot, pauses only); the correction is one step into the
flywheel's accumulator (fl_acc), executed by fl_ffw. (v1 nudged fl_ravg 1/128 step a probe -> the rate ran to its cap; v2/v3 wrote
fl_want, colliding with the flywheel's own excursion: 22 % early = random.) v4: 55..61 % early with the mouse still (bang-bang at work).
Pause curves (LED tap, 8 s motion, stop, 4 s), phase vs the motion phase:
* probe off: wanders to -88..-137 us by ~2-4 s (out/rig/pause_curve_pp4_off.json).
* probe on, ref 115 us: flat to +-2 us, but at a constant -11..-18 us (pause_curve_pp4_on.json).
* **probe on, ref 128 us: within +-2..3 us of the motion phase for 4 s (one trial +-7)** (pause_curve_pp4_ref128.json). Default now 128.
Open: the cost (probe every 4th read in pauses: ~130 us in the level-3 slot -- the tail (click release, wheel) delayed on those reads;
measure with latrec); the probe also runs in the servo's turnarounds (>= 8 reads without an edge); acquisition when a pause starts far
off (the bang-bang walks there at ~3.7 us per probe); ref per sensor / boot (the change's place vs the lock target could depend on P).

## Idle lock: calibration without motion from power-on (V, 2026-12-14, builds pp_v8..v15)
Why: the motion calibration (MOTION-edge drift, 96 samples) starts only at the first motion -- the first ~0.1..0.4 s after power-on unlocked
-- and its mean was ruled by tails (sd 40..170 ticks, wrap outliers): 66.5 then 68.2 on one boot, the lock never acquired. Now (KO1_FL_PPROBE,
on from boot; 'Z' 10 [9] 255 = off):
* ACQUIRE (P held still): each probe scans a frame for the 0x01:53 change (a throwaway read after the bank switch -- the first is stale;
  a change confirmed by the next read; the start dithered 0..17 us), the change's move between consecutive probes (<= 4 reads: wider pairs
  wrapped) / k = the drift a read; the trimmed mean of 32 -> the base and the rate's fraction; outside nominal +-2 units: rejected (a bad
  measurement would let the tracking lock to a harmonic: a one-frame slip per probe looks in phase).
* TRACK: the bang-bang probe (phase step into fl_acc + 1/1024 frequency nudges; the base at +-3/4); lost (re-acquire) when the rate pins,
  the base leaves acquired +-1, or the early share leaves 35..65 % over 256 probes. Calibrated after 512 stable probes.
* The probe in the SPI-end slot (v4's context). A level-5 interrupt of its own (v5..v10, to keep its busy-wait off the tail) broke stock's
  driver on several boots (preempted mid-sequence: bad bursts, the restart never completing, A8F4 stuck). Instead, on a probe read the slot
  runs the click core's step and the wheel first, so nothing in the tail waits behind it. Not on a read whose burst has motion, nor once a
  MOTION edge came after it was due (the first motion's report path untouched).
* The motion calibration (fallback, probe off): the median of the per-read drifts.
Result, 8 power-on boots (6 s still, then the first servo burst; work/boot_lock.py): idle acquisition clean on 6 (P 68.09..68.30, ~40 scans,
~0.15 s), struggling on 2 (116 / 395 rejected); the first motion locked on 5 (data age 19..22 / 23..31 us). Open: (1) the acquisition's
precision on some boots (a fine pass); (2) the motion loop losing the lock at the takeover after a good idle lock (boot 7: idle tracking
balanced at 68.09, both bursts unlocked) -- the old per-boot bimodality of the motion loop, now isolated.

## The plan/69 review acted on (V, 2026-12-14, builds hc_v1..2, pll2_v1..v7; KO1_FL_PLL2=1)
* **MOTION captured in hardware** (KO1_FL_HWCAP; on in PLL2): GPIOTE130 IN -> DPPIC130 ch 3 -> the vendor's PPIB bridge -> DPPIC134 ch 3 ->
  TIMER132 CC[4] (stock's 1 MHz timer, 100 us period; both channels the radio core's, unused). Works on every boot, no capture missed.
  The software capture's lateness: p50 3, p90 4..5, p99 13..14 us, by phase: edges 64..88 us after the read 17..40 us late (something
  masks level 2 there), the loop's edges (216..240) 3..5 us with rare 50..99 us spikes. The review's "20 us poisoning" is overstated at the
  operating point, but the capture removes it for free.
* **The motion loop as a PI + first-order sigma-delta** (MOD_FLPLL): rate form (each read the modulator takes rate + kp x e, P = base +-1 by
  rounding), kp 0.25 / read, ki = kp^2/4 (~1/250 of the old kick), no deadband / earliest-of-4 / forced return read; the base follows the
  rate at +-3/4. On boots where the sensor's frame follows P: **first motion locked on every such boot, data age mean 17.9..18.6 us,
  p90 21.9..25 us** (old loop's good boots: 19..22 / 23..31).
* Idle: the acquisition now accepts two consistent results anywhere in base +-4 (one boot read 70.2 sixteen times -- outside the old
  nominal +-2 window); bang-bang tracking with a gear-shifted frequency step, slip window 25..75 %. A scan-meter tracking (the change's
  time in a +-28 us window into the same PI) is in the code, off (pp_scanmode): its readings jumped ~30 us between scans unexplained.
* **The remaining failures are the sensor, not the loop**: on ~3 of 10 power-on boots (and after 2 of 3 lock-off switches) the frame runs
  ~90..95 us whatever P is (P 64..71 written, Teensy frame 90.7..95.0; MOTION edges scattered). The 246 registers stock's init writes are
  identical on good and bad boots; shutter (0x0B/0x0C) not longer (slightly shorter); the image a little darker. With the lab writing P
  through stock's path the frame follows P linearly (P 60..75: 72.9..91.2 us) with no hysteresis, and a lock-off without the long state
  also gave 81.4 us at P 67. So an intermittent sensor mode (the datasheet's "self-adjusting variable frame rate"?) lengthens the frame
  beyond P on some boots; open: what enters / leaves it (work/bad_boot.py, state_regs.py, p_sweep_state.py).
* **Isolated (V, same day, 10 power-on boots each, work/iso_boots.py):** the lock never started (KO1_FL_NOAUTO): 10 / 10 normal (81.5..81.8 us
  at P 67); the lock with the idle probe off from boot (KO1_FL_PPOFF): **10 / 10 locked, all 20 bursts data age mean 17.6..19.8, p90
  20.7..26.3 us**, the first motion after 6 s still included (the motion calibration + the PI pull it in); the lock + probe (v7): ~3 / 10
  long-frame. **The idle probe's bank-1 visits (0x01:53 reads, its 0x7F switches) put the sensor into the long-frame state** -- not the P
  writes, not stock. (The lock-off switches that caused it ran with the probe live in the pause.) Builds to use: KO1_FL_PLL2=1 +
  KO1_FL_PPOFF=1 (mouse_pll2_v8_ppoff). Open: whether a probe with stock-like SPI timing / shorter bank-1 stays is safe; the pause hold
  without it (the PI re-locks in a few ms after a pause).
* **Legacy removed (2026-12-14, the user: focus on the current loop):** the bang-bang / earliest-of-4 loop, the idle probe (acquisition,
  tracking, scan meter, 'Z' 10), the tail-SPI pause probe (option B, KO1_FL_TAILSPI, --frame-lock-pause) and their knobs ('A' [12] 2 / 3).
  --frame-lock now builds the PI + sigma-delta loop on the hardware-captured MOTION phase only (no KO1_FL_PLL2 / HWCAP / PPROBE / PPOFF
  switches). Build pll2_v9, 10 power-on boots: all locked, 19 / 20 bursts data age mean 17.5..19.7 us (p90 24.7..28.8); one burst held
  the frequency (83.3 us) ~27 us off phase (mean 45.8) -- open.
* pll2_v9 vs v8 (interleaved, 2 x 3 boots each): same mean (~18.5 us), p90 v8 21.5..25.8 vs v9 24.9..29.4 -- the only differences are
  layout / register allocation (fl_apply lost the switched-off probe code). Not the P write's instant (fl_wdly 0..30 us: p90 25..27, writes
  32..64 us after the read; work/wdly_sweep.py), not the read's start (every read started by the hardware compare in both; work/hs_count.py).
  Open. A burst losing the lock: 2 in ~50 (v9, v10).
