# 63 -- the motion burst started by the read timer in hardware (plan, 2026-12-13; nothing built yet)

**Goal.** The sensor's motion burst starts at a fixed, hardware-determined time after the read timer's compare -- no interrupt entry, no
code path, no per-boot variation between the compare and the first SPI clock. Today: TIMER130 COMPARE0 -> IRQ -> read_isr -> read_pro ->
es_try -> chip select down -> SPIM START, ~1..20 us later depending on what the core was doing (plan/61 s11: the frame lock's bimodal
per-boot phase, hypothesis "the read timer -> SPI start delay differs per boot"). Labels: V (measured / read on the mouse), H, U.

## 1. What is in place (V, 2026-12-13)

* **DPPIC133 channel 0 is the radio core's** (PERIPHCONF entry 174, plan/58): CHENSET bit 0 sticks from AP1, bit 1 does not.
* TIMER130 (0x5F9A2000): SHORTS = 1 (COMPARE0 -> CLEAR), CC0 = 4000 (250 us at 16 MHz), PUBLISH_COMPARE[0..7] = 0 (nothing published).
  Same bus as SPIM130 and DPPIC133: no bridge.
* SPIM130 (0x5F9A5000): SUBSCRIBE_START (0x080) = 0; PSEL.SCK 0x02, MOSI 0x0A, MISO 0x07 (P0.02 / P0.10 / P0.07), **PSEL.CSN
  disconnected**, CSNPOL (0x5B8) 0 (active low), IFTIMING.CSNDUR (0x5B0) 2. Chip select today: P2.07 (PSEL form 0x47), GPIO, by software
  (0x5F938408 OUTCLR down, 0x5F938404 OUTSET up). The P0 / P2 pins' CTRLSEL is 0 (GPIO) and SPIM130 drives SCK / MOSI with it: the vendor's
  PERIPHCONF GPIO entries (value 0x2) are PIN_CNF reset values with CTRLSEL 0, not "control select 2" (plan/58's reading corrected).
* The motion burst is one SPIM transaction: TX {0x16, 0 x6}, RX 7, the set-up left standing between bursts (spi_fast, plan/39).

## 2. The design: the whole burst in hardware while armed

Wiring (armed): TIMER130 PUBLISH_COMPARE[0] = ch 0 | EN; SPIM130 SUBSCRIBE_START = ch 0 | EN; DPPIC133 CHEN bit 0; **SPIM130 PSEL.CSN =
0x47** (the SPIM drives chip select for the transaction: down, CSNDUR, 7 bytes, up). The compare that starts the read interrupt starts the
burst in the same clock: the burst no longer depends on the core.

* **Why hardware chip select:** a software chip select would have to be put down before the compare (up to a read period early) and would
  hold the sensor's port selected across anything else. With PSEL.CSN the chip select is exactly the transaction.
* **Why it must be disconnected for every other transfer:** stock's register accesses (0x0E06BD78) are address, delay, data with chip select
  held across, by GPIO. With PSEL.CSN connected the SPIM would raise it between the two. So PSEL.CSN is connected only while armed, and
  every other SPIM user disarms first.

**Arm / disarm** (one owner: `hs_arm()` / `hs_disarm()`, the only writers of the four registers above and of PSEL.CSN):
* `hs_arm()` at the end of a read's SPI end (the same place es_try's gates are known, ~15 us after the read, ~230 us before the next
  compare), only if the next tick reads (the divider) and es_try's gates hold. It takes the SPI (SPI_TAKE, 0x2300AAC7 = 1, AAC6 = 6:
  everything else sees the bus busy, as during a burst), clears EVENTS_END, then PSEL.CSN, then SUBSCRIBE_START, then the publish.
* `hs_disarm()`: publish off, SUBSCRIBE_START off (from here no new start), then: if a burst started (EVENTS_STARTED) wait for its END
  (<= 12 us, bounded: 40 us, then STOP and count), then PSEL.CSN disconnected (chip select back to the GPIO, which is high), the SPI given
  back. Race-free: after SUBSCRIBE_START is off, the only burst possible is one already started, and it is waited for.
* The read interrupt runs as today; read_tick's spi_burst finds the burst started (es_started's path) and the SPI end decodes it. With the
  burst from hardware es_try does nothing.

## 3. Lifecycle (the user's 2026-12-13 condition: every state change bigger than the hot path stays correct)

Every path that uses the SPIM or changes what the sensor does disarms first, and nothing re-arms until a read's SPI end with all gates true:

| event | path | what happens |
|---|---|---|
| boot, sensor init, script loads | stock's transfers via spiw_xfer (wrapped) | never armed before the first sound read; spiw_xfer disarms anyway |
| a register command (DPI, rate, lift, P writes by the host) | spiw_xfer | disarm, the command, the next SPI end re-arms |
| the frame lock's P write (fl_wr), fl_apply_tail | our code | disarm first (the tail runs after the burst: no wait) |
| fl_wdog (stuck flags) | our code | disarm first, then its STOP / chip select up |
| the sensor's self-reset / stock's re-init (paw_tick, 0x3A = 0x5A) | stock transfers | disarm via spiw_xfer; gates false until sound again |
| SPI off (0x0E06BCD4, sleep / deep sleep) and spi_init | spiw_off / spi_init | disarm |
| divider says the next tick does not read, a pause, idle | the SPI end | not re-armed (no stray bursts) |
| link changes, wired <-> wireless, OTA bulk mode | they stop reads or use other paths | any SPIM use disarms; reads stopping just leaves it armed for a compare that does not come (the next user disarms) |
| SPILOG probes (sl_probe, sl_dump7) | our code | disarm first |

Invariants (plan/53):
1. Armed => PSEL.CSN = 0x47, SUBSCRIBE_START enabled, the publish enabled, the SPI taken; disarmed => all four off, PSEL.CSN disconnected.
2. No SPIM transaction other than the motion burst ever runs with PSEL.CSN connected.
3. At most one burst per compare; a compare while disarmed starts nothing.
4. The GPIO chip select (P2.07 OUT) is high whenever PSEL.CSN is connected (so disconnecting it never drops chip select).

## 4. Scope, switch, measurement

* `KO1_MOUSE_HWSTART=1` (MOD_HWSTART), off by default (plan/55); needs MOD_EARLYSPI / MOD_SPIFAST; not with MOD_HWREAD (plan/60's other
  read source) or MOD_ONSET (its extra reads start bursts from the edge) until handled. A runtime off switch (debug channel) for A / B.
* Counters: hs_arm_n, hs_disarm_n, hs_wait_n (disarm waited for a burst), hs_stop_n (bounded wait expired), hs_hw_n (bursts the read
  found started by hardware).
* Measurement: the Teensy's frxe (NCS falling vs the read grid): today's start jitter vs hardware's (expected: a constant offset, sub-us);
  the frame lock's per-boot bimodality across several boots (plan/61 s11): gone if the hypothesis holds.

## 5. Steps

1. **Bench check of the hardware chain alone, no firmware change** (proves the PERIPHCONF grant, PSEL.CSN on P2.07 with CTRLSEL 0, and the
   DPPI wiring before any code depends on them): over SWD, the radio core halted (DHCSR: no read code runs, the burst's set-up stands, the
   link drops -- the cable keeps the mouse powered), PSEL.CSN = 0x47, SUBSCRIBE_START and the publish on, CHEN bit 0. TIMER130 keeps
   running: a burst every 250 us. The Teensy (frxe) sees NCS fall at the read grid; SPIM130 RX holds fresh bytes (0x16's reply). Then
   everything back as it was read (the four registers, PSEL.CSN, CHEN), EVENTS_END cleared, the core resumed (or reset if anything is in
   doubt). Without the PERIPHCONF entry the DPPI channel would not enable (the 2026-12-13 baseline).
2. Emulator (chain2): TIMER PUBLISH_COMPARE -> DPPIC -> SPIM SUBSCRIBE_START, PSEL.CSN framing; the read path with MOD_HWSTART;
   lifecycle tests: a register command mid-stream, a P write, a pause and resume, SPI off / on, the sensor re-init.
3. Build isolation T6 (work/elf_isolation.py): only the declared hooks change.
4. On the mouse (cable, OTA-capable build kept): the off switch first, then on; the counters; frxe; the rig for freezes; the user's feel.

## 6. Start-up path

Nothing here runs before the first sound read (arming is from the SPI end of a read); spi_init / spiw_xfer / spiw_off get a disarm call
that is a no-op while never armed. Not start-up-path code in the brick rule's sense; the emulated boot still runs as part of step 2.

## 7. Bench results (2026-12-13 ~13:40, V; radio core halted over SWD, all registers restored, CTRL-AP reset after each)

* **The DPPI start works:** TIMER130 keeps counting with the core halted (CC1 captures 0x276 -> 0x68F); with SUBSCRIBE_START, the publish
  and DPPIC133 CHEN bit 0 set, SPIM130's EVENTS_STARTED and EVENTS_END go to 1 within 100 ms and RXD.AMOUNT = 7 (the burst's length);
  after CHENCLR / the publish / the subscription off and the events cleared, they stay 0. The chip select (GPIO) stayed high: the sensor
  ignored the clocks.
* **SPIM130 cannot drive P2.07:** PSEL.CSN = 0x47 reads back 0x1FF (refused; its other pins are on P0). Section 2's hardware chip select is
  not possible on this board. Chip select stays a GPIO.

## 8. Revised: hardware START, chip select by software around it

The data's time is set by the START (the 0x16 address clocked at the compare + the SPIM's start latency, constant); the chip select only has
to be down before it and up after. So: `hs_arm()` puts P2.07 down (GPIO OUTCLR) along with the subscription and the publish; the SPI end
puts it up as today. Chip select down while armed: up to ~230 us before the burst with arming in the read's tail (PixArt: NCS low with no
clock is idle; the burst's snapshot is taken at the address byte). Optionally later: arm from a second compare (CC4 = period - ~40 us) to
keep that window short. Invariant 1 becomes: armed => P2.07 low, SUBSCRIBE_START and the publish enabled, the SPI taken; invariant 2:
no other transaction runs while armed (all users disarm: section 3 unchanged); invariant 4 dropped. All-hardware chip select would need
GPIOTE130 over a PPIB bridge (more PERIPHCONF entries): not now.

## 9. Correction (2026-12-13 ~15:10, V): SPIM130 CAN drive chip select on P2.07 -- section 2 stands, section 8 withdrawn

Section 7's "refused" was a write to PSEL.CSN **while SPIM130 was enabled** (PSEL must only be written disabled; the 0x1FF was that, not a
routing limit). plan/64 step 2: disabled SPIM131..136 accept every port's pins in PSEL (SPIM120 only port 0). The A / B on the mouse
(`work/hs_csn_bench.py`; radio core halted, TIMER130 -> DPPIC133 ch 0 -> SPIM130 START every 250 us, one session):
* **A, PSEL.CSN disconnected:** STARTED / END set (bursts run), **0 NCS falls** on the Teensy, RX all 0xFF (the sensor not selected).
* **B, PSEL.CSN = 0x47 written with ENABLE 0, then ENABLE 7:** reads back 0x47; **89 NCS falls in 22 ms, interval 249.97 / 250.00 / 250.03 us
  (min / p50 / max)**; RX `00 BF 34 FF 00 00 00 9B`: the sensor answered the burst (0xBF the healthy observation byte, plan/61).
* Restored in order (DPPI off, publish / subscription off, ENABLE 0, PSEL.CSN off, ENABLE 7), CTRL-AP reset: clean boot, the mouse on USB.

So the whole burst -- chip select down, CSNDUR, 7 bytes, chip select up -- runs in hardware from the read timer's compare, with +-30 ns
spacing (the Teensy's resolution). The design is section 2's again, with one rule from this: **PSEL.CSN is only ever changed with SPIM130
disabled** (ENABLE 0 -> PSEL.CSN -> ENABLE 7, ~3 global-domain writes, ~3 us), in hs_arm() / hs_disarm(). The GPIO chip select (P2.07 OUT)
stays high under it (invariant 4).

## 10. Built (2026-12-13 evening): `KO1_MOUSE_HWSTART=1` (MOD_HWSTART), off by default

Code: fw/motion/mouse_motion.c (`hs_*`, after es_try), fw/mouse/settings_cmd.c ('H' 0x48, only in HWSTART builds), src/mouse_build.py
(the switch; needs the early SPI start, the SPI fast path and the one SPI claim; not with onset / HWREAD; wraps stock's 0x0E06BC70 (SPI
abort: the driver's callback + one direct call) and 0x0E06BEB0 (n-byte register read, 0x0E083344's call), the two stock users of the bus
flag outside our wrappers (found by literal scan of the stock image)).

* **States** 0 off / 1 armed / 2 disarm asked while the hardware's burst runs. hs_arm (from 0: the SPI end, or a read interrupt whose tick
  did not read): the gates (es_try's), the bus taken (0x230084CC = 0, AAC7 = 1, AAC6 = 6), once: TIMER130 PUBLISH_COMPARE[0] = ch 0, DPPIC133
  CHENSET; then STARTED / END cleared, PSEL.CSN = 0x47 with the SPIM disabled around it, SUBSCRIBE_START = ch 0. **Steady state** (the SPI
  end, state 1, gates true): only the bus retaken and STARTED cleared -- the subscription and the chip select stand.
* **The read**: hs_check (read_pro, before es_try): the compare's burst counted, or started now if the arming came after the compare
  (TASKS_START, chip select still the SPIM's); spi_burst returns "started" (hs_go). The SPI end decodes as before (AAC7 set).
* **Every other SPI user disarms first**: paw_wr / paw_rd (HS_DISARM), spiw_xfer (defensive), spiw_off / stock's SPI abort (hs_disarm_wait:
  waits <= 60 us for a running burst's SPI end, else STOP, STOPPED, END and the SPI-end pend cleared, released), spi_init, fl_take
  (HS_DISARM), fl_apply / sl_probe in the SPI end (hs_release: the bus is free there), fl_wdog (armed and waiting = not stuck; its forced
  reset releases first). hs_disarm: subscription off, read back, 3 us, then STARTED: 0 -> undo (chip select back, bus given), 1 -> state 2.
* **Counters** hs_n[8]: arms, re-arms, compare-started bursts, late starts, undone disarms, waiting disarms, releases, forced stops.

Verified (V, emulation):
* chain2 (out/chain2.py, now models DPPIC133, SPIM130 SUBSCRIBE_START, EVENTS_STARTED, and counts START-on-a-running-transaction; fixed:
  DPPI channel numbers matched across controllers -- SPIM130's ch-0 subscription had fired on DPPIC020's ch 0): tests/test_hwstart.py --
  every count delivered; 119 of 120 bursts the hardware's (the first before arming); 0 overlaps; switched off and on mid-stream: released,
  software bursts while off, re-armed after, 0 overlaps.
* Function level (native_check): hs_disarm before the compare gives the bus back, subscription off first, PSEL.CSN only between ENABLE 0 and
  7; during a running burst -> state 2, the SPIM never disabled; the SPI end after a pending disarm releases.
* plan/55 T6: the build **without** the switch is byte-identical to the image on the mouse (pre-manifest sha256 d2567fd500d855dd, the same as
  before the change); with it: only hs_* / the wrappers new, the read / SPI-end path, paw_wr / rd, the SPI wrappers, fl_apply, sensor_init,
  spi_init changed, the rest of the RAM code moved (this release's one hot-path change).
* Start-up path: sensor_init (the abort callback through hs_w_abort) and spi_init (a disarm no-op at boot) are start-up code: the build's
  independent checks (the emulated boot) before it goes on the mouse.
* **Off at boot** (2026-12-13 15:30): `hs_on` (zero-init) -- the first boot runs as the build without the switch (only moved in RAM);
  the debug channel's 'H' ([8] = 1) turns it on, 0 off (tests/test_hwstart.py test_boot_default_is_off).
* **ko1's own checks:** the start-up copies (relink_boot.image_check) pass for the flash image; its chain simulation of the RAM-moved twin
  faults in the MOTION interrupt (on_gpiote -> stock's GPIOTE handler -> pc 0, 1.2 ms in) for the frame-lock configuration **with or
  without this switch** (the image on the mouse faults there identically): a simulator gap for ON_WRAP builds, not this change. The
  hardware start is covered by tests/test_hwstart.py's chain runs in the standard configuration.
* Regression (chain2's change): 76 passed, 6 failed -- the same 5 fail with the sources before this change (test_usbdirect age bound,
  test_relink x3, test_trace [ours]); test_reproduces_chainstat was UC_ERR_NOMEM in the long run and passes alone (old and new chain2).
* Flash image: builds/hs/mouse_flock_hs_v2.hex (ELF next to it): the running image's command + KO1_MOUSE_HWSTART=1.

## 11. On the mouse (2026-12-13 ~16:00, V): builds/running/mouse_flock_hs_v2.hex, cable flash, verified

* Boot: enumerates; hs_on 0, state 0, PSEL.CSN disconnected, no subscription (SWD). `work/hwstart.py on|off|status` ('H').
* On: late starts 0 throughout; ~300k bursts started by the compare; no forced stop; 4 disarms undone (register traffic).
* **Churn:** arms ~= releases (~167k of ~298k reads): fl_apply releases before each frame-lock P write (the lock writes P on ~60 % of reads
  once its rate is learned, idle too: three 2-byte transfers at +16 / +28 / +40 us after the read -- **the same with the switch off**,
  Teensy) and the next SPI end re-arms; the writes start ~4 us later with it on. Correct, but ~8 global writes per write-read: next, keep
  PSEL.CSN for the lock's single-transaction writes (each a whole SPIM transaction: the hardware chip select frames it).
* Servo A/B, quick_cmp (Teensy data age; host intervals), interleaved off / on twice, same boot:
  off: age mean 14.3 / 20.9 us, p90 36.1 / 55.2 us; on: mean 12.4 / 14.2 us, p90 17.3 / 40.4 us; host report interval unchanged
  (median ~1.18 ms both). On is better in both pairs; small sample, one boot (the per-boot bimodality needs several boots).
* Left off (the boot default); servo off.

## 12. v3: armed through the frame lock's writes (2026-12-13 ~16:30, V)

fl_apply no longer releases before the lock's P writes: each is one whole SPIM transaction (2 bytes, START .. END), framed by the hardware
chip select while PSEL.CSN stays connected (fl_wr's GPIO writes do not reach the pin and leave the GPIO high); released only if the
writes could still run at the next compare (fl_now() + 40 us > the read period). On the mouse (builds/running/mouse_flock_hs_v3.hex): arms
only at each switch-on (1, 3, 7 over three), releases 0 / 1 / 4, every read re-armed the cheap way, late 0.

Same boot, interleaved (quick_cmp): off 46.1 / 45.4 / 46.0 us mean age, on 44.8 / 45.3 / **16.3** us -- the frame period 81.8..81.9 us
(the lock drifting, not locked: a uniform age, mean ~half a frame) until the last run (83.3 us, locked). **The per-boot "bimodality" is the
frame lock converging or not**, with the switch off and on alike; the hardware start does not decide it. Multi-boot A/B (CTRL-AP reset per
boot): s13.

## 14. On by itself once the grant is live (2026-12-14, V; builds/hs/mouse_flock_hs_v11zd)
The user lifted the start-up rule ("touch startup path if it means correct behaviour and better performance"). The hardware start was off at
every boot only as a start-up precaution; s11..13 measured it better (data age p90 36..55 -> 17..40 us, late starts 0). Now hs_init_tick
(~3 s after boot) sets hs_on = 1 when the grant check finds the DPPI channel live (hs_init == 1), unless the debug channel's 'H' set it this
boot (hs_host). KO1_MOUSE_HSAUTO=0 keeps the old behaviour.
* Firmware flashed before the table has entry 174 (tests/test_hwstart.py, from the factory table): on the proven IronSide with the slot
  erased, the tick writes the entry once and resets, without arming before the reset; the next boot finds it live and turns it on. Any
  other IronSide, a changed table, an occupied slot, or the entry present but not applied: no write, no reset, and it stays off (3 / 5 / 6 /
  8). 'H' 1 can't arm it then either (hs_gates needs hs_init == 1). The other direction (older firmware on a mouse with the entry) is
  plan/58's proven revert (pcdel).
* On the mouse: hs_init 1, hs_on 1, state 1 ~10 s after the flash; ~78k bursts started by the compare in ~2 s, 0 late.
* tests/test_hwstart.py: 19 passed (new: the auto-on, the host's choice kept, the tick from an unmodified table, the four refusals).
