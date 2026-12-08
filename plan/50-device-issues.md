# 50. The device-side issues after plan/49 (2026-12-06)

What was left on the mouse and the receiver after the HRT report path (plan/49), and what each turned out to be. V = measured.

## HRT under configuration traffic: the yield (V)

At 8 kHz with configuration traffic the HRT receiver lost USB twice: once a software reset (B1, plan/49), once EP0's status stage stuck
NAKing with the host giving up (read over SWD: DIEPCTL0 EPENA, DIEPTSIZ0 a ZLP, DIEPINT0 INTKNTXFEMP | NAK; the USB interrupt firing
~46000 times a second). IRQ 41 at 0x40 could land inside Zephyr's irq_lock sections, which the EGU path (0x60) never could.
Now IRQ 41 looks first: BASEPRI (unchanged by an exception: the interrupted code's) non-zero, or the EGU (37) active -> it lowers its own
priority to 0x60, the EGU path's level, pends itself and returns: it runs the moment the lock is released, still above Zephyr's USB
interrupt (0x80), which the EGU path always preempted; 0x40 again after. The endpoint model lands IRQ 41 inside a lock at random and
checks it touches nothing.

A first version also stepped aside for Zephyr's USB interrupt, down to 0xA0: at 4 kHz the reports went irregular (interval std 15..17 us,
0.5 % late, count error p99 0.34, against 5..8 us and 0.02 on the EGU path, the same mouse): the arm waited out the SOF handler that the
EGU path never waited for. Corrected as above.

8 kHz, 5 minutes, 1000+ config reads (the load that broke it):

| receiver | late reports | interval std | worst gap |
|---|---|---|---|
| EGU path | up to 39 % | up to 61 us | 30 ms |
| HRT, first yield | 0.03..1.0 % | up to 13 us | 30 ms |
| **HRT, the yield as now** | **0.013..0.083 %** | **2.0..4.1 us** | **0.5 ms** |

Present throughout, armed = collected, no crash, nothing stuck (96k yields, 341 arms held for a Zephyr write). 4 kHz: interval std
6.7..8.3 us, count error p99 0.020, CRCOK -> arm 12.1..13.0 us, set point ~101 us.

## The watchdog (V; earlier "no watchdog" was wrong)

Stock's main thread starts WDT010 (0x53013000): 1 s (CRV 0x7FFF at 32.768 kHz), reloaded every ~0.8 s. A hang that starves it resets the
receiver within a second; so does something outside the radio core (a hang under irq_lock in the protocol thread was reset in ~1 s with
both reset-reason registers 0: not the watchdog, likely the application core or the secure domain supervising it).
Added: the watchdog's timeout NMI (NMIEN, so it also reaches interrupts-off code) -> fl_wdt: a 4-word hang record (0x2FC0FCE0: PC, LR,
uptime), the NMI enable cleared, then the watchdog's own reset (the full crash record does not fit its ~61 us). First version went on
into the crash record's software reset: the watchdog kept its state through it, the NMI fired again at boot, twice, the boot-loop rule
sent the core to the bootloader, which parked in the NMI (recovered over SWD). Now every reset of ours clears the NMI enable first
(FL_PRE_RESET in fw/mouse/fault.c's reset, the reboot log's wrappers, fl_wdt). Proven on the hardware with an NMI pended over SWD: the hang
record (PC, LR, uptime), the watchdog's reset, the app back (no bootloader). `work/rx_crash.py` prints it.

## The link stalls (V, partly)

Receiver trace with a stall trigger (reason 5: no measured frame for over 1 ms; `dongle_trace.py --trigger --reasons 5`): a 1.6 ms gap,
13 frames. The receiver's radio events show nothing at all in it: no address match, no CRC error; its slot timer switched to its 250 us
search window (stock's 8 kHz window = a frame and its retry) and stayed on the one channel (single-channel build, no hop). So the
receiver listened and nothing arrived: the mouse did not send, or nothing reached it.
Mouse side: a trace trigger for a stall (arm mode 5, `mouse_trace.py --wait-stall`: 4 resends in a row, or 1 ms without a TR_TX point).
(An earlier note here said most 8 kHz frames skip TR_TX: wrong, normal captures have one TR_TX per FRAME.)
With the current builds stalls have become rare: none in a 60 s host capture at 8 kHz (earlier ~1..5 a minute with alpha.5), one in ~10
minutes of receiver trace. Open: whether the mouse stopped sending or its frames did not arrive.

Dual capture (mouse + receiver, both triggered on a stall, 3 times; 2026-12-06 afternoon): the mouse did send. In every stall both ends keep their
exact timing; the receiver takes the frame and sends its ACK at its normal 55 us; the mouse's radio is ready to receive (RXREADY) but sees no
address; its resends every 125 us (normal timing, channel 78) are not heard. No PLL step around any of them. Both directions lost together with
the timing intact: frames lost on the air (the one channel, plan/38's finding again), or both radios off frequency.
Host-side gap watch (synthetic motion, 8 kHz, 6 min, single 2478): 14 gaps of 3.1..4.1 ms; the first 9 exactly 30.72 s apart (30000 x 1.024 ms,
or 240000 microframes), each with a second one 0.87 s later. After a receiver reflash (mouse not restarted), 5 min: 11 gaps, two of them 6 x
30.72 s apart at a new phase, the rest irregular. Not settled: a periodic source in the receiver (the phase moved with its restart) or the room.
Stock's tick handler on the mouse has only the 500 / 2000-tick jobs (no 30000).
A/B against a 5-channel hop set failed as a test: `ko1 link channels switch` did not re-link the mouse (0 link-ups; the receiver hopped over
the new set, the mouse stayed on 78 x 5: reports every ~2 ms), and the switch back to 2478 did not re-link either; a receiver reflash restored it.
A working channel A/B: `ko1 link channels set F`, then `work/ko1_dbg.py --via wired link auto` and `link wireless` (the mouse soft-resets and
re-links on the override). 8 min each, synthetic motion: 2404 MHz 3 gaps, 2478 MHz 5 (two more legs lost to a container restart): no clear
channel dependence yet.
Radio side, not the host (2026-12-08): usbdirect's poll counter (longest run of microframes without an IN token while the endpoint was idle,
read and cleared every 2 s) stayed at 0..4 in every window that held a gap (a 4 ms gap on the host's side would be ~32): the host kept
polling, the receiver had nothing. Gaps after the link settled, 8 kHz, synthetic motion: 2404 MHz 6 in 24 min (0.25 / min), 2478 MHz 28 in
32 min (0.88 / min). Most last 3.5..4 ms on either channel. The receiver's hop count (linkstat) did not move in the stalls: its frequency
register stayed on the channel (single mode's check). The mouse's view of three stalls (dual capture): one with ACKs coming and going over
4.5 ms (interference-like), two solid blocks of 1.4 and 2.8 ms (nothing either way, at -38 dBm: no address match, no CRC error at the
receiver), then normal at once. Next: the receiver's RSSI in the silent slots of a stall (plan/20 3b's noise floor): high = something on
the channel; low = the mouse's frames are not reaching it.

## The mouse's slow-read boot: the read lock's frequency term (V in the simulator)

One boot in ~20 (2026-12-05): reads ~500 ppm slow against the host, a sawtooth. 500 ppm is the anchor's most (one 1/16 us tick a read with
--slot16): a read timer (TIMER130, global domain) further off its slot timer than that never settles. Added a frequency term
(fw/motion/mouse_motion.c pl_step): corrections all one way for 128 reads in a row (longer than any pull-in; a few-ppm crystal offset never
does it) move a persistent period trim a tick that way (up to 8 ticks, 4000 ppm); a jump resets the run. chain2 got a read-timer drift of
its own (`rdrift`); `work/readlock_drift.py`:

| read timer vs slot timer | anchor only: phase error span | with the frequency term |
|---|---|---|
| -1000 ppm | 6.50 us (sawtooth) | 0.12 us |
| -600 | 7.25 | 0.06 |
| -300, 0, +300 | 0.06 / 0.00 / 0.06 | the same, at the same rest point |
| +600 | 7.75 | 0.06 |
| +1000 | 7.00 | 0.06 |

## The SOF timestamp: the USB interrupt in two passes (V)

The PLL's SOF time was a TIMER021 capture in usbdirect's wrap of Zephyr's USB interrupt (0x80), behind irq_lock (BASEPRI 0x60) and every
higher interrupt: a late capture falls outside the PLL's gate (-3..+5 us) and is not used. USBHS publishes only EVENTS_CORE and sits in the
global domain: no hardware capture without a cross-domain DPPI bridge. Instead (MOD_USBTOP, every usbdirect build; `KO1_DONGLE_USBTOP=0`
for A/B): IRQ 134's vector is `usb_top` (fw/dongle/usbdirect.c). Its priority is 0x40 (IRQ 41's level) between interrupts:
* top pass (found at 0x40): a SOF pending (GINTSTS & GINTMSK bit 3) and TIMER021 running -> CAPTURE[1] and DSTS (the frame number) read
  together; then its own priority down to Zephyr's 0x80 (read over SWD on the hardware) and return. The line is still asserted (nothing
  cleared), so it pends again at 0x80.
* bottom pass (found at 0x80): Zephyr's `_isr_wrapper` called as a function (it takes IRQ 134 from IPSR, runs udc_dwc2_isr_handler = our
  ud_usb_isr, pends PendSV if a thread was woken, returns with bx lr), then 0x40 again. Zephyr's code, lock and masks are unchanged.
* ud_sof uses the top pass's capture when it has one (n_tsof; otherwise its own late one, n_bsof: a SOF that came after the top pass).
  With an exact stamp the arm's compare (stamp + 118 us) can be behind the counter after a long wait: then it arms at once (a compare in
  the past fires only at the timer's wrap).
* The first hardware run paired the top pass's stamp with a frame number read in the bottom pass: past the next SOF (a long Zephyr lock)
  they differ by one microframe, 125 us in the host clock measure's base (its window is +-200 us): PLL steps 4927 and 36 re-locks in one
  leg. Now the frame number is read with the stamp (ud_dsts).
`work/ud_ep_model.py` runs both passes through the real wrapper, the bottom one after random waits up to 124 us: the priority 0x40 ->
0x80 -> 0x40, no endpoint access in the top pass, the stamp used, the arm never behind the counter.

8 kHz, synthetic motion, configuration traffic (~1500 reads per leg), 5 min a leg, receiver op 6 and the PLL counters:

| build | SOF samples not used | SOFs stamped above the lock | PLL steps | re-locks | frame error |
|---|---|---|---|---|---|
| before (A) | 7.05 / 5.93 / 7.05 / 7.04 % | - | 86..125 | 0 | -1.6 .. +3.1 us |
| two passes, frame number late (B) | 1.86 / 0.38 % | 99.7 % | 4927 / 133 | 36 / 0 | -3.0 .. +61.7 us (leg 1) |
| **two passes (B2)** | **0.39 / 0.40 %** | 99.8 % | 135 / 163 | 0 | -1.6 .. +1.7 us |

The ~0.4 % left are SOFs whose top pass was itself held past the gate (the radio at 0x20, IRQ 41 at the same level).
Report timing unchanged: 4 kHz, synthetic motion, no load, 3 x 30 s per visit, B2 A B2 A: interval std B2 4.73 / 5.39 / 4.68, 3.55 / 3.05 /
3.24 (mean 4.11 us), A 4.10 / 4.43 / 4.61, 3.31 / 5.16 / 3.00 (mean 4.10); count error p99 0.020..0.025 against 0.020. The visits differ
more than the builds. B2 is the installed receiver (2026-12-08).
