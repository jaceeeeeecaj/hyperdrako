# Chain sync, M0: static ground truth and the probe build (2026-11-12)

Companion to `plan/16-chain-sync.md` (rev 2). Labels: **V** read in the stock images (tool named), **D** vendor data (Zephyr devicetree, nrfx
sources), **H** inferred (reason given), **U** unknown. Nothing here ran on hardware. What only hardware can answer is in section 6: the `probe`
module and `ko1 cfg chainprobe`.

## 1. DPPI, bridges and what the images were built with

**Topology (D, `nrf54h20.dtsi`).**

| Controller | Address | Peripherals on its bus that matter here |
|---|---|---|
| DPPIC020 (radio core, local, 32 ch) | `0x53022000` | RADIO, TIMER020 / 021 / 022 (`0x53028000 / 29000 / 2A000`, 8 CC, `hfxo`), EGU020, IPCT (`0x53024000`), PPIB020 |
| DPPIC130 (global "main", 8 ch) | `0x5F922000` | GPIOTE130 (`0x5F934000`), IPCT130 (`0x5F921000`), PPIB130 / 131 |
| DPPIC132 (8 ch) | `0x5F991000` | QDEC130 / 131, GRTC, TDM, PDM |
| DPPIC133 (8 ch) | `0x5F9A1000` | **TIMER130 (read timer), TIMER131 (dongle SOF timer), SPI130 (sensor)** |
| DPPIC134 (8 ch) | `0x5F9B1000` | TIMER132 / 133, PWM131, SPI132 / 133 |

**How events cross (D, nrfx `helpers/nrfx_gppi_dppi_ppib.c`, `soc/interconnect/apb/*haltium*`, v3.9.0).**
* Inside the global domain a channel is joined between two buses through the main bus (DPPIC130); the connection itself is **not written by the
  application**: nrfx only enables the channel on each controller. Which channels a core may use on each global controller is fixed by the
  devicetree's source / sink channel masks, which also generate the UICR the system controller applies.
* Between a core's local domain and the global domain the bridge is **IPCT** (send task / receive event pairs), not PPIB. PPIB020 only joins
  buses inside the radio core's local domain.
* Rev 2 of the plan said "PPIB" for the local-to-global step: wrong, corrected there.

**The tables compiled into the images (V, words read from the hex; field names D from `nrfx_interconnect_apb_t` = {DPPIC, allocator word, publish
mask, subscribe mask, PPIB, bus size}).**

| Image | Controller | Publish mask | Subscribe mask | PPIB |
|---|---|---|---|---|
| mouse `0x0E086384` | DPPIC130 | `0x3F` | `0x05` | - |
| mouse | DPPIC132 | `0x05` | `0x08` | - |
| mouse | DPPIC134 | `0x05` | `0x08` | - |
| mouse `0x0E0863CC` | DPPIC020 | `0x3F` | `0x3F` | PPIB020 |
| dongle `0x0E0C3F24` | DPPIC130 | `0x20` | `0x1F` | - |
| dongle | DPPIC132 | `0x05` | `0x08` | - |
| dongle `0x0E0C3F54` | DPPIC020 | `0x0F` | `0xF0` | PPIB020 |

Followed in the mouse image by the IPCT table: `{0x5F921000 (IPCT130), .., 0xFF, 0xFF}`, `{0x53024000 (radio IPCT), .., 0xFF, ..}` (V).

Readings:
* **DPPIC133 is in neither image** (V: no entry, and no literal `0x5F9A1000` anywhere). nrfx emits an entry only for a controller with a non-zero
  mask, so the build gave this core no channel there. H: the UICR was generated from the same configuration, so the system controller grants
  none either. **No DPPI task on TIMER130, TIMER131 or SPI130 should be designed in** until `chainprobe`'s `dppic133` step says otherwise.
* DPPIC130 and both IPCTs have masks, so a route GPIOTE130 (MOTION, P0.09) -> DPPIC130 -> IPCT130 -> radio IPCT -> DPPIC020 -> a radio-domain
  timer is not excluded (U: which IPCT channel pairs the UICR links; `chainprobe`'s `bridges` step dumps what is there).
* The masks differ between mouse and dongle: they are board configuration, so nothing can be assumed from one for the other.

## 2. The radio-domain timers are free (V)

* No literal `0x53029000` / `0x5302A000` (TIMER021 / 022) in either stock image, and no access in the FWIR lift (the mouse's resolved
  peripherals: RADIO, TIMER020, DPPIC020, the read timer, EGU020, `0x53012000`, `0x53013000`). Limit: an access through a driver object would not
  show in the lift; the literal scan covers that.
* Mouse vector 41 (TIMER021) is the common interrupt wrapper (`0x0E073961`, as IRQ 37 and 42; IRQ 40 and 44 have direct vectors), and
  software-ISR-table entry 41 (`0x0E08A6A0 + 8 * 41`) is `{0, 0x0E07E737}`, the spurious handler: **free, and a data edit installs a handler**.

## 3. Where the mouse's slot grid can move (V, `fwir.py touch TIMER020`, stock mouse image)

TIMER020: PRESCALER 5 (1 us ticks), BITMODE 0 (16 bit), SHORTS = COMPARE3_CLEAR, interrupts on COMPARE3 and COMPARE6 (init `0x0E071E44`).

| Function (run address) | Context | Writes | Meaning |
|---|---|---|---|
| `0x0E071E44` | init | STOP, CLEAR, PRESCALER, BITMODE, SHORTS, CC0..5 = 0 | set-up |
| `0x23002508` | thread `rf_rx_recv` | CLEAR, START, CC3 = 500 or `[0x2300A960]` | **link start** (pairing / connect) |
| `0x23001CC4` | slot-end interrupt, and `0x0E072150` | STOP, CLEAR, all CC = 0, events cleared, radio disabled | **link teardown** (from the miss counter, below) |
| `0x2300212C`, `0x2300229C` (+ `21E4`, `2300`) | ACK handler | CC0..CC6 from the period (+ the `0xAA` byte) | **the stretch** (one slot) and the ACK-time compare set |
| `0x23002954` | slot end | CC3 = `[0x2300A962]`, other CC | the restore after a stretch; the per-slot compare set |
| `0x23003344` | IRQ 434 context, callers `0x23001208`, `0x230014C8` | TASKS_CAPTURE[7], reads CC7, may start the radio | an immediate-send path; **stock's own software capture into CC7** |

Consequences for `rlock` (plan/16 section 2):
* The phase of the grid is set by a timer clear in exactly two places, link start and link teardown. **A channel hop does not clear the timer**
  (no clear outside those two, V). So "align once per link start, mirror the stretch" is complete as far as the static picture goes; the
  supervisor counter is the run-time check.
* CC7 is a capture-only register stock already uses as scratch (no compare interrupt, no publish). A second timer can be aligned to the grid by
  capturing TIMER020 into CC7 and itself back to back with interrupts off: no TIMER020 register has to be taken. (The probe's op 5 does this.)
* TIMER020 PUBLISH_COMPARE[4..6] are unused (the init and teardown write 0; only [0..3] are set, to DPPI channels 3, 2, 0, 1). COMPARE[6] is the
  frame-build compare (CC6 = CC3 - 10, its interrupt enabled): publishing it to a free DPPIC020 channel gives a **hardware capture of every
  frame build on TIMER021**, local domain, no grant needed (H until `chainprobe`'s `local-dppi` step).

## 4. The dropout: both ends tear the link down on a miss counter (V structure, H timing)

* **Dongle** (slot-timer interrupt, `0x23002220` -> `0x23001570`): every slot without a frame adds 1 to `[0x23006FC0]`; when it reaches
  `[rf_cb_table + 4] >> 1` (a halfword set per link, value U) it calls `0x23001540`: a callback, then `0x23001098` (slot timer STOP + CLEAR,
  state `[0x23006FA1] = 0`, two event flags for the receive thread), state byte `[0x23008421] = 0x0C`. A second counter (`[0x23008012]` against
  `[0x23008010]`) ends in the same teardown plus `sof_timer_stop`.
* **Mouse** (slot end, `0x23002954`): `[0x2300A958]` counted against `[0x2300A956]`, then `0x23001D64` -> `0x23001CC4` (the teardown of section 3).
* On both ends the link then comes back through the **`RF_RX_RECV` thread**, a poll loop that sleeps between passes (`dongle_flow.md`, V), and
  the link start runs with a 500 us period first (`CC3 = 0x1F4`, V).
* So the 10.5..10.7 ms floor is more likely **a full teardown and thread-level re-acquire** than a 5 x 2 ms channel search (rev 2's arithmetic):
  a fixed sequence with a sleep quantum in it gives a hard floor, which is what the data show (H). The two readings are separated by the
  counters that already exist: `link_lost` / `link_up` on the main legacy build's stats, `link_ups_seen` on a fine dongle.
* What it changes in the design: the first lever is the **threshold and the re-acquire path**, not the hop. Candidates, in order of cost:
  the miss threshold (one value per end, if a longer wait would have recovered the link by a hop), the thread's sleep between passes, and only
  then a dongle that follows the mouse's hops. All change behaviour on the air: default off, matched pair where both ends count.
* Open (static, next): the value written to `rf_cb_table + 4` and `[0x2300A956]` per rate; the sleep length in ticks and the tick rate; what the
  mouse does between teardown and the next link start.

## 5. A defect found on the way: `eager-wake` and `xtal` shared two RAM bytes (V, fixed 2026-11-12)

`eager-wake` kept its idle count and its GPIOTE channel at `STATS + 112 / 113`; `xtal`'s clock request keeps its onoff client at `STATS + 112..127`
and zeroes the first 8 bytes at every request (`wxco`: `str r3, [r2]`, `str r3, [r2, #4]`). Effects with both selected:
* each new clock request (after a release, i.e. after the power-down path ran) forgets the channel, so the next arming takes **another** GPIOTE
  channel from the allocator; 3 are free after the buttons, then the module goes inert until a power cycle (H for how often the request
  re-runs on the user's mouse; V for the mechanism);
* while a request is pending the two bytes are the client's list link: an idle count written there is a wild pointer for the driver (H: the
  window is short and the sensor is normally not reading yet).

Fix: `EW_IDLE, EW_CH = 136, 137` (unused by every module). The selection's bytes change, so **an image with both `xtal` and `eager-wake` built
before this date should be rebuilt and reflashed.** Each module's own check passed before because each was checked with its own write guard.

## 6. The probe build

`probe` (module, `out/modbuild.py`; tail code; +0 on every ledger row) adds one command (GET 0x96, request length 11): read32, write32, write8,
two task triggers back to back, two captures back to back with both results, and the TIMER021 interrupt count (software-ISR-table entry 41 ->
a handler that clears the compare events and counts). Addresses are limited to peripherals and the system control space. It works alone and
with `plock` (its handler passes every other request length to the lock's).

```
sudo ./ko1 install mouse --mouse-features=fix-a,fix-b,lod,sds,probe --clock 128 --irq-level 3 --skip-tests --no-backup
./ko1 cfg chainprobe --raw chainprobe.json
```

| Step | Question (plan/16) | Pass means |
|---|---|---|
| `timer021-registers` | U2.1 | TIMER021 holds BITMODE / PRESCALER / CC as written |
| `timer021-runs` | U2.1 | it counts at 1 MHz against the host clock |
| `same-clock` | rule 2's premise | TIMER020 and TIMER021 captured back to back keep their offset (run with the dongle's servo / fine off: a stretch moves it by design); also shows that captures land at once on a local timer |
| `irq41` | U2.1, U2.4 | the handler is entered about 16 times a second at level 3 |
| `local-dppi` | section 3 above | every frame build is captured on TIMER021 in hardware, phase steady |
| `bridges` | U3.1 | raw dump of the IPCT, DPPIC130 and GPIOTE130 words (read-only) |
| `dppic133` | finding 2 | a channel on the read timer's controller can be enabled, or not |

The last two touch global peripherals. A refused access can fault and reset the mouse; the script reports the lost reply as that step's answer
and `--only` runs what remains. Everything it changes it puts back.

Checked in emulation: 414 cases on the real code against a model (every op, allowed and refused addresses, the write log exact, the reply and its
tag, other lengths handed on unchanged, the handler), 3 mutations caught, the script against a chip model (allowed, different clock, dead timer,
reset). **Not verified:** anything on hardware; that a request of length 11 crosses the radio link intact (requests up to length 5 and replies
of 16 are known to, M).

Not in the probe: the MOTION-edge phase histogram (plan/16 U3.2..U3.4). It needs an interrupt hook on the GPIOTE line and belongs to the
`motion-edge` work, after TIMER021 is confirmed. The dongle has no probe yet; its questions (TIMER021 there, RADIO event publish, `DWT`) need the
same command in the dongle's post-pass framework.

## 7. The probe run on the user's mouse (M, 2026-11-12, twice; `chainprobe.json`)

| Step | Result |
|---|---|
| `timer021-registers` | BITMODE 3, PRESCALER 5, CC = 64000 read back as written |
| `timer021-runs` | 0.994 and 0.999 MHz against the host clock (the host's two timestamps bracket a radio round trip each) |
| `same-clock` | slot period 125 (4 kHz); offset TIMER021 - TIMER020 was 56 or 57 us in all 60 captures; 0 captures late |
| `irq41` | 17 interrupts in about a second (15.6 expected plus the command round trips) |
| `local-dppi` | publish and subscribe words held, channel 10 enabled; 30 captures all at phase 45 modulo 125 (spread 0) |
| `bridges` | DPPIC020 CHEN 5, DPPIC130 CHEN 5; every IPCT subscribe / publish word 0 on both sides; GPIOTE130 CONFIG[3..5] in use (`0x104A1`, `0x10081`, `0x10433`), no PUBLISH_IN |
| `dppic133` | CHEN stayed 0 after CHENSET; TIMER130's SUBSCRIBE_CAPTURE word itself held `0x80000007` (the timer is this core's, its DPPI controller is not). No reset |

Readings: the software pair (offset 56..57, frame build at TIMER020 count 115) and the hardware capture (phase 45) agree: 115 + 56 = 171 = 46
modulo 125. The 1 us is the software pair's own quantisation. **TIMER021 is a second clock face of the slot grid.** Tier A of the MOTION route
(plan/16 3.1) has no existing IPCT link to ride on; whether this core may create one is the next probe question, and tier B (software capture on
TIMER021 in the GPIOTE interrupt) needs none.

## 8. `rlock` (built 2026-11-13, emulation only)

`out/rlock_patch.py`; design in its docstring. Sites: the stock read interrupt's tick call (`0x0E06C0C2` -> WRTK), vector 41 (-> WRIQ, a direct
interrupt with the stock read interrupt's prologue, ending in the stock one's code after its tick call), the read-timer stop function
(`0x0E06C1E0` -> WRSP), GET 0x96. Code 1084 bytes in the retired script bodies (none in the tail). RAM `STATS + 148..175`.

Checked: WRIQ against a model on 900 random states and captures; WRTK / WRHO on 600 (every hand-over condition, the exact register set-up);
the stop hook, the commands and status pages; the closed loop with the real handlers at 1 / 2 / 4 / 8 kHz and three leads (steady: every read
exactly on the lead, 0 corrections; 11 stretched slots of 1..124 us: 11 corrections, no fault; link down: holdover, hand-back after 8, re-lock
after link-up; rate changes; 5 % of interrupts 15..45 us late; wired, divided rate and switch-off never taken over; stop and off while locked);
12 mutations, all caught; ledger: every slot-end, motion and button row equal to the same build without it, the stock read tick +14.
The selection `fix-a,fix-b,lod,sds,debounce-fixed,click-core,anti-slam,rlock,path,fps-fixed,xtal,eager-wake` builds and passes with `--clock 128`.

**What emulation cannot show (U until the user's run):** that a direct vector for IRQ 41 behaves as IRQ 418's does on the device; the handler's real
latency against the 12 us room a shortened period needs (only the first reads after a hand-over shorten); the read-path tail at 8 kHz with one read
per slot (stock oversamples at 115 us for a reason: a late read now misses its build); sleep and wake through the stop hook; feel.

## 9. `rlock` on the user's mouse (M, 2026-11-13, `ko1 cfg rlockstat --seconds 10`, one window per rate)

| Rate | State | Corrections | Holdovers | Faults | Hand-overs (total) | Last correction |
|---|---|---|---|---|---|---|
| 4 kHz | LOCKED, lead 80 | 0.0 /s | 0.0 /s | 0 | 0 (1) | +29 us (the acquisition) |
| 8 kHz | LOCKED, lead 80 | 1.2 /s | 16.1 /s | 0 | 0 (4) | -13 us |

Readings:
* **The direct vector, the hand-over and the hold work on the device** at both rates (M). The U items of section 8 that this closes: IRQ 41 as a
  direct interrupt, and a locked 125 us read at 8 kHz.
* 4 kHz, 0 corrections: nothing stretched the grid in the window, so the dongle was not running a servo at 4 kHz (stock starts its own only at
  8 kHz, V; `fine` would show about 19 a second). With no stretch the read needs no correction at all: the two timers are one clock.
* 8 kHz, -13 us at 1.2 /s: a stretch of 112 us is -13 modulo the 125 us slot, and 106..125 is what stock's coarse servo sends (`200 - d`, V). So
  this is stock's 8 kHz servo, each move absorbed in one holdover and one correction (H for the attribution; the dongle build of the run is not
  recorded).
* 8 kHz, the other ~15 holdovers a second: reads that found no frame-build capture since the read before. With one build per read a single slot
  whose COMPARE[6] did not fire (or fired after the read) shows; at 4 kHz the second slot's capture hides it, hence 0 there. The rate is close to
  the hop rate measured at 8 kHz on this link (16.7..19.6 channel changes a second, M, `radio_link_capabilities.md`), so a hop slot is the first
  suspect (H). A holdover keeps the period, so the read is where it should be; it only matters if 8 come in a row (none did: faults 0).
  To settle: read what the hop path does to CC6 / the compare (static), or count holdovers against `channels` on the same run.
  **Settled statically in section 10: no frame build is missing; these are reads whose handler started a lead or more late (H until NLATE).**
* Total hand-overs 4 at 8 kHz: one at 4 kHz, the rate change (a fault and a new hand-over by design), and two more outside the window (H: the
  link restarting around the rate change).

Not yet known: feel; `e2e` at both rates against plock; the read-path tail at 8 kHz (late reads that miss their build); sleep and wake.

## 10. The 8 kHz holdovers: not missing frame builds, late reads (2026-11-13, WP1 of plan/17)

**Static (V, `fwir.py touch TIMER020` / `touch P53022000` and capstone on the stock mouse image; RAM code = flash `0x0E086AB4` run at `0x23000C58`).**
The H of section 9 (a hop slot without a frame build) is wrong:

* The slot runs a fixed state cycle on state byte `0x2300B394`: COMPARE[6] -> `slot_start_tx` `0x23002D10` (builds the frame, state 8 -> 4);
  COMPARE[3] -> slot end `0x23002954` (in state 4 it restores a stretched slot); the ACK -> `radio_ack` `0x23001E58` (state 8, optional stretch).
  Dispatch: `0x23003230` tests EVENTS_COMPARE[6] (`+0x158`), [3] (`+0x14C`), [4], [5] in that order.
* Every write of CC6 (`+0x558`) outside link start and teardown sets **CC6 = CC3 - 10**, and happens either at the slot boundary (slot end
  `0x23002A40` / `0x23002A8E`, the restore) or in the ACK handler moving it later (`0x23002198..0x230021DA`: CC3 = `[0x2300A962]` + the stretch byte
  `[r4 + 0x149]`, unsigned, so CC6 only moves later). No path puts CC6 behind the count inside a slot or at or above CC3, so COMPARE[6] fires in every
  slot while the link runs. (If an ACK were handled after count CC3 - 10 and stretched the slot, COMPARE[6] would fire twice in that slot: two
  builds, not none. H that it never happens: the ACK arrives mid-slot.)
* The hop is `0x23001CA8` (RADIO `+0x70C` / `+0x708` FREQUENCY and one task), called from `slot_start_tx` (`0x23002D90`, `0x23002F8E`) when the
  no-exchange counter `[0x23009E90]` reaches `[0x23009E8C]`. It touches neither TIMER020 nor DPPI.
* DPPIC020: every stock CHENSET / CHENCLR write is one of bits 0..4 (the computed ones trace to 1, 2 or 8). Channel 10 is never touched.
  PUBLISH_COMPARE[6] (`+0x1D8`) is written only by `0x0E072150` (all publish words to 0, the teardown path). So the capture route stays up while the
  link runs.

**Mechanism (V in emulation: `rlock_patch.py`, closed loop "reads held off past their frame build").** In a timer that is in place, the read compare
fires at `R - T` and the build is captured at count `T` after the wrap, so the build comes `2T = lead` after the compare. A read whose handler starts
`>= lead` after its compare reads CC3 after that build: it takes the next period's capture and writes the sentinel. At one build per read (8 kHz),
the next read then finds nothing: **one holdover, no correction, the period kept, no fault**. At 4 kHz, the second slot's build lands before the
next read, so it shows nothing. That is exactly the signature of section 9's run (8 kHz: ~15 holdovers/s with 0 faults; 4 kHz: 0). Every such
read has also **missed its frame build**: its motion goes out one report later. So the ~15/s at 8 kHz is a lower bound on late reads (about 0.19 %
of reads starting 80 us or more late), not a link event. This answers Q5 in part: late reads exist at 8 kHz, at least at that rate. **H** until
the counters below confirm it on the device. Why handlers start that late is **U**. IRQ 41 runs at level 3 (copied from IRQ 418, `--irq-level 3`),
under the slot timer (level 0) and the radio (level 1), and is masked by every `irq_lock` (BASEPRI 0x60 masks levels >= 3). plock saw the same kind
of entry tails (`lean_lock.md`: 5..7 % at -64..-25 / +16..+47 us, suspected `--irq-level 3`). The hop-rate coincidence is not a mechanism found
in the code.

**Diagnostic added (rlock, emulation only).** At entry, the read handler captures TIMER021 into CC4 (`TASKS_CAPTURE[4]`, local domain, lands at
once). Entry delay = CC4 - CC0, plus the CC1 that ended the period when the timer wrapped first. NLATE (`STATS + 176`, u16) counts reads with
delay >= lead; MAXLAT (`STATS + 178`, u16) keeps the largest delay. Both sit in the status page 0xDF (bytes 12..15), so `ko1 cfg rlockstat` shows
them with no protocol change. Bytes 176..179 are also plock's, and plock and rlock conflict. Cost: 19 instructions per locked read, before
the stock tick. Slot end, radio and ACK stay +0 (ledger gate passes). Mutations `nolat`, `nowrap`, `late1` are caught. Run protocol: flash, then
`./ko1 cfg rlockstat --seconds 10` at 8 and 4 kHz in fast motion. At 8 kHz, late ~= holdovers confirms the mechanism; late at 4 kHz shows how
common it is where holdovers cannot see it; max entry gives the size, which decides the 8 kHz lead (WP0 item 5).

**Known limitation found on the way (V in emulation; present in the build already on the mouse).** A correction (CC1 = R + d) lasts one period,
and the next read restores CC1 = R. If that read's handler starts late:
* after the corrected period's wrap: the following period gets the correction as well (applied twice). The next measurement sees -d. If d <= M
  (= T - 12), it is simply corrected. Otherwise it folds to S - d: one read period S - d too long. At lead 24 (M = 0), even a 1 us `fine` stretch
  does this;
* at or after count R but before the wrap at R + d: CC1 = R is written below the count, the compare is missed and the timer runs on to CC2:
  one read period a slot long (phase unchanged mod S).

Neither faults nor shows in any counter. Both need a read `>= T` late right after a correction. With `fine` (1 us) at the default lead, the
first is a +1 / -1 pair and the second a 1 us-wide window, so it is negligible at the measured late rate. With stock's 40 / 50 / 112 us stretches,
it is a lost read each time. The original loop check passed at the default lead only by its seed: seed 9 of the quick loop shows a 336 us gap at
4 kHz. Reproduce: `python out/rlock_patch.py late STOCK.hex 80 0:12` (25 % of reads 15..45 us late: 4 gaps). The option `rlock.lead` is limited to
>= 32 for this (M >= 4). A fix needs the handler to know which period a pending correction belongs to: the entry capture above already says whether
the handler wrapped. Design it after NLATE / MAXLAT have sized the problem on the device; do not change the read timing on emulation data alone.

## 11. The dropout thresholds, both ends (static, 2026-11-13; plan/17 WP4 step 2)

**Mouse (V, capstone on the RAM code; per-rate set-up `0x230023D0`, thread `rf_rx_recv`, keyed on the rate byte `[0x2300B39A]`):**

| Rate code | Slot `[0x2300A962]` | Hop after `[0x23009E8C]` empty slots | Teardown `[0x2300A956]` | Preload `[0x2300A954]` |
|---|---|---|---|---|
| 0x80 (8 kHz) | 125 | 4 | 96 (12.0 ms) | 72 |
| 0x40 (4 kHz) | 125 | 4 | 96 (12.0 ms) | 72 |
| 0x20 (2 kHz) | 250 | 4 | 60 (15.0 ms) | 48 |
| 0x10 (1 kHz) | 500 | 4 | 30 (15.0 ms) | 10 |
| 1..8 (low rates) | 1000 | 12 / 8 / 6 | 100 / 50 / 30 | 90 / 40 / 20 |

(The common tail also writes `[0x2300A960]` = 250, the link start's first period.) The slot end (`0x23002954`) counts `[0x2300A958]` in each slot with
`[0x2300B20F]` set and tears down at `[0x2300A956]`. The ACK handler zeroes it (`0x230021EA`) unless `[0x2300B1F7]` is set. `[0x2300B1F7]` is set only by
`0x0E07254C`, which also writes the rate byte: **the rate-change drain**. The counter is then preloaded to `[0x2300A954]` once, so a rate change tears
the link down 24 slots (3 ms at 4 / 8 kHz) later. A random loss at 4 / 8 kHz therefore tears down after **96 empty slots = 12 ms**. A hop comes after
every 4, so about **24 hops (about 4.8 rounds of the 5-channel list) come before any teardown**.

**Dongle (V; per-rate set-up `0x23001700`, radio interrupt):** the same numbers. Slot `[0x2300801A]` = 125 at 0x40 / 0x80; `[0x23006FA4]` = 4 (by
analogy the hop count, H: its reader is not traced); teardown `[0x23008010]` = 96 at 4 / 8 kHz (60 at 2 kHz, 30 at 1 kHz); preload `[0x2300800E]` = 72
(set by the drain path in `0x23002220` behind the flags `0x230083CC` / `0x230083CB`). The slot-timer interrupt counts `[0x23008012]` and at 96 calls
`0x23001098` and `sof_timer_stop`. The other counter of section 4 (`[0x23006FC0]` against `[rf_cb_table + 4] >> 1`) has limit 1000 slots. `+4` is
2000 (`0x7D0`) in the config block that `0x0E0B4458` builds at `0x23006D78` and `0x0E0B4A18` copies into `rf_cb_table`, and no other writer is in the
lift (H: one through a pointer is not excluded). That is 125 ms at 8 kHz: not the dropout.

**Consequences for WP4:**
* Section 4's H ("the 10.5..10.7 ms floor is more likely a full teardown and thread-level re-acquire") is **unlikely**. A teardown on either end needs
  12 ms of empty slots before the re-acquire even starts, so gaps of 10.5..12 ms cannot be teardowns. Gaps of 12 + re-acquire ms may be. The floor
  is more likely the two ends **losing and re-finding each other on the hop sequence** while the link stays up (H). The candidate "raise the teardown
  threshold so a hop gets its chance" is moot: hops already get about 24 chances.
* What separates the readings on the device is the same as before: `link_lost` / `link_up` (main legacy stats build) or `link_ups_seen` (fine dongle)
  during an e2e run. **Gaps without a link-up are hop-level.** Open (static, next): how each end picks the next channel after 4 empty slots (the
  `[0x23009E90]` / `[0x2300B3A0]` table on the mouse, `0x23006FA4` on the dongle), and whether the two can step out of phase (one end received in a slot,
  the other did not). That is the candidate (c) mechanism.

## 12. Results 2026-11-13 evening (M): the entry-delay rlock build, and `rxchainprobe` on the dongle

Set-up: mouse `fix-a,fix-b,lod,sds,debounce-fixed,click-core,anti-slam,path,fps-fixed,xtal,eager-wake,rlock`, **`--irq-level 4`** (the 13 Nov runs: 3),
`--clock 128`; dongle main build `+xtal,+rxprobe`, with and without `+fine`. One 10 s `rlockstat` window per case.

| Case | Corrections | Holdovers | Late reads (entry >= lead) | Largest entry since power-up |
|---|---|---|---|---|
| 4 kHz, no fine | 0.4/s (last +40) | 0 | 0 | 37 us |
| 4 kHz, fine | 16.7/s (last +1) | 0 | 0 | 94 us |
| 8 kHz, no fine | 1.4/s (last -1) | **3.2/s** | **0.0/s** | 94 us |

**Section 10's mechanism is refuted for this run (M):** at 8 kHz there were 3.2 holdovers a second and **no** read started a lead or more late. So these
holdovers are not late reads. Part of them is expected: a stock-servo stretch that pushes the build past the next read (stretch >= R - 2T = 45 us; stock
sends 40, 50 or 106..125) costs one holdover and then one correction. That accounts for at most 1.4/s. **The remaining ~1.8/s are unexplained** (U). Either
a frame build really does not happen in some slots, against the static reading of section 10, or a capture is lost. The 13 Nov rate (16/s) was at
`--irq-level 3` with no entry counter, so late reads may have been the cause then. They cannot be now. Section 10's static part (every CC6 write, the
DPPI route) stands. The next step is a counter of frame builds per read: TIMER022 in counter mode on the same DPPI channel 10 (`TASKS_COUNT`
subscribed), read at each read. Zero builds in a period = a build missing; two = a double build (the late-ACK stretch of section 10).

e2e (4 kHz, one run each): p99 251..254 us and late 0.013..0.034 % with rlock, with or without fine (plock builds: p99 278..287 us). One ~10.75 / 11.0 ms gap
in each run: the dropout (section 11) is untouched by rlock and fine.

**Dongle, `rxchainprobe` (M, both builds, no reset):**
* **TIMER021 is usable on the dongle** (registers hold, 1.000 MHz against the host). Q10, first half: yes.
* **DPPIC020 channel 10 routes on the dongle** (TIMER021 COMPARE[2] -> ch 10 -> its own CAPTURE[3]: captured exactly at the compare).
* Stock's use: DPPIC020 channels 0 and 1 enabled (CHEN 3). TIMER020 PUBLISH_COMPARE[2] -> ch 0 and [3] -> ch 1. TIMER020 SUBSCRIBE_CLEAR (`+0x08C`) and
  SUBSCRIBE_CAPTURE[4] (`+0x0D0`) <- **ch 2**: something publishes on channel 2 and clears TIMER020 and captures CC4 with it. That fits "the dongle
  clears TIMER020 at every ADDRESS" (H: the publisher is RADIO ADDRESS; its publish word is not in RADIO `+0x180..0x1FC`, all of which read 0).
  TIMER020 CC3 = 250, CC2 = 230, CC5 = 2, CC4 the capture (19 / 145). CC7 stays 0: free, as the static read said.
* **Consequence for WP5:** the hardware arrival capture needs no RADIO publish word of its own. TIMER021 SUBSCRIBE_CAPTURE[n] = `0x80000002` joins the
  existing channel 2 (a channel can have several subscribers) and timestamps every ADDRESS on TIMER021, with no software latency. To verify on the device
  with one probe write before it is built on.
* DWT: CYCCNT exists (DWT_CTRL `0x48000000`: NOCYCCNT clear, 4 comparators), stopped, DEMCR TRCENA off. Usable for stage stamps after two writes.

**Channel-2 check (M, 2026-11-13, user, `rxprobe`):** TIMER021 set up (1 us, 32 bit), SUBSCRIBE_CAPTURE[3] = `0x80000002`, started, CC3 read three times with
the mouse moving: **21333 each time**, the value left by `rxchainprobe`'s own `dongle-dppi` step. So no capture arrived from channel 2. Consistent with
`dongle-map`: DPPIC020 CHEN was 3 or 2 in every sample (channels 0 and 1); **channel 2 was never enabled**. In normal operation the dongle's radio
interrupt captures and clears TIMER020 in software (`radio_isr` writes TIMER020 `+0x50` / `+0x0C`, section 2 of the fwir touch). Stock's
channel-2 subscription is set up by `0x0E0B4814` (H: a test-mode path, it sits beside the `rf_test` functions) and is not live. **The WP5 shortcut
is refuted (M: a second run showed TIMER021 counting, 1140775 -> 1514146 between two captures, CC3 staying 0 with channel 2 subscribed, and CHEN reading
3, 2, 3).** A hardware arrival capture needs RADIO's own ADDRESS / END publish word. Its offset
is not in `+0x180..0x1FC`: it must come from the nRF54H20 register map (D) before anything is routed.

**RADIO publish offsets (D, nrfx MDK `bsp/stable/mdk/nrf54h/nrf54h20/nrf54h20_types.h`, NRF_RADIO_Type; base `0x5302C000`, radiocore.h).** EVENTS: READY 0x200,
ADDRESS 0x20C, FRAMESTART 0x210, PAYLOAD 0x214, END 0x218, PHYEND 0x21C, DISABLED 0x220, CRCOK 0x22C, CRCERROR 0x230. PUBLISH_x = EVENTS_x + 0x100 (ADDRESS
0x30C, END 0x318, PHYEND 0x31C). SUBSCRIBE: START 0x108, STOP 0x10C, DISABLE 0x110. Cross-checked against the stock code's own accesses: FREQUENCY 0x708,
SHORTS 0x400, TXPOWER 0x710, PACKETPTR 0xED0 all match (V).
**Stock's DPPI set-up (V, `fwir.py touch RADIO` on dongle_rad_stock): `0x0E0B4814`** writes TIMER020 PUBLISH_COMPARE[2] = ch 0 -> RADIO SUBSCRIBE_STOP,
PUBLISH_COMPARE[3] = ch 1 -> RADIO SUBSCRIBE_START, and **RADIO PUBLISH_ADDRESS = ch 2** -> TIMER020 SUBSCRIBE_CLEAR and SUBSCRIBE_CAPTURE[4]. Channels 0 / 1
are toggled in use (CHEN 3 / 2); channel 2 is never enabled (M), and the radio interrupt does the clear and capture in software. An event publishes on
one channel only, so a hardware arrival capture on TIMER021 must **re-point PUBLISH_ADDRESS to a free channel** (10). Enabling channel 2 would switch on
stock's dormant hardware clear of TIMER020: never. Re-pointing changes nothing stock does while channel 2 stays off (H; the rf_test path is the only
other writer of these words, and it rewrites them, so the re-point must be re-armed after any link restart, as rlock does on the mouse).

**ADDRESS -> TIMER021 on the dongle (M, 2026-11-13, user, `rxprobe`): works.** PUBLISH_ADDRESS read `0x80000002` (stock's dormant channel 2), set to
`0x8000000A`, TIMER021 SUBSCRIBE_CAPTURE[3] = `0x8000000A`, CHENSET bit 10 (CHEN read `0x403` = channels 0, 1, 10): CC3 read 4146108, 4331398, 4524273 us,
distinct and rising with the mouse moving, i.e. every received frame's ADDRESS timestamped on TIMER021 in hardware. Restored afterwards (CHEN 3,
PUBLISH_ADDRESS `0x80000002`, TIMER021 stopped). **This is WP5's arrival capture:** no interrupt latency in the arrival time. Residues mod 125 (108, 23, 23)
differ because the grid is the mouse's clock plus the servo's stretches, which is what the ruler is meant to measure.

**`ruler` on the user's dongle (M, 2026-11-13, 4 kHz, `+fine,+ruler,+xtal --fine-setpoint 30`):** armed; 3792 samples/s on the hardware arrival (3796
evaluations/s), 0 age rejects, 0 re-arms after the first; age (ADDRESS -> evaluation) 5..29 us since power-up, tracked mean 27.2 us. So the radio
interrupt's latency spread was small already (a few us). `fine watch` 10 s (`fine_ruler.json`): locked 100 %, 17 corrections/s, 0 jumps. The first 0.8 s are
the end of an acquisition (phi 23 -> 30 over 0.2 s, corrections running fast). **From t > 1 s: phi 28.6..31.0 us (p1..max), d 28..31, error -2.0..+1.0 us.**
v8's reference was 27.2..30.8, so the spread is 2.4 us against 3.6. WP5's gate passes at 4 kHz; 8 kHz is not yet run. Open: SOF-unusable samples 141/s
(3.5 %); whether that is the ruler's gap test (a SOF capture pair torn by the radio interrupt) or as before is unknown: no figure from plain v8.

**Correction (V + M, 2026-11-13, late): stock DOES use channel 2.** The earlier "channel 2 is never enabled (M)" was a sampling artefact of a steady link.
DPPIC020 CHENSET bit 2 is written by `rf_rx_recv` at link start (`0x230012C2`), by the slot-timer interrupt after a missed slot (`0x2300226A`) and by the
radio interrupt (`0x23001C96`). CHENCLR bit 2 is written in the radio interrupt at the ADDRESS (`0x23001A1E`). So after a miss the dongle lets the next
frame's ADDRESS clear and capture TIMER020 in hardware: the slot timer re-aligns to the mouse. The first `ruler` re-pointed PUBLISH_ADDRESS to channel 10,
broke this, and **the link crashed at 8 kHz on the user's dongle** (the probe's few-second test had the same exposure). The ruler now captures
**CRCOK** (PUBLISH_CRCOK `+0x32C`, unwritten by stock) and never touches the ADDRESS word or channel 2; its check fails on any write to them (mutation
`addr` = the first version). The section-12 statement "WP5's arrival capture needs no RADIO publish word of its own; re-pointing changes nothing stock
does" is withdrawn. CRCOK's offset from the frame start depends on the frame length (H: mouse frames are of one or two lengths); the age statistics in
`rxruler` will show it.

## 13. The hop rule on both ends, and why they can chase each other (static, 2026-11-13; plan/17 WP4)

**Mouse (V, capstone).** In the frame-build handler (`slot_start_tx` `0x23002D10`, state-8 path `0x23002F62`) `[0x23009E90]` counts slots without an
exchange (zeroed by the ACK handler, literal at RAM `0x230020AC`). At `[0x23009E8C]` (4 at every rate from 1 kHz up) it is zeroed, the index `[0x2300A95C]`
(`[0x2300A95A + 2]`) steps **+1 mod 5**, and the channel `table[0x2300B3A0 + index]` is set by `0x23001CA8` (FREQUENCY `+0x708`, a task at `+0x07C`). The
link-start path (`0x23002D74`) steps the same way.
**Dongle (V).** Its slot timer (TIMER020, cleared at each received ADDRESS) raises COMPARE[2] only when no frame came in time. Handler `0x230023B4` ->
`0x230010D8`: `[0x23006FA8]` += 2, or += 1 when `[0x23008418]` (set in the radio interrupt's bookkeeping at `0x230020DE`) was set. At `[0x23006FA4]` (4 at
4 / 8 kHz, from the per-rate set-up `0x23001700`) it is zeroed, the index `[0x2300800A]` (`[0x23008008 + 2]`) steps **+1 mod 5**, and `table[0x230083C6 + index]`
is set through `0x23000FD0` (the same set-frequency routine). Also from the radio interrupt at `0x23001D52`, with `[0x23008423]`.
**So both ends walk the same 5-channel list in the same direction, each on its own miss count, and their step intervals are about equal** (mouse: 4 slots
of 125 us; dongle: 2 missed periods of 250 us at 4 kHz, H for the exact cadence at 8 kHz).

**Hypothesis (H) for the 10.7 ms dropout:** an asymmetric loss (the dongle got the frame, the mouse lost the ACK) makes the mouse step while the dongle
stays. From then on each end steps whenever it misses the other, at nearly the same interval: one index apart, they **chase each other round the list**
and meet only when their timings slip against each other, or when the 96-slot teardown (12 ms, section 11) restarts the link. That would give a gap
with a hard floor set by the slip rate, never shorter than a few dwell times, and occasionally a link restart (gaps > 12 ms). It fits the measured
shape (10.5..15 ms, floor near 10.7). It is not proven: the dongle's count semantics (`[0x23008418]`) and the 8 kHz cadence are not traced.

**Candidate fix (production, dongle only, no mouse change):** the receiver's classic remedy, follow once and then dwell. The first step after a loss
stays as stock (4 counts, about 0.5 ms), so a single lost ACK recovers as today. **Every further step waits 5x as long** (20 counts, about 2.5 ms),
so the mouse sweeps all 5 channels during one dwell and must meet it. Worst case after a desync is about 0.5 + 2.5 = 3 ms instead of a chase. It is
one count and a "first step" flag in `0x230010D8`: default off, a matched check on the real slot-timer handler, and a two-end simulation of both hop
rules before any flash.
**What decides it on hardware first:** during an `e2e smoke` run, whether a gap comes with a link-up (`fine status` `link_ups`, or `ko1 cfg stats`).
No link-up means a hop-level chase. Then, ideally, the dongle's channel index sampled during a gap.

**Correction and simulation (2026-11-13, late; `work/hop_sim.py`).** The dongle does not count on its own: on every received frame it **copies the mouse's
hop count from the frame header** (`0x23001EC6`: `[0x23006FA8] = header >> 2`; the mouse writes `seq | count << 2` into the header in `slot_start_tx`), and
holds back one step with the flag when the count is about to reach 4 (`0x230020DE`). The mouse never resets its count on an ACK: it steps it down by
one on an exchange that carried data (`0x23002E84`) and up on a slot without one. A model of both rules as traced (4 kHz; H: the mouse sends and has data
in every slot) **recovers within 0.5 ms** from random loss (up to 20 % each way), from blackouts of any length (both ends keep stepping in lockstep, since
both count the same empty slots) and from ACK-only loss. **So the chase hypothesis above is refuted** as far as the traced rules go. The fixed
10.75 ms gap (the same length in both samples of the 2026-11-13 run, no link-up) must be a fixed-length event on one side.
**Locating it:** the ruler (v2.1) records the gap between consecutive evaluated arrivals: the longest since power-up, the count of gaps >= 5 ms, and the
last one. A host-side gap with a matching radio-side gap is on the mouse / air side; without one it is in the dongle -> USB path. The "follow once,
then dwell" fix is withdrawn until then.

**The late-handler limitation is fixed (2026-11-14, emulation; `rlock_patch.py` docstring).** BLANK is now a pending state (0 none, 1 written before the
wrap of the handler's period, 2 written after it). The next read restores, keeps or undoes the correction according to whether it started past its own
wrap. Every CC1 write is clamped to the entry count + 6 us. Gate: `late`, 25 % of reads 15..45 us late, 24 seeds: 0 lost reads at leads 64..92 (before:
4 of 12 seeds at 80). The entry-delay counter is now the option `rlock.diag` (off by default) so that the user's selection fits its caves (rlock 1216
bytes).
