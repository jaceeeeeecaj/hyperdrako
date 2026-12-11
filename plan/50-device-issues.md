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
Two kinds of gap, 2026-12-08 (8 kHz, synthetic motion, `work/rx_gapside.py` next to gapwatch: usbdirect's runs of microframes in which a
report waited armed and uncollected, and in which nothing was armed):
* **3.4..4.1 ms, most of them: the host.** Every one matched a run of 27..29 microframes with a report armed and not collected (such runs
  appeared nowhere else); linkstat saw ~9660 good frames a second through them, no empty slot. The PC's xHCI did not poll the receiver for
  ~3.5 ms. They come and go: 5 in 9 minutes in one run, none in the next 10 (busring: bus 1 recorded around each pause), once 9 exactly
  30.72 s apart. Bus 1 (one xHCI) also carries a second 8 kHz mouse, an 8 kHz keyboard, an SSL 2+ audio interface (isochronous, always
  streaming), a webcam, the PC's Intel Bluetooth, a YubiKey, the Teensy and the mouse's cable; buses 3/4 (another controller) are empty.
  Not firmware: move the receiver to a port on the other controller, or find the pause on the PC.
  (Earlier today's "radio side, the host polls through them" was wrong for these: that poll counter judges only microframes with the
  endpoint empty, and in these the endpoint held a report.)
* **1.5..1.8 ms, rarer (~1 in several minutes): the radio.** No frame arrives for ~13 microframes (nothing armed, nothing waiting); the
  dual captures: both directions lost with the timing intact, the receiver's frequency register on the channel. Not settled between
  interference and anything else; frequency diversity (plan/20) is the fix if it is interference.
An RSSI sample at the end of an empty slot (a diagnostic build) was the wrong place: the receiver's radio has stopped listening there by
then (no RX state in idle slots either). Dropped; the channel's level needs a sample inside the listen window.
The channel counts above (2404 vs 2478) mixed both kinds and are not evidence either way.
Radio losses by channel (2026-12-08, 8 kHz, synthetic motion refreshed every ~3 min, rx_gapside, only seconds with motion): 2478 MHz
19.6 min: 2 losses >= 1 ms, 2 PC pauses; 2450 MHz ~8 min: 0 (the rest of that leg disturbed by wiring work at the receiver); 2404 MHz
8.5 min: 0 losses, 9 PC pauses. About one 1.5..1.8 ms loss per 10 min on 2478: too rare to rank channels without hours of runs, and too
small for plan/20's protocol change. **Closed as rare, accepted** (user, 2026-12-08); 2478 stays. If stutter is ever noticed:
`--channels auto` first.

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

**Boot survey (2026-12-11, V; work/boot_ppm.py: memory reads only, the frame-lock build):** 20 soft boots on the cable (the link switched
to radio: a radio-core reset each, the read counter restarting) and 5 power cycles on battery (through the receiver): every boot within
+-35 ppm of the slot timer (most +-5), pl_trim 0 on all 25. No slow boot; at the Dec 5 rate (1 in ~20) 25 boots miss it ~28 % of the time.
Seen on the way: phase-lock jump corrections (a re-sync, 134..418 ticks = 8..26 us) on 3 of the 25 links within their first ~15 s; their
cause is open. Fault resets through the receiver cannot be used for this: the receiver re-delivers the fault command after the reset
(two early faults: the bootloader).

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

## The SOF split breaks the set point (2026-12-09, hardware A/B) — V

`ko1 install dongle --no-hrt / --no-sof-split`, each leg flashed, the mouse re-linked over its cable (a receiver flash does not always
bring it back by itself), 60 s of synthetic 4 kHz motion, the set point's own measures (`ko1 cfg pll --poll`) over the window:

| build | CRCOK -> arm | set point | reports judged | missed |
|---|---|---|---|---|
| both off | 14.6-15.1 us | 99.1-103.1 us | 79k-235k | 0.2-4.5 % (the host) |
| **HRT only** | **11.9-12.5 us** | **100.8-101.8 us** | 232k | 0.08-0.18 % |
| SOF split only | 14.7 us | 109.6 us | 6k | 98.9 % |
| both on | 12.1-13.1 us | 90.3 / **8.2** us | 55 / 209k | 93 % / 1.2 % |

With the split the set point's judging (pq_sof, in usbdirect's SOF handling, now in the bottom pass) sees too few reports, mostly the
stragglers, and the derived target goes anywhere (8.2 us: every report a whole microframe late, felt by the user as slower response).
HRT alone is the best build. H: the bottom pass runs late, past the next arm (judged needs "nothing armed since"); the SOF judging and the
probe have to use the top pass's view (en at the top pass) or move into it. Until then: `--no-sof-split`.

Against older receivers (2026-12-09, the same method and mouse; alpha.3 / alpha.5 built from their tags with the same flags):

| receiver | CRCOK -> arm | set point | judged / missed |
|---|---|---|---|
| 0.5.2-alpha.3 | 14.3 / 14.4 us | 85.6 / 102.6 us | 222k 0.59 % / 21k 38 % |
| 0.5.2-alpha.5 | 14.4 / 14.4 us | 98.5 / 98.5 us | 31k 25 % / 59k 15 % |
| current, HRT only | 11.9 us | 100.6 us | 233k 0.008 % |

The judging code is the same in all three (pll.c pq_sof unchanged since alpha.5): the EGU path's runs judge fewer reports and miss more
(the host's share varies run to run, cf. the both-off legs above), HRT judges nearly every report and misses almost none.
