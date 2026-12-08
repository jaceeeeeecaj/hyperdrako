# 18. Sensor-paced reads: handoff (2026-11-15)

For a fresh session. Read plan/17 (chain sync, the build ledger in section 1b) first; this file covers only the sensor-paced-read work started on
2026-11-15. Standing user rules (unchanged): the agent never flashes or opens a device, the user flashes and measures; one change per flash; hot paths
must not grow; every patch gets checks on the real code in emulation, a model, mutations, a write guard and a ledger row (production vs diagnostic).

## 1. Goal

"Option 3" of out/analysis/sensor_paced.md: read the sensor on every sensor frame that has motion and let the radio frame take whatever has been summed,
instead of one read a fixed `lead` before each frame build. No read phase, no lead, and the per-power-up difference of an unlocked read
(the user's "feels different after every replug / reflash") goes away. Model (work/read_age_model.py, 46 us measured read path): newest motion at the
4 kHz frame build 114 -> 85 us mean, p99 151 -> 126.

## 2. State

| Piece | Status | Where |
|---|---|---|
| `live-delta` (mouse module): frames carry `sums - BASE`, BASE = sums at each build (STATS + 144); one queue-2 token; stock receiver | **works on the mouse** (user, 2026-11-15); keep in the daily build | out/live_delta_patch.py, tests/test_live_delta.py |
| `eager-busy` (mouse module): the idle loop spins on MOTION (P0.09) and calls the tick op from the idle thread | **rejected on hardware**: report-stream freezes of 0.7..1.2 s and 2..26 ms gaps while moving and clicking; gone with live-delta alone. Mechanism unknown. Marked DO NOT USE in the catalog / feature texts | out/eager_busy_patch.py, tests/test_eager_busy.py |
| `ko1 e2e trace` + work/motion_glitch.py (host diagnostic): every report's dx/dy and every button event; wraps, spikes, reversals, stalls, gaps vs clicks | built, used to find the freezes | ko1_e2e.py (run_trace / print_trace), ko1_link.py (EV_KEY), tests/test_motion_glitch.py |
| `pin-poll` (mouse module): the replacement for eager-busy | **built and checked 2026-11-15, not yet flashed** (section 3; deviations in 3b) | out/pin_poll_patch.py, tests/test_pin_poll.py |

The user's current daily mouse build (no rlock):

```
sudo ./ko1 install mouse --mouse-features=fix-a,fix-b,lod,sds,debounce-fixed,click-core,anti-slam,path,fps-fixed,xtal,live-delta,ce-static --mouse-options debounce-fixed.post=2,debounce-fixed.plock=0,debounce-fixed.relock=10,anti-slam.window=40,fps-fixed=13.3k-b --irq-level 4 --clock 128 --skip-tests --no-backup
```

Dongle: `./ko1 install dongle --dongle-features=+xtal,+display,+fine,+ruler --clock 128 --skip-tests --no-backup` (with a `--scene` when they want one).

## 3. Next: `pin-poll` (design agreed with the user)

The read is started from an interrupt, like every stock read, never from the idle thread (the one structural difference of eager-busy).

* **Timer:** TIMER021 (0x53029000), free in this selection; `rlock`, `probe` and `motion-edge` also use it / vector 41, so `pin-poll` excludes them.
  Set up as rlock's WRHO does (out/rlock_patch.py: stop, clear, PRESCALER 5 = 1 us ticks, BITMODE 32 bit, CC0, SHORTS, INTENSET, IRQ 41's NVIC priority
  byte copied from IRQ 418's so it sits at the read chain's level, ISER1 bit 9, start). Period: option `pin-poll.period`, default 16 us.
* **Vector 41** -> a direct handler with the stock read interrupt's prologue (as rlock's WRIQ). Clear COMPARE[0]. Then:
  transport byte 0x2300AE83 != 1 or budget used up -> stop the timer;
  MOTION high (P0 IN 0x5F93800C, bit 9) -> re-arm, budget - 1;
  MOTION low and armed -> disarm (one attempt per low period: never read a frame twice);
  spi_burst's in-flight flag 0x2300AAC7 set -> leave it (that frame is the read in flight's);
  driver outside its read state (0x2300BD23 == 1, or (0x2300BD22 & 0xF7) != 0xB7: the tick op would take its status path, which posts a message to the
  sensor worker every 4th call) -> stop;
  else call the tick op ([0x23009D28] + 0x40) and leave through the stock read interrupt's exit (0x0E06C10C). Other exits: plain pop and return.
* **Start / budget refill:** in the direct path after the motion callback (the path module's WPTH already calls a per-read hook for eager-wake /
  eager-busy; add `pin-poll`'s): a read with motion refills the budget (255 polls, ~4 ms at 16 us) and starts the timer if it is not running.
* **RAM:** STATS + 138 (running / armed bits) and + 139 (budget). Free in every selection that can contain pin-poll (eager-wake 136..137, probe
  140..143, live-delta 144..147, rlock 148..183).
* **Rules in compose:** needs `path` and `live-delta`; excludes `rlock`, `probe`, `motion-edge`, `eager-wake`, `eager-busy`.
* **Ledger gate:** like eager-wake's (EW_GATE: the direct-path rows may grow by a few instructions, every other row +0).
* **Checks to write** (pattern: eager_busy_patch.check_webi / check_weby, plock_patch.Emu): the handler on the real code with a scripted pin, budget,
  transport, SPI flag, driver state and ops (tick op exactly once per low period, never with the flag set, stop on bad state / transport / budget,
  registers kept, no stray writes, exits through the right path); the start code's register writes against a list (TIMER021, NVIC IPR / ISER);
  the per-read hook against a model; vector 41's stock word checked before patching; mutations for each guard.
* **Risk to state to the user:** eager-busy's freeze mechanism was never found. If it came from reading at sensor-frame rate itself (e.g. the
  sensor worker's coordination: it sets 0x2300A8F4 while busy, waits on 0x2300A8F8 = burst in flight and aborts a burst after two waits), pin-poll can
  freeze too. Hardware test: `ko1 e2e trace --seconds 20` while flicking and clicking, compared with live-delta alone.

### 3b. As built (2026-11-15), where it differs from the design above

* **Collision guard (new, WPPG on the tick op's table word 0x0E086494):** stock's tick op sets A8F8 and calls spi_burst, which refuses while a transfer
  runs (AAC7); a refusal leaves A8F8 set and counts BD1F, and the second in a row calls spi_abort ([0x2300A864]) (V). eager-busy guarded its own reads
  but not the timed read, which collided with its reads often while moving: a candidate for its freezes (U). WPPG: poll running + transfer in flight
  -> skip that timed tick once; a second busy tick in a row goes to the tick op as stock (a stuck transfer still reaches stock's recovery).
* **SPI busy at a poll keeps the poll armed** (the design disarmed): a frame that lands during a timed transfer is read right after it, not a report later.
* **Budget counts every poll**, not only high samples (a pin stuck low still stops the poll).
* **Every exit goes through the stock read interrupt's exit** 0x0E06C10C (ISR_DIRECT_PM + the reschedule test), not a plain return: a poll that
  wakes the core from idle must run pm_system_resume as any stock interrupt does.
* **No driver ops ([0x23009D28] == 0) stops the poll.** The tick op is called directly (0x0E07CC84), not through the table.
* Costs measured: WPPS 7 (still) / 12 (moving) / 41 (start); poll interrupt 46..50, 66 with a read; read tick +6. Ledger gate PPL_GATE in modbuild
  (the ledger's motion read pays the cold start); work/hotpath_ledger.py now maps the NVIC (0xE000E000).
* Daily build with pin-poll instead of eager-busy: `patched_ABLODSDSCESDBFFPSFXTLPATHLIVEPPOLCLKASLAM_C5412B_G128_Q4.hex`.
* Not done yet: feature_catalog.py entry (FEATURES.md / panel).

Work in small steps (one function or one check per turn): a long single write of this module was cut off twice in the last session.

## 4. Facts found on 2026-11-15 (V = read in the stock image)

* Stock queues one radio entry per read with motion (queue 2, 8 deep) and the frame builder 0x0E088A20 pops one per frame: several reads per report
  need live-delta (V).
* Idle loop 0x0E07AFC8; its `bl arch_cpu_idle` at 0x0E07AFE6; each pass reprograms the system timer (0x0E0830E4). Idle thread stack 0x140 bytes
  (0x0E07ADD2). The image has no FPU instructions (exception frames 32 bytes) (V).
* Tick op 0x0E07CC84: read branch = atomic_set(0x2300A8F8, 1), spi_burst(0x16, 6); status branch every 4th call = a function pointer and
  k_msgq_put(0x2300A86C) via 0x0E07C7D8 with purge-and-retry when full (V). Sensor worker thread 0x0E07CEAC coordinates through 0x2300A8F4 / A8F8 (V).
* `msr basepri` is not encodable by Keystone; copy the bytes from the stock image (e.g. 0x0E07E774 `msr basepri, r3` = 83 f3 11 88) (V).
* The 2 ms loss cycle (plan/17, "L1 blocks" row) is still open and unrelated: most fine-dongle captures lose an exchange in 1..2 report slots of 8.

## 5. Other open items (from plan/17)

* Find the 2 ms process behind the grid-locked loss cycle (mouse or dongle).
* The 60 Hz rhythm seen in three runs (`ko1 cfg rxcoalesce` alongside `ko1 e2e raw` tells host side from radio side).
* Per-replug variation: `ko1 e2e raw` + `ko1 cfg rxservo fine watch --raw` over several replugs, to tell the hop set from the 2 ms cycle.
