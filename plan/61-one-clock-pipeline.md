# 61 -- the one-clock pipeline: where every stage stands, and the three open steps (2026-12-11)

Why: the user's goal (2026-12-11): "a perfect pipeline ... everything clocked at 1 rate, then everything just nudged in time but perfectly
synced ... low latency and synchronous". One master clock (the host's USB SOF, 125 us), every stage a fixed offset from it. This file is the
hand-off: read it first to pick the work back up. Labels: V (code / measured), H (inferred), U (unknown).

## 0. RESUME HERE (state at the end of 2026-12-11)

**On the devices**
* Mouse: the frame-lock + radio-read build with the "too few reads" supervisor (`ko1 features commands` prints its install line: `--frame-lock
  --radio-read --phase-lock 26 --grid125 --pll --slot16 --status-yield --ota --click-left fast --click-right fast --click-fast-us-left 400
  --click-fast-us-right 400 --irq-level 3 --clock 128`). Its ELF (symbol addresses for peeks): builds/running/mouse_flock_radioread_flC.elf
  (untracked; /tmp/relink_* and the scratchpad are cleared between sessions: copy the newest /tmp/relink_*/a.elf right after each install).
  Polling 4000 (the user's usual 8000: `ko1 cfg --via receiver set polling 8000`). Link mode auto.
* Receiver: `ko1 install dongle --grid125 --pll --usb-direct --channels 2478 --clock 256` (no --ota), PLL target 103.
* The user's daily mouse build: the same as above without `--frame-lock --radio-read`, with `--fps 13.3k`.

**Open issues, in priority order**
1. **The ~1 s stalls (section 7).** Each one matched a "too few reads" fallback of the radio-clocked read (hw_slow_n). Cause upstream (H:
   the link / the radio's slot schedule). Open question to the user: are they seen on the daily build too? Next: a rolling event log of
   the last N slots (TIMER020 CC3 / CC6, link flags, read times) frozen at hw_slow_n's event (section 6 (a)); read the receiver's PLL
   re-locks and `ko1 link once` right after a stall; `ko1 e2e trace` on the host to time the stop.
2. **The read_tick BusFault (plan/59 end).** Once, on battery, plain frame-lock build: stock's sensor-driver ops pointer (paw_drv_obj+4)
   read as 0x00070101. Stock never writes that; relocation checks and three traffic replays clean. Next: the crash log extended with the
   memory around paw_drv_obj (the 51-byte USB control buffer below it) and the NVIC active / pending bits (section 6 (b)).
3. **Step B leftovers (section 3).** The frame lock on the radio clock holds at 4 kHz (217/256 within +-5 us vs 245/256 on TIMER130); p90
   +7.6 vs +3.2 us; the 8 kHz / 1-frame-a-read regime never tested on either clock; which of the two capture changes fixed it is open.
4. **Step C (section 4)**, the hardware SPI start: not started.
* Closed today: step A (the host's poll position is stable across receiver sessions), the boot ppm survey (no slow boot in 25).

**How to read the mouse's state without SWD** (SWD does not answer on battery): `python3 work/ko1_dbg.py --via receiver peek ADDR [N]` with
addresses from the ELF (`work/sensor_sample.py`'s syms(), stock RAM through work/stockaddr.py); the radio-read counters hw_on_n, hw_off_n,
hw_watch_n, hw_link_n, hw_sup_n (no reads), hw_slow_n (too few), hw_reads, hw_src; the frame lock: `work/flock.py` / flock.q(link, target,
2), work/flock_edges.py ELF receiver; the crash log: `ko1_dbg.py --via receiver crash`. Motion tests: ask the user, start on their "go".

## 1. The chain, stage by stage

| # | Stage | Clocked by | Tied to the previous stage | Status |
|---|---|---|---|---|
| 1 | Host polls the receiver | host USB controller | it is the master (SOF) | where in the microframe it polls: not measured per session (U) |
| 2 | Receiver radio slot | receiver PLL (plan/31) | locked to SOF at a FIXED offset, `target 103` (plan/57 2026-12-10, in the receiver's store) | V locked; the offset a static guess |
| 3 | Mouse slot timer | TIMER020 (radio domain) | follows the receiver every frame | V |
| 4 | Sensor read | daily: TIMER130 (global domain) chased in software (phase lock, plan/50/59); `--radio-read`: TIMER021 cleared by the frame build in hardware (plan/60) | daily +-3 us, rare jump corrections; radio-read 98 % within 1 us | radio-read opt-in; ~9 % of reads 1..4 us late |
| 5 | Sensor frame | the sensor's own oscillator | frame lock (plan/57) steers its period P (bank 7 0x42) to the reads | see step B below |
| 6 | Report -> host | receiver arms on arrival | waits for stage 1's next poll | armed->taken median 51 / 74 / 121 us on three boots of 2026-12-11 (e2e_age): the largest session-to-session swing |

Measured 2026-12-11 and not a cause of the swing: the read timer vs the slot timer per boot (work/boot_ppm.py): 25 boots (20 soft on the
cable, 5 power cycles on battery) all within +-35 ppm, pl_trim 0 (plan/50 "Boot survey").

## 2. Step A -- the host's poll position, measured per connection (plan/31 step 4; MEASURED 2026-12-11: stable, not the swing)
* **Result (V, 2026-12-11):** the receiver's poll probe, 5 s each with synthetic motion (ko1_dbg synth 2 8; the mouse on the radio, cable in),
  over 4 receiver sessions (3 replugs, each a fresh receiver: its SOF count restarting): the host takes the report on average 14.2, 14.3,
  10.9, 11.1 us after the receiver's SOF capture; the earliest 9.2..9.7 us every session; max 27..51 us. The poll position moves ~3.5 us
  between sessions, not tens of us: the fixed target is not what makes sessions differ (H below falsified). The receiver's PLL error
  over the same windows: min / max -62..+56 us in two sessions, -20..+4 in the others (since its last read): the next candidate for the
  session-to-session swing is the share of reports that miss their poll (+125 us each), driven by those PLL excursions (to measure:
  e2e_age's missed-poll share and `ko1 cfg --via receiver pll` re-locks / error range, per session).
* (Before the measurement:)
* H: the receiver's fixed `target 103` is right on some sessions and costs up to a whole poll (+125 us) on others, if the host controller
  polls at a different point of the microframe after a receiver replug / host reboot. The "always slightly different feel" (user) fits.
* Measure first: the receiver's poll probe (`ko1 cfg --via receiver usbdirect --probe on`, read `ko1 cfg --via receiver usbdirect`, then
  `--probe off`; fw/dongle/usbdirect.c ~line 366: it busy-waits up to 120 us once per 16 arms, so on for ~5 s only). Repeat over ~4
  receiver replugs (the user replugs on a READY cue). If "us after the SOF capture" moves between sessions: step A is real.
* Fix if real: the receiver measures the poll position once per connection and sets its PLL target from it (minus a margin from the
  measured jitter), instead of the stored 103.

## 3. Step B -- the frame lock on the radio clock (WORKS on the bench at 4 kHz since the capture fix; see below)
* What changed (uncommitted at the time of writing): fw/motion/mouse_motion.c `fl_edge` -> in plan/60 state 1 (`hw_src`) the MOTION edge's
  time since the read comes from `hw_since_read()`: TIMER021's CAPTURE[2] (counts from this slot's frame build), CC0 (the read point), the
  compares counted since the last read (`hw_cnt`) and a still-pending COMPARE0, read under BASEPRI = IRQ 41's level; `hw_live` (a compare
  seen since hw_on) else the edge is skipped; `hw_p` the slot. ko1.py / src/mouse_build.py no longer refuse `--radio-read` with
  `--frame-lock`.
* Simulator (V): work/flock_hw_sim.py (chain2, HWREAD + 12k-lock, lock in observe mode fl_moff = 4, sensor frames 83.0 us so the
  edges sweep the read, sparse motion): 231 edges over all four quarters of the 250 us read, firmware - truth a constant 9.86 us (entry +
  the read's start) within 2 us; no slot errors; 5 edges in the last 10 us before a read land after it (the compare is ~10 us before the
  SPI start: the same reference as TIMER130's clear in state 0).
* Bench (2026-12-11, build `--frame-lock --radio-read --phase-lock 26 ... --irq-level 3`): hw_src 1, 1 handover, no fallbacks. But the lock
  does not hold: at 8 kHz polling (1 frame a read, P 100, target 107 us) edges cluster at ~77 us with a group at 7..36 us; at 4 kHz polling
  (3 frames a read, P 67, target 65.3 us) the edge phase in the frame is spread over the whole frame, 23 of 256 within +-5 us; steers per
  edge 0.34 (an earlier state-0 status read 0.18).
* **A/B done (2026-12-11, 4 kHz polling, 3 frames a read, ~25 s of the user's motion each, work/flock_edges.py):** state 0 (TIMER130):
  245 of 256 edges within +-5 us of the target, edge - target p10..p90 -2.2..+3.2 us, steers per edge 0.06. State 1 (radio clock): 23 of
  256, -32..+31 us, 0.34. **The bug is in hw_since_read on the hardware** (the simulator passed). Lead suspect (H): the capture task write
  to TIMER021 and the CC[2] read right after it: the write still in flight, CC[2] holds the previous edge's capture (a stale, random time;
  chain2 does not model posted writes). Fix to try first: CC[2] preset to 0xFFFFFFFF, the capture, read until it changes (bounded);
  then the same A/B. hw_on's parity check reads TIMER020 CC7 the same way (check it too).
* **Fixed (2026-12-11, same protocol, ~25 s of the user's motion, state 1 throughout: 1 handover, 0 fallbacks, 305k radio-clocked reads):**
  217 of 256 edges within +-5 us of the target (p10..p90 -2.0..+7.6 us), steers per edge 0.05 (state 0: 245 / 256, -2.2..+3.2, 0.06).
  The change: hw_since_read presets TIMER021 CC[2] to 0xFFFFFFFF and reads it back before the capture task, then reads until the capture
  replaced it; hw_on's parity check does the same with TIMER020 CC7. The counter of late captures (hw_cap_late) stayed 0: the capture was
  always there at the first read, so the stale-capture hypothesis is not confirmed. Which part fixed it (the read-back ordering the
  accesses, or the parity check reading a stale CC7 and starting hw_cnt one slot off) is U: to pin down, revert one at a time.
  Open: p90 +7.6 vs +3.2 us on state 0 (a wider late tail), and the 8 kHz / 1-frame regime (never tested on either clock).
* (Before the A/B, the plan was:) The same measurement on the plain `--frame-lock` build (state 0, TIMER130), cable in for a 1 min flash, link mode
  radio, 4 kHz polling, ~25 s of the user's motion, then `python3 work/flock_edges.py ELF receiver` (edge phase in the frame vs target;
  the ELF: the newest /tmp/relink_*/a.elf right after the install). Clearly better on state 0 -> a bug in hw_since_read's timing (check: TIMER021's prescaler
  vs TIMER130's tick, CC0 vs the read's start, the read in state 1 starting HW_ENTRY earlier). The same -> the lock itself is weaker than
  the 2026-12-10 numbers suggested (they used a different metric: the Teensy's light probe, frame age at the read), and the radio clock is
  not the problem.
* Also open: the 8 kHz, 1-frame-a-read regime was never tested on either clock; the early edges (7..36 us after the read) look like MOTION
  re-raised right after the burst (H), and the lock's "earliest of 4 edges" rule takes them as the phase.

## 4. Step C -- the read's SPI burst started in hardware (NOT started)
* TIMER021 COMPARE0 -> DPPI -> SPIM130 TASKS_START (and the chip select by a GPIOTE task) would take out the 1..4 us software tail of the
  radio-clocked read. SPIM130 / GPIOTE130 are in the global domain, TIMER021 in the radio domain: the cross-domain event bridge (PPIB) must
  be proven on the bench first (plan/17's chainprobe did radio-domain links only).

## 5. State of the devices and the tree mid-day (2026-12-11; superseded by section 0)
* Mouse: `ko1 install mouse --frame-lock --radio-read --phase-lock 26 --grid125 --pll --slot16 --status-yield --ota --click-left fast
  --click-right fast --click-fast-us-left 400 --click-fast-us-right 400 --irq-level 3 --clock 128 ...` (EXPERIMENTAL: the lock not holding,
  above). After the A/B: the plain `--frame-lock` build (state 0) is on the mouse, link mode auto, polling 4000; its polling set to 4000 for the test (was 8000: `ko1 cfg --via receiver set polling 8000` to restore). The user's daily: the
  same without `--frame-lock --radio-read` and with `--fps 13.3k`.
* Receiver: `ko1 install dongle --grid125 --pll --usb-direct --channels 2478 --clock 256` (no --ota: mouse updates over the air go through the
  slow settings relay, ~40 min for a whole image; add --ota for bulk mode). PLL target 103 (stored).
* `ko1 features commands` prints the install command each device was built with (new 2026-12-11).
* New, uncommitted at the time of writing: plan/61 (this), work/boot_ppm.py, ko1 features commands (ko1.py, ko1_manifest.py,
  tests/test_manifest.py), `ko1 install mouse` over the air (`--use-ota` / `--no-ota`, auto only with a bulk-capable receiver;
  tests/test_install_ota.py), the frame lock on the radio clock (fw/motion/mouse_motion.c, ko1.py, src/mouse_build.py), the recorder's stall
  log and fl_apply timing (MOD_LATREC only; work/latrec.py), the Teensy `rgap` read-gap monitor + tools/teensy/README.md, plan/50's boot
  survey. work/ko1_dbg.py is changed too but never committed (standing rule).
* Open bug (plan/59 end): a BusFault in read_tick, stock's ops pointer read as 0x00070101 (plain frame-lock build, 2026-12-11).
* Lessons of the day: measure from outside where possible (the user: no resident recorders that can nudge the pipeline); fault injection
  through the receiver re-delivers the command after the reset (two early faults -> the bootloader; ko1_dbg help); `fl_apply`'s P write
  costs 40 us at level 3 on ~60 % of reads (the lock dithers P between two values) and never stalls.

## 6. Observability: what the radio core's debug hardware allows (2026-12-11, V)
* Read over the wireless debug channel (`ko1_dbg peek` through the receiver: the core reads its own PPB; no SWD, which does not answer on
  battery): the Cortex-M33 ROM table (0xE00FF000) lists SCS 0xE000E000, DWT 0xE0001000 (4 comparators, DWT_CTRL 0x48000000), FPB
  0xE0002000, **ETM 0xE0041000** (devtype 0x13, devarch 0x47724A13: ETMv4) and CTI 0xE0042000 present; ITM, TPIU and the entry after CTI
  not present. No trace sink in the core's own map (an ETM stream would need the chip-level one).
* **DAUTHSTATUS = 0xAA: secure and non-secure, invasive and non-invasive debug all "implemented, disabled"** for the radio core (the secure
  domain sets this at boot from its protection settings). Consequences: ETM will not trace; a self-armed DebugMonitor watchpoint (DWT
  comparator + DEMCR.MON_EN) very likely will not fire either (to confirm with one test before relying on it); SWD cannot halt the core.
  DEMCR 0, DHCSR 0x03000000 at the time.
* Enabling debug means changing the protection settings (UICR / the secure domain): plan/58's "never without proven recovery". A separate
  project with brick risk; not started.
* So, without touching protection: event-time capture in software, never per function: (a) a rolling event log (the last N slots' TIMER020
  CC3 / CC6, link flags, read times) frozen when the supervisor's "too few reads" (hw_slow_n) fires: the stall's lead-up; (b) the crash log
  extended with the memory around paw_drv_obj (the 51-byte USB control buffer below it, the object) and the NVIC active / pending bits:
  the BusFault's writer. Both cost nothing until their event, except (a)'s few stores a slot.

## 7. The 1 s stalls (2026-12-11, open)
* On the frame-lock + radio-read build (flC: the supervisor now also falls back on too few reads: fewer than 3/4 of the nominal in its 2 ms
  period, hw_slow_n): each stall the user reported matched one fallback by "too few reads" (2 stalls -> hw_slow_n 2; hw_sup_n 0,
  hw_watch_n 0, hw_link_n 0), the radio clock handing back after each. The fallback is within 2 ms, yet the user still felt ~1 s stops:
  the slow reads are a second symptom of something upstream (H: the radio's slot timer / the link: a re-sync or a gap in the radio's
  schedule), which would also stall the old read timer's builds (the first LATREC run of the day, a frame-lock build on TIMER130: 87 read
  gaps > 1 ms in a minute). Asked the user: are the stops seen on the daily (no frame lock, no radio read)? Next: section 6 (a), and the
  receiver's PLL re-locks / link empty runs read right after a stall.

## 8. Session 2026-12-11 evening: stalls caught from outside, SWD on battery (V unless marked)
* **work/stall_watch.py** (new, nothing on the mouse): host evdev gaps (a stall: >= 40 ms between motion reports with motion on both sides,
  >= 8 reports and >= 40 counts in the 20 ms each side), the receiver's link / PLL / endpoint counters 1/s, the mouse's read-source
  counters peeked after each stall; verdicts RADIO SILENT (frames from the mouse stop) / link up but no motion (frames go on, reports
  armed drop: the mouse sends frames without motion; labelled NOT REPORTED in the first runs) / HOST. Logs: out/stalls/.
* **Mouse restarts:** 19 warm starts since its last cold start, sessions 3..13 min, none with a crash, watchdog or stock-reset record (the
  boot log): the pattern of the system-mode thread's inline reset (the wired / wireless switch), which follows "USB present". The cable
  was not enumerating on the PC (last at 18:41). One at 18:53:39 during the session, cause U (asked the user: the cable, a charger?).
* **Two kinds of stop** (flC build: frame lock + radio read):
  - 60..150 ms, link up: frames keep arriving at the normal rate but reports armed drop by half (the mouse sends frames without motion);
    "too few reads" fallbacks (hw_slow_n) around them, 9 in the first 11 min of uptime. These are the organic ones.
  - ~3 s, RADIO SILENT (frames halve over the 4 s window, no CRC errors, no PLL re-lock), hw_link_n +1 once: at 19:03 (the user wiring
    SWD) and 19:12:40 (during this session's SWD dumps, the user felt it). H: a debugger attach (the debug domain's power-up request, the
    secure domain opening debug) pauses the radio core ~3 s; then these two are artefacts, not the user's stalls. Test: one SWD connection,
    then continuous PC sampling: one stop only at the attach = the attach; stops throughout = SWD reads disturb the mouse.
* **SWD answers on battery** (the user, 2026-12-11 evening): DPIDR 0x6BA02477; AP1 reads (VTOR 0x23000000, the app's vectors at 0x0E067000).
  **DAUTHSTATUS read over SWD = 0xFF** (all debug implemented and enabled; the core's own read gave 0xAA, section 6): with a debugger
  attached the radio core is debuggable: halting, DWT watchpoints (plan/59's read_tick BusFault: a watchpoint on paw_drv_obj+4 armed by the
  debugger), non-halting PC samples (`pcs 20`: 20 in 414 ms at 10 kHz, mostly 0x0E079730 and RAM code).
* **Correction (same evening):** idle, the mouse still sends ~130 keep-alive frames a second; only motion adds more. So "frames fell to
  ~150..230/s" means the mouse stopped sending MOTION, the link stayed up: the freezes are in the read / motion pipeline, not the radio.
* **The freezes caught live (2026-12-11 ~19:17..19:21, flC build, 4 kHz):** each multi-second freeze the user reported: reports armed fell
  to the idle rate (~10/s) while keep-alives went on; the read supervisor's "too few reads" fell back only ~3.5 s into one (an SWD
  watchpoint on hw_slow_n, work/swd_watch.py + the sketch's new `watch`: halted in TIMER130's read interrupt, IRQ 418). Continuous PC
  samples over one SWD connection (`pcs`, ~50 / s, work/.. pcs_stream) through a freeze: the SAME profile as before it (idle ~40 %,
  stock U_0e06abbc ~15 %, fl_apply ~10 %, slot_timer / spi_end_isr / hw_isr ~2..5 %): nothing stuck, the reads go on, they carry no motion.
* **The frame lock's steering switched off live** (debug 'Q' mode 7: fl_moff 8 -> 12, observe only, the base P held; 19:21:09): no freeze
  in the following minutes (the user: "not getting stalls anymore"); before it, one every 1..2 min. H (strong): the lock's P steering
  (bank 7 0x42 rewritten on most reads) makes the sensor stop reporting motion for seconds. To confirm: A/B/A on the same boot (mode 3
  back on, freezes return?), then the mechanism (which P values, how often; the daily build has no lock, consistent with "not seen there").

## 9. The freezes counted on a motion rig (2026-12-12, V)

**Rig.** An SG90 on an Uno (`tools/uno_servo`, `loop 30 150 1500 0`: 30 -> 150 -> 30 deg at constant speed, 1.5 s a leg, each leg's end
timed over serial) moves the mouse; `work/rig_watch.py` reads the host's motion reports (evdev) and calls any gap > 100 ms inside a leg
(150 ms skipped at each end) a freeze. No human in the loop: known motion, so a gap is a freeze, not the user stopping. `--each` prints a
line per leg for setting the mouse up (the sensor's height / the arm's contact decide whether both directions track: check for 10 clean legs
in a row before counting). Logs: out/rig/.

**A/B (both wireless, receiver beta.4 RXSOFSERVO, same rig; only the stable stretch counted):**

| mouse build | stable legs | freezes |
|---|---|---|
| `--frame-lock --ota`, no `--radio-read` (F12k-lock) | 261 (11:34:24..11:40:55) | 3: 11:36:50 ~1.7 s, 11:38:14 ~2.5 s, 11:40:12 ~2.7 s (+ ~5 s at 11:34:02 just before) |
| clean `--fps 13.3k --ota` | 323 (11:49:21..11:57:25) | 0 |

The freeze looks the same as by hand: both directions, zero reports for 1.5..5 s, then back. At the lock build's rate 0 in 323 legs is
~2.5 % by chance. **The frame lock causes the freezes; `--radio-read` is not needed for them.** With section 8 (steering off live, observe only: no freezes) the steering
(P writes to bank 7 0x42) is the part; the lock's fps (12k-lock vs 13.3k) is a confound this A/B does not separate.
Open: the lock build's 30->150 legs also ended with 100..150 ms gaps the clean run did not show (different mouse position: ~310 vs ~575
reports a leg; rig or a smaller steering effect, unknown).

**OTA over the beta.4 receiver failed safely** (11:41): ~1 KB/s, and each verify pass found new wrong 32-byte pieces (0x16380, 0x1fa20,
0x23200..0x23320, 0x24d80) in different blocks; refused after 3 passes, the running image untouched. Not seen with yesterday's receiver
(bulk path). Flashed over the cable instead.

Next: the mechanism (which P values / how often before a freeze: SPILOG on the rig with steering on), and a fix the rig can verify
(same count, 0 freezes).

## 10. Inside the freeze: the sensor log on the rig, and the lock's modes A/B'd (2026-12-12 afternoon, V)

**Set-up.** Receiver: beta.4 + `--ota` (bulk path; OTA over the radio works again, ~2.3 KB/s). Mouse: `--frame-lock --ota` + KO1_MOUSE_SPILOG
(no `--radio-read`), installed over the air only (the cable is not available). SPILOG v3 (fw/motion/mouse_motion.c sl_*): flat bursts and
the lock's 67 <-> 68 dither counted, not logged (the ring spans ~4 s); the trigger is the motion's return after >= 0.4 s without motion
(GRTC), so one capture holds the lead-up, the whole stop and the recovery; byte 1 of the burst (the observation byte) logged. The arm clears
the header with the hooks disarmed (v1's arm raced the hooks and false-triggered at once). Unattended: `work/spilog.py capture --count N`
(arm, wait, read over SWD, re-arm), `work/spilog_freeze.py CAPTURE.json` (the summary). Captures: out/rig/spilog_capture_*.

**What a freeze is (6 captures, 4 with the full stop, identical):**
* the motion stops between two reads; nothing else changes: reads go on at ~4000/s, no short or failed burst, no stock transfer;
* every read for the whole stop: status 0x34 (bit 7 no motion, bit 5 set), observation byte 0xBF (& 0xF7 = 0xB7: healthy). So stock's
  sensor check (paw_tick: 4 reads in a row with bit 5 clear or a bad observation byte -> re-init) does NOT fire: the sensor says it is fine;
* the lock keeps dithering 67 <-> 68 (its corrections stop: they need MOTION edges);
* 2.43 .. 2.86 s in (2430, 2441, 2683, 2682, 2860, 2860 ms) the sensor starts answering all zeros (its own watchdog / reset); 4 such reads ->
  stock's check writes 0x3A = 0x5A (the power-up reset) and the 376-transfer init script; the lock restarts from P 0 -> 68; motion back
  ~45 ms after the reset. The rig's freeze lengths (~2.5 s, some 1.7 / 5) are this.
* Status bit 4 (0x34 / 0xB4 vs 0x24 / 0xA4) follows the lock's writes (set while it steers, clear after the re-init until it writes again):
  not the fault.
So: the sensor's motion engine stalls while its SPI, status and observation logic look healthy, and only its own reset clears it.

**The lock's modes A/B'd at run time, one boot, rig, random order, 2 x 6 min each (work/rig_modes.py; 'Q' mode bits):**

| mode | P writes / s | steers / s | ff steps / s | freezes (11.7 min) | / min |
|---|---|---|---|---|---|
| 7 observe only | 0 | 0 | 0 | 0 | 0.00 |
| 2 proportional, no learned rate | 366 | 183 | 0 | 6 | 0.51 |
| 1 learned rate, steps of 1 | 2540 | 155 | 1118 | 7 | 0.60 |
| 3 both (default) | 2545 | 87 | 1191 | 15 | 1.29 |

(writes / s measured with work's peeks of fl_writes / fl_steer / fl_ff over 10 s each, rig moving.) **The P writes cause the freezes**
(each write = 0x7F = 7, 0x42 = P, 0x7F = 0 right after the burst, fl_apply); no writes, no freezes. Not a fixed risk per write: mode 2
writes 7x less than mode 1 and freezes as often; the counts (6..15) do not separate finer models.

**Open / next.** Which part of a write stalls the sensor (the bank switch, the period write, its moment in the frame), and a lock that does
not trigger it; or a lock that writes rarely enough (the rig: freezes a minute against writes). A product build without the lock (13.3k
fixed) does not freeze (s9).

## 11. The stall from inside, continued: the frames stop (2026-12-13, V unless marked)

**Decoy, round 2** (after the rig's mouse was reseated): observe-only 0 / 233, decoy (writes, P unchanged) 0 / 232, steering 1 / 233.
With s10: decoy 0 / 465 vs steering 7 / 465 in the same sessions. **The P change is the hazard, not the access.**

**On the cable too** (USB powered, wired reports): steering froze 5 times in 4.2 min. Not the radio, not the battery.

**Lower frame rate is not the strategy** (user): 8k-lock (P 100, an exact share, no learned-rate dither) still froze (1 / 233); abandoned.
**The lock's target moved** (65 vs 30 us after the read, 'Q' [9]): 5 vs 5 freezes / 466 legs: no effect at the scale the lock can place it.

**The write guard** (fw/motion/mouse_motion.c fl_apply, 'A' op; a shortening write predicted within -14..+12 us of the edge's phase waits a
read): 3 freezes vs 1 unguarded / 466 legs each (cable): no benefit. The rate itself varies a lot between sessions (cable 1.2 / min at
04:38, 0.1 / min at 05:00): every A/B needs its arms interleaved on one boot.

**The timing benefit any fix must keep** (work/flock_age.py: the data's age at the read from the lock's edge log):

| | mean | median | p90 | p99 |
|---|---|---|---|---|
| steering (mode 3) | 16.9 us | 17.0 | 22.8 | 30.1 |
| no steering (mode 7 = no frame lock) | 41.2 us | 41.5 | 72.6 | 81.7 |

**The frames stop.** SPILOG flags (`spilog.py capture --flags N`, set at the arm in the header's pad[4]): bit 0 every P write with its time
after the read + every MOTION edge; bit 1 the trigger 0.4 s into the stop; bit 2 the frame register 0x01:53 polled in the lock's SPI slot
(every read in a stop, every 32nd otherwise); bit 3 bank 7 0x40..0x53 read back once in normal motion and once in a stall. Tools:
work/spilog_writes.py, work/spilog_kill.py.
* 0x01:53 changes at every read while the frames run; at the stall it changes for a few more reads, then **sticks** (0x12, 0x8f, 0x2c in
  three captures) for the whole stall, until the sensor's own reset. The frame engine stops, not only the motion.
* The write between the last probe that saw it change and the first that saw it stuck (the killing write): 67 -> 68 (longer, 1 step),
  71 -> 67 (shorter, 4), 67 -> 68 (longer, 1). **Both directions.** Their positions (edge times by software interrupt): ~77 and ~79 us after
  the last MOTION edge, ~5 us before the next -- but a third of all writes land in that band harmlessly.
* Bank 7 0x40..0x53 read back: **identical** normally and in a stall (0x40 = 0x40, 0x41 = 0x0F, 0x42 = P, 0x43 = 0, 0x49 = 0x10, 0x4A = 8,
  0x4B = 0x82, 0x4D = 0x4E, 0x4E = 0x34, 0x50 = 0x0A, 0x51 = 0x16, 0x52 = 0x50, 0x53 = 4; init writes 0x40 = 0x41: bit 0 self-clearing).
  The stalled state is not visible there.

**The edge's timestamp.** Hardware capture (GPIOTE130 -> DPPI -> TIMER130 CAPTURE) is not possible from the radio core (DPPIC133 not its,
plan/58). The edge's IRQ at level 2 ('Q' mode bit 3, mode 11) instead, A/B on one boot (KO1_MOUSE_RDLAT, work/rdlat.py): the read
interrupt's latency unchanged (p50 2.75, p99 4.5..4.75, p99.9 8.0..8.25 us; > 5 us 0.86 -> 0.93 %), the data's age slightly better
(mean 16.5 / 15.6 vs 16.7 / 16.9 us). Buttons at that level not tested (none pressed on the rig).

Open: when a write to 0x42 takes effect (the next frame, or the one in progress), and what else of the frame state a change upsets; the
killing write's position with the edge at level 2; a lock that changes P rarely or only where the sensor tolerates it.

## 12. App-core debug: the CTRL-AP's DEBUGWAIT route (2026-12-13, research; nothing written to the device)

* AP0 stays unreachable even with the app firmware's Zephyr PM locks set (0x2F0009D8 / DC = 1 via AP1, read back): the AP0 read
  stalls, and the abort leaves the debug bus stuck (AP1 too) until a power cycle. No more AP0 tries until the app core is held awake.
* **CTRL-AP (AP4, revision 2) debugger-side offsets**, from Nordic's nrfutil-device 2.24.0 (`plugin-probe-worker`): its register-name
  jump table (indexed by offset/4+1) gives
  0x00 RESET, 0x04 ERASEALL, 0x08 ERASEALLSTATUS, 0x0C APPROTECT.STATUS, 0x10 MAILBOX.TXDATA (V2), 0x14 MAILBOX.TXSTATUS (V2),
  0x18 ERASEPROTECT.STATUS, 0x1C ERASEPROTECT.DISABLE, **0x20 MAILBOX.BOOTMODE (V2)**, 0x24..0x2C mailbox (V1 names), **0x38 BOOTSTATUS**,
  0xFC IDR. Cross-check: our live read of +0x38 = 0x0C070000 decodes as BOOTSTATUS (BOOTSTAGE 0xC = IronSide SE >= v20, SEQNUM 14,
  no command, no error). +0x20 read 0 (normal boot mode). +0x30 = 0x16 (22 = nRF54H20 in Nordic's device db), +0x34 = 2: unnamed.
* **BOOTMODE format** (sdk-nrf `ug_nrf54h20_ironside_boot.rst`): bit 7 DEBUGWAIT, 5 SECONDARYMODE, 4 SAFEMODE (ROM), **3-1 OPCODE**,
  0 MODE (ROM). Opcodes: ERASEALL = 1, DEBUGWAIT = 2. So DEBUGWAIT is the value **0x4**; **0x2 would be ERASEALL** (erases MRAM10 user
  pages, global RAM and the UICR, unless UICR ERASEPROTECT blocks it). The register is retained across resets: clear it after use.
* Flow: AP4+0x20 = 0x4 -> AP4+0x00 RESET = 1 (then 0) -> poll AP4+0x38 until CMDOPCODE (bits 14-12) = 2 and CMDERROR (11-9) = 0 ->
  AP4+0x20 = 0 -> app core halted with CPUCONF.CPUWAIT = 1; release with a write of 0 to 0x5201150C (app CPUCONF_S + 0x50C) via AP0.
* Open before using it: whether this unit's ERASEPROTECT is set (a typo'd 0x2 must not be survivable only by luck: the sketch will
  only accept the literal 0x4 for +0x20); whether the vendor's boot path tolerates a halted app core long enough (the radio core may
  wait on the app core over IPC at start-up).
* **Ran it (2026-12-13):** BOOTMODE 0 -> 0x4 (read back), RESET 1/0; 112 ms later BOOTSTATUS 0x0C072000 (CMDOPCODE 2, CMDERROR 0,
  BOOTERROR 0); BOOTMODE cleared (reads 0). Then through AP0, no WAITs: DHCSR 0x02100000, CPUWAIT (0x5201150C) 1, PERIPHCONF word 0
  0x5F080518 (= the old dump), app vector 0x0E030000 = 0x2F002B40, app RAM readable. The mouse did not enumerate while the app core was
  held (the radio core's start-up waits on it); `appgo yes` (CPUWAIT 0) -> the mouse enumerated within 4 s.

## 13. The lock's per-boot spread was its learned rate, not the boot (2026-12-13 evening, V)

work/flock_diag.py (CTRL-AP reset per boot, servo, Teensy truth + an SWD snapshot of fl_*): on v4, **fl_r = 30037 on every boot** = the
nominal 1/3 step a read (21845) + the clamp's 1/8 (8192): pinned. The rate ran through fl_ffw only on reads that reached it -- not the
excursion's return, not proportional-steer reads, and **not edge reads that did not decide yet (most reads in motion)** -- so it needed far
more than 1/3 and the proportional steer held a standing 5..17 us error whose resting phase differed per boot: age 9..23 us mean, p90 14..79
over 8 boots (two earlier boots never locked: 81.8 us frames). Fixes (fw/motion/mouse_motion.c): fl_facc accumulates the rate on the return
and steer reads (v5), the surplus carried up to 3 steps (v6), and edge reads that do not decide run fl_ffw (v7). v7, 4 boots: **fl_r 21845
(the nominal) on all, e within +-4 us, all locked, age 20.0..21.2 us mean, p90 24..27 us** (the target: data ready 18 us before the read).
v5 (first fix only), 8 boots: all locked, 17..20 / 21..24. These runs are with the hardware start off (its boot default).
Next: the margin (18 us) now that the read start is fixed in hardware (plan/63); and freezes re-measured (P writes on ~70 % of reads).
