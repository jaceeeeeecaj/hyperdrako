# Changelog

hyperdrako's versions: `VERSION` (SemVer), `ko1 version` prints the full one (with the git commit). The rules are in `ko1_version.py`:
MAJOR when something that worked stops working (a command or flag, a patch, the dock engine's message or store format, the display relay
protocol, the settings layout on the mouse). MINOR for a milestone: the recommended daily build changes (a patch promoted to it or dropped from
it), or, below 1.0, a break. PATCH for every other release: fixes, and new experimental or diagnostic patches, options, commands and tools
(scheme since 0.3.1; 0.1.0..0.3.0 bumped MINOR for every new feature). Below 1.0 everything is experimental and a MINOR may still break
things; the entry says so when it does.

A release: update `VERSION` and this file in one commit, tag it `v<VERSION>` (`git tag v0.2.0`). Between releases `ko1 version` shows the
commit after the release number (`0.1.0+g5c798c0`, `.dirty` with uncommitted changes).

## 0.5.2-alpha.10 (2026-12-17) - alpha

alpha.9 plus the onset read's double report fixed (the testers' worst gap / stutters) and a read-only boot configuration query for the
panel. The receiver is unchanged since rc.2; the frame-lock build's image is alpha.9's. The maintainer's build: as alpha.9's.
- Mouse: **the chip's boot configuration, read only** (fw/mouse/settings_cmd.c `uicr_stat`, GET 0x96 'U', every source build): whether
  UICR's PERIPHCONF pointer and the vendor's 174 entries are as shipped, and what was added after them (hyperdrako's DPPIC133 grant,
  entry 174, plan/58 / 65, or anything else), with IronSide's version, the vendor table's FNV-1a and the table's address. No test write
  (the DPPI check hs_grant_live does would disturb a running hardware read start); bus-fault-safe reads; on request only. The panel's
  Device tab shows it; older builds answer as stock (one byte). Rig mouse: "hyperdrako's grant added" over the cable and the receiver.
  tests/test_dbg_peek.py: as shipped, ours, others, pointer / table changed, nothing written.
- Mouse, `--onset-read` without `--frame-lock`: **the extra read becomes the grid's read** (fw/motion/mouse_motion.c `on_regrid`, plan/78).
  The extra read ran off the read grid and the grid's own read followed less than a slot later: two reports inside one polling interval
  after every pause, which report-interval testers count as a late report ("stutters") with the pause before it as the "worst gap" (the
  community tester: worst gap 3.13 ms on alpha.9 vs 0.76 ms on alpha.5). Now, while the phase lock runs, the read timer restarts at the
  extra read with the next read one read period after the ideal read point of the slot its report catches. Servo A/B (6400 DPI, 4 kHz, fast
  / medium sweeps, work/stall_hunt.py + work/tester_metrics.py), alpha.5 receiver: worst late gap 2.88 / 2.63 ms -> 1.25 / 0.88 ms (alpha.5
  1.50 / 0.67, onset read off 0.63 / 0.50); beta.5 receiver, same binary (`on_nogrid` over SWD): 2.89 / 2.88 -> 1.26 / 2.63 ms, late gaps
  14..15 -> 10..13 per 10k (what is left: radio slot slips and retransmissions, on every build). Onset latency unchanged (onset_shape.py
  `--var on_nogrid`, 64 trials: first read 7..11 us both arms). `on_nogrid` = 1 restores the old behaviour; `on_rg` counts the restarts.
- `--frame-lock` builds: unchanged (the image is byte-identical to 0.5.2-alpha.9's). With the lock the regrid raised the frame stops (the
  sensor's ~2.5 s reset: the "1-2 s dropouts") from 0 to 2 in 10 min of servo flicks each, and moving the lock's edge time with it crashed
  the mouse (plan/78). The dropouts themselves: 1 in an 8 min mixed soak and 2 in 10 min of flicks with the regrid, 0 in 20 min without (10 mixed, 10 flicks);
  the restart recovers each (`pm_rs`).
- Tools: work/stall_hunt.py (report gaps and lumps in servo motion), work/tester_metrics.py (the tester's metrics from a capture),
  work/fl_soak.py (patterns in rotation with the health counters over SWD), onset_shape.py `--var`.

## 0.5.2-alpha.9 (2026-12-17) - alpha

rc.2 plus the frame lock's fixes from reviews 3..5 and the onset read on the lock (plans 72..76). Experimental parts behind flags; the
receiver is rc.2's (no receiver change since). The maintainer's build: `--frame-lock --onset-read --phase-lock 26 --grid125 --pll --slot16
--status-yield --ota`, fast clicks 400 / 400, `--irq-level 3 --clock 320`.
- Mouse, **the sensor clock fault solved** (plan/73, 74): the PAW3950 trims its frame clock from the interval between the host's 0x6C polls at
  start-up; stock's init core is now ours in C (`my_init`) with the poll period set exactly, the runtime RESTART fixed, three init attempts
  (`init_retry`) and a recalibration request to the lock after each. Start-up path: changed (ran on 20 power-on boots x 6 bursts, the
  soak: 0 long-frame states, 0 restarts, plan/75).
- Mouse, `--frame-lock`: the P write's guard timed on the 0x42 byte's instant; a one-shot phase jump on the first edge after a pause (aimed
  4 us early, clamps 8 / 11 steps, an outcome log); the flywheel while waiting after a jump; the mode scripts' own 0x07:42 writes re-learnt
  (they reset P after the lock's write); P held through pauses after 80 reads (no idle dither: the long-frame trigger). Rig (12k, 4 kHz):
  data age mean 18.3 us, p99 30 us in motion; reads 2..6 after a rest 23 us mean (plan/75, 76).
- Mouse, `--onset-read` **with the frame lock** (plan/76): the onset read now builds with the early SPI start (only for the tick's read or
  the onset's) and keeps the lock's writes off the extra read. 4 kHz, 72 servo onsets: MOTION edge -> first read median 15.8 us (16.6 in a
  second run of 120), against 108 without it and 119 on beta.5; read 1's data 16 us old instead of 44. Run-time switch `on_off` and
  counters (`on_xn`, `on_why`, `on_lg`) over SWD. In slow, sparse motion it adds at most ~2.5 % reads.
- Known: 2 of 72 onsets waited a full read in one run (0 of 120 in the next; not explained). At 8 kHz polling the 12k lock runs one 125 us
  frame a read and is worse than at 4 kHz (plan/77, the 8 kHz plan).
- Tools: work/onset_shape.py, onset_report.py, onset_ab.py, onset_raw.py, onset_cost.py, pattern_cmp.py, relock.py (reads split from the
  lock's writes), lf_soak.py, pm_*_test.py. Plans 72..77.

## 0.5.2-alpha.9-rc.2 (2026-12-15) - alpha, release candidate

rc.1 plus the second review's fixes (plan/70 s5):
- Mouse, `--frame-lock`: MOTION's interrupt (IRQ 105) at level 3 -- it was level 2, above Zephyr's irq_lock while sharing its vector with
  stock's button handler (kernel queues); stock re-sets it after boot, the lock re-asserts it. The loop: acquire / track gains (gentler in
  lock), conditional integration, the base moving only in lock and in the same read, the modulator's residue +-1/2 step, an outlier gate,
  the edge's time and count read as one, the hardware capture's read checked, P rewritten after a sleep, the write guard on;
  on_vec no longer installed. Rig: the plain `--frame-lock` build 24 / 24 bursts locked over 8 power-on boots, data age mean
  18.3..21.1 us, p90 22.3..26.6 us. Known: a rare sensor state (90..95 us frames P does not control) seen once in ~60 bursts.
- Receiver: the report accumulator (ud_put) and the clock trim's samples (pq_rate) updated with interrupts off (races with IRQ 41 /
  the USB interrupt). Emulation tests only, not yet run on a receiver.

## 0.5.2-alpha.9-rc.1 (2026-12-15) - alpha, release candidate

dev's line since alpha.8; experimental parts behind flags, the daily build's defaults unchanged. Since alpha.8:
- Mouse: **`--frame-lock` rebuilt** (EXPERIMENTAL, plan/67, plan/69, plan/70): MOTION timed in hardware (GPIOTE130 -> the vendor's PPIB
  bridge -> TIMER132), one PI loop into a first-order sigma-delta on P (the old bang-bang / earliest-of-4 loop removed), the base P
  calibrated from the first motion's edges. Rig (12k-lock, wireless, hardware read start on): 30 / 30 power-on boots locked from the first
  motion, data age mean 17.5..19.7 us, p90 21.5..29 us. Known: ~1 burst in 25 loses the lock (the next recovers); the build without the
  hardware read start (`KO1_MOUSE_HWSTART`) not yet run on the rig.
- Mouse: **`--frame-lock-pause` removed** (a break, allowed below 1.0): the idle / pause probes (sensor bank 1, 0x01:53) put the PAW3950
  into a 90..95 us frame state P cannot control on ~3 boots in 10 (plan/67).
- Mouse: the motion burst started by the read timer in hardware (`KO1_MOUSE_HWSTART=1` builds, plan/63 / 65: the firmware adds its own
  DPPIC133 grant once on the proven IronSide -- the start-up path; off by default).
- Measurement builds and tools: PureSync (`KO1_MOUSE_PURESYNC`, plan/68: a timed sensor write; no effect on the PAW3950), the sensor lab
  (plan/66), the LED_P tap, isolation switch `KO1_FL_NOAUTO`, work/boot_lock.py, iso_boots.py, lock_loss.py, bad_boot.py, wdly_sweep.py,
  hs_count.py. Plans 63..70.

## 0.5.2-alpha.8 (2026-12-11) - alpha

dev's line (everything from alpha.6 on, beta.4's, plus beta.5's fix), released as an alpha: experimental parts behind flags, the daily
build's defaults below. Since the last entries:
- Mouse: **the sensor read clocked by the radio's timer in hardware** (`ko1 install mouse --radio-read`, EXPERIMENTAL, plan/60): TIMER021,
  cleared by the slot timer's frame build through DPPIC020 channel 5, raises the read at a fixed lead before the next frame build (IRQ 41);
  the phase lock locks once and hands over; back to the read timer on TIMER021's watchdog (no frame build for two slots), the link gone,
  or the read timer as a 2 ms supervisor finding no read. Bench 2026-12-11: 4 048 reads / s from the radio clock, the read's phase 98 %
  within 1 us, a 30 s pause, plugging in and out and ten minutes of use with no fallback but the expected one at plugging in.
- Mouse: **the phase lock's step at the end of the SPI end** (after the decode) with **set-then-verify** on its period write: the read
  tail had run it at level 4, where a late step wrote the period behind the timer's count and the reads stopped for minutes (the freezes
  of 2026-12-10, plan/59). The tail keeps the click core and the wheel.
- Mouse: `--frame-lock 12k|8k|4k` with `--frame-lock-margin` / `--frame-lock-pause` (EXPERIMENTAL, plan/57: the sensor's frames held to
  the reads); with it, one atomic SPI claim for every user and stock's register read / write in C with the bank tracked (plan/59).
- Measurement builds: the lateness / freeze recorder (`KO1_MOUSE_LATREC=1`, work/latrec.py), the glitch recorder (frame lock builds).
- Tools: work/stockaddr.py and `ko1_dbg.py peek --elf` (stock RAM where a source build moved it), the Teensy's `frxe` / `wake`, fs_phase,
  flock_* checkers. The simulator (chain2) pauses jobs only at safe points and models TIMER021. Plans: 58, 59 (shared resources), 60.
- Mouse: **idle straight to WFI while the radio or the cable is active** (on by default; `ko1 install mouse --no-idle-wfi` leaves it out).
  Zephyr's idle loop ran its power policy with the interrupt mask raised on every idle entry; with stock's 1 ms tick pending it can never
  choose a sleep state, so it was pure delay: the read interrupt's reads over 5 us 27..67x fewer, the SPI-end interrupt ~5 us earlier on
  most reads (plan/56, plan/57). Asleep on battery stock's policy runs as before. The radio's keep-awake spin is kept (runtime switch 'K').
- Mouse: **the sensor's burst started at the read interrupt's first instructions** (on by default; `--no-early-spi`): SPI end after the read
  event p99 17 -> 14 us, max 21 -> 17 us (plan/57). Mouse, trace builds: **irqscope v2** (every interrupt on the trace's timeline while
  armed; work/irqscope.py, Perfetto output) and the SPI-end-late trigger.
- Mouse: **the read interrupt's tail one level lower** (click-core's steps, the wheel, the phase lock's step in IRQ 39 after the read; on by
  default with --phase-lock and --irq-level 3..6, `--no-read-tail`): the SPI end not held behind them (plan/57). Fixed: a double scroll
  step (the button thread's wheel count against the motion callback's clear: stock's race, plan/53).
- Mouse, measurement builds: the read interrupt's latency histogram (`KO1_MOUSE_RDLAT=1`, work/rdlat.py); runtime switches on the debug
  channel: 'I' idle-WFI, 'K' the keep-awake spin, 'G' the phase lock's lead (plan/57 sweeps without a reflash).
- Tools: work/pcscope.py (where the CPU spends its time, sampled over SWD, any image), work/rdlat.py; e2e_age's SOF fit robust to stale
  stamps. Plans: 55 (hot path isolation), 56 (processor model), 57 (the wireless latency budget).
- Receiver: the settings store (plan/54) with the PLL target / auto; note: a static target left in the store overrides the automatic one
  (`ko1 cfg --via receiver pll --auto on`).

## 0.5.2-beta.5 (2026-12-10) - beta

**0.5.2-alpha.5 with one fix, nothing else**: everything between alpha.5 and beta.4 (alpha.6 .. beta.4: HRT, the SOF split, the crash
log, the reset log, OTA, the store, the middle / side button engine) is left out on purpose. The receiver's images are alpha.5's.
- Mouse (fix): **the side-button storm at every connect.** click-core's report refresh "forgot" the radio's last-sent button mask by writing
  its complement into it; with the link down the send failed, the complement stayed, and the next mask built from it (0xFC: every bit
  click-core does not own) went out when the link came up: middle, back and forward pressed on the host, re-sent every refresh.
  fw/features/click_glue.c: no retry / refresh while the link is down (the link-up byte, CK_LINKUP from src/mouse_build.py); a forget whose
  send fails is undone. Found with the receiver's trace stopped on the phantom frame (dev, cce14d0); regression test
  tests/test_click_retry.py (an outage with sends failing at random: no mask with bits click-core does not own; fails without the fix).
- Tooling: out/chain2.py maps the core's cache controllers (from a6e870c), so the build's chain-simulator check runs on this tree again
  (alpha.5's receiver code calls stock's cache clean; the check stopped there). No firmware change.

## 0.5.2-beta.4 (2026-12-09) - beta

The mouse updated over the air (plan/47), and the receiver's crash log back.
- **OTA (`--ota`, off by default):** `ko1 install mouse ... --ota`; then `ko1 ota mouse FILE.hex` updates the mouse through the receiver
  (or the cable, `--via wired`), `ko1 ota status`. The image is staged in the vendor bootloader's second slot, checked whole (CRC-32, vector
  table), then copied over the running one from RAM and the mouse restarts; a cut transfer leaves the running image untouched (run it again
  to resume). Power lost during the copy (under a second): the cable rescue. Any mouse image can be installed; one built without `--ota`
  has no OTA, so the update after it needs the cable again.
- **Bulk mode (`--ota` on both ends):** `ko1 ota mouse FILE.hex --bulk`: for the update the link's radio is bulk mode's, 48-byte packets
  from the receiver, each acknowledged; 150 KB in ~2.8 s on the user's hardware (the relay path: ~60..80 s). Both ends restart at the end;
  `ko1 ota exit` takes the receiver out by hand, the mouse gives up by itself after 15 s without a packet. Outside an update: one flag
  checked at the top of the radio and slot-timer interrupts (OTA builds only).
- Found on the way, fixed in `--ota` builds only: a relayed settings message of 10 pieces (37..40 bytes) loses its last piece in a `--pll`
  mouse (its header equals the PLL's clock-trim code 0xAD; the trim applied, the link can drop). Daily builds without `--ota` still have it.
- **Receiver: the crash log and boot-loop exit are back in every source build** (alone, from 0.5.2-alpha.6's: no reboot log, no watchdog
  record, nothing else of alpha.6..beta.2): a receiver image that faults twice within 5 s of boot comes up in its bootloader. Receiver
  builds are therefore no longer byte-identical to alpha.5's (beta.3's promise); everything else in them is beta.3's.
- Mouse: unchanged from beta.3 without `--ota`.

## 0.5.2-beta.3 (2026-12-09) - beta (hotfix)

Hotfix: the receiver back to 0.5.2-alpha.5's. On the user's Windows timing rig and in feel, alpha.5's receiver is clearly better than beta.2's
(the improvement came with only the receiver changed), although the receiver's own counters rated beta.2's HRT best (plan/50): they see the
arm, not the host. Until the cause is found, beta.3 ships the receiver that measured best where it counts. The mouse is beta.2's, unchanged.
- Receiver: fw/dongle, fw/motion/dongle_motion.c and src/dongle.py as in alpha.5: no HRT (the EGU path only), no SOF split, no crash log
  (no bootloader fallback: SWD only, CLAUDE.md), no watchdog hang record, no reboot log, no gap-side counters. Its images are byte-identical
  to alpha.5's (before the manifest; checked for `--grid125 --pll --usb-direct --channels 2478 --clock 256`, sha256 3cb4a666.., and the trace
  build, 9d045a17..); the shared trace recorder keeps the mouse's newer capture triggers out of the receiver's (TR_RX).
- `ko1 install`: `--no-hrt` and `--sof-split` removed (nothing to switch); `--no-reset-log` (mouse) stays. hyperdrako-panel offers no
  receiver switches for this release.
- Mouse: unchanged from beta.2 (alpha.7 + reset info; byte-identical to beta.2's builds).

## 0.5.2-beta.2 (2026-12-09) - beta

The receiver without the SOF split by default (it upset the timing target on hardware), HRT kept; switches to leave out what came after
alpha.5; the README rewritten; plan/51 (sensor probing).
- Receiver: **the SOF split is off by default** (plan/50, hardware A/B 2026-12-09): with it the set point's poll judging saw almost no
  reports and the derived target went anywhere (8.2 .. 109.6 us; at 8.2 every report a microframe late). HRT alone is the best build
  (CRCOK -> arm 11.9-12.5 us, target ~101 us, 0.008-0.18 % missed polls; alpha.3 / alpha.5: 14.3-14.4 us, up to 38 % in a run).
  `ko1 install dongle --sof-split` (`KO1_DONGLE_USBTOP=1`) builds it in; `--no-sof-split` is accepted and is the default.
- `ko1 install`: `--no-hrt` (receiver, with `--usb-direct`) and `--no-reset-log` (mouse) leave out the parts added since 0.5.2-alpha.5:
  with both, an alpha.5-like build that keeps the wheel-click release net. Recorded in the build manifest (`off`, and `on` for
  `--sof-split`) and the file name (`_NOHRT`, `_NORESETLOG`, `_SOFSPLIT`); the same switches as `KO1_DONGLE_HRT=0`,
  `KO1_MOUSE_BOOTLOG=0`. hyperdrako-panel offers them as switches.
- README: rewritten for the current state. plan/51: probing the sensor (its frame clock, LED_P on the 1.9 V rail, the probes ranked).
## 0.5.2-beta.1 (2026-12-09) - beta

First beta of 0.5.2: the receiver's SOF timing fix, the report gaps explained, the mouse's wheel-click fix, and why-did-it-reset records.
- Receiver: the USB interrupt split in two (the SOF stamped above Zephyr's lock: unusable SOF samples 0.4 % from 6-7 % under load), the
  gap-side counters (the 3.5-4 ms report gaps are the PC's, plan/50), radio losses ~1 per 10 min on 2478 accepted.
- Mouse: the wheel-click / side-button lost-release safety net; the boot log; the reset info (conditions snapshot, reboot log of stock's
  resets, watchdog hang record, a fault's stack words), all readable with `work/mouse_bootlog.py`, `work/ko1_dbg.py crash` and the panel.
- Build guard against initialised variables in our C; `ko1 link channels switch` re-links a cabled mouse.
- Tools: the Uno servo sketch, the Teensy's light-sampling commands; docs: SWD on demand for both devices; plans archived (plan/archive).
- Mouse: why it reset (MOD_RESETINFO, every source build; `KO1_MOUSE_RESETINFO=0` off): a conditions snapshot every 0.1 s (battery %,
  charging, link, USB, battery ADC) kept across a warm reset as "just before the reset"; a reboot log of stock's four software resets
  (which, caller, uptime, conditions); the watchdog's hang record (its NMI, armed 2 s after boot, cleared before every reset of ours and at
  the first ticks); 24 stack words above a fault's frame. `work/mouse_bootlog.py` and `work/ko1_dbg.py crash` print them;
  `work/btn_net_check.py` covers them (19 cases). The system-mode thread's inlined reset (the wired / wireless switch) cannot be wrapped:
  a warm start with no entry anywhere is that one.
- Build guard: a source build of the mouse or receiver with initialised variables in our C stops with a message (plan/42): the relinker
  places them correctly, but every harness and tool that reads stock's RAM assumes one shift. No current image changes.
## 0.5.2-alpha.7 (2026-12-08) - alpha

The receiver's SOF stamped above Zephyr's lock, the report gaps explained (most are the PC's), the mouse's wheel-click release fix and boot log.
- `ko1 link channels switch`: with the mouse on its cable, its link is cycled (a soft reset and a new connect), so it takes the new set; it
  never followed before (the receiver hopped alone). Without a cable it says to switch the mouse off and on.
- Removed: the `KO1_MOUSE_NO_TRIM` experiment switch (plan/50's stall tests).
- Mouse: a safety net for the buttons stock's engine keeps (the wheel click, the side buttons): a release lost to the one-channel edge scheme
  (an edge dropped in the lockout, the channel left un-armed) left the button down on the host until the next click. From stock's 1.024 ms
  tick (wrapped, fw/motion/mouse_motion.c bn_tick), from the first tick after boot: a button down, no lockout, its pin released for 2 ms ->
  the release, the press edge re-armed. `work/btn_net_check.py` (9 cases on the built image);
  `KO1_MOUSE_BTNNET=0` off.
- Mouse: a boot log in retained RAM (0x2FC0FF00; the same tick wrap, from its first tick): warm starts (a reset with power kept: fault,
  watchdog, software reset, flash) counted, each with the session before it; a cold start (power lost, incl. a deep brown-out) begins it
  again. `work/mouse_bootlog.py [--via receiver]`. The reset-reason register reads empty already at the first tick (cleared earlier at start-up).
  `KO1_MOUSE_BOOTLOG=0` off. `work/btn_net_check.py` covers it (12 cases).
- Receiver: the USB interrupt in two passes (plan/50, every usbdirect build; `KO1_DONGLE_USBTOP=0` off): a top pass at 0x40 stamps the SOF
  (and its frame number) above Zephyr's lock, then Zephyr's own handler runs at its level through its own wrapper. SOF samples the PLL
  could not use at 8 kHz under configuration traffic: 0.4 % (was 5.9-7.1 %). The arm is never scheduled behind the timer. usbdirect op 6
  reports the top passes and where each SOF was stamped. The endpoint model runs both passes.
- Receiver: usbdirect counts runs of microframes with a report waiting uncollected / with nothing armed (op 6); `work/rx_gapside.py`. The
  3.5-4 ms report gaps seen at 8 kHz are the PC not polling (plan/50), the 1.5-1.8 ms ones radio losses.
## 0.5.2-alpha.6 (2026-12-08) - alpha

Receiver report path above the kernel's lock (HRT), its yield, the watchdog hang record, the receiver's SWD recovery documented. Snapshot
of the state before the SOF timestamp split; link stalls still open (plan/50).
- Docs: both devices are recoverable over SWD with the Teensy (mouse `dfu2`, receiver `rxbl yes`); README, CLAUDE.md, the agent brief and
  bootstrap, README_ko1_flash updated (the receiver had been listed as having no recovery).
- plan/50: the link stalls traced on both ends at once (the mouse sends, the receiver ACKs on time, neither hears the other for ~1.6..4 ms,
  timing intact); a 30.72 s periodic run of gaps seen once; no 30 s constant in any stock image.
- Mouse trace: arm mode 5 also stops on 1 ms without a TR_TX point. Build: `KO1_MOUSE_NO_TRIM=1` (experiment: the slot clock trim ignored).
- Receiver HRT: IRQ 41 yields to Zephyr's irq_lock (BASEPRI) and the EGU, down to 0x60 for that once (plan/50): EP0 hung at 8 kHz under
  configuration traffic without it; under that load now 0.01-0.08 % late reports (the EGU path: up to 39 %).
- Receiver: the watchdog (stock's WDT010, 1 s) leaves a hang record through its NMI (PC, LR, uptime); every reset of ours clears that NMI
  first. Receiver trace: a link-stall trigger (reason 5) and a reason filter (`dongle_trace.py --reasons`).
- Mouse read lock: a frequency term (plan/50): a read timer more than 500 ppm off its slot clock (one boot in ~20) is followed instead of
  sawing; chain2 `rdrift`, `work/readlock_drift.py`. Mouse trace: arm mode 5 (`mouse_trace.py --wait-stall`, 4 resends in a row).

- Receiver report path above the kernel's lock (plan/49, with usbdirect, every source build; `KO1_DONGLE_HRT=0` for the old path): motion
  frames go from the radio interrupt to IRQ 41 (0x40), the report endpoint's one owner, no EGU, no stock queue. Measured: CRCOK -> arm
  13.1 us (was 15.7-16.2), the set point ~3.7 us later: every report ~3.7 us fresher at the same miss rate. Stuck-endpoint recovery and
  no arm during a TX FIFO flush (the wedge plan/39 saw, caught on SWD); dropped reports requeued whole. `work/ud_ep_model.py` (a dwc2 IN
  endpoint model). The receiver also keeps a reboot log of stock's own software resets.
- chain2: the receiver's IRQ 41 modelled as pended and prioritised on the hardware.

- Receiver crash log (every source build, plan/48): a fault on the receiver's radio core leaves a record in retained RAM and resets it
  (stock: a halt until unplugged); two faults within 5 s of boot in a row start its bootloader, where `ko1` flashes it without SWD.
  `work/rx_crash.py [clear | test N]`, `work/rx_crashlog_check.py`. Group 6 cmd 0x7E.
- SWD to the receiver: its MRAM map, boot selector and bootloader (plan/48, `out/analysis/bootsel/receiver_mram_dump.json`); the Teensy
  sketch's `rxbl yes` puts it in its bootloader with nothing written; `probe2`, `pcs` (PC samples without halting), `half`.

## 0.5.2-alpha.5 (2026-12-05) - alpha

Absolute positions as a feature (off), the sensor read audited, the dock screen's inactivity timeout.
- `--abs` (mouse and receiver, both with `--pll`; **off by default**): motion as 16-bit running totals (header 0x0A), the receiver reports
  total - baseline; a totals frame without its ACK is resent with its totals refreshed (merge on resend); wheel and buttons keep the ACK and
  the resend. Handshake: the connect's capability byte | 0x08, the receiver's downlink item 0xAE once per connect; until then relative, so
  an --abs mouse with another receiver stays relative. Chain simulator, 5 % frame and 5 % ACK loss: all counts delivered; 8 kHz age p99
  362.9 -> 238.7 us, p50 and 4 kHz unchanged. Hardware (4 kHz): every frame a totals frame, the counts as relative. Not yet: one way
  without ACKs and gated listening (the sequence bit, the duplicate rule and the radio set-up on both ends).
- `work/abs_status.py`: is --abs live (the mouse's and the receiver's build manifests, the motion frames' headers on the link). The receiver's
  manifest records abs.
- Sensor read audit against the PAW3950 datasheet (live registers, the read path traced): Motion Sync, rest, ripple, snap and downshift off.
  `MOD_RXFAST`: the SPI end reads the burst's RX bytes as two words and decodes from the copy (radio link up only; wired stays stock):
  read -> queue put 20.8 us (p99 21.0), no refused puts; with lead 32 the age median 109.4..112.8 us against 121.4 at lead 40. Receiver
  PLL target 99 vs 113 and the derived target's cold start measured.
- Dock screen: `--screen-timeout-mode inactivity`: the timeout counts from the mouse's last input (buttons held, wheel, motion), a screen the
  timer darkened wakes on input; `fixed` (the default) unchanged. Not flashed by its author.
- Open: radio 8 kHz delivered no motion on this tree in one hardware run (with and without --abs; frames mostly not received), not yet
  looked into.

## 0.5.2-alpha.4 (2026-12-05) - alpha

Wired 8 kHz fixed. Hardware-run by the agent on the user's devices.
- Wired 8 kHz: the reads every 125 us, not stock's 115 (`rd_period`). On the cable nothing set the read period (the radio's phase lock does
  it on the radio): 8696 reads/s against 8000 polls/s put two reads in one report 696 times a second, the wired jank (plan/25's unexplained
  696 Hz). Synthetic motion, the host's reports: wired 8 kHz 4.6 % doubled -> 0 in 240,000; wired / radio 4 kHz unchanged (0).
- `work/report_counts.py --wired`: the mouse's own reports over its cable.
- Parked, plan/46: the sleep states in use (the sensor never rests, every script ends with rest disabled; Competition writes long rest timers
  and disables rest again; the CPU idles in a bare WFI only), and the middle grounds for power without latency.

## 0.5.2-alpha.3 (2026-12-04) - alpha

The receiver PLL's penalty fixed; 8 kHz measured. Hardware-run by the agent on the user's devices. Wireless, sensor read -> host take:
**4 kHz median 121.5 us, p99 123..124** (0.5.2-alpha.2: p99 238, the median 114..152 from run to run); 8 kHz median ~120 us.
- Receiver PLL: the penalty comes back down (1 us after four clean windows, misses <= 1/1024) and goes up above 1/256 (was 1/64, and only
  up: one transient held the target up to 16 us early until the receiver restarted). ~0.2 % of reports a poll late.
- The receiver's source build passes its checks again (`work/dongle_native_check.py` now covers the set point's RAM, plan/40): receiver
  installs no longer need `--skip-tests`.
- `work/e2e_age.py` stream mode works at 8 kHz (both trace rings wrap and stop together).
- Mouse trace: TR_RADIO records which radio event and the link state. plan/39: at 8 kHz the radio interrupt preempts ~96 % of sensor
  reads (+5.4 us), and 2 % of reads miss their frame build: most of the 8 kHz tail.
- Plans: 43 (the unattended build / check / flash / measure loop), 44 (a chain ready for 16 / 32 kHz; the sensor's SPI from the PAW3950
  datasheet), 45 (a wireless algorithm against interference that cannot make things worse, proposal).

## 0.5.2-alpha.2 (2026-12-04) - alpha

(Tagged on a release commit on top of dfab56a, the middle-click fix; not an ancestor of later releases.)

Source only, fast clicks, the middle-click fix. Hardware-run by the agent on the user's devices. **Breaks:** the mouse's
patch pipeline is gone (plan/41): the mouse is built from source only; patched mouse builds, the mouse's `ko1 features` selection and the
`ko1 cfg` settings only patched builds answered are removed. The receiver: radio core from source, application core patched, as before.
- Receiver PLL (plan/40), with `--slot16` mice of this tree:
  - The set point is measured from the host, not a constant: while the mouse is idle the receiver arms empty probe reports at chosen
    phases and reads from the SOF records in how many microframes each went; the best arm phase minus safety minus R1 (measured) is the
    target. A sustained miss rate in use adds a penalty. `ko1 cfg pll --poll` / `--auto on|off`. Chain sim: on time and ~115 us at hosts
    polling at SOF + 4, 9 and 70 us (the old constant: 60 us older at + 70, misses at + 4); this PC: 100 us derived.
  - The mouse's slot clock trimmed (0xAD, capability 0xC7): measured against the host's microframes over long baselines, applied as
    single 62.5 ns ticks; the loop also measures keep-alives. The phase holds through pauses: isolated frames 4 / 10 / 25 ms apart all go
    with the poll after their arm (age ~122 us; before ~200, misses at 10 ms and up). PLL steps ~18/s -> ~0.3/s.
  - The ~17 % of first frames after a gap that went a slot later were stock channel hopping (a receiver built without `--channels`): build
    the receiver with `--channels 2478` (single channel, the recommended set-up); then none.
- Source only (plan/41): the source build no longer needs the patch composer (native modules from frozen data, `src/native_v5.json`; the
  frozen patched references `src/patched_refs.json.gz` for its checks); `ko1 install` builds from source by default; the patch-era C,
  receiver diagnostics and unused experiments removed; the presets keep only settings the source builds have. `ko1 cfg fps-status` /
  `fps-set` read the frame rate from a source build's manifest.
- Clicks (plan/42): `--click-left` / `--click-right {stock,fast,safe}` (fast: pressed once the top contact has been open the fast time, or
  the bottom contact closed; release after 3 read ticks closed; anti-slam applies), `--click-fast-us` (default 625: no press from any
  recorded touch or tap) and per button `--click-fast-us-left` / `-right`; the contact log `--click-log` with `work/clicks/record.py`
  (on the cable). Build-time toggles `--no-fix-a`, `--no-fix-b`, `--no-sds`, `--no-ce-static`. The user runs fast at 400 us on both.
- Fix: middle click no longer locked out after the first lift-off (btn_timer ended a lockout with an atomic set missing its value, so the
  middle hand-off flag stayed set); `out/stockdiff.py` now compares that argument too.

## 0.5.2-alpha.1 (2026-12-03) - alpha

An alpha snapshot of the whole chain measured end to end (plan/37..39). Hardware-run by the agent on the user's devices. Wireless, 4 kHz:
sensor read -> host take **117.9 us median, p99 121.6** (stock servo 202.5; the PLL at its old default 115 us 230.2).
- Receiver PLL: default target 100 us (`fw/dongle/pll.c`). The report is armed ~16 us after the frame's END and must sit ~12 us in the
  endpoint before the host's poll: at 115 most reports went a microframe late, steadily (invisible in the report spacing). Isolated motion
  frames (the first after > 1.1 ms; the mouse sends them at once, not on the slot) are no longer measured (each was a false step). The
  PLL's step runs after the frame's dispatch, parked for the next ACK.
- `--slot16` (mouse, with `--pll`): the slot and read timers at 16 MHz; the receiver's PLL steps in 1/16 us (capability 0xC6, step 0xAC).
- Mouse read path: the sensor burst starts before click-core's per-read work; the burst's DMA set-up in the global domain (~1 us an access) is
  not rewritten while nothing else used the SPIM. Read -> queue 31.5 -> 27.6 us. Recommended `--phase-lock 40` (was 45).
- `--status-yield`: motion before the link-quality report's chunks. fps-fixed 16k-b. The sensor's register access in every source build.
- Vendor C: batches 2..21 (button, macro, LED, battery, protocol, radio set-up, sensor start-up, SPI set-up, GPIO edge, rate apply, ...): the
  mouse runs 94 stock functions as our C; stockdiff and mutation-checked.
- Debug: the debug channel answered in the USB interrupt (`--usb-isr-debug`), Teensy SWD tooling.
- Mouse, source builds: a crash log (`fw/mouse/fault.c`, plan/34 step 2). Every fault (CPU fault or Zephyr's fatal error) leaves a
  record in retained RAM (PC, LR, registers, fault status, uptime; the last two kept) and resets the mouse instead of halting until a power
  cycle; two faults in a row, each within 5 s of boot, go to the vendor bootloader instead of a boot loop (`ko1` can flash it there,
  `ko1_flash.py --yes exit-bl` leaves it). `work/ko1_dbg.py crash [clear|test N]`. Proven on the device.
- Measurement: `work/e2e_age.py --period 0` (stream mode: slot-timed frames as in use, the host's take observed from usbdirect's SOF records);
  `report_counts.py`, `pause_starts.py`, `tx_kinds.py`, `sensor_regs.py`, `chan_compare.py`; TR_TX / TR_GRID / TR_STEP in the mouse trace.
- Chain simulator calibrated to the hardware (`chain2.HW_2026_12`: 128 MHz cores, arm margin, host poll, global-domain access cost, SPI
  time); regression tests hold the arm window and the age. Its IT-block guard now covers all RAM code.
- Known: the receiver's inline arm (MOD_ARMRX) wedged usbdirect's endpoint on the hardware: in, off. `ko1 cfg fps-status` fails on source
  builds (it queries the debounce module). The PLL target is tuned to this host's poll (next: host-agnostic).

## 0.5.0-beta.2 (2026-11-30) - beta

A beta snapshot: the mouse's timing measured and tightened on the device (plan/34). Hardware-run by the agent on the user's machine.
- Debug channel over USB / the receiver (`work/ko1_dbg.py`): `peek` (read-only, bus faults suppressed), `snap` / `diff` (boot-state
  snapshots), `synth` (synthetic motion: an octagon of counts after the sensor decode), `link wireless|auto` (motion over the radio with the
  cable in: unattended tests).
- Phase lock as an anchor (`--phase-lock 45`): off by more than 8 us corrected in one read, 2..8 us by 1 us per read, within 2 us none (the
  read period exactly the slot). Measured over 8 boots: queue wait 18.8..19.2 us (was 46..78 us, 9..120 us within a session), the read's
  phase to the slot the same on every boot within 0.5 us. `PL_SERVO=1`: the old per-read servo.
- Trace sampler: its put/take pairing follows the queue's real occupancy (the "300 us boots" were its own error).
- `ko1_flash --no-verify` reads back the last 4 KB anyway (an unverified flash lost its final block); flashing verifies by default.
- Mouse recovery: the factory boot selector (wheel + both side buttons at power-up) and SWD from a Teensy 4.1 (`tools/teensy/ko1_swdboot`:
  `bl yes`, `catchboot`, `reboot`, dumps), plan/33. `work/phase_boots.py`: per-boot timing, unattended.
- The boot recorder (plan/32) is off: it bricked a mouse (recovered).

## 0.5.0-beta.1 (2026-11-29) - beta

A beta: the source builds are the new base, everything below is experimental and checked in emulation and the whole-chain simulator; the
hardware runs are the user's. MINOR (below 1.0 a MINOR may break): `--queue-depth` replaced `--motion-queue` on source builds.
- Source builds (`ko1 install mouse|dongle --from-source`): both radio cores linked from stock as source plus our C (plan/26). Mouse: 49 stock
  functions in C (the motion path, the radio and slot code, link control, rates, long messages, the settings command, the sensor thread, the
  wheel); `--motion-c GROUPS` (sensor, queue, radio, wheel) / `--stock-motion`; `--without MODULES`; `--no-hot-ram` refused with our C
  (`motion_cb` from flash breaks the link, plan/27). Checks: native / own / dongle-native equivalence, RAM moved by 1 MB, the manifest read back;
  the dongle's checks translate a build whose RAM moved.
- Dongle `--usb-direct` (plan/30): the mouse's HID IN endpoint armed by the dongle itself, Zephyr out of the report path (SOF read in our
  interrupt wrapper, the completion read from the endpoint, its interrupt masked, Zephyr's writes refused), arm on arrival (`ko1 cfg usbdirect`).
- `--pll` (plan/31, mouse and dongle, experimental and off by the user's verdict: it feels wrong): the radio slot phase-locked to the SOF.
- Mouse: the phase lock (`--phase-lock`, default 45; 0 off), `--grid125`, `--onset-read`, `--fps`, `--queue-depth`.
- Diagnostics: the mouse trace (`work/mouse_trace.py`, per-read counts, `--sampler`: a record per 64 reads for ~8 s), the dongle trace
  (`work/dongle_trace.py`, `--trigger`: a capture around a slip), the poll probe and the per-microframe poll count (`ko1 cfg usbdirect
  --probe`, `--clear-polls`), `work/usbmon_gaps.py`, `work/pair_rec.py` (against a reference mouse), `work/chain_state.py` (a per-session
  fingerprint and its diff).
- Found and kept: the host skips ~2-4 % of microframes on the mouse's endpoint (measured on the dongle); the mouse's clock -18 ppm against
  the host; the open-loop FLL (~2000 ppm) only without `xtal`.
- Analysis: the whole-chain simulator runs both images with CPU time and preemption (`out/chain2.py`) and reproduces the 8 kHz traces; peripheral, RAM and module-claim ownership tables (`out/analysis/zmap`). The motion path in C composes onto module builds (`out/motion_patch.py --on`).
- Mouse: `motion-queue` (experimental): the radio's motion queue holds 1..8 reports (`ko1 install mouse ... --motion-queue 2`; stock 8; `--motion-queue.read 125`: one read a
  slot at 8 kHz). Stock reads every 115 us and sends every 125, so its queue is full while the mouse moves. +0 on every path.
- Mouse: `queuestat` (diagnostic): the motion queue's fill level at every read, `ko1 cfg queuestat`. No build manifest with it (the S-CMD site).
- `ko1 install`: backups hold the whole image. Before, they stopped at the stock length, without the modules' code behind it: **mouse backups of patched builds in `backups/`
  from before this are not complete; do not restore them.** `ko1 fw dump --whole` does the same by hand.
- The button service's reference model no longer replaces click-core's (the click-core / anti-slam checks ran against the wrong one and stopped with an error).

## 0.4.6 (2026-11-21)

State at this release (it supersedes the entries below where they differ: the pair veto, the re-send / refresh and the burst-call tick are gone):
- Mouse (buttons): the button service owns all five buttons. Left / right SPDT, per button `safe` (latch) or `fast`: `buttons.fast-us`
  (.left / .right, 0..3000 us, 0 = press at the top contact's break, from the edge interrupt); a fast press not yet at the bottom contact is
  released only after the top contact has stayed closed `buttons.fast-release-ms` (default 3; break bounces no longer release it); a 5 ms
  settle after every release (only the bottom contact presses meanwhile). Middle / side: a level held 4 ms. Edges from stock's own GPIOTE
  channels on the four contacts (adopted, re-linked after sleep / wake; the free channels stay free, so eager-wake gets one). Stock's own
  edge paths are shut (its engine lockout held, SENSE off on the service's pins: its SENSE handler wrote the radio's one-shot button byte and
  made phantom / storm clicks). The read-tick sample runs at the SPI-end interrupt's exit, after the read's decode and send, and only while
  the sensor driver reads (nothing in front of the sensor read any more). No button message of its own.
- Mouse (anti-slam with buttons): one slam window from the sensor's lift state, the same for every mode: from a real lift through the landing
  to `anti-slam.window` after it; presses are not committed while it is open, releases never held. `anti-slam.pair` / `.lifted` are
  click-core's and refused with buttons.
- Mouse: `buttons.stats=on` and `ko1 cfg hangstat`: reads finishing and button interrupts since the last readout, the sensor driver's state,
  the anti-slam window, stock's pressed mask against the mask the radio last accepted (a dropped button message shows as the two differing).
  eagerstat page 4 (button counters, live edge channels).
- Build: path and xtal default to assembly (their C made tracking worse on the mouse); anti-slam, click-core, click-irq default to C (the
  assembly stays as the cost reference). C is compiled with single-instruction IT blocks (the emulator the checks run on mis-executes longer
  ones). `--irq-level 4` belongs in every build: without it the reads jitter across the frame build (4..30 % of 4 kHz reports off the grid).
- Known open: a hang after some time on wireless (no fault recorded; `hangstat --via receiver` while it is stuck); an occasional release lost
  after a drag (suspected: the radio dropped the button message; `hangstat` shows it); the timing services restructure (plan/24).

### Earlier, unreleased notes folded into 0.4.6

- Mouse (buttons): no button message of the service's own any more: the re-send, the refresh and their options are gone. With them off the
  receiver's phantom button reports stopped (2026-11-20, on the mouse); the radio gets exactly stock's button messages. The service keeps the
  decision (latch, single-contact 4 ms, anti-slam's landing window and pair veto) and reports through the stock report function.
- Mouse (buttons + anti-slam): the pair veto, in the latch. A slam throws both plungers at once (2026-11-04 pin log: 34 of 40 slams had the
  other NC break within 0.5 ms, 1 of 22 real clicks). Each NC break is stamped (TIMER021, or 022 next to its owners; free-running 1 MHz, read
  on contact changes only); a press commits at its NO make, ~0.84 ms after its NC broke, so the other button is known by then: both broke
  within 1 ms and the other was not already down -> no press on either for `anti-slam.pair` ms (default 5), one still down after that is
  reported then. A click with the other button resting, a chord, two clicks 3 ms apart: at once. The landing window alone missed slams
  without a clear lift and landings the lift-off thread saw late.
- Mouse (buttons + anti-slam): the landing window is back. A slam drives resting fingers into the buttons, and those are real presses (the
  bottom contact closes), so the latch alone takes them; without stock's engine the stock landing lockout had gone too. anti-slam now goes
  with buttons: its lift-off thread hooks raise the window flag after a real landing (anti-slam.window, .minlift, .lifted), and the service
  takes no press while it is up (a press still held when it closes is reported then; releases are never held). anti-slam's lift / landing
  hook checks run with buttons too. buttons' RAM packed into its own 11 bytes (the refresh count no longer touches plock's).
- Mouse (buttons): every mouse button is the service's now, not only left and right: middle (P2.05) and the two side buttons (P1.07, P1.09)
  are single-contact switches, read at every read tick, a level counting once it has held 4 ms (bounce, slam chatter and bad reads all last
  far less); the stock debounce engine's reports and timers are dropped for all five, and the delivery / refresh keeps all five true on the
  receiver. Each GPIO port is read once per sample. Read tick ~274 instructions. plock's cost gate now measures plock alone (its image and
  its reference without buttons), so a selection with both no longer charges the button service to plock.
- Mouse: **`buttons`**, the button service (plan/23, fw/core/s_btn.c), replacing click-core, anti-slam and click-irq. Left and right are read as
  the SPDT latch of the debounce references: bottom contact closed = down, top contact closed = up, both open = no change, both closed = a bad
  read (ignored). No added latency on either contact, no timers, immune to bounce and slams. Its own GPIOTE channels on all four contacts
  (both edges) plus a sample at every read tick; reports through the stock report function (profile mapping, wired and wireless); wireless,
  a press / release the radio did not take is sent again at the next tick and the state is refreshed every `buttons.refresh` ms (default
  100). Checked end to end through the linked sites of each composed image (the read tick's burst call, the GPIOTE interrupt chain, the
  report function) on scripted contact waveforms: clean click with bounce on every contact, slam, all-closed bad read, partial press, double
  click, lost edges, a full button queue; tests/test_buttons.py runs that over a matrix of compositions. Read tick ~135 instructions.
- Mouse (fix, C click core, wireless): `click-core.refresh` (default 100 ms, 0 = off): the unchanged button mask is sent again this often.
  The receiver keeps the last button message it got and the mouse only sends on a change, so a phantom or a lost release stayed on the
  host until the next click (2026-11-20: left + middle + side + extra held 16 s while the mouse's last mask sent was 0x00); now at most
  100 ms. 10 one-byte messages a second. New mutation `norefresh`.
- `ko1 cfg eagerstat`: up to 10 tries for the stats reader over the receiver, and a note when it falls back to crashlog's pages.
- Mouse (diagnostic, eager-wake.stats=on + C click core): a send spy on stock's send veneer records the OR of every button mask the mouse
  sends (button_main, macro engine, delivery), how many had bits beyond left / right, and what the macro mask ever held; `ko1 cfg eagerstat`
  says whether the mouse ever sent middle / side / extra (2026-11-20: phantom left + middle + side + extra bundles of 0.13 ms during motion).
  clickwatch flags presses under 2 ms as PHANTOM?.
- Tool (clickwatch): re-scans for KO-ONE input devices every 2 s and listens to new ones (a switch to the cable makes the mouse another
  device: a session went blind after it), notes devices that go away, and starts the comparison again when the mouse's counters restart
  or it switches wired / wireless (instead of reporting hundreds of false MISSED presses).
- Mouse (fix, C click core): the report delivery touches only the bits of the buttons click-core owns; every other bit stays as stock last
  sent it. Composing the whole mask from stock's words included the macro engine's virtual buttons (0x23009C70), which stock ORs into press
  reports but not into releases: re-sends could put back macro bits a release had dropped (phantom middle / side / extra presses,
  2026-11-19 clickwatch export: left + middle + side + extra together for 115 ms, right + extra for 5 ms).
- Mouse (fix, wireless, C click core): fast clicks merged into one long press (2026-11-19 clickwatch export: 5 clicks in 0.75 s reached the
  host as one 746 ms press, 4 presses missed). Stock clears a released button's bit in its pressed mask only when the button_main thread
  runs; starved during fast flicks, the release waits there and every press after it finds the bit still set, so nothing is sent. The
  delivery check now takes the bits of the buttons click-core owns from click-core's own state (stock's bit: 1 << (function - 1) for a
  mouse-button profile entry), so a release goes out within a tick whatever button_main does. New mutation `ownmask`. clickwatch: a MISSED
  lists the long presses just before it.
- Tool: `ko1 clickwatch` (Linux, sudo): a background click logger. Every press / release (all buttons), wheel step and the motion around
  them as the host sees them (evdev), in a rolling window (default 60 min) and a JSON-lines log, compared with the mouse's own counters
  (eager-wake.stats=on + click-core): STUCK (the host holds a button the mouse says is released), MISSED (presses the mouse reported that
  never reached the host), RESENT (the mouse re-sent button reports). Local page http://127.0.0.1:8777 (timeline, anomalies, recent clicks,
  CSV / JSON export); Ctrl-C writes a final export. "Weirdness happened" marks (the page's button, M, or Enter in the terminal) save
  the 20 s before them (--mark-s) as their own clip with the mouse's counters read at that moment.
- Mouse (fix, wireless, C click core): stuck buttons and missed clicks during fast flicks. Stock sends the button report (send type 7) from the
  click report function for a press and from button_main for a release and ignores the result; with the radio's transmit queue full of motion
  frames the send fails (returns 6) and the report is gone (a lost release = the button stays down on the host; 2026-11-19: left stuck with
  click-core's presses = releases and the button queue never full). Now every regular read tick compares the pressed mask with the last mask
  the send got through and sends again until it goes. `ko1 cfg eagerstat` shows the re-sends (page 3). New mutation `noretry`.
- Mouse (diagnostic): with `eager-wake.stats=on` and click-core, `ko1 cfg eagerstat` also shows per button the presses / releases click-core
  reported, its logical state, the contacts now and the release-fallback byte, the landing window's held presses, pair vetoes and the core's
  lock: run while a button is stuck, it says whether click-core missed the release or reported it and it was lost after (2026-11-19: left
  stuck after fast clicks with flicks, the button queue never full). +4 instructions per click report.
- Mouse: no assembly left in a `--impl c` build of the daily selection. click-core's glue into the stock button engine and the read tick
  (WCLK, WEDG, WDSP, WTSK) is C (fw/features/click_glue.c); where a hook displaced a stock function's first instructions, the C code goes on
  through a generated entry thunk (out/thunk.py: stock's own instructions, literals and calls re-encoded, then a jump behind them; anything else
  that depends on where it sits is refused). S-CMD's site is `mov r0, r4; b.w s_cmd_site` and the C dispatcher ends in the stock reply code
  itself (its shim is gone); interrupt masking is one intrinsic header (fw/include/irq.h, as CMSIS). The register-saving wrappers (WCKR / WPIN, the asm-reader call) are
  compiled only for selections with callers in assembly (click-irq.impl=asm, clicklog, btn-resync, crashlog / plock / rlock readers).
- Composer: C sections are linked against the others' last positions with a scratch address for any in the way, and the placer repeats until
  no address moves (fastguard on + fast-us 400 failed to link: two sections in one slot).
- Mouse (fix, click-core): stuck buttons and missed clicks under heavy motion. Every click report goes into the button queue (k_msgq, 7
  entries, read by the button_main thread); stock puts with no wait and, when the queue is full, PURGES it and puts again, so every pending
  press / release was thrown away (a lost release = the button stays down on the host). Now (a) our reports check the queue with interrupts
  masked and wait a tick while it is full (never lost, at most a tick late; counted, shown by `ko1 cfg eagerstat`), and (b) both stock
  producers drop their own new event instead of purging (worst case one lost scroll step). C click core only (`--impl c`); the purge fix in
  both. New mutations `noqfull`, `purge`.
- Mouse: **S-READ** (plan/22 section 6 step 2, fw/core/s_read.c): vector 418, the read timer's interrupt, is ours, in C. It does what the stock
  handler did (read 2026-11-19: the event, the tick divider and the driver's tick op, the scroll wheel's dividers and decoder, PM, reschedule) and
  owns the read: eager-wake's extra read, the skip and retime's restore are branches in it; a skip no longer leaves the handler (the wheel keeps
  running). Checked: the stock handler and a model agree; S-READ equals the model on random regular ticks; its eager parts against the model.
- Mouse (fix, request mode): (1) a request only while the read timer runs (its count moves): a read pended while the mouse sleeps touched the SPI
  with its domain possibly off, the suspected cause of request-mode freezes that stopped the whole core (no hang or dump record could be
  written); (2) the skip after an eager read is decided at its decode: only one with motion skips the next read (15% of eager reads were empty).
  New mutations `norun`, `skipmot`.
- Mouse: eager-wake's assembly is retired: C (fw/features/eager_wake.c) is the only implementation (`eager-wake.impl=asm` builds C).
  Retired with it, as they existed only in assembly and needed rlock: `eager-wake.mode=direct` (hung the mouse) and the `motion-edge`
  diagnostic (`modbuild.RETIRED`). With rlock, eager-wake needs mode request and live-delta.
- Correction: the stock read ISR's second call is the scroll wheel's decoder, not a report call (the skip cost a wheel sample, not a report).
- Mouse (diagnostic): `eager-wake.stats=on` (C only, `--impl c`): per-stage counters for eager reads (MOTION edges handled, requests, eager
  reads run, SPI bursts they started, their decodes and those with motion, regular decodes, requests merged into a regular read), read by
  `ko1 cfg eagerstat` without crashlog, which names the first stage that loses reads. The reader is the first C client of S-CMD
  (fw/features/ew_stats.c, GET 0x96 length 14, reply 'E'): S-CMD now owns the site whenever a C client is selected. Cost: +6 instructions per
  decode (its own ledger gate against stats off), every other row +0. New mutations `nosc`, `noflight`; S-CMD's mutations cover the C client.
  plan/22 section 6 step 1: to find why request mode does nothing on wireless.
- Mouse (fix): eager-wake with click-core: the click filters count read ticks, and an eager read (request) or a moved read (retime) is not a
  regular tick, so it shortened the fast press / release filters and the release fallback ("retime with C seems to skip filtering"). The
  eager read now sets a mark (STATS+91) around the tick op (retime: on the moved read) and click-core's poll skips that read. asm and C;
  new mutation `nomark` in both modules, caught by both models.
- Composer: `xtal`'s RAM (the state byte and the onoff client + spec) is declared without plock (with plock it was already in plock's).
- plan/22 section 6: the sensor and click path owned in C, in five steps.
- Mouse (finding): `rlock` is broken on hardware with pauses / lifts: the wireless link dies after the first one (README_rlock.md). C, the
  daily selection + live-delta, works with lifts, so eager-wake request + live-delta (no skip) is the build to use.
- Mouse: `crashlog` with `rlock` (fault catcher only, `crashlog.hang=0`): rlock's GET 0x96 handler passes every request it does not answer to
  crashlog's reader, so `ko1 cfg crash` works on an rlock build. For finding the rlock crash.
- Composer (plan/21 M0): modules declare their STATS RAM and the hardware they own (timers, IRQ vectors, DPPI channels); compose() derives
  conflicts from the declarations and refuses two modules editing the same bytes. Images unchanged. `modbuild.py resources` prints the map;
  `tests/test_resources.py` requires every refused pair to be explained by a declared resource or an edit overlap (all 48 are).
- Notes: `plan/archive/21-integration-architecture.md` (services, extension points, lifecycle harness, rlock retired, new code in C).
- Mouse (plan/21 M1): S-CMD, the GET 0x96 dispatcher, the first service in C (`fw/core/s_cmd.c`, `fw/include/stock.h`). When two or more
  readers are selected (crashlog + clicklog, rlock + crashlog) it owns the reply site and calls them as clients in priority order (rlock,
  crashlog, clicklog), the stock reply when none answers; the readers' ad-hoc chains are gone. One reader alone keeps its direct hook (images
  unchanged). Checked against the legacy chain build on every request length 0..20 with codes and pages (reply, r3..r7, RAM, writes, return);
  the readers' own checks run through it; mutations caught. **Hardware (2026-11-19): manifest, crash record, eagerstat pages and the contact log
  answered through it; the stock reply for the rest.** `ko1 fw flash --fast` measured: 11.6 s against 15.0 s for erase + program + verify.
- `ko1 install --fast`: flashes with `ko1 fw flash --fast`. `--impl c` (or `asm`) sets `<module>.impl` for every selected module that has a C
  version (eager-wake, path, xtal, anti-slam, click-core, click-irq); a module's own `--<module>.impl` wins.
- Hardware (user, 2026-11-19): the daily selection with all six modules in C works.
- Mouse: path, xtal, anti-slam, click-core and click-irq in C too (`fw/features/*.c`, `<module>.impl=c`; default still assembly). Identical to
  the assembly under a new differential test (`out/difftest.py`: the same random states through both, every peripheral write, RAM byte,
  stock call and exit compared; 0 differences in every converted function, in the daily selection and in variants); every mutation caught or
  n/a (49 / 14); the click core costs 60..66 instructions per unchanged tick against 82 in assembly. New cost rule for C builds: no costlier
  than the same selection in assembly on any ledger row (the relative gates run on that assembly build). `tests/test_c_modules.py`.
- Finding (plan/22 section 2.1): click-core's filters count read ticks, and eager-wake (request and retime, assembly and C alike) adds or
  shortens a read at motion starts: a filter step can be lost at a press-then-move. Not fixed yet.
- Notes: `plan/archive/22-c-conversion.md` (what the conversion showed, the plan for the remaining modules).
- Mouse: eager-wake in C (`fw/features/eager_wake.c`, option `eager-wake.impl=c`; default still the assembly): retime, request on the stock,
  plock and rlock timer layouts, crashlog's counters; every mutation a `MUT_*` switch. Same checks as the assembly (5 selections: all pass,
  every mutation caught or n/a). Smaller code (edge 156 vs 180 bytes, read ISR 64 vs 72, per read 72 vs 76) and the same instruction counts on
  every measured path but the per-read one (+2). The build has a generic C module path (`c_functions`): one placer entry per function.
- Notes: rlock alone fails on hardware too (user, 2026-11-19): a regression in rlock itself since 2026-11-13; parked.
- Mouse: plock + eager-wake request + live-delta + crashlog in one build, the locked read without rlock's second timer (plan/21 section 7).
  plock's reader is an S-CMD client; next to plock, eager-wake's counters move to STATS + 140 and the hang catcher's block packs into
  148..175 (both were inside plock's 176..190). **Fix found by the hardware smoke test:** request mode's spacing test assumed the stock timer
  layout (period in CC0); under plock CC0 is the read and CC1 the period, so it now uses CC0 / CC1 as on rlock's timer, and the check models
  plock's layout. eager-wake retime with plock is refused (it would move plock's read). Other images unchanged.
- Composer (plan/21 M2): extension points. The GPIOTE interrupt (software ISR entry 105) is the first: the composer orders its clients
  (click-irq, eager-wake) and gives each its next hop; click-irq no longer names eager-wake, eager-wake no longer steps aside for click-irq.
  All 46 test images byte-identical.
- Build: `out/cbuild.py`, C for the firmware: the bundled clang 18 (`ziglang` 0.13.0 in `.tools/`, here or in the parent folder) compiles for
  the Cortex-M33 (-Os, one section per function), links each section at the address the placer gives it against stock symbols as absolute
  addresses, and refuses any section left unplaced. `tests/test_cbuild.py` (skipped without the toolchain): placement, symbol resolution,
  same source -> same bytes.
- Flasher: `ko1 fw flash --fast` (experimental): 0.3 ms per packet instead of 1 ms and shorter bootloader waits; every packet is still
  acknowledged and the whole image verified. Prints the time of erase + program + verify.

## 0.4.5 (2026-11-18)

- Mouse: `rlock.lead` defaults to 92 us (was 80): the read 92 us before the frame build, the largest lead the 125 us slot keeps unclamped.
  `ko1 cfg lock-lead` still changes it live; `--rlock.lead 80` gives the old one.
- Tools: `work/motion_rec.py rec --name PART` records any mouse (e.g. `--name endgame`); an empty recording says so instead of crashing;
  `show` names a frame / report beat only when its line holds at least 2 % of the count residual (before, it explained noise lines with the
  nearest 13.3k fold).

## 0.4.4 (2026-11-18)

- Mouse: `eager-wake.mode=request` works with `rlock` (needs `live-delta`; excludes `motion-edge`). The read stays locked to the radio slot
  (rlock, TIMER021); a MOTION edge after a pause pends rlock's own read interrupt (IRQ 41) and WERQ, in front of rlock's handler, does one extra
  read there (TIMER021 untouched, so the lock is untouched). Only while locked, never within 50 us after a read or 20 us before the next.
  Checked on the real code against models (WEWV on TIMER021, WERQ in every request / event / driver / lock state), every eager-wake and rlock
  mutation caught or n/a, the ledger gate passes. Before: rlock + eager-wake could only run the old direct mode, which hangs the mouse.
- `ko1 install`: rlock + eager-wake request no longer asks for `--irq-level 4` (only the direct mode reads from the GPIO interrupt).

## 0.4.3 (2026-11-18)

- Mouse: `eager-wake.mode=request` together with `live-delta` drops the skip-next-read. With live-delta a frame carries the motion not yet
  sent (sums - BASE) instead of one queue entry per read, so the extra read leaves no backlog: it only lets the next frame carry the motion
  start earlier, and every regular read stays on the grid.
- Tests: the suite's memory use (Unicorn emulators in reference cycles; up to ~59 GB) is collected per mutation job and periodically in the
  emulator wrappers; mutation workers are capped at 8 and replaced every 8 jobs. Peak for the whole suite ~46 GB -> it finishes.
- Tests: three stale expectations fixed (eager-wake's default is idle-ms 50 and its wrapper sits in software ISR entry 105; rlock with
  eager-wake needs mode direct; mouse abs is a modular build and the main dongle set carries abs).
- Tools: `radio_runs/measure.sh` (one session: builds, polling, servo, channels, then the report timeline and the dongle's chain / link
  counters at 4 and 8 kHz). First run and reading: `out/analysis/radio_tighten_20261118.md`.

## 0.4.2 (2026-11-18)

- Tests: `test_e2e_slow_clean_stream` built touching bursts and lacked an import (failing since 0.3.1); request mode has its own module test selection.
- Mouse (fix): `eager-wake.mode=request` skips the next regular read after its extra one. Stock queues one radio entry per read with
  motion and sends one per frame, so the extra read left the queue one entry ahead for the rest of the movement: every wireless report one
  period old until the next pause (felt at touchdown after a lift). Now one entry per period again, and the read grid still does not move
  (1 kHz and above).

## 0.4.1 (2026-11-18)

- Mouse: rlock + eager-wake is refused unless `eager-wake.mode=direct` is given (or motion-edge needs it): with rlock eager-wake could only
  be the direct mode, which hangs the mouse, and it was chosen silently.
- Mouse: `eager-wake.mode=request` (experimental; the default stays `retime` until it has run on the mouse): the MOTION edge only asks the read's
  owner for one extra read, as the reference drivers do (Zephyr's PixArt driver: the motion interrupt submits work, never reads; out/analysis/
  eager_wake.md section 16). It sets a request flag and pends the read timer's interrupt (IRQ 418) in software; the wrapper on vector 418 then
  calls the driver's tick op itself, in the read's own interrupt and through its gates, and runs the stock ISR's exit steps. TIMER130 is never
  touched, so the read grid keeps its rhythm (no phase jump, the likely cause of the jagged feel with `retime`). Only if the last read started
  >= 50 us ago and the next is not due within 20 us; a compare event at the same time leaves the read to the stock ISR.

## 0.4.0 (2026-11-18)

MINOR: the recommended build behaves differently. `eager-wake` goes from inert to active, click-core takes left / right away from the stock
debounce engine and Speed Click, and `eager-wake.idle` is now a time (`eager-wake.idle-ms`, default 50 ms) instead of 8 reads.

### Install and tools

- `ko1 install` / `ko1 features`: one flag per feature (`--click-core --click-core.left fast --click-irq.fast-us=800 --no-eager-wake --dongle.xtal`),
  values with a space or `=`; translated to the comma lists, which still work (mixing both for one device is refused). Same image as the comma
  form (checked byte for byte apart from the manifest build time).
- Every patched build carries a build manifest (version, build time, selection, every option); `ko1 features installed` reads it live, `out/
  manifest_patch.py show X.hex` from a file. Nothing changes on any hot path.
- `ko1 cfg crash [--clear | --test]`, `ko1 cfg eagerstat [--seconds N]` (eager-wake armed or not, edges handled, re-times, the read timer's period and
  count, the sensor driver's state), `ko1 cfg clicklog record | tune | compare`.
- `ko1 cfg clicklog compare` (fix): clicks are paired with the PC's by time, not by position (a top-contact flicker shifted every later pair and showed
  as "shallow clicks held 70 ms"); flickers are counted apart; the PC capture runs until the contact log is drained.
- `work/motion_rec.py rec | show | gaps`: records the report stream from evdev; timing against the PC (drift, USB microframe slips), the count
  spectrum (sensor frames against reports), and the gap histogram with a suggested eager-wake stillness.
- Dongle: `chainstat`, live statistics of the report chain from radio frame to USB host (`ko1 chain start | live | once | stop`). Excludes `ruler`.
- Tests: mutation checks stop at the first failure, run the mutated module first and run in parallel (`modbuild.py --jobs`): the production
  selection's full mutation check takes ~36 s instead of 20..30 min.

### Clicks

- Mouse: click-core **owns** the buttons it runs in fast / safe mode: the stock edge handler re-arms the pin and runs the core (WEDG), the stock
  debounce engine starts no timer for them (WTSK, so Speed Click's work item is never scheduled), and the four contact pins stay connected with
  their pull-ups (WPIN, one pin per read tick). Fixes the crash with `debounce-fixed.pre` > 0 (Speed Click's work item re-queued while queued
  corrupted Zephyr's timer list: precise bus fault in `remove_timeout`, 3 records) and clicks not working with Speed Click off. `debounce-fixed`
  now applies to middle and side only (and to a button left in `stock` mode).
- Mouse: `click-irq`, experimental (needs click-core): the NO contacts get GPIOTE channels, so a safe press is reported at the NO edge; a fast
  press is timed from the NC edge by a hardware timer (`click-irq.fast-us`, default 300; 0 = no filter; `.left` / `.right` per button). Run on the
  mouse since 2026-11-17. Next to a TIMER021 owner (rlock, probe, pin-poll, motion-edge) its timer moves to TIMER022 (IRQ 42; unused by stock),
  so it now combines with `rlock`.
- Mouse: `click-core.fastguard=on`: a brief touch of the top contact no longer releases a fast hold that has not reached the bottom contact.
  `click-core.relfbf=MS` (fast) and `click-core.relfb=MS` (safe): release a press whose contacts are both open that long (a missed release).
- Mouse (fix): with click-irq, the read-tick fallback filter follows `click-irq.fast-us` (it was a fixed ~2 ticks).
- Mouse: `clicklog`, diagnostic: a microsecond contact log for the fast-us tuner. Not for the daily build (it reads both ports every tick).
- Mouse: `btn-resync`, experimental: re-sends the stock button byte until the radio queue has it (stock fire-and-forget bug, below).

### Motion

- Mouse: `eager-wake` works for the first time. Its wrapper sat on IRQ 308, which is dead on this core: it never started an early read, and its
  MOTION channel, once armed, stayed armed and raised IRQ 105 on every MOTION edge for nothing. Now on IRQ 105 (behind click-irq's wrapper when
  both are selected), and it **re-times** the read instead of calling the sensor driver: the MOTION edge after a stillness moves TIMER130's next
  compare to now + 8 us (checked by a second capture; a late write puts the period straight back), and a wrapper on vector 418 restores the
  period. Every read is still the stock read; eager-wake only moves the grid once per stop. The first rewiring called the driver's tick op from
  IRQ 105 and hung the mouse within 20..30 s (kept as `eager-wake.mode=direct` for diagnosis only, needs `--irq-level 4`).
- Mouse: `eager-wake.idle-ms` (1..60, default 50): the stillness before eager-wake arms, as a time at any polling rate (at most 254 reads: 63 ms at
  4 kHz, 31 ms at 8 kHz). The old default, 8 reads = 2 ms at 4 kHz, fired ~88 times a second during slow aiming (in-movement gaps reach 1..3 ms) and
  felt jagged. `eager-wake.idle` (reads) still works.

### Crashes and hangs

- Mouse: `crashlog`: a fatal error (HardFault, bus / usage fault, oops, panic) writes a record to MRAM (survives a power cycle) and resets the
  mouse instead of the stock halt that needed a power cycle. Verified on the mouse (`ko1 cfg crash --test`).
- Mouse: `crashlog.hang=MS` (EXPERIMENTAL, default 0 = off): a CPU never idle for MS (a loop or an interrupt storm) is recorded (reason 100: where
  the CPU was, which interrupts, the sensor driver's state) and the mouse reset; hold left + right 5 s for a manual dump (the key threads' wait
  states) when it freezes with the CPU idle. The first version reset the mouse on false hangs: its 2 ms sample period was 8 read periods on the
  same crystal, so every sample landed in the read interrupt, and stock's keep-awake spinner (a priority-14 thread) counted as busy. Now the
  period is random (1.5..2.5 ms) and priority >= 14 counts as idle.

### Findings

- GPIOTE130's interrupt on the mouse's radio core is IRQ 105, not 308 (measured 2026-11-17).
- Stock bug: button changes are sent to the radio only while the link is up and never retried; a release during a dropout stayed held at the host,
  a button held at power-on was never seen.
- Report timing (`work/motion_rec.py`): the mouse sensor runs at ~13.7k frames/s (with `fps-fixed=13.3k-b`), so each report carries 3 or 4 frames at
  4 kHz (1 or 2 at 8 kHz): a count ripple at ~1.7 / 2.3 kHz. Wired, the read timer drifts ~34 ppm against the PC's USB clock: a USB microframe slip
  zone every ~3.9 s, up to ~90 us. Through the receiver at 4 kHz the dongle's reports drift ~50..250 ppm: slip zones every ~0.75 s (stock runs its
  SOF servo only at 8 kHz).

## 0.3.1 (2026-11-17)

Link telemetry and channel choice on the dongle (a PATCH release: new experimental and diagnostic patches; the daily build is unchanged and
nothing that worked stops working).

- Dongle: `linkstat`, link counters on the radio core: per channel of the hop set the good frames, CRC and address errors, and RSSI (mean,
  best, worst, and of bad frames); per slot phase the good, bad and empty slots; hops, slot ends and empty runs. Read with `ko1 link live`
  (a refreshing table, `--log` to JSON lines) and `ko1 link once`. Run on hardware: 0.006 % frame errors at about -40 dBm, and 127..278 hops/s
  coming from silent slots, not from losses.
- Dongle: `chanset`, the link channels by setting (dongle only: the mouse takes whatever set the dongle sends at link-up):
  - `--channels F1,..,F5`: your own 5 channels;
  - `--channels F` (single mode): one channel and no switching. Once the radio is on the channel, the dongle also skips stock's silent-slot
    hop step;
  - `--channels auto`: at every dongle start (~25 ms, before the link) a scan of 2402..2480 MHz picks the quietest channel and holds it;
  - at run time, `ko1 link channels` (show / `set` / `clear`), `ko1 link channels scan` (the band as the dongle heard it, and the pick) and
    `ko1 link channels switch F` (move a running link now and measure the outage, with `linkstat`).

  The override set at run time is forgotten at every dongle restart, so a built-in setting wins after a flash. A set within 2 MHz of the
  dongle's search channels is refused, and stock is kept.

  Run on hardware: a single channel at 2478 MHz (0 errors in 20,600 frames, 0 hops/s), and the auto scan (real readings, a sensible pick).
- Dongle (fix, before any release): the first single-mode version left the dongle on its search channel after a connect, so the mouse never
  linked (hardware, 2026-11-16). The skip now needs the radio itself tuned to the channel. A connect-sequence check reproduces the failure on
  the old version and passes on the fix. The fixed version is not yet run on hardware.
- Dongle: radio-core flash for patches proven usable to 0x0E0DE020, 86 KB more than before (`rxspaceprobe`, diagnostic, run on hardware). Every
  dongle post-pass now uses that space.
- Feature catalog: `linkstat`, `rxspaceprobe` and `chanset` listed (FEATURES.md / .json); the catalog test passes again.
- Notes: `plan/19-link-telemetry.md` (the observability plan and the first readings), `plan/20-hop-protocol.md` (the channel and hop design:
  sticky single channel first), `out/analysis/link_telemetry.md` and `out/analysis/hop_static.md` (the stock hop rules read from the code:
  the pairing-address channel generator, the downlink, the idle slot, the re-tune).
- Known, not fixed here: two display-engine checks fail on the application core in the `display` build, and the test `test_e2e_slow_clean_stream`
  fails. Both were already present before these changes; `--skip-tests` hides the display ones.

## 0.3.0 (2026-11-16)

New features and one break, allowed below 1.0: the dock display's saved scene (MRAM store) has a new layout, so a dongle updated to this
version starts with the built-in face until its scene is saved again (or installed with `--scene`). A 64 KiB scene also needs hardware gate A1b
(`AGENT_TASK_dongle_display.md`) before daily use.

- Mouse: `pin-poll`, sensor-paced reads from an interrupt (experimental module, needs `path` and `live-delta`, excludes `eager-wake`, `rlock`,
  `probe`, `motion-edge`; the replacement for the rejected `eager-busy`): while the mouse moves, a hardware timer polls the sensor's MOTION
  pin every few microseconds and starts a read on every sensor frame with motion. Option `pin-poll.period` (8..64 us, default 16). Checked in
  emulation; not yet run on a mouse.
- Dock scenes: `"and": [{"var", "op", "value"}, ...]` on an `if` or a state screen, more conditions that must all hold. Compiled into a run of
  the existing IF ops (each false one skips the rest and the body), so the engine on the dongle is unchanged (no reflash needed for it).
- Dock display: scenes up to 64 KiB (65535 bytes, was 12000), e.g. 255 frames of 64x32 or ~68 full-screen frames. Engine version 3: new RAM
  buffers and a new MRAM store layout (both headers first), so a scene saved by the old engine is not loaded after the update (save it again);
  `ko1 screen` refuses a scene over 12000 bytes for an old engine and says to reinstall. The store now reaches past the address range the
  bootloader was shown to write (gate A1b in AGENT_TASK_dongle_display.md): needs a hardware check before daily use. Faster CRC-32 at commit and
  power-up.
- Linux udev rule (`ko1 fw udev-rule`, README): matches `SUBSYSTEM=="hidraw"` too, and adds an optional rule for the evdev nodes (read
  access for `ko1_link.py stats`); its output can be piped straight into `/etc/udev/rules.d/70-crdrako.rules` (README_ko1_flash.md said 99,
  where `uaccess` does not apply).
- Dock display (fix): no random values on the dock right after power-up. The engine took the radio core's status block as present when its
  DPI bytes were non-zero, but until the radio core's first write that block is leftover RAM. It now waits until the stock unpack has taken a
  real status since power-up (its state struct is zero at boot), as the stock layout does; until then the mouse values are 0 (the stock
  layout scene shows no digits for 0).

## 0.2.0 (2026-11-15)

New features and one rejected module (a MINOR release; nothing that worked stops working).

- Mouse: `live-delta` **run on the mouse** (user, 2026-11-15) and recommended for the daily build: every radio frame carries all the motion not
  yet sent, as of the moment it is built, as an ordinary delta (stock receiver). Frame build -1 instruction, motion send -5. Checked on the real
  code, including the frame build landing at every instruction of a motion callback.
- Mouse: `eager-busy` (sensor-paced reads from the idle loop) **rejected**: on the mouse it froze the report stream for 0.7..1.2 s, several times
  in 20 s, with many 2..26 ms gaps while moving and clicking; gone with `live-delta` alone. Status `rejected` in the catalog (not offered; still
  buildable for reference). A first fix in emulation (one read per MOTION low period, no tick op outside the driver's read state) did not cure it.
  The next attempt, `pin-poll` (reads started from a timer interrupt), is designed in `plan/archive/18-sensor-paced-handoff.md`, not built.
- Tools: `ko1 e2e trace` (every report's dx / dy and every button press / release, kernel timestamps) with `work/motion_glitch.py`: wraps,
  spikes, reversals, stalls and gaps, and how close each is to a click. `ko1 e2e raw` analysis (`work/e2e_blocks.py`) gains a rhythm line: delays
  locked to the link's report grid (an internal 2 ms cycle) told apart from a 50 / 60 Hz source. `work/read_age_model.py`: age of the newest motion
  at the frame build per read scheme.
- Notes: `out/analysis/sensor_paced.md` (the static checks: queue, idle site, priorities), `plan/archive/18-sensor-paced-handoff.md`; plan/17's chain table
  corrected (the late reports on fine dongles are mostly a grid-locked 2 ms loss cycle, not Wi-Fi).
- README rewritten around feature selections, the dongle and the dock screen (the per-profile quick starts and hash table are gone; the
  named profiles are still built by `ko1 patch`).

## 0.1.0 (2026-11-15)

The first numbered version: everything up to now, on CRDRAKO's official firmware 1.09.02.05.

- Mouse: the patch registry and modular builds (`ko1 install mouse --mouse-features=...`, `--mouse-options`): the DPI downshift fixes, lift-off
  distance, short set-down, fixed debounce and frame rate, two-contact click modes, anti-slam, phase lock (plock, rlock), crystal read clock,
  direct motion path, eager motion wake, static competition tuning, absolute positions, live motion in every frame (`live-delta`); the legacy
  bundle (lock, db, track, click, rx);
  `--clock`, `--irq-level`.
- Dongle: screen layout, absolute positions, SOF phase fix, host servo, fine servo and ruler, relink, coalescing, crystal 16 MHz, register probe;
  `--clock`, `--screen-timeout`, `--fine-setpoint`.
- Dock display (`display`, experimental): the screen engine on the dongle's application core and the relay on its radio core; the host API
  (`ko1 screen`): pictures, text, the clock, variables, scenes the dongle runs and saves (engine version 2); state screens and overlays;
  `ko1 install --scene FILE.json` flashes a scene with the dongle; the lcd_app logo is replaced by the scene from power-up.
- Tools: `ko1 cfg`, `ko1 fw` (flash, verify, dump), `ko1 restore`, `ko1 e2e`, `ko1 soak`, `ko1 features`, `ko1 version`.
