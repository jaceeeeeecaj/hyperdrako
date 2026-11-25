# Stock firmware remap: quick status (2026-11-24)

The goal is to name every function in the two stock radio-core images. Each one is either Zephyr / Nordic code, which has source, or
the vendor's own code, which has to be read from the binary. That tells us what we must own (plan/24 step 0) and where stock is slow.
The full write-up is in `../zephyr_map.md`.

## What the images are
- Both are unmodified **nRF Connect SDK v3.1.0** on **Zephyr `ncs-v3.1.0`**, built with **GCC 12.2 (Zephyr SDK 0.17.1)**, according to
  their boot banners.
- **The radio protocol is the vendor's own.** It is not ESB and not Gazell: neither matched anything. The slot grid, ACKs, resends, the
  `0xAA` grid correction and hopping are all vendor code.

## Coverage (2026-11-24, third pass; `class_<dev>.csv` from `work/zclass.py`, real code bytes as fwir lifts them)
| Class | mouse | dongle |
|---|---|---|
| named: Zephyr / Nordic / SEGGER / libc, matched | 603 fn, 54 KB, 45 % | 544 fn, 49 KB, 66 % |
| Zephyr by position (between matched neighbours, no name, H) | 106 fn, 4.0 KB, 3 % | 98 fn, 2.4 KB, 3 % |
| vendor, converted to C and equal to stock (`fw/motion`) | 14 fn, 4.0 KB, 3 % | 16 fn, 4.0 KB, 5 % |
| vendor, read by hand (fwir symbols) | 17 fn, 4.8 KB, 4 % | 22 fn, 2.7 KB, 4 % |
| vendor, a note cites an address in it | 146 fn, 28 KB, 23 % | 49 fn, 5.4 KB, 7 % |
| vendor, nothing | 406 fn, 26 KB, 21 % | 199 fn, 11 KB, 15 % |

(44 / 29 further "functions" hold no code: data.) **Code taken for the vendor's that is not (2026-11-24, the user's suspicion):** with Nordic's
`radio_test` sample, the nrfx drivers and SEGGER RTT as references, 65 mouse and 41 dongle functions got names: the GPPI / DPPI / IPCT layer,
`nrfx_timer`, `nrfx_egu`, `nrfx_pwm`, RTT. **The factory RF test (`RF_test_Thread`, dongle 0x0E0B3800..0x0E0B4300) is Nordic's radio_test.c,
modified, in source order:** `radio_channel_set` exact, `endpoints_clear` 0.97, `radio_ppi_config` 0.96, `radio_rx` 0.85; not accepted but clear:
`radio_disable` 0.90 (0x0E0B39CC), `generate_modulated_rf_packet` 0.83 (0x0E0B3C4C), `radio_config` 0.76 (0x0E0B3B20), `radio_handler` 0.69
(0x0E0B3A1C), `timer_handler` 0.65, `radio_test_start` 0.59 (H). It is not the mouse-link protocol, which still matches nothing. It explains IRQ 40's
second connect (level 7: dongle 0x0E0B41C0, `radio_test_init` 0.57, H) and the table handlers that never run (`nrfx_timer`'s). libm: no match.

First pass: 403 of 1010 and 379 of 725. The function counts grew because starts reached only through a pointer or a tail call were missing
(neighbours were merged into one block). "Unnamed" is not all vendor: many unnamed functions sit between Zephyr names.

How far to trust it (`work/zcheck.py`, builds with known symbols):
* Function starts: 592 found, 592 true, of 598.
* Same code, other configuration: 468 of 471 names right (one reference build; with four merged, 477 of 478).
* 40 % of the reference hidden, as a stand-in for vendor code, 4 runs: 20 of 1172 names wrong, all but two on hidden functions (907 hidden
  in all), nearly always a sibling of the right one. `exact` on a short function can be a twin (`z_ready_thread` / `z_unready_thread`).
  Hidden Zephyr functions are not vendor functions: real false positives on vendor code are not measured.

Checks against the notes' hand decoding: `usbd_thread` 0x0E075028, `nrfx_gpiote_init_check` 0x0E078AEC, `arm_irq_priority_set` 0x0E073814;
new: the USB interrupt (mouse 0x0E075FE4, dongle 0x0E0B8034) = `udc_dwc2_isr_handler`; dongle 0x0E0B7068 = `usbd_event_carrier`; the
unnamed -8 thread 0x0E0C13DC = `udc_dwc2_thread_0`; 0x0E07BB90 (the notes' pend primitive) = `z_pend_curr`.

Corrections this pass made:
* 0x0E075D14 is **not** the dwc2 ISR (the old guess): it is `usbhs_enable_core`, then `udc_dwc2_enable` 0x0E075D70, then the ISR 0x0E075FE4.
* Vectors (V, raw words): IRQ 40 and 44 have direct vector entries on both images (mouse also 308, 418, 421, 434; dongle also 418). So
  the software-table handlers of IRQ 40 (0x0E079CFC mouse, 0x0E0BA84C dongle), called `slot_timer_isr` in older notes (fwir_symbols corrected), never
  run from the vector; the real entries are 0x0E072574 and 0x0E0B4AE4. `dongle_flow.md`'s "every vector points at the wrapper" is wrong.
* Dongle IRQ 418 has a direct handler (0x0E0B1AA4) that reads TIMER130's COMPARE[0] event; no connect call and no other TIMER130 user was
  found (U: leftover, or enabled in a way the static pass does not see).
* First-pass names `z_thread_abort` (mouse 0x0E07BF84, dongle 0x0E0BC8E4) and `k_heap_free` (0x0E082962, 0x0E0C2782) were on the neighbour;
  `z_timer_expiration_handler` (0x0E07C470, 0x0E0BCDD0) is `sys_clock_tick_get`; mouse 0x0E07ACA4 is `z_sys_init_run_level`.

## What it showed
- **Mouse, sensor to radio frame:** vendor code end to end. Zephyr only appears in the interrupt exit (about 13 instructions each), one
  `k_sem_give` and `nrf_gpio_pin_set`. The cost is in the vendor's structure, for example memcpy taking 76 of the frame build's 299
  instructions.
- **Dongle, radio to USB:** the vendor's radio interrupt (311) plus a dispatcher thread (151). The real cost is *between* stages: three
  thread hops (radio interrupt to ring, to dispatcher, to protocol thread, to USB thread), each a kernel hand-off plus a context switch.
- **Copies:** a 7-byte frame is memcpy'd once on the mouse and twice on the dongle, using picolibc's generic byte-loop memcpy.

## Tools (`work/`, run in the `/root/zref/venv` venv)
| Script | Does |
|---|---|
| `zref_setup.sh`, `zref_refs.sh`, `zref_remap.sh OUT REF...` | rebuild it all: the reference tree, every reference build, the matched CSVs (byte-identical, checked 2026-11-24) |
| `zfuncs.py` | function starts (calls, vectors, pointers, tail calls; jump tables excluded), used by zmatch and zmap |
| `zcheck.py starts / prec / loo` | measures the matcher on builds with known symbols |
| `zres.py mouse / dongle` | the resource map (`resources_<dev>.md`) |
| `zref_kbuild.sh`, `zref_app/` | reference Zephyr builds for nrf54h20 cpurad (USB HID device_next, SOF, SPI, GPIOTE, timers, ADC, GRTC) |
| `zmatch.py` | finds reference functions in a stock hex. Linking is masked. Passes: exact / near, anchored between named neighbours, similarity, ordered; callee check; also matches against static libraries |
| `zmerge.py` | union of several references: best match per address, aliases kept, conflicts dropped |
| `zmap.py` | every function start (bl targets, vector table, RAM code mapped back to flash), named or vendor |
| `zannotate.py` | each function with the repo notes that mention it |
| `zpath.py` | hot-path ledger stages with every instruction attributed to its function |

References used: `kitchen`, `kitchen_sof`, `kitchen2` (linked without gc: poll / reboot / flash / ZMS / CRC), `x_base`, `x_nogc`, `x_pmd`, `x_pmr`,
`x_o2` (`ext.overlay`: 3 HID, GPIOTE130, SPI130, ADC, timers; with PM_DEVICE, runtime PM, -O2; `x_rt` / `x_rtt`: radio_test, nrfx timer / EGU /
PWM / GPPI, SEGGER RTT; `work/zref_app3`), the ESB and Gazell samples
(no match), picolibc and libgcc. The ref tree lives at `/root/zref` (~1 GB, outside the repo; setup in `work/zref_README.md`).

## Outputs (this folder)
`names_<dev>.csv` (matches) · `functions_<dev>.csv` (every function) · `annotated_<dev>.csv` (+ notes) · `path_<dev>.md` (hot paths by function) ·
`resources_<dev>.md` (IRQs and levels, peripheral registers by function and context, RAM words with several vendor writers)

## Motion path in C (`fw/motion`, `out/stockdiff.py`, `tests/test_motion_c.py`; plan/24 step 0)
30 stock functions rewritten in C and run against the stock bytes on the same random states: **0 differences in 3000 states each, every stock
instruction reached** (RAM, register accesses in order, calls out with arguments and basepri, result, saved registers) (GCC 12.2; clang 18 too). Planted errors are all caught (`tests/test_motion_c.py`).
* Mouse, sensor to air, whole: spi_end_isr, paw_decode, motion_cb, radio_send, radio_state, q_put / get / get_len / count, frame_build, slot_start,
  slot_boundary (0x23002954), slot_timer (vector 40), radio_irq (vector 44: ACK, pairing answer, `0xAA` grid shift, link up).
* Dongle, air to HID, whole: radio_irq (vector 44: re-anchoring, ACK, SOF servo, pairing, link up), slot_miss, slot_next, slot_irq (vector 40),
  ack_payload, frame_get, ring_take, rx_dispatch, push_msg, report_build, ring_put / peek / pop, report_submit, hid_in_complete, hid_sof.
* `ring_put` differs on purpose: **stock returns with interrupts masked (basepri 0x60) when an entry does not fit its slot** (`n >= ring[5]`); ours
  unlocks. No caller read so far can reach it (the slot size is set at start-up, not read here: U).
* **Compiler: GCC 12.2 (stock's) for fw/motion only (user, 2026-11-24)**, -Os with the small helpers inline (`cbuild.compile_gcc`, pinned); clang
  stays a second check. Random states, image build: worst +28 (mouse radio_irq), +22 (dongle rx_dispatch), +21 (dongle radio_irq): still over plan/22 section 3 there.
* **Images (`out/motion_patch.py`):** the C linked in place of the stock functions, RAM code in the same RAM bytes, entries at the stock addresses, every
  other byte as stock; code that does not fit goes to the last page's tail (mouse motion_cb's overflow; dongle long messages, link-up, report_build,
  thread level or rare). Refused if any reachable code refers into the freed bytes. Each replaced entry of the image equals stock (1500 states);
  the hex is byte for byte the checked image. Standalone: not combinable with the modules. ko1 does not know it.
* Usual states, whole path, nothing stubbed (`out/motion_rows.py`; hotpath_ledger stubs functions the C inlines, so it cannot compare): mouse SPI end
  100 -> 80, motion callback 165 -> 159, frame build 374 -> 337, idle slot 159 -> 158, plain ACK 78 -> 81, slot boundary 125 -> 129; dongle dispatch
  299 -> 235, report 217 -> 133, IN complete 172 -> 131, slot miss 24 -> 26. Instructions, not time.
* The emulator drops instructions after two IT blocks of the dongle's slot_next (the same run differs with a trace hook on): replaced in the
  emulated copy by an equivalent branch (`stockdiff.Machine`).
* **Preemption (`out/preempt.py`, `tests/test_preempt.py`, 2026-11-24):** 18 pairs of contexts, the higher one taken at every instruction boundary of
  the lower (58757 points stock, 54214 ours, 30..45 start states a pair; boundaries in and right behind IT blocks skipped): **ours reaches no final
  RAM state stock does not, no faults.** Two planted ordering bugs (publish before copy; `empty` cleared first) are seen. Not covered: nesting
  deeper than two, the exclusive monitor, peripheral order across the two contexts, time, and code that is not replaced.
* **Stock races found (ours keeps them, V in emulation):** the mouse's radio queues lock with basepri 0x60 (levels 3..7), the slot interrupt runs at
  level 0: if it takes an entry between q_put's `head == tail` compare and `full = 1`, the queue says full with a free slot, and puts are refused until the
  next get. Needs a queue one short of full. **Queue 2 (motion) holds 8 entries, the others 24 (V: 0x0E0725C0)**, so motion can get there in
  a link loss; a refused motion stays in the accumulators (motion_cb), so it is late, not lost (V in the code). What the caller does with a refused button
  change is not read (U). Dongle: ring_pop (no lock) against ring_put can leave `empty` set with an entry in the ring; only if the `usbd` and the
  message thread preempt each other, and both are cooperative (dongle_flow.md): not reachable as read.
* **Closed loop (`out/chain.py`, `tests/test_chain.py`, plan/24 step 1, first version):** both images' own code, sensor to host, with loss, outages, bad
  channels, hops, the 0xAA servo, clock drift, 8 / 4 / 1 kHz. Stock and C in all four combinations: the same air trace, host reports and final RAM in 19
  scenarios (60..150 ms each); every sensor count arrives, up to 50 % loss. Planted errors: 8 of 10 seen; not seen: the servo's `x -= 6` and its counter reset
  `R8(0x2300841A) = 0` (the latter only in the scenario that hardly uses the servo). Reproduces plan/24's backlog (median age 188 us with
  no loss, 1.8 ms at 20 %). **Not modelled: CPU time (handlers take 0 us), preemption, DPPI gating of the receiver, sleep, pairing, buttons, wheel; air
  times are assumed. Not calibrated against the hardware (off-grid share, chainstat), so plan/24's condition for trusting it is not met.**
* **Stock servo, 8 kHz:** in the loop a correction (200 - f) lands the arrival at 75, which still asks for one, of 125 us = no phase change, and repeats (125
  in 150 ms, one bad-channel scenario). **The hardware notes speak against it on the user's setup (2026-11-25):** corrections about 1.2/s with a last one of
  112 us (plan/17 3.8, rlock run), sawtooth 35 -> 79 (sof_servo.md, already read as `200 - d` onto 75): one correction at a time, no long trains.
  **Measured 2026-11-25 (M, `e2e_results/20261125-*cur-8k*`, `chain-8k.jsonl`, `link-8k.jsonl`; dongle sof + servo + xtal + chainstat + linkstat, all channels 2478;
  mouse path, irq-level 4): no servo trains.** 3 x 10 s: 52 / 47 / 16 missed ticks a second; 63..72 % of them in clusters of 5 or more, 2..20 ms long, starting about every
  95..105 or 190..206 ms (often; not always); no fixed spacing (most common 2, 3, 5, 9 ticks). Dongle over 15.7 s: 124877 frames in, 124873 reports collected:
  it loses none. 607 missing frames (38/s) are missing before it. rx_gap: 8 gaps of 128..192 us, so 40 / 50 us corrections are rare; 192..256 holds
  both a skipped slot (250) and a 106..119 us correction. link window (9.7 s): no CRC errors, 0..1 empty slots (one lone missing frame makes no
  `empty`: the window is two slots). Clusters at ~10 Hz fit slow points of the hand's circles (H): not separable without dx, dy. `servo_gaps.py`'s train share
  (28..37 %) does not decide: its random reference is not clustered. `rxservo status` afterwards: sof_state 3, rate code 128 (running).
  **Trace with dx, dy (M, `20261125-145005_trace-8k`): the misses are mostly the hand.** 82.6 turns in 15 s = 5.5/s, so 11 slow points a second (91 ms: the clusters' rhythm).
  636 of 703 misses (90 %) at a local speed of 1..2 counts a report (1.16 % of those), 67 at 2 counts and up (0.10 %, 8/s); none above 5 counts (no such motion).
  Low speed leaves the last 67 open: zero-count ticks, lost frames, about 1.2/s servo stretches.
* Dongle rx_dispatch reads uninitialised stack for a motion frame of 2..6 bytes (stock; the sender always sends 1 or 7: H).
* **Never run on hardware. No timing model.**
* Not converted: the mouse's tick op / SPI burst, wheel, long messages (0x2300284C), link teardown (0x23001D64); the dongle's rate set-up
  (0x23001700), hop list (0x23000E90), link-lost (0x23001098, 0x23001570), long-message builder (0x230007EC); USB (Zephyr, stays).

## 8 kHz: the motion queue is always full (2026-11-25)
* V (code): set-period turns 125 us into a read every 115 us (0x0E06C24C); one slot every 125 us; radio queue 2 holds 8 (0x0E0725E4). 695 reads a second too
  many: in motion the queue fills in about 12 ms and stays full, each report about 8 slots (1 ms) old; surplus reads are refused and merge.
* M (hardware, mouse 0.4.2 with path + xtal, dongle 0.4.5): merging shows as size modulation at 696 Hz and its harmonics, 65..90x noise, controls at 640 / 760 Hz
  flat (`work/merge_spectrum.py`, the two 2026-11-25 traces). That is the surplus merging, so a full queue (H: the only place stock merges); the **1 ms itself is not measured**.
* Closed loop (S): age p50 1080 us stock, 330 at depth 2, 207 at 1; with late reads (up to 30 us) depth 1 loses 1.5 % of the ticks, depth 2 none. 125 us reads alone
  do not help (a backlog never drains). The user's selection: 1059 -> 311 us (`work/queue_build.py`). 4 kHz: no change.
* Module `motion-queue` (modbuild; depth 2 by default, `.read=125` optional), `work/queue_hex.py` for one byte of a finished hex. **Not run on a mouse.**

## 8 kHz: the dongle keeps one report standing too (2026-11-25)
* M (`chain-8k.jsonl`): rx_to_sub 62..90 us mean, 84 % at 56 us or more; with nothing waiting it is 12..20. S: the loop with chainstat's latencies (12 us to
  submit, 17 to arm, collected 7.5 after the SOF, IN complete 33 us later) gives 11..25 us; adding a 60 us slower thread hop in 0.2..1 % of the reports gives 56..64 %
  waiting, rx_to_sub 69..78, arm_to_col 70, rx_to_col 156..165 (hardware 141..185): one slow hop leaves a report in front of every later one until a tick is
  missed. The 33 us, the 60 us and the 0.2..1 % are fitted; the cause of the slow hops is not known (U).
* `coalesce` never acts on it (one in flight, one waiting). Answers plan/17's open question: a backlog does form in real use, of one report.
* Not fixed on purpose: draining it costs an empty poll and a double report at every slow hop; the standing report is a constant delay (consistency first). **The user decides.**
* Cost of the C images by state: every radio / slot state's mean is at most +5.3 instructions over stock, the sent / acked frame states 37..50 below (mouse); the
  large single values are the link coming up, grid shifts, pairing.

## Open
1. Still unnamed inside the Zephyr area, with a close reference: `dwc2_tx_fifo_write` (0x0E07563C, 0.67), `pinctrl_configure_pins`
   (0x0E077AC8, 0.80), `pm_device_runtime_get` (0x0E073118, 0.83), `uarte_135_init` (0x0E077F44, 0.84): different options, not accepted.
   IPC / icmsg and nrfs are partly named; the vendor's settings storage has no reference yet.
2. Resource map (`resources_<dev>.md`, `dppi_<dev>.md` (every DPPIC020 channel, the set-up functions executed), `ram_<dev>.csv`, `threads_<dev>.csv` (all 20 / 11 threads: entry,
   name, priority), `subsystem_<dev>.csv` (each unread vendor function by the threads / interrupts that reach it: 892 B of 53 KB mouse, 724 B of 17 KB dongle reached by none)).
   **Not complete:** accesses through driver objects are not resolved
   (SPI130, GPIOTE, GPIO on the dongle); RAM objects are those addressed statically. fwir's own contexts are
   limited by its root list (`slot_timer_isr` now points at the direct vector entry on both; on the dongle `thread:rf_test` is a root).
3. Move the motion path into our C. Mouse: SPI-end handler, frame build / resend, ACK grid correction. Dongle: radio RX + ACK, dispatcher
   motion entry, USB arm / complete, SOF servo. Each goes in behind the stock entry points, with differential tests against stock.
   Started: see above. Next: the cost; the chain simulator.
4. The whole-chain simulator (plan/24 step 1): **complete, `out/chain2.py`, see the last section** (`out/chain.py` is the zero-time first version, kept for the C / stock comparison).

## Ownership (plan/25 step 0, complete 2026-11-25)

* `owners_<dev>.csv` / `devices_<dev>.csv` (`work/zdevices.py`): every peripheral the radio core touches, with the Zephyr device (its config struct), nrfx object, and
  every function that reaches it directly or through an object. Mouse 34, dongle 29 peripherals, none without an owner. The 46 vendor accessors that had no name are read
  (list `HAND` in the tool): half are Nordic's radio test sample, the rest WDT, constant latency, TIMER132 one-shot, SPI130 set-up.
* `rammap_<dev>.csv` (`work/zram.py`): the RAM from the RAM code to the last object. Every byte range carries its owner (functions that load it, or the device / list /
  buffer it belongs to), stacks by thread. Nothing unowned: vendor 30 kB mouse / 20 kB dongle, Zephyr / nrfx 46 / 58 kB, stacks 35 / 30 kB. Granularity: an object, up to
  the next address anything refers to; the fields inside vendor structures are in `ram_<dev>.csv` only where they were read.
* `claims_<dev>.csv`, `claims.md` (`work/zclaims.py`): which stock functions and objects each module edits, its declared hardware and RAM, and what they share.
* Dongle USB (0.5): the arm and the complete are Zephyr's own (`udc_dwc2` driver: `udc_dwc2_isr_handler` 0x0E0B8034, `udc_dwc2_thread_0` 0x0E0C13DC, `udc_dwc2_ep_enqueue`
  0x0E0C0A8E; the stack `usbd` thread 0x0E0B7078, `hid_dev_submit_report` 0x0E0BFEA8). Source in the reference tree, matched; left as they are. Ours are the functions
  on both sides: `report_submit`, `hid_in_complete`, `hid_sof` (all in C).
* C onto a module build (0.6): `out/motion_patch.py DEV --on BUILD.hex`; what a module edits stays the module's (and, for lack of room, the fewest more).
  `tests/test_motion_on_modules.py`.

## The preemptive simulator (plan/25 step 1, complete 2026-11-25; `out/chain2.py`, `tests/test_chain2.py`)

Both real images execute on one clock with instruction time, nested interrupts by level (basepri / primask honoured), cooperative threads; TIMER020 / 130 / 131, DPPI, RADIO
by their registers (`work/chain2_cal.py`, `chain2_replay.py`, `chain2_grid.py`). About 40 s a simulated second.

* **Reproduces, without fitting it:** the user's own hand (smoothed trace) replayed, missed 8 kHz ticks by speed, all of them inside the model:

| counts a tick | depth 8: hardware / simulator | depth 2: hardware / simulator |
|---|---|---|
| 0.4 .. 0.8 | 27.0 / 26.3 % | 28.3 / 28.0 % |
| 0.8 .. 1.0 | 11.9 / 10.6 % | 12.7 / 13.0 % |
| 1.0 .. 1.2 | 3.3 / 3.9 % | 6.8 / 7.9 % |
| 1.2 .. 1.5 | 0.48 / 0.61 % | 2.8 / 3.0 % |
| 1.5 .. 1.8 | 0.15 / 0.17 % | 0.54 / 0.62 % |
| all | 0.62 / 0.65 % | 5.40 / 5.69 % |

  (depth 2 was run after the model was finished: a prediction. The third trace, faster hand: 0.31 / 0.28 %.) Gap sizes agree (2 ticks: 703 / 764). The 696 Hz merging and its
  second harmonic, controls at 640 / 760 flat.
* **Calibrated (fitted) on chainstat:** the USB hops (arm 15.5, dwc2 8.5, usbd 14, message 4.5 us, the arm's measured slow tail), the arrival phase (START 14..22: the frame
  68..72 us after the SOF). With that: frame -> USB 86 us (hardware 62..90), -> armed 19 (17..19), -> collected 75 (61..77), frame -> host 180 (141..185), 88 % waiting
  56 us or more (84 %). The least frame -> USB, 12.9 (12.6), came out before any fit. The slow tail's cause is still unknown; its frequency is the hardware's own.
* **Off-grid at 4 kHz:** 0..23 % by the phase against the microframe, mean 5.2 %, peak cycle 7.1 s = 125 us / 17.5 ppm (hardware: episodes every 6.98 s, about 550 hops/s; simulator
  up to 830/s; single runs 0..30 %). Which phase a given run had is not known: a range agrees, not a run. Build B (path, eager-wake, click-core, click-irq, anti-slam) runs, MOTION edges included.
* Findings: (1) **stock's servo is only evaluated while the dongle's TIMER131 stamp of the SOF falls in a 10 us window of 125** (it resets the last stamp to 0xFF, and the test
  compares with that): a few per cent of the time, which gives the 7 s rhythm of the stock episodes; there it corrects in trains at the upper edge (f 75). (2) the phase decides everything at
  8 kHz: at f 58..76 one report stands in the dongle (age +125 us), at f 5..40 none does. (3) the sensor-to-host age at depth 8 is p50 1.24 ms, p99 1.39; at depth 2 0.43 / 0.59 ms, of which
  the queue is 980 / 200. Still not measured on hardware.
* CPU load: mouse 20 %, dongle 53 % (USB spins included). The C images on the user's build give the same reports and stages.
* **NOT in it:** caches and bus waits beyond an average per instruction, other threads' work, sleep, search / pairing, buttons, wheel, the radio's analogue side (loss is a number);
  1 kHz is not validated. Ramp 40 us and 14 us turnaround are bounded by the code (idle TXEN at 84 is READY at 124.5, CC1 is 16 before CC3), not measured.

## queuestat on the hardware (M, 2026-11-25, `queuestat8.hex`) and what it corrected
* 8 kHz, a slow hand (86.4 % of the reads with motion): waiting 0..8 = 8.0 28.0 13.3 6.6 5.3 5.3 5.9 8.7 19.0 %, mean 3.70, refused 1.59 %. Simulator, the slow trace scaled to the same
  share (interpolated between 85.4 and 87.9 %): 7.5 32 14.7 6.8 5.3 4.8 4.8 6.3 18 %, mean 3.4, refused 1.4 %. **The stated prediction (7..8 in motion) was wrong for such a hand; it holds only
  while nearly every read has motion** (trace-8k, 97 %: 75 % at 8, mean 7.1, S). So the queue is not a constant 1 ms: it fills and drains with the speed, and the age swings 0.2 .. 1.3 ms (S; the queue share 0.1 .. 1 ms is M).
* 4 kHz: 0: 13.5 %, 1: 86.4 %, never more than 3. **The simulator's 4 kHz set-up was wrong** (250 us slots; the image uses 125 us there): it gave 5..8 waiting. The rate is now set by the images' own
  functions (0x230023D0, 0x23001700: slot, hop 4 instead of 40, limits). Now 100 % at 1; the 13.5 % at 0 (the slot interrupt took it before the count, or a still read) is not reproduced.
* The 8 kHz results above were rerun after that: unchanged (0.65 %, 5.69 %). 4 kHz off-grid: 0..21 %, mean 5.4 %.
