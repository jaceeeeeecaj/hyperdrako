# plan/31: the radio slot phase-locked to the USB SOF (replacing stock's band servo)

## Why
Stock's SOF servo is a band controller: the dongle measures the SOF phase and, only when it is out of bounds, sends the mouse a one-off
stretch (the 0xAA byte in the ACK payload; the mouse sets TIMER020 CC3 = base + byte for one slot, plan/17 3.3). So the frames wander inside
the band (+-10 us within a run, 4 kHz 2026-11-28) and lock at a different place in it on each link (shift -50: 112 one run, 91 the next).
An outer loop on top of it (usbdirect phase_loop, kept as an experiment, off) inherits both. With arm on arrival (plan/30) the dongle adds
~2 us; the remaining latency and its variability are this phase alone.

## How it is done properly
One master clock, the host's SOF; the radio schedule a fixed, computed offset from it; a continuous PLL, not a band:
1. Measure in hardware, every frame. RADIO EVENTS_ADDRESS -> DPPI -> TIMER021 CAPTURE (no interrupt latency in it; the ruler did this,
   plan/17 WP5) against the SOF capture on the same timer. Phase error e = arrival - SOF - target, every frame.
2. A PI controller on the dongle (every frame; integrator for the crystal offset between mouse and host, ~+-50 ppm = ~6 ns per slot; low
   bandwidth so the SOF capture's interrupt jitter averages out).
3. The correction to the mouse in every ACK (a signed slot adjustment in ticks, replacing the out-of-bounds 0xAA stretch), the mouse applying
   it to that slot's length (TIMER020 CC3) with the fraction carried, so the mean is sub-microsecond. The sensor read stays phase-locked to
   the slot (already: phase_lock), so it follows.
4. The target computed, not tuned: the host's poll position (measured once per link: the endpoint's EPENA clear, sampled) minus a margin
   from the measured jitter; arm on arrival (plan/30) then has a fixed, known wait.
Result: the same phase on every link and every boot, the frame-to-poll wait fixed (expected a few us of spread instead of +-10 and a
different place each lock).

## Steps
1. (Done: both sides are our C, active in the source builds.) Dongle fw/motion/dongle_motion.c: servo() compares the frame's arrival with
   the last SOF capture on TIMER131 (1 us, 8 bits): 0..74 us no correction (the band), 75..94 a kick of 200 - arrival, 95..124 a fixed 40,
   each after two out-of-band frames in a row; ack_payload() sends it as 0xAA + byte. Mouse fw/motion/mouse_motion.c: grid_shift() sets
   TIMER020 CC3 = slot + byte for one slot (the grid moved by the byte), slot_boundary() puts it back. All in 1 us units.
2. Dongle: the hardware capture (DPPI channel from RADIO ADDRESS to TIMER021 CAPTURE[3]) and the phase error per frame, traced (no control yet).
3. Mouse: accept a per-slot signed adjustment in the ACK (the existing byte, new meaning under a flag both sides agree on at link-up, so a
   stock peer still works), with the fraction carried.
4. Dongle: the PI loop replacing stock's servo when both sides have it; status in `ko1 cfg usbdirect`.
5. Hardware traces: phase spread, lock time, the same place after re-link and reboot; then the computed target from the poll position.

## Status (2026-11-28): built, simulated; first hardware run next

`ko1 install mouse|dongle --from-source ... --pll` (dongle also --usb-direct). Mouse (fw/motion/mouse_motion.c, MOD_PLL): the capability
byte 0xC5 in the connect message (short m[3], full m[10]); ACK code 0xAB + a signed byte (-8..8 us) moves the grid that slot exactly as
stock's 0xAA does (grid_fine; the slot boundary restores the period as for 0xAA). Dongle (fw/dongle/pll.c, MOD_PLL): the capability read in
rx_search; the SOF grid filtered from usbdirect's SOF captures; each new frame's CRCOK captured on TIMER021 by DPPI channel 10; the law
(deadband 0.75 us, half the error with the fraction carried, +-8 us a step, one in flight) in rx_frame instead of servo(); the step sent
through stock's correction byte and pending flag with code 0xAB. Off for the link (stock's servo) when the mouse is not capable or the
error stays beyond 40 us for 64 frames once locked. `ko1 cfg pll [--target US] [--on|--off]`; dongle trace events 16 (error, 1/4 us) and
17 (step, us). The experimental outer loop on stock's servo is removed.
Simulator (both images, the CRCOK capture modelled, the mouse's crystal 40 ppm off): locked from +57 us in 8 steps of -8 then 4.8, 2.9,
0.9 (no overshoot); after it the error stays within +0.13..+1.25 us (the mouse's 1 us grid), one 1 us step per ~25 ms of drift; every report
delivered (tests/test_usbdirect.py test_pll_locks_the_frames_to_the_sof). Not modelled: the SOF capture's interrupt jitter (the grid
filter's job; its rejects are counted in the status).
RAM: the dongle's RAM code grew by 64 bytes with the loop's calls, so relink moves stock's .data/.bss/no-init (0x230026E0..0x23020000)
up by 64, into free RAM (as the mouse's hot path does). dongle_native_check and manifest_src_check now translate a moved build's side
(inputs forward; RAM, peripheral-write pointers, call arguments and registers back): every entry equal to the reference; a mutation
(the ACK's 0xA8 -> 0xA9) is still caught.

## First hardware run (2026-11-28) and the fixes

Locked (capable, on, locked, never gave up) but: (1) the target put the frames at SOF + 126, just after the host's poll (the report reaches
the endpoint ~21 us after the frame's end, not ~3: END -> dispatch 17 us); (2) a +1 us step about every second frame: the mouse's slot clock
runs ~2000 ppm off the host (its timers on the open-loop FLL, as the dongle's were before the xtal module), and the frames between steps
are its payload acknowledgements, not losses; (3) host-side USB stalls: most likely the ACK payload, the only dongle -> mouse channel, busy
with steps, so the vendor channel's messages to the mouse starved.
Fixed on the dongle only (the mouse firmware unchanged): target 96 (the arm at ~117); the error filtered (1/4 a frame), deadband 1.5 us,
steps of half the filtered error (at most 4 us locked, 8 acquiring), taken off the filter; a frame 16 us from the filter not used; no step
while a message for the mouse is queued and at least 4 frames between steps (up to ~4000 ppm followed).
Tried and dropped: a frequency term in the mouse (it wound up on the acquisition steps), and applying the step at the slot boundary
(judged broken on a simulator artefact: run() called in pieces stalls the simulator's sensor model; the test now runs continuously).
Simulator, one run: 40 ppm, after lock -1.0..+0.4 us, no steps in 250 frames; 500 ppm (the simulator's link fails above ~500, stock's too)
+0.8..+1.9 us, one step per 16 frames; every report delivered.

## Second hardware run (2026-11-29, 4 kHz, c82e029): locked and quiet

`ko1 cfg pll` between two reads: error -2.06..-0.94 us, 4 steps; never gave up; no frame rejected; SOF captures not used 1.7 %.
Trace (3 captures, ~53 ms): phase error -1.75..-0.5 us (p99 -0.5), 1 step; frame -> armed 2.25 us median, p99 3.2; frame received at
SOF + 110 median (the trace's SOF reference is the interrupt, which jitters; the loop's grid is filtered), armed at SOF + 113, before the
poll; repeats 0 / 0 / 2. The mouse's slot clock offset was much smaller than in the first run (it wanders: FLL).
Open: 8 kHz; whether the host-side stalls are gone.

## Measure, not guess (2026-11-29)

The mouse's clock: out/xtal_patch.py and out/analysis/lean_lock.md 9-11 (2026-11-05, measured): both radio cores carry Nordic's fll16m driver,
never requested, so FLL16M stays in open loop (~2000 ppm off, wandering on the mouse); the mouse module `xtal` (in selection a) puts it in
bypass from the crystal, measured on the read timer (TIMER130). Not measured: which clock the mouse's slot timer TIMER020 counts. Now
measured by the dongle (`ko1 cfg pll`, since the last read): the mouse's slot clock from frame intervals without a step in them, the host's
SOF period, both against the dongle's TIMER021, and their difference.
Found with it: the SOF grid dropped the period's fraction one SOF ahead, so any period within 1 tick fitted (0..500 ppm; the hardware's
"125.06 us" was this, not the host). The grid point keeps its fraction now: the simulator's exact host reads -16..-20 ppm, the mouse's
40 / 500 ppm read 40.1 / 500.0.

## Host recordings (2026-11-29, work/motion_rec.py, 4 kHz, 10 s circles each)

a (loop on): report clock +42 ppm vs the PC, offset from the grid -318..+185 us, 28 microframe slips (0.1 %) in zones ~1.0 s apart.
b (loop off, stock's servo): 0 ppm, -3..+126 us, 17 slips, zones ~1.5 s apart. c (arm on arrival off): +2063 ppm, 2827 slips (8.1 %).
c is not "arrival off": `pll --on` before it gave up at once (still "locked" from before, the phase moved 44 us by stock's servo meanwhile:
64 frames far off), and the hand-back left our pending step in stock's correction byte (it would go out as stock's 0xAA). So c ran with
no servo holding the link: the radio timing then runs 2063 ppm off the PC's clock (V, host side). Which clock is off is not settled:
the dongle-side host figure was the period filter's (biased by late captures, 166..1326 ppm), and the trace's TIMER021 reads 32.000..32.008
MHz against the PC. The loop is not better than stock's servo at the host in these numbers.
Fixed: on -> acquisition again; off / give-up -> our pending step cleared from stock's byte (both atomic); the host's clock measured from
the controller's microframe count (DSTS.SOFFN) between not-late SOF captures ~1 s apart (emulated: +150 / -80 ppm read within 3 ppm with
late-only jitter and 1 % SOFs missed).

## The clocks are fine; the poll position was assumed (2026-11-29)

Measured (`ko1 cfg pll`): host SOF vs the dongle +18.1 ppm (96 000 microframes), +17.9 (8000); the mouse's slot vs the dongle -0.3 / 0.0 ppm
(85 207 slots): the mouse against the host -18 ppm. No clock is 2000 ppm off. rec_c2 (stock's servo running, arm on arrival off): +1745 ppm,
2665 slips (7.9 %) again, against rec_b's 17 with arrival on: the timed arm at SOF + 118 races the host's poll, so the poll is not "just
after the SOF" as assumed (the target 96 and the arm offset were set from that assumption). motion_rec's "report clock" there is the fit of
reports landing a microframe late or early, not a clock.
The poll probe (usbdirect, `ko1 cfg usbdirect --probe on`, trace event 18): after an arm, once per 16, the endpoint watched until the host
takes the report (at most 120 us, CC5); its time after our SOF capture. Simulator: the host's poll at SOF + 7.5 read 4.6..8.8, mean 6.1.

## The poll, measured (2026-11-29)

`ko1 cfg usbdirect --probe on`, 4 kHz, 364 polls: the host takes the report 7.44..25.94 us after our SOF capture, mean 10.22. So the host does
poll just after the SOF: the conclusion of the entry above (that it does not) was wrong; the arm at SOF + 118 is ~14 us before the next
poll, and rec_c2's slips are not explained by the poll position. Not measured yet: what happens at a slip.
The slip trigger (dongle trace, ON_WRAP now compiled for the dongle): `dongle_trace.py --trigger`: the ring wraps until 1 a frame off the
loop's target by > 3 us while locked, 2 a frame interval off the slot grid by > 4 us, or 3 a frame finding the last report still in the
endpoint (the host did not poll it); then half a ring more; the reason and the events 1.5 ms before to 0.5 ms after it are printed.
Simulator: trace builds with RAM moved do not run in chain2 (start state from stock's RAM with pointers into RAM code that moved; the build
on the hardware, c659ffa, fails there too while it runs on the dongle): a harness limit; the dongle check and the tests pass.

## Slips caught (2026-11-29, `dongle_trace.py --trigger`, 4 kHz)

Loop on, 3 captures, all reason 2: a frame of the mouse's other kind (header 0x14, then 0x2C: a message, longer than a motion frame, sent
on to the host on endpoint 0x82) has its CRCOK later after its start: read as -5 us, a false +1 us step each time. Fixed: the loop and
the clock measure use motion frames only (fixed length).
Stock's servo, 2 captures, both reason 3: a report armed 30 us into a microframe was still in the endpoint when the next frame came
~250 us later: two of the host's polls (~10 us after each SOF) did not take it. Whether the host did not poll or the endpoint NAKed is
recorded now at that trigger (events 20: DIEPCTL NAKSTS, DIEPINT INTKNTXFEMP / INEPNAKEFF; 21: the TX FIFO's free words).

## At a slip the dongle is ready (2026-11-29, 8 captures)

Every slip caught (loop on and off; buttons 0x1C in six = the user's hand, 0x00 in the last two): the report in the endpoint, its FIFO full,
NAKSTS 0 (not refusing), and the host's polls after the next two SOFs did not take it. Next, the PC's side: Linux's HID driver keeps one URB
on the endpoint and resubmits it after each report; the host controller polls only while one is queued. work/usbmon_gaps.py measures the
completion -> resubmission delay and the report intervals from usbmon.

## The host's URB is always queued (2026-11-29, usbmon)

work/usbmon_gaps.py, 10 s at 4 kHz, 33 880 reports: completion -> resubmission median 4 us, p99.9 17, max 36; none later than 100 us. So
the host driver always has a URB on the endpoint: the "the PC resubmits late" hypothesis is refuted. Open: whether IN tokens reach the
endpoint at a slip. The arm now clears DIEPINT INTKNTXFEMP (4), INTKNEPMIS (5) and NAK (13, a NAK sent); the not-polled trigger records
them with XFERCOMPL, EPENA and NAKSTS (event 20) and DIEPTSIZ's PKTCNT / XFERSIZE (event 22): NAK set = tokens came and the core refused,
none = no token came.

## At a slip no IN token came (2026-11-29, 3 captures)

dtrace4k_slip4: at every slip the endpoint read EPENA only: no NAK sent, no INTKNTXFEMP, no INTKNEPMIS, no XFERCOMPL, NAKSTS 0; DIEPTSIZ
PKTCNT 1, XFERSIZE 0 (the 8 bytes in the FIFO, the packet not sent). For ~250 us no IN token reached the endpoint while the host had a URB
queued (usbmon): the host controller did not poll it. Next: how often and in what pattern the host polls at all. usbdirect now counts,
per microframe with on-time SOFs at both ends and the endpoint empty throughout, whether an IN token came (NAK / INTKNTXFEMP set, cleared at
each SOF): `ko1 cfg usbdirect` "host polls" (microframes, without a poll, the longest run, runs of 2+); `--clear-polls`. Simulator: 0 %
dropped -> 0 counted; 5 % -> 7 / 66. usbdirect's block grows to 256 bytes (to pll's at 0x23028700; the check's mask with it).

## Verdict (2026-11-29): the loop feels wrong

With the loop engaged the motion feels like acceleration, though more responsive; the user's verdict: bad and wrong. Off until a design
the user accepts (`ko1 cfg pll --off` live; builds without --pll). Not ruled out: the per-start lock-in moving the mouse's grid and, through
the phase lock, the sensor reads (unmeasured).
