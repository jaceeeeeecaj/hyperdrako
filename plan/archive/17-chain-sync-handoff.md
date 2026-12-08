# 17. Chain sync: handoff (state, facts, and the remaining work as procedures), 2026-11-13

This file is the working brief for whoever continues `plan/16-chain-sync.md` (rev 2). It is written so that an agent with no memory of the earlier
sessions can pick up any one work package and build the right thing. Where it and `plan/16` disagree, **this file is newer**; `plan/16` keeps the
reasoning and the full design text.

**2026-11-15:** sensor-paced reads (`live-delta`, the rejected `eager-busy`, the next module `pin-poll`) have their own handoff: `plan/18-sensor-paced-handoff.md`.
**2026-11-15:** link telemetry (radio counters, tracer, `ko1 link` live reader) is designed in `plan/19-link-telemetry.md`; the dongle code space it needs is proven (`rxspaceprobe`, 86 KB).

Labels on every claim: **V** read in the code or run in emulation (tool named), **M** measured on the user's hardware, **D** vendor data (devicetree,
nrfx source, datasheet), **P** public source, **H** inferred (reason given), **U** unknown. Do not promote H or U to V without the test named
beside it. Addresses are for mouse image `54H_mouse_Cpurad_App_v01.09.02.05.hex` and dongle image `54H_dongle_Cpurad_App_v01.09.02.05.hex`.

Contents: 1 goal and architecture, 1b build ledger (production / diagnostic), 2 what exists, 3 certain facts, 4 uncertain, 5 how to work here, 6 work packages in order, 7 traps, 8 questions
only the user can answer.

**Update after the user's runs (2026-11-13, late; `chain_sync_static.md` section 12):**
* 8 kHz, no fine, `--irq-level 4`: 3.2 holdovers/s with **0 late reads**. The late-read explanation below is refuted for this run. At most 1.4/s come from
  stock-servo stretches; ~1.8/s are unexplained. Next: a build counter (TIMER022 counting DPPI channel 10) per read.
* e2e 4 kHz with rlock: p99 251..254 us, the best of any build. The ~10.7 ms dropout is still in every run.
* Dongle `rxchainprobe`: TIMER021 usable, DPPIC020 channel 10 routes, DWT CYCCNT present. The channel-2 shortcut for WP5 failed on the device: channel 2
  is never enabled in normal operation (the radio interrupt captures and clears TIMER020 in software). WP5 needs RADIO's own publish offset (D).
* **WP5's arrival capture works on the device:** RADIO PUBLISH_ADDRESS (`+0x30C`, D) re-pointed from the dormant channel 2 to channel 10, captured on TIMER021
  CC3: every frame's ADDRESS timestamped in hardware (`chain_sync_static.md` section 12).
* The user does not like how `fine` feels (not pursued now; e2e cannot see the difference).

**Status 2026-11-13, evening (WP1, emulation only, nothing flashed):**
* Q2 settled statically: no stock path skips TIMER020 COMPARE[6] or touches DPPI channel 10 while the link runs (the hop is not it). The 8 kHz
  holdovers are reads whose handler started `>= lead` after the read compare: they took the next build's capture early (V in emulation, exact
  signature; H on the device). Each also missed its frame build, so ~15/s at 8 kHz is a lower bound for Q5. `chain_sync_static.md` section 10.
* rlock now records each read's entry delay (TIMER021 CC4 at entry): NLATE / MAXLAT at `STATS + 176 / 178`, shown by `ko1 cfg rlockstat`. Option
  `rlock.lead` (32..92, steps of 2, default 80). `Plock.options` fixed (the catalog test passes). `README_rlock.md`.
* WP4 static: both ends tear down at 96 empty slots (12 ms) and hop every 4, so the 10.7 ms gap floor is not a teardown (H: hop-level). Section 11.
* WP2 (dongle probe) built, emulation only: see WP2's status below. Its run is one dongle flash (WP2 "Run protocol").
* **Found:** a pre-existing rlock limitation. A read that starts late right after a correction can apply the correction twice, or miss CC1 and run
  on to CC2: one read period up to a slot long, once, with no fault or counter. Rare at the default lead with `fine`; a lost read with stock's coarse
  stretches. Reproduce: `python out/rlock_patch.py late STOCK.hex`. Not fixed on purpose: size it with NLATE first (section 10, WP1 item 7).

---

## 1. Goal and architecture in ten lines

Goal: lowest latency at lowest jitter, the same every session. One master clock (the host's USB SOF); each stage at a fixed, measured offset to the
next, placed backwards from the poll; the events that break the chain (dropouts, backlog, stolen slots) removed at their mechanism.

There are three independent oscillators, so only two tracking loops are legitimate:

```
 [sensor RC, +-%]            [mouse crystal]                                   [dongle crystal]      [host, master]
  sensor frame ─L3 loop─>  TIMER021 (read) ══ same clock ══ TIMER020 (grid) ──air──> arrival ─L1 loop─> SOF / poll
                            no loop: rlock (BUILT, works on hardware)                  (fine v8, exists)
```

| Stage | What | State |
|---|---|---|
| L1 | mouse slot grid -> host SOF, by 1 us stretches from the dongle (`fine` v8) | exists, held on hardware at 4 and 8 kHz (M, 2026-11-10); ruler to be moved (WP5) |
| D | dongle: arrival -> on the bus; motion as a running sum, not a queue (`rxacc`) | not started (WP3) |
| L2 | sensor read placed `lead` before the frame build | **`rlock` built and LOCKED on hardware at 4 and 8 kHz (M, 2026-11-13)** |
| L3 | sensor frame locked to the read | measured (WP6 strobe, 2026-11-15): period wanders ~950 ppm, phase uniform; frame term = up to one frame of fast jitter. **Parked**: a faster frame preset is the cheaper lever |
| L1 blocks | **the user's "fixed latency blocks" = stock dongle's servo sawtooth (M, 2026-11-14, `ko1 e2e raw` + `work/e2e_blocks.py`)** | stock dongle: every **6.98 s** (6.82..7.20) a 0.9..1.2 s hopping episode, the delivery at a USB microframe boundary landing on either side (~550 hops/s, 17 % of the time). Current dongle (`fine`): **no episodes**; only an isolated one-report resend-like glitch every **2.0488 s** (12 of 16 on the grid; 2.048 s on a ~400 ppm slow RC timer: a periodic task, mouse or dongle, U). Later the same day (fine + ruler + coalesce, S30): off-grid reports were **mostly resend-like delays** (a report 125..250 us late, the next ones catching up: frames lost on the air), 0.4..45/s across runs and replugs, insensitive to the set point (20..50, adaptive) and to rlock's lead (64 / 92); boundary hops 0.2..16/s. Re-analysed 2026-11-15 (`e2e_blocks.py` rhythm line): two causes, neither Wi-Fi-like. (a) In 6 of 11 fine captures **67..92 % of the delays fall in one or two report slots of 8** (3 more at 50..58 %; 25 % = anywhere) (a 2 ms cycle on the link's own grid; phase changes at each replug): something inside the mouse or the dongle costs the first exchange of one report in 8, the retry slot (2nd slot of a 4 kHz report, sof_servo.md) carries it. Source U: a 2 ms task on either end. (b) The three lead runs have no grid lock but a **60.00 Hz rhythm on the host's clock** (coherence 0.19..0.40, chance 0.05; one ~1.4 ms window per cycle): mains or a display refresh. Next: change the display refresh rate (does (b) follow?), find the 2 ms process (a) |
| E | dropouts, stolen slots | mechanism partly read (section 3.6); WP4 |

---

## 1b. Build ledger: production or diagnostic (keep this current; user's rule, 2026-11-13)

The goal is chain sync: every stage at a fixed, measured offset to the host's poll. A diagnostic build answers a question and then leaves.
**Rule: every new module, feature, counter or hook goes into this table in the same change**, with its role and what removes it.
Production = meant to stay in the user's daily build. Diagnostic = measurement or test only; never in the final chain-sync build.
"Diagnostic inside production" = measurement code living in a production module: it must be gated off or stripped before the final build.

| Piece | Device | Role | Chain stage | State | Leaves when / note |
|---|---|---|---|---|---|
| `rlock` (read on TIMER021, capture, one-period correction, hand-over) | mouse | **production** | L2 | on hardware, LOCKED 4 / 8 kHz | replaces `plock` once accepted on feel |
| `rlock` entry-delay count (NLATE / MAXLAT, about 14 instructions per read) | mouse | **diagnostic**, option `rlock.diag` (default **off** since 2026-11-14) | L2 | on hardware (2026-11-13 builds) | stays as an option for measurement builds |
| `rlock` period-tagged corrections (pending state, clamp to the count) | mouse | **production** | L2 | built 2026-11-14, emulated, not flashed | fixes the late-handler defect (WP1 item 7) |
| `rlock.lead` option | mouse | production (setting) | L2 | built | stays |
| `plock` | mouse | superseded production | L2 | old builds | fallback only until rlock is accepted |
| `path`, `xtal` (mouse) | mouse | production | read path / clocks | on hardware | stay |
| `eager-wake` | mouse | production | read path | on hardware, but **inert in every build**: its GPIOTE CONFIG named P4.16 (fixed 2026-11-14), and IRQ 308, its hook, is not enabled while awake (stock enables it only around sleep; eager_wake.md 13) | **cannot work**: IRQ 308 is not a connected line on this core (NVIC ignores writes, M 2026-11-15). Drop from the daily build (+10 per read for nothing); motion-edge still uses its channel code |
| `probe` (register peek / poke, `chainprobe`) | mouse | **diagnostic** | ground truth | done its job (2026-11-12) | not in daily builds; conflicts with rlock anyway |
| `servo` (RXSERVO), `sof`, `abs`, `layout` | dongle | production (main build) | L1 / D | on hardware | `servo` is replaced by `fine` or the WP5 ruler if either is accepted |
| `fine` (v8 / v9) | dongle | production candidate | L1 | on hardware; **user dislikes the feel** (2026-11-13) | open: accepted, reworked under WP5, or dropped |
| `fine` v9 measurement hooks (processing p99.9, poll position) | dongle | diagnostic inside production | D / L1 | on hardware (adaptive default) | strip if the set point becomes static |
| `xtal` (dongle) | dongle | production | clocks | on hardware | stays |
| `relink` | dongle | production candidate | D | built, not run on hardware | |
| `coalesce` (= WP3 D1) | dongle | **production** candidate | D | extended 2026-11-14 (status block, cmd 0x6F, depth bound), emulated, not flashed | its counters (~12 instructions per motion report, consumer thread) are diagnostic inside production: gate them off once the backlog rate is known |
| `rxprobe` (register peek / poke, `rxchainprobe`) | dongle | **diagnostic** | ground truth | on hardware 2026-11-13, answered | remove from the daily dongle build after the WP5 channel-2 check |
| `timelog` (RXTIMELOG, `rxlog`) | dongle | **diagnostic** | D | old | measurement builds only |
| frame-build counter (TIMER022 on DPPI ch 10), proposed | mouse | **diagnostic** | L2 | not started | removed once the 8 kHz holdovers are explained |
| `rxacc` (WP3) | dongle | production | D | **is `coalesce`** (see above) | |
| dropout fix (WP4) | ? | production | E | cause not found: the hop-chase design was withdrawn (section 13 correction) | |
| ruler arrival-gap record (longest gap, gaps >= 5 ms, last) | dongle | **diagnostic** inside production | E | built, emulated | strip once the dropout's side is known |
| `work/hop_sim.py` (two-end hop model) | host | diagnostic (tool) | E | written | stays as a tool |
| `spaceprobe` (markers at 0x0E08C000 / 0x0E08D000 / 0x0E090000 / 0x0E09F000, probe op 6 "call") | mouse | **diagnostic** | code space | run 2026-11-14: all four ran | done; keep for probing further out (past 0x0E09F020) |
| `rxspaceprobe` (dongle, out/rx_space_probe.py): markers at 0x0E0C9000 / 0x0E0CA000 / 0x0E0D0000 / 0x0E0D8000 / 0x0E0DE000, group 6 cmd 0x74 calls them (`ko1 cfg rxspaceprobe`); the last radio-core post-pass | dongle | **diagnostic** | code space (for plan/19 link telemetry) | built and checked 2026-11-15 (the image byte for byte, every marker and index on the real code, other commands untouched, 6 mutations caught by behaviour; stock, RXSERVO, RXFINE bases); survey before it (M): 0xFF from 0x0E0C8CD0 to 0x0E0E2000, the bootloader refuses reads there | **run 2026-11-15 (M): all five markers written and executed: radio-core flash usable to at least 0x0E0DE020 (86 KB past the old PAGE_END)**. Done; keep for probing further (to 0x0E0E2000 needs the flasher cap raised) |
| `linkstat` (dongle, out/rx_linkstat_patch.py; plan/19 T2): per-channel good / CRC / address errors and RSSI, per slot phase mod 16 good / bad / empty, hops, empty runs; wrappers on the vector 44 / 40 shim literals; group 6 cmd 0x75; `ko1 link live` | dongle | **production candidate** (the RSSI best / worst and the phase table are diagnostic inside it) | link telemetry | built 2026-11-15; **run 2026-11-16 (M, plan/19 §10/§11)** | keep; reading for plan/20 |
| `chanset` (dongle, out/rx_chanset_patch.py; plan/20 H2 static mode, §6c): the 5 link channels by setting, `--channels` built in or `ko1 link channels set` (RAM override, group 6 cmd 0x78); the stock generator runs first, its set replaced only if the dongle finds the setting valid; stock hopping unchanged; single channel (`set F`); `--channels auto`: a scan at power-up picks the quietest channel and holds it (user, 2026-11-16: "select the best channel at first link and that's it"); single mode skips the dongle's silent-slot hop step once the radio is tuned (slot-timer interrupt: 30 instructions instead of it; +13..36 when not single; checked against stock on 1500 slot ends and 40 connect scenarios). **Hardware 2026-11-16: the first version (variable-only check) left the dongle on the search channel after a connect, so the mouse never linked; fixed with the radio-register check, the connect check reproduces the failure on the old version**; op 3 `switch` moves a running link (plan/20 §3b S1, diagnostic inside production: measures the re-link outage) | dongle | **production candidate** | channel choice (plan/20) | built and checked 2026-11-16, not flashed: 1543 cases on the real generator against the stock image as reference (table, stock side effects, the command); 10 mutations; end-to-end set -> link-up -> clear through the real stub; no hot path (~23..192 instructions once per link-up) | user: flash, then `ko1 link channels` and A/B sets with `ko1 link live` (mouse off/on after each set) |
| `chainstat` (dongle, out/rx_chainstat_patch.py; plan/19 §12): the report chain stamped on TIMER021 (first build: the DWT cycle counter, which **does not count on the dongle**, hardware 2026-11-17: every count right, every time 0) at RX (egu_trigger), SUBMIT (HID write veneer), ARM (endpoint 0x81), COLLECT (IN 1 XferCompl) and SOF; per stage count / mean / min / max / 8-bucket histogram; `ko1 chain start / live / once / stop` (group 6 cmd 0x76); chained in front of fine's and abs's stubs | dongle | **diagnostic** | chain observability (where a report's time goes inside the dongle) | built and checked 2026-11-17, not flashed: 3000 events through the real sites on stock / RXSERVO / RXFINE against a byte-exact model, registers / flags / stack as the code stood in for, chained stubs entered as their bl gave; 14 mutations; end-to-end start -> scripted chain -> read. Stopped 14..21 instructions per hook; running: radio interrupt +30..59 / frame, USB interrupt +26..57 / SOF and up to +157 / collection, threads +26..59 | user: flash with the daily dongle, `ko1 chain start`, then `ko1 chain live` at 4 and 8 kHz |
| build manifest (both, out/manifest_patch.py; always attached by `ko1 install` / `ko1 features build`, the last step): version, build time, selection, options; readers: dongle group 6 cmd 0x79, mouse GET 0x96 length 9 (chained in front of the stock code or the module handler); `ko1 features installed` | both | **production** (tooling: no hot path) | knowing what runs | built and checked 2026-11-17, not flashed: the readers through the real sites (dongle chain; mouse stock form with the SQUAL reply and SQUAL_POST call as stock; mouse rlock / probe form entered as their bl gave), 8 mutations, end to end with ko1_manifest's page reader | user: flash, `ko1 features installed` |
| code-space extension `sp.EXT` (0x0E08C000..0x0E09F000) in `plock_patch.place_functions` | mouse | **production** (build infrastructure) | all | in use from 2026-11-14 | stays |
| `ruler` (WP5): RADIO **CRCOK** -> DPPI ch 10 -> TIMER021 CC3 (hardware arrival), SOF pair on TIMER021, d = A + mean age - SOF (`out/rx_ruler_patch.py`) | dongle | **production** | L1 | v1 (ADDRESS) crashed the link at 8 kHz: withdrawn; **v2 (CRCOK) on hardware 2026-11-13, holds at 4 and 8 kHz** | replaces TIMER131 as the servo's ruler; needs `fine` today, serves any L1 loop after it |
| `ruler` status (cmd 0x6E, `ko1 cfg rxruler`) and its age statistics | dongle | diagnostic inside production | L1 | built | strip the age min / max / last once the age is known; keep the armed flag |
| `motion-edge` (WP6 tier B: edge stamp on TIMER021 CC5, snapshots, `ko1 cfg motionphase`, `work/motion_phase.py`) | mouse | **diagnostic** (separate module; eager-wake itself stays production and carries none of it when the module is off) | L3 | built 2026-11-14, emulated (998-step sequence check, 7 mutations, ledger +3 per read), not flashed | leaves after Q12 is answered; WP8 `flock` would need its own production detector |
| `ko1 cfg edgeprobe` (tier A, WP6 step 5: GPIOTE130 -> DPPIC130 -> IPCT130 -> radio IPCT -> DPPIC020 -> TIMER021 CC5; `ko1_probe.run_edge`, `tests/test_edge_probe.py`) | mouse | **diagnostic** (a host script on the `probe` build; no firmware of its own) | L3 / eager wake | first run 2026-11-15 (M): GPIOTE130 channel 0 latches P0.09 (20/20), publish on DPPIC130 ch 5 and CHENSET hold, IPCT links **IPCT130 0 -> radio 0, 2 -> radio 2** (the DPPIC130 channels stock enables: CHEN 5, subscribe mask 0x05); the full route (IPCT130 SUBSCRIBE_SEND[0] = ch 5) carried **nothing** to the radio side. Second run: `dppi-canary` **reset the mouse** (DPPIC130's channel-group registers are not this core's; the step is opt-in now); `edge-route-fixed` (publish on ch 0 / 2, no IPCT130 subscription written) did not reach TIMER021 either. Runs 4 and 5 (no power cycle, then a radio-core restart only): no links at all, GPIOTE channels 0 / 1 holding 0x90 (P0.09, disabled: stock's own release pattern, so stock uses P0.09 through GPIOTE around sleep / wake). After a real mouse restart: links 0 -> 0, 2 -> 2 again; `radio-half` (hand-made IPCT130 sends) reached the radio IPCT's event but its publish (DPPIC020 ch 11 -> CAPTURE[5]) left CC5 unchanged. Run 6 (after a restart, proven pair): radio half again no capture, but its control ran on a stopped TIMER021 (script bug, fixed): undecided. **Our IPCT130 subscription carried nothing on either link (runs 1 and 6)**: this core cannot feed the bridge itself. Run 7: fixed wiring none (radio side received 0 of 20 on ch 0 and 2); radio IPCT publish lost every hand-made send while the local control captured. **Q11 answered: tier A closed** (eager_wake.md, "Tier A closed") | done; not in any build |
| `ko1 e2e raw` + `work/e2e_blocks.py` (report timeline, hopping episodes and isolated glitches on the delivery model) | host | **diagnostic** (a host tool) | L1 / D | built and run 2026-11-14 | stays as a measurement tool (4 kHz and below; 8 kHz cannot show a microframe step) |
| `ko1 e2e trace` + `work/motion_glitch.py` (every report's dx/dy and every button event; wraps, spikes, reversals, stalls, gaps and their distance to a click) | host | **diagnostic** (a host tool) | live-delta / eager-busy glitch hunt | built 2026-11-15 | stays as a measurement tool |
| `live-delta` (mouse module, out/live_delta_patch.py): every frame carries the motion not yet sent as of its build (sums only grow, one queue-2 token, frame = sums - BASE, BASE = sums at STATS + 144) | mouse | **production candidate** | L2 read age (groundwork for sensor-paced reads) | built and checked 2026-11-15 (emulation: callback / builder against stock, the builder at every callback instruction, conservation end to end, 8 mutations caught; daily selection + live-delta passes the ledger gate: motion send -5, frame build -1, nothing grows); not flashed | flash alone on the daily selection; then eager-wake-busy on top |
| `eager-busy` (mouse module, out/eager_busy_patch.py): sensor-paced reads, the idle loop spins on P0.09 while moving (MOVE at STATS + 138, window 16 reads) and starts a read per motion frame through the tick op at BASEPRI 0x60 | mouse | **rejected on hardware** (kept for reference, not for daily builds) | L2 read age | built and checked 2026-11-15 (WEBY / WEBI on the real code against models, 6 mutations caught; daily selection + live-delta + eager-busy passes the ledger gate: direct path +7, nothing else grows). **First flash (user, with live-delta and dongle +fine,+ruler at once): occasional mouse crashes.** Fixed in emulation 2026-11-15: one read attempt per MOTION low period (the first version could read one frame twice) and no tick op call outside the driver's read state (the first version could drive its status path, a k_msgq_put every 4th call, in a tight loop with the pin stuck low). Cause on hardware U | reflash the fixed build; isolate: live-delta alone, then + eager-busy Hardware 2026-11-15 (fixed build): freezes of 0.7..1.2 s and many 2..26 ms gaps while moving and clicking (`ko1 e2e trace`, 5 freezes in 20 s; no wrong motion values); gone with live-delta alone, so eager-busy is the cause. Mechanism U |
| `pin-poll` (mouse module, out/pin_poll_patch.py, plan/18 section 3): TIMER021 polls P0.09 every pin-poll.period us (default 16) while moving (flags STATS + 138, budget + 139, 255 polls refilled by each read with motion) and starts a read per motion frame from vector 41 at IRQ 418's level; WPPG on the tick op's table word skips a timed read once instead of letting spi_burst refuse it (2 refusals in a row = spi_abort) | mouse | **production candidate** (experimental) | L2 read age | built and checked 2026-11-15 (WPPS / WPPG / WPPI on the real code against models, 13 mutations caught, tests/test_pin_poll.py; daily selection + pin-poll passes the ledger gate: direct path +40 on the cold start / +12 steady, read tick +6, nothing else grows) | user flashes it in place of eager-busy; `ko1 e2e trace --seconds 20` flicking + clicking vs live-delta alone |
| `flock` (WP8) | mouse | production | L3 | only after WP7 | |

Target production chain (what the final build is made of, if every package lands): mouse `rlock` (diagnostics gated off) + `flock`, dongle `rxacc`
+ the WP5 ruler (with `fine`'s loop or its successor) + the dropout fix + `xtal` on both ends. Everything marked diagnostic is absent.

**Code space (2026-11-14).** The user's daily selection had filled the mouse's caves (the copy1 and copy3 script bodies, 808 + 812 bytes, with
about 6 bytes free; the tail page, 800 bytes, with about 40 free). Survey (M, `ko1 fw dump --start 0x0E08B000 --length 0x75000`): data to `0x0E08C000`,
then **erased flash all the way to `0x0E100000` (464 KiB)**, every read allowed. Whether the bootloader writes there and the CPU executes there is what
`spaceprobe` answers. **Answered (M, 2026-11-14): all four markers (0x0E08C000, 0x0E08D000, 0x0E090000, 0x0E09F000) were written and ran.** The
placer now has a fourth region, the extension `sp.EXT` = 0x0E08C000..0x0E09F000 (76 KiB). Every function falls back to it last, so the caves no longer
bound a selection. Example: the daily selection with `rlock.diag=on` overflows click-core's WCKR into it, and both builds pass every check with
`--irq-level 4`. The flasher's twice-the-stock-size check allows images up to about 0x0E0B0A00; past 0x0E09F020 is not yet proven. Retiring
competition mode (script D, about 1 KB) is not needed.

## 2. What exists (inventory)

### 2.1 Files made or changed in this work (none committed; the tree has many other uncommitted files that are not part of it)

| File | What it is |
|---|---|
| `plan/16-chain-sync.md` | the roadmap, rev 2, with a status block at the top |
| `plan/17-chain-sync-handoff.md` | this file |
| `out/analysis/chain_sync_static.md` | every static finding, the probe run and the rlock run (sections 1..9). **Read it before any work package** |
| `out/rlock_patch.py` | `rlock`: assembly, reference models, unit checks, the closed-loop simulator, ledger gate, mutations. `python out/rlock_patch.py check STOCK.hex`; `... late STOCK.hex [LEAD] [SEEDS]` reproduces the known limitation |
| `out/rx_probe_patch.py`, `tests/test_rx_probe.py` | WP2: the dongle probe (post-pass, model, checks, mutations); host `Mouse.rxprobe`, `ko1 cfg rxprobe` / `rxchainprobe`, `ko1_probe.run_dongle` |
| `README_rlock.md` | user-facing: what rlock is, the commands, how to read `rlockstat`, the known limitation (linked from `README_latency.md`) |
| `out/modbuild.py` | + `Probe` and `Rlock` modules, `prb_*` functions; `Plock.hooks` leaves the GET site to the probe when both are on; `EW_IDLE, EW_CH` moved to 136, 137 |
| `out/plock_patch.py` | `REGION` gained `WPRB`, `WPIQ` (tail placement) |
| `ko1_probe.py` | the scripted probe (`ko1 cfg chainprobe`): seven steps, each returns (ok, data, text) |
| `ko1_cfg.py` | + `Mouse.probe`, `Mouse.rlock_status`, `rlockstat_text`, subcommands `probe`, `chainprobe`, `rlockstat` |
| `ko1_features.py`, `feature_catalog.py`, `FEATURES.md`, `FEATURES.json` | `probe` and `rlock` registered; catalog regenerated |
| `tests/test_probe.py`, `tests/test_rlock.py`, `tests/fake_hid.py` | 21 tests, all pass (7 s) |
| `chainprobe.json` | the user's raw probe values (M) |

### 2.2 Modules as built

**`probe`** (diagnostic; tail code; +0 on every ledger row). GET group 1 cmd 0x96, **request length 11**: `[7]` op, `[8..11]` address LE, `[12..15]`
value LE, `[16]` tag. **Reply length 7**: `[6]` 0x50, `[7]` op (0xEE = refused), `[8..11]` result LE, `[12]` the tag. Ops: 0 read32; 1 write32 then
read back; 2 write8 then read back; 3 with interrupts off write 1 to `address` then to `value` (two task registers); 4 the TIMER021 interrupt
count (`STATS + 140`, u32); 5 as 3 on two TASKS_CAPTURE registers, then both CC registers (task + 0x500) read while still masked, result = low 16
of the first | low 16 of the second << 16. Addresses allowed: `0x5xxxxxxx` and `0xE000Exxx` only (op 5: both must be `0x5xxxxxxx`). It installs
software-ISR-table entry 41 (`0x0E08A6A0 + 8 * 41`) = {TIMER021, WPIQ}. Works with `plock`; **cannot be selected with `rlock`** (same GET site,
same timer). The 11-byte request reached the mouse intact on the user's set-up (M); that the run went through the dongle rather than a cable is H (the slot grid was live at 4 kHz during it).

**`rlock`** (replaces `plock`; conflicts with `plock` and `probe`). Exact mechanism, because later packages build on it:

* TIMER021: PRESCALER 5 (1 us), BITMODE 3 (32 bit), `CC1 = R`, `CC2 = R + S`, SHORTS = COMPARE1_CLEAR | COMPARE2_CLEAR (0x6), `CC0 = R - T`,
  interrupt on COMPARE0 only. R = report period (1000 / 500 / 250 / 125 us), S = slot (125 at 8 kHz, else R / 2), `T = lead / 2`.
  CC2 exists only so a missed CC1 can never let the timer run on: worst case is one period of R + S.
* Capture route (armed by the module, re-armed because the stock link teardown clears publish words): TIMER020 `PUBLISH_COMPARE[6]` (`+0x1D8`) =
  `0x8000000A`; TIMER021 `SUBSCRIBE_CAPTURE[3]` (`+0x0CC`) = `0x8000000A`; DPPIC020 `CHENSET` (`+0x504`) = `1 << 10`. COMPARE[6] is the frame-build
  compare (CC6 = CC3 - 10, 10 us before the slot boundary).
* In a timer that is in place, every frame build lands on count T (mod S). The read fires at `R - T`, the wrap is T later, the build T after the
  wrap: **read to build = 2T = lead**.
* The read interrupt (vector 41 -> `WRIQ`; a direct interrupt that copies the stock read interrupt's prologue `mov r0, sp; bic r1, r0, #7; mov sp,
  r1; push {r0, r3, r4, lr}` and ends by `bl 0x0E0709B4` then `b.w 0x0E06C0C6`, i.e. inside the stock interrupt after its tick call):
  1. clear EVENTS_COMPARE0; if not locked, leave through the stock exit `0x0E06C10C`;
  2. `[0x2300AACB]` (report ticks per ms) differs from the stored one -> fault (rate change);
  3. `CC1 = R` (undo last period's correction); read CC3, write the sentinel `0x00FFFFFF` back;
  4. CC3 was the sentinel -> holdover (period stays R; counter; 8 in a row -> fault);
  5. else, unless the blank flag is set (one read after a correction): `d = fold(CC3 - T)` into `[-M, S - M)` with `M = T - 12`; `d != 0` ->
     `CC1 = R + d` for this one period, blank = 1, corrections++; 32 corrections in a row -> fault;
  6. fault = hand back: `WROFF` (TIMER021 interrupt off and stopped, sentinel, NVIC disable 41, **TIMER130 INTENSET COMPARE0**).
* Hand-over: `WRTK` replaces the stock read interrupt's `bl 0x0E0709B4` at `0x0E06C0C2`. Locked while the stock timer ticks -> hand back.
  Otherwise every 16th tick `WRHO`: armed flag set, CC3 not the sentinel, transport query `0x0E06E448` returns 1 (wireless), report divider
  `[0x2300AE8A] == 1`, ticks per ms in {1, 2, 4, 8}, **TIMER020 CC3 == S**. All true: set the timer up as above, copy NVIC priority byte of IRQ 418
  to IRQ 41, enable 41, **TIMER130 INTENCLR COMPARE0**, start. Any false: arm the route, write the sentinel, try again 16 ticks later.
* The read-timer stop function `0x0E06C1E0` is hooked (`WRSP`): hand back first. Wired mode never passes the transport test.
* Commands (GET 0x96 length 2, plock's codes so `ko1 cfg lock`, `lock-lead` work): 0xFC on, 0xFB off, 0xFA query, 0x80 + lead / 4 set lead (hands
  back, re-acquires), 0xDE / 0xDF two 16-byte status pages from `STATS + 148`. `ko1 cfg rlockstat` decodes them.
* RAM `STATS + 148..179`: ST 148, OFF 149, LEAD 150 (u16, 0 = the build's `rlock.lead`, default 80), R 152, S 154, T 156, M 158, BLANK 160, HOLD 161,
  RUN 162, TPMS 163, NCORR 164, NHOLD 166, NFAULT 168, NHAND 170, LASTD 172 (s16), POLL 174, ARM 175, NLATE 176 (u16), MAXLAT 178 (u16; 176..179
  are plock's bytes too, and the two conflict).
* Entry delay (added in the evening of 2026-11-13): the handler starts with TIMER021 `TASKS_CAPTURE[4]`, then delay = CC4 - CC0 (+ the old CC1 if the
  timer wrapped first). Delay >= lead counts into NLATE (that read missed its build); MAXLAT keeps the largest.
* Limits by construction: lead in 2 us steps, `24 <= lead <= S - 32` (93 us at 4 and 8 kHz); a stretched slot costs **two** reads its length
  (the capture is seen at the read after it, applied at the end of that period) and one correction; a stretch that pushes the build past the read
  costs one holdover first and is then corrected modulo S (a 112 us stretch of a 125 us slot is corrected as -13).
* Cost (V, ledger): every slot-end, motion and button row equal to the same build without it; the stock read tick +14 while not locked. Code
  1150 bytes in the retired script bodies (1084 before the entry delay), nothing in the tail.

### 2.3 Verification status

| Thing | Emulation | Hardware |
|---|---|---|
| `probe` | 414 cases against a model, 3 mutations caught | ran twice, all steps answered (M) |
| `rlock` | 1635 cases, closed loop at 1 / 2 / 4 / 8 kHz with three leads, held-off reads, 15 mutations caught; flash-time leads 32 / 64 / 92 | LOCKED at 4 and 8 kHz, 0 faults in a 10 s window each (M); **feel, e2e, sleep / wake not yet reported; the entry-delay build not flashed** |
| eager-wake RAM move | `xtal,path,eager-wake` check and mutations pass | flashed as part of the rlock build (M: it ran); no separate observation |
| user's full selection with rlock | `ko1 features build mouse` passes with `--clock 128` | flashed (M) |

Tests **not** run to completion in this work: `tests/test_modbuild.py`, `tests/test_plock.py`, `tests/test_ko1_features.py` (a combined run was
killed at 30 minutes). `tests/test_feature_catalog.py::test_catalog_covers_everything_and_copies_the_rules` fails on `plock.lead` (the catalog
lists the option, `Plock.options` is empty): it failed before this work.

---

## 3. Certain: the facts to build on

### 3.1 Clocks and domains

| Fact | Label |
|---|---|
| TIMER020 / 021 / 022 at `0x53028000 / 29000 / 2A000`: radio core local domain, 8 CC each, clocked by `hfxo`, IRQ 40 / 41 / 42 | D |
| TIMER130 (`0x5F9A2000`, IRQ 418, mouse read timer), TIMER131 (`0x5F9A3000`, dongle SOF timer), SPI130 (`0x5F9A5000`, IRQ 421, sensor): slow global domain, `fll16m`, 6 CC | D, V |
| FLL16M is open loop (20000 ppm rated, ~2000 ppm seen) unless the `xtal` feature requests bypass from the crystal | D, M |
| Mouse TIMER020: PRESCALER 5 (1 us ticks), BITMODE 0 (16 bit), SHORTS = COMPARE3_CLEAR, interrupts COMPARE3 and COMPARE6; CC3 = slot period | V (`fwir.py touch TIMER020`) |
| TIMER021 is unreferenced by both stock images (no literal, no FWIR access) and **usable on the mouse**: registers hold, counts at 1 MHz with PRESCALER 5, IRQ 41 delivered, captures land at once | V, M |
| TIMER021 and TIMER020 are one clock: offset 56..57 us in 60 back-to-back captures; the hardware capture of COMPARE[6] sat at phase 45 mod 125 in 30 of 30 | M |
| The mouse crystal is ~18 ppm fast against the user's host; a slot stretch can only delay the grid | M, V |
| Host: microframe 125 us +-62.5 ns; the HID endpoint is polled every 125 us at every polling rate (`bInterval = 1`) | P, V |

### 3.2 Event routing on the nRF54H20 (this is where the earlier plans were wrong)

| Fact | Label |
|---|---|
| DPPIC020 (`0x53022000`, 32 ch) serves the radio core's local peripherals. Stock uses channels 0..4; channel 10 is free and works | V, M |
| DPPIC130 (`0x5F922000`) serves GPIOTE130 (`0x5F934000`) and IPCT130 (`0x5F921000`). DPPIC133 (`0x5F9A1000`) serves TIMER130 / 131 / SPI130 | D |
| **DPPIC133 is not granted to the mouse's radio core**: absent from the image's nrfx table; `CHENSET` read back 0 on the device, no reset | V, M |
| TIMER130's own SUBSCRIBE word holds a value (the timer is this core's); only its DPPI controller is not | M |
| Local <-> global events cross through **IPCT** (radio IPCT `0x53024000`; SUBSCRIBE_SEND[n] `+0x080 + 4n`, PUBLISH_RECEIVE[n] `+0x180 + 4n`), not PPIB. PPIB020 joins buses inside the local domain only | D (nrfx v3.9.0 `helpers/nrfx_gppi_dppi_ppib.c`, `soc/interconnect/apb/*haltium*`) |
| Global-domain channel links are fixed by the devicetree source / sink masks (and the UICR generated from them); the application only enables channels | D |
| nrfx table in the mouse image (`0x0E086384`): DPPIC130 publish 0x3F subscribe 0x05; DPPIC132 0x05 / 0x08; DPPIC134 0x05 / 0x08; DPPIC020 0x3F / 0x3F with PPIB020. Dongle (`0x0E0C3F24`): DPPIC130 0x20 / 0x1F; DPPIC132 0x05 / 0x08; DPPIC020 0x0F / 0xF0 | V |
| On the mouse every IPCT SUBSCRIBE_SEND / PUBLISH_RECEIVE word is 0 on both sides; DPPIC130 CHEN = 5; GPIOTE130 CONFIG[3..5] in use, no PUBLISH_IN set | M (`chainprobe.json`, step `bridges`) |
| The USB core publishes no SOF event (only EVENTS_CORE): the SOF is timestamped in the USB interrupt | D |

Register offsets used throughout (nRF54 TIMER): TASKS_START 0x000, STOP 0x004, CLEAR 0x00C, CAPTURE[n] 0x040 + 4n, SUBSCRIBE_CAPTURE[n] 0x0C0 + 4n,
EVENTS_COMPARE[n] 0x140 + 4n, PUBLISH_COMPARE[n] 0x1C0 + 4n, SHORTS 0x200 (COMPAREn_CLEAR = bit n), INTENSET 0x304, INTENCLR 0x308 (COMPAREn =
bit 16 + n), BITMODE 0x508, PRESCALER 0x510, CC[n] 0x540 + 4n. DPPIC: CHEN 0x500, CHENSET 0x504, CHENCLR 0x508. A publish / subscribe word is
`0x80000000 | channel`. GPIOTE130: EVENTS_IN[n] 0x100 + 4n, PUBLISH_IN[n] 0x180 + 4n, CONFIG[n] 0x510 + 4n, this core's interrupt group INTENSET5
0x354 / INTENCLR5 0x358. NVIC: ISER1 `0xE000E104`, ICER1 `0xE000E184`, priority byte of IRQ n at `0xE000E400 + n`.

### 3.3 The mouse's slot grid (V unless marked; `chain_sync_static.md` section 3)

* The grid's phase is set by a TIMER020 clear in exactly two functions: link start `0x23002508` (thread `rf_rx_recv`; CLEAR, START, CC3 = 500 or
  `[0x2300A960]`) and link teardown `0x23001CC4` (slot-end interrupt and `0x0E072150`; STOP, CLEAR, all CC = 0). **A channel hop does not clear
  the timer.**
* The stretch: the ACK handler (`0x2300212C`, `0x2300229C`, flash `0x0E087FEA..0x0E08803E`) sets CC3 = `[0x2300A962]` + the `0xAA` byte for one
  slot; the slot end (`0x23002954`, `0x23002A32`) puts it back.
* TIMER020 has no free CC. CC7 is stock's own capture-only scratch (`0x23003344` captures into it, reads it, may start the radio); a back-to-back
  capture into CC7 with interrupts off is the way to read the grid without taking a register.
* PUBLISH_COMPARE[4..6] are unused by stock (only [0..3] are set, to channels 3, 2, 0, 1); the teardown writes 0 to [0..6].
* Rates: 1 kHz slot 500 / report 1000; 2 kHz 250 / 500; 4 kHz 125 / 250 (two slots per report); 8 kHz 125 / 125. Stock reads every 115 us at
  8 kHz (set-period `0x0E06C240`: r0 = 0x7D -> CC0 = 0x73, ticks per ms 8).
* Frames are built at COMPARE[6] (boundary - 10 us); a queued entry leaves in the first slot whose build follows it.

### 3.4 The mouse's read chain (V; `mouse_flow.md`, `plan/13`)

Read timer interrupt `0x0E06C0A8` (direct vector, IRQ 418) -> `0x0E0709B4` (divider `0x2300AE8A`) -> tick op (`[[0x23009D24] + 4] + 0x40`) ->
`spi_burst` (asynchronous, EasyDMA) -> SPI end interrupt IRQ 421 -> decode `0x0E07CA04` -> (module `path`) the motion callback directly, else a
semaphore and a priority-6 thread -> `send` into the radio queue. IRQ 418, 421 and the button interrupt 308 must share one hardware level
(stock 7, `--irq-level 3` puts all three at 3): their calls into `send()` are not re-entrant. Tick to callback done: 30..59 us on the direct path
(M, 99.6 %), stage A (tick to decode) ~30 us median (M). Software ISR table: `0x0E08A6A0`, 471 entries of {arg, isr}; vector 41 is the common
wrapper `0x0E073961`, table entry 41 the spurious handler `0x0E07E737`.

### 3.5 The dongle's path (V from `dongle_flow.md`, `usb_poll_signal.md`, `AGENT_TASK_dongle_fastpath.md`; times M from RXFINE v9)

```
radio_isr 0x230019D8 (IRQ 44, level 1): evaluation, ACK armed, EGU triggered in software
 -> rx_put_isr 0x0E0C4B88 (IRQ 37, level 6): queue_put, dispatcher 0x0E0C49F0 -> PUSH_MSG 0x0E0C44BC (0x18-byte block, k_queue 0x23004124)
 -> hid_msg_consumer 0x0E0C46B4 (cooperative -13): report into HID ring 2 (0x23005DDC + 2 * 0x280, 25 entries); report_submit 0x0E0C49A4 if busy flag 0x23006D4C clear
 -> dwc2_ep_enqueue 0x0E0C0A8E -> dwc2_thread 0x0E0C13DC (cooperative -8): dwc2_xfer_next 0x0E0C0CF4 arms the endpoint at 0x0E0C1682
 -> host IN -> usbhs_isr (IRQ 134, level 4) XferCompl 0x0E0B817C -> dwc2_thread -> msgq -> usbd (-8): hid_in_complete 0x0E0C4554 pops ring 2, submits the next
```

* Dongle RAM code: RAM = flash + `0x14F3C2E4`. Thread priorities must not change: ring 2's peek and pop take no lock and are safe only because
  both threads are cooperative.
* Processing time, evaluation to endpoint armed: 4 kHz 93 % in 30..40 us, p99.9 71..72 us; 8 kHz p99.9 ~119 us with 1.4 % over 80 us (M).
* A report not armed when the host polls waits one poll. With one report per poll in continuous motion, one late frame leaves the ring one deep
  until a poll finds nothing new: +250 us at 4 kHz, +125 us at 8 kHz (V semantics; **prevalence on today's builds U**).
* TIMER131 CC0..CC5 are all used by sof / servo / fine; its capture registers' upper bits are not the count (always take the low byte).
* Proven-free dongle RAM: `0x23028000..` (RXTIMELOG wrote 16 KiB there coherently, M); fine v8 / v9 owns `..+0x3F` behind a magic word. Never
  use the ring-queue areas.
* Fine v8: one gated estimator, stock's servo bypassed while set, 16 agreeing samples to move, computed stretch beyond 15 us. Stock's servo runs
  only when a link comes up at 8 kHz, and sends 40, 50 or `200 - d` (106..125) us.

### 3.6 The dropout (V structure, H that it is the measured 10.7 ms event)

* Dongle, slot-timer interrupt `0x23002220` -> `0x23001570`: each slot without a frame increments `[0x23006FC0]`; at `[rf_cb_table + 4] >> 1` it
  calls `0x23001540`: a callback, `0x23001098` (slot timer STOP + CLEAR, state `[0x23006FA1] = 0`, two event flags), state `[0x23008421] = 0x0C`.
  A second counter `[0x23008012]` against `[0x23008010]` ends in the same teardown plus `sof_timer_stop`.
* Mouse, slot end `0x23002954`: `[0x2300A958]` against `[0x2300A956]`, then `0x23001D64` -> `0x23001CC4`.
* Both ends then re-acquire through the `RF_RX_RECV` thread, a poll loop that sleeps between passes; link start begins with a 500 us period.
* Measured: a gap of 10.5..15 ms in 53 % of 4 kHz windows (about one per 10 s of fast motion), hard floor near 10.7 ms, present on stock (M,
  `work/e2e_gaps.py`). The link runs 5 channels chosen by the dongle; four of five sit inside Wi-Fi channels 1 / 6 / 11 (M, P).

### 3.7 Sensor (D from the datasheet notes, P from the SensorLock article, V for the firmware)

* MOTION = **P0.09**, active low (M). With Motion Sync off (the user's setting) it falls when the delta registers become non-zero and is released
  by the read. `eager-wake` owns one GPIOTE130 channel on it (falling edge, CONFIG `0x00020901`), taken from the nrfx allocator at first arming.
* Frame period = `07:42` (unit, x 1.25 us) x a multiplier between `06:62` (shortest) and `06:53` (longest); `06:6D / 06:6E` change with them in the
  vendor's recipes (meaning undocumented). Vendor values: `07:42` = 20 or 40, multipliers 2..3. `07:42 = 60` with multipliers 1 was accepted (M).
* The sensor's RC oscillator is off by single-digit percent and moves with temperature (P). So a "20k" preset is not 20000.0 fps.
* Sensor processing after a frame ~28 us, SPI burst ~5 us on a fast MCU (P). No frame counter, no sync input, no documented frame-phase register.
* SensorLock's mechanism is withheld: "a method for controlling sensor frame timing beyond setting a framerate"; early versions stalled the sensor
  on some surfaces because of a conflict "with the sensor's behavior when changing modes" (P).

### 3.8 The rlock run (M, 2026-11-13, one 10 s window per rate)

| Rate | Corrections | Holdovers | Faults | Hand-overs total | Last correction |
|---|---|---|---|---|---|
| 4 kHz | 0.0 /s | 0.0 /s | 0 | 1 | +29 us (the acquisition) |
| 8 kHz | 1.2 /s | 16.1 /s | 0 | 4 | -13 us |

Certain from it: the direct vector, the hand-over and the hold work on the device at both rates. Not certain: see section 4.

---

## 4. Uncertain: what is not known, and what closes each

| # | Unknown | Why it matters | How to close it |
|---|---|---|---|
| Q1 | How rlock **feels**, and `ko1 e2e` against the plock build at 4 and 8 kHz | plan/15 priority 1: a build can pass every gate and be rejected | the user (WP0) |
| Q2 | Cause of the ~15 holdovers a second at 8 kHz. **Static: no missing build (V). H: reads whose handler starts `>= lead` late** (exact signature in emulation) | each such read also misses its build (Q5) | `rlockstat` on the entry-delay build: late/s ~= holdovers/s at 8 kHz (WP0 item 6) |
| Q3 | Whether the -13 us corrections at 8 kHz are stock's coarse servo (112 us stretches). H from the arithmetic; the dongle build of that run is not recorded | decides whether pairing with `fine` removes them | the user states the dongle build; with `fine` on expect ~19 corrections a second of +1 at both rates |
| Q4 | rlock through sleep and wake, and through a wired plug / unplug | the stop hook and the hand-back were only emulated | the user (WP0) |
| Q5 | Read-path tail at 8 kHz with one read per slot: a late read now misses its build (stock oversamples at 115 us). Lower bound from Q2 (H): ~15/s handler starts `>= 80 us` late | may need a longer lead at 8 kHz, or shows as late reports | NLATE / MAXLAT at 8 kHz, lead 64 / 80 / 92; `e2e` late share |
| Q6 | Prevalence of the standing backlog on today's builds | size of WP3's gain (it removes the possibility either way) | RXTIMELOG pair run: radio ISR -> collected, mean ~95 us = none, ~250+ us at 4 kHz = standing |
| Q7 | Which stage owns the dongle's 80..120 us tail at 8 kHz | whether D1 is enough or D2 is needed | stage stamps (WP2 / WP3) |
| Q8 | Whether the dwc2 core runs in DMA or FIFO mode; what else shares ring 2; whether the consumer can arm the endpoint without the driver thread | WP3's design | static read of the dongle image |
| Q9 | Whether the dropout is the teardown of 3.6, and the thresholds' values and the thread's sleep length | WP4 | the existing `link_lost` / `link_up` counters during a gap; static read of the writes to `rf_cb_table + 4`, `[0x2300A956]`, and the sleep call |
| Q10 | Whether the **dongle's** radio core may use its TIMER021, and which RADIO events have a free PUBLISH | WP5 | a dongle probe (WP2). The dongle's nrfx masks differ from the mouse's, so nothing carries over by assumption |
| Q11 | **Answered 2026-11-15 (M): no.** Our IPCT130 subscription carries nothing, no fixed wiring from DPPIC130 0 / 2, and the radio IPCT's publish does not reach DPPIC020 | hardware capture of the MOTION edge (tier A): closed | scripted `ko1 cfg probe` writes and read-backs on a `probe` build (WP6 step 5) |
| Q12 | MOTION edge to frame end: offset, spread, and how often an edge exists at low speed; the RC's short-term noise | L3's set point and loop bandwidth | the detector histogram (WP6) |
| Q13 | **The L3 actuator**: does any live write move the frame phase or period cleanly | whether L3 exists at all | WP7 |
| Q14 | The mouse's clock sign against other hosts | fine can only delay; a slow mouse needs the wrap or a signed trim | `fine watch` on another host; WP9 |
| Q15 | Build-to-arrival time (ramp 40 us + ~34 us frame by arithmetic, never measured) | the absolute budget only | dongle stage stamps |

---

## 5. How to work here

### 5.1 Rules that are not negotiable

1. **Never flash, never open a device.** No `ko1 install`, `ko1 fw`, `ko1 e2e`, `ko1 cfg` against hardware. The user flashes and measures. Host
   tools are tested against `tests/fake_hid.py` or a model.
2. Every patch has: a checker on the **real code in Unicorn**, a Python reference model, mutations (a deliberately wrong build must fail a real
   check, not crash), a write guard (any RAM write outside the declared block fails), and a ledger run (`work/hotpath_ledger.py`).
3. The hot path does not grow (`plan/15`). Slot end and radio have deadlines: no call out to MRAM there.
4. Wired mode stays stock. Anything that changes behaviour on the air defaults off or falls back to stock.
5. Emulation proves logic, not timing. State what was not verified. Keep U visible; do not bake an assumption into both the build and its checker.
6. One change per flash; ask for a flash only with a stated question and what each answer means. A/B: same mouse, surface, port, three runs a
   side, order swapped.
7. Every install command given to the user carries `--clock 128 --skip-tests --no-backup`, and `--irq-level 3` on mouse installs.
8. Dongle: never flash without the backup; always the pair (`patched_RXLAYOUT_APP.hex` + the patched radio core).

### 5.2 Environment

* The system Python has no pip. Make a venv and install `unicorn capstone keystone-engine pytest intelhex`; run everything with it from
  `hyperdrako/`.
* `python out/modbuild.py build STOCK.hex --features a,b,c -o OUT.hex`, `... check STOCK.hex OUT.hex --features a,b,c [--mutations]`.
  `python ko1.py features build mouse --mouse-features=... --clock 128` is the path the user's install takes (it writes the image to the current
  directory and updates `out/SHA256SUMS`: run it from a scratch directory).
* `python work/fwir.py touch NAME --ir out/ir/mouse_stock.fwir` (peripherals are named `TIMER020`, `RADIO`, `RDTIMER`, `P53022000` ...; a raw
  address finds nothing), `fn fADDR --ir ...` for a function's blocks, effects and callers. `--ir out/ir/dongle_rad_stock.fwir` for the dongle.
  `fwir.py asm --image` on the dongle image crashes (`TypeError` in `seeds`): disassemble with capstone directly (flash = RAM - `0x14F3C2E4`).
* Slow: `tests/test_modbuild.py` runs over 30 minutes; a full-selection `modbuild.py check --mutations` about 7 minutes. Run targeted checks while
  iterating, the full suites once at the end, in the background.

### 5.3 Adding a mouse module (the pattern `Probe` and `Rlock` follow)

1. Assembly as lists of lines, assembled by `sp.assemble(lines, address)`. Use `movw` / `movt` pairs for addresses (`_a(reg, addr)`).
2. A `Module` subclass in `out/modbuild.py`: `functions(ctx, addrs)` -> `[(name, lines)]` (two placement passes: `addrs` may be empty on the
   first, so give defaults), `hooks(ctx, addrs)` -> `[(address, old bytes, new bytes, fn, reason, is_data)]`, `check(ctx, img, F)`, `mutations`.
   `cave = True` when it has functions; `retires = False` only if all its code is in the tail.
3. Register: `ORDER`, `CODE`, `MODULES`; conflicts in `compose`; `COSTED` and a ledger gate if any row may grow; placement in
   `plock_patch.REGION` (0 = copy1 body, 1 = copy3 body, 2 = tail; unlisted = 0). Start-up code belongs in the caves, not the tail.
4. `ko1_features.py` (`MOUSE` entry with `conflicts`, `MODULAR`), `feature_catalog.py`, then `python feature_catalog.py --write`.
5. Host command in `ko1_cfg.py` (`Mouse` method, `sub.add_parser`, the `elif a.cmd ==` chain), simulator support in `tests/fake_hid.py`, tests.
6. RAM: `STATS = 0x2300B7A8`, 192 bytes, zero at power-up. Taken: plock 0..92 and 176..191; click-core 96..102; anti-slam 104..111; xtal's clock
   client 112..127 and spec 128..135; eager-wake 136..137; probe 140..143; rlock 148..179 (176..179 shared with plock, which conflicts). **Check every new byte against this list**: two modules
   each passed their own write guard while sharing bytes 112 / 113.

Dongle changes are post-pass variants (`out/rx_fine_patch.py`, `rx_coalesce_patch.py`, `xtal_patch.py`): found by pattern, checked against the bytes
they replace, applied to whichever radio core is built, registered in `ko1_features.py` (`DONGLE`).

---

## 6. Work packages, in order

Each has: goal, inputs, procedure, checks, gate, and what would stop it. Do them in this order unless the user says otherwise; WP7 can run beside
anything once WP6 has delivered the detector.

### WP0. The user's pending runs (no agent work; ask for exactly this)

1. Feel with the rlock build, at 4 and 8 kHz, against the previous plock build.
2. `sudo ./ko1 e2e smoke` at both rates on both builds, three runs a side, order swapped; `python3 work/e2e_gaps.py` on the results.
3. Which dongle build ran on 2026-11-13. Then the pairing `sudo ./ko1 install dongle --dongle-features=+fine,+xtal --fine-setpoint 30 --clock 128
   --skip-tests --no-backup` and `./ko1 cfg rlockstat --seconds 10` at both rates: expect ~19 corrections a second, last correction +1.
4. Sleep and wake: idle until it sleeps, wake, `rlockstat`: LOCKED again, hand-overs one higher, faults one higher at most.
5. At 8 kHz: `./ko1 cfg lock-lead 64` and `92`, each with `e2e smoke`: the late share decides the 8 kHz lead.

6. (New, one flash: the entry-delay build, same selection as the rlock build) `./ko1 cfg rlockstat --seconds 10` at 8 and 4 kHz in fast motion.
   At 8 kHz, late/s about equal to holdovers/s confirms Q2's mechanism on the device; late/s at 4 kHz and the largest entry delay size Q5 and the
   known limitation.

Reading the answers: faults in steady motion, or reads stopping, reject the build (fallback `./ko1 cfg lock-off`, or reflash plock). Feel worse with
numbers equal: do not argue; ask for the blind A/B (`lock-on` / `lock-off` are live).

### WP1. rlock follow-ups (small, mouse, emulation only)

1. **Explain the 8 kHz holdovers (Q2).** `fwir.py touch TIMER020` on the stock mouse image; list every function that writes `+0x558` (CC6),
   `+0x304 / +0x308` (INTEN) or DPPI `CHENCLR` in the resend and hop paths (`0x0E087CB4` ACK / slot-end switch, `0x0E088B6C` slot start,
   `0x23002954` slot end). Find a path in which COMPARE[6] does not occur in a slot, or occurs later than `R - T` after the wrap. Write the result
   into `chain_sync_static.md` section 9. If it is the hop slot: no change needed; state it. If builds are being captured late for another
   reason, say so before anything else is built on the capture.
2. **A flash-time lead option** `rlock.lead` (as `plock.lead`): the default used when `STATS + 150` is 0, 24..(S - 32) in steps of 2; add to the
   `compose` option whitelist, `Rlock.options`, the catalog. Consider a separate 8 kHz default only after WP0 item 5.
3. Fix `Plock.options` (add `plock.lead`) so `tests/test_feature_catalog.py` passes; this is a pre-existing mismatch, a one-line change.
4. Run the three suites listed in 2.3 to completion in the background and report.
5. Documentation: a short `README_rlock.md` (what it is, `lock`, `lock-lead`, `rlockstat`, how to read it), linked from `README_latency.md`.
6. Only if the user confirms rlock: mark `plock` as replaced in the catalog (`replaced_by=["rlock"]`), keep it selectable as the fallback.

7. (Added 2026-11-13) **The known limitation** (`chain_sync_static.md` section 10, `rlock_patch.py late`). Size it with NLATE / MAXLAT first. Then a
   fix in which the handler knows which period a pending correction belongs to. The entry capture already tells it whether it wrapped. The cases:
   restore before the wrap; already applied twice -> undo (folded like a measurement); still to apply -> keep. Plus never write CC1 at or below the
   count. Gate: `rlock_patch.py late` shows 0 gaps over many seeds, and the quick loop passes over 16 seeds, not one.

Gate: all tests pass; the holdover cause written down with its label.

WP1 status: **item 7 done 2026-11-14** (`late` gate: 0 lost reads at leads 64..92 over 24 seeds; floor of `rlock.lead` raised to 48; the entry-delay
counter moved behind `rlock.diag`, off by default, to fit the code budget of the user's selection: 1216 bytes); (2026-11-13:) items 1, 2, 3, 5 done (emulation); item 4 done: test_modbuild 31 passed (80 min), test_plock 7 passed, test_ko1_features 15 passed after fixing a
pre-existing crash in `ko1.mouse_free_cave` (a legacy profile's `generate: None`); test_ko1 61 passed, 1 pre-existing failure in ko1_e2e (`test_e2e_slow_clean_stream`, untouched code); item 6 waits on
the user; item 7 open.

### WP2. Dongle probe (answers Q7, Q10, Q15's time source)

Goal: the same peek / poke command on the dongle, so its "may this core touch that" questions are answered by script.

1. Read `out/rx_fine_patch.py` for the command hook it already has (`ko1 cfg rxservo fine ...` reaches the dongle's radio core) and
   `out/analysis/dongle_ram.md`. Reuse that hook: a new sub-command carrying {op, address, value}, the mouse probe's ops 0, 1, 2, 3, 5.
2. Same address guard (peripherals and system control space only). State at `0x23028040+` behind its own magic word if any is needed.
3. Host: `ko1 cfg rxprobe` and a scripted `ko1 cfg rxchainprobe` in `ko1_probe.py` style. Steps:
   * TIMER021 registers / runs / same clock as the dongle's TIMER020 (the dongle clears TIMER020 at every ADDRESS: capture both back to back and
     compare **differences over one slot**, not a fixed offset);
   * IRQ 41 delivery is **not** needed on the dongle (the ruler is read in existing interrupts);
   * a free DPPIC020 channel: the dongle's nrfx masks are publish 0x0F, subscribe 0xF0, and stock's own channel use is unread: list the
     PUBLISH_* words of RADIO (`0x5302C000`) and TIMER020 first (read-only), then route one free RADIO event (ADDRESS or END) to a TIMER021 capture;
   * `DEMCR` (`0xE000EDFC`) and `DWT_CTRL` (`0xE0001000`): is CYCCNT implemented and unused (the guard must then also allow `0xE0001xxx`).
4. Checks as for the mouse probe (model, every op, guard, write log exact, mutations). Default off, a diagnostic variant.

Gate: built, emulated, and a one-line run protocol for the user. Stop if the command hook cannot carry 9 bytes: report the limit.

**WP2 status (2026-11-13, emulation only, not flashed): built.** `out/rx_probe_patch.py`, dongle feature `rxprobe` (diagnostic, default off). It is a post-pass
on whichever radio core is built: after coalesce, before xtal and the clock (`build_dongle_variants`). The group-6 `bl` at `0x0E0B2E2A` goes to a 272-byte
stub behind the image end: cmd 0x6D is the probe, every other command goes on to the old handler (stock `0x0E0B29B0`, RXSERVO's rs_cmd or RXFINE's rf_cmd) with
all registers as on entry. Request `[6]` op, `[7..10]` address, `[11..14]` value, `[15]` tag; reply as the mouse probe's. Ops 0, 1, 2, 3, 5; addresses
`0x5xxxxxxx`, `0xE000Exxx` and `0xE0001xxx` (DWT). PRIMASK is restored, not cleared.
* The hook carries the bytes (V): the protocol thread clears 64 bytes of `0x23006D08` and copies the whole message (`0x0E0B231C`). Whether the application core
  forwards all 16 bytes is U. The tag is the last byte, so a shortened request shows on the host as "reached it shortened", never as a wrong value.
* Checks: the real stub against a model on 800 random requests (every op, the guard, alignment, PRIMASK 0 and 1, the masked writes); every other group-6 command
  passed on untouched; the real RXSERVO / RXFINE handlers give the same replies behind it; 9 mutations caught; on stock, RXSERVO, RXFINE, RXFINE + relink +
  coalesce. `ko1 features build dongle --dongle-features=+fine,+xtal,+rxprobe --clock 128` passes. Host: `ko1 cfg rxprobe`, `ko1 cfg rxchainprobe`
  (`ko1_probe.run_dongle`), tested against the real stub in Unicorn (`tests/test_rx_probe.py`).
* Static, on the way (V, `fwir.py touch TIMER020` on dongle_rad_stock and a literal scan): stock uses TIMER020 CC0..CC6 and never CC7 / CAPTURE[7]; the dongle
  image has no literal of TIMER021 (`0x53029000`), the DWT or DEMCR.
* `rxchainprobe` steps: `dongle-map` (read-only: TIMER020's compare / publish / subscribe words, DPPIC020 CHEN, RADIO `+0x180..0x1FC` nonzero words, CC7 over
  5 reads), `timer021-registers`, `timer021-runs`, `dongle-dppi` (TIMER021 COMPARE[2] -> channel 10 -> its own CAPTURE[3]: no stock register touched; refused
  if stock uses channel 10), `dongle-dwt` (read-only, last). Not tested: same clock as TIMER020 (D; the dongle clears TIMER020 at every ADDRESS), and routing a
  RADIO event. Which RADIO offsets are the ADDRESS / END publish words must be read from the nRF54H20 register map first. That is the next step once the dump is in.
* **Run protocol (user, one flash of the dongle pair):** `sudo ./ko1 install dongle --dongle-features=+fine,+xtal,+rxprobe --fine-setpoint 30 --clock 128
  --skip-tests` (no `--no-backup`: rule 8 asks for the dongle backup, which overrides rule 7 here), then `./ko1 cfg rxchainprobe --raw rxchainprobe.json` with the mouse connected. A
  `[LOST]` line is the answer for that step: the dongle reset, which means not allowed.

### WP3. `rxacc`: the dongle delivers motion as a running sum (plan/16 section 4; M1)

Goal: make the standing backlog impossible and shorten the hand-over. **Design D1 first.**

**Status (2026-11-14): D1 = `coalesce`, extended; emulated, not flashed.** D1's accumulator is the same algorithm as `coalesce` (merge into the newest
queued report, never the one on the bus; never across a button edge or a sum that does not fit; byte-equal with the host on time), so no second
module was written. Q8 was answered there (V): only the consumer and hid_in_complete touch ring 2, both cooperative. Added: the status block
(0x23028060) and group 6 cmd 0x6F (`ko1 cfg rxcoalesce`), the depth bound (plain motion through stalls of 40 polls: at most the report on the bus
plus one), 9 mutations. Builds on stock and on `+fine,+ruler,+xtal` (`--fine-setpoint 30 --clock 128`). Static result: after a 20-poll host stall
**stock keeps a standing backlog of 20 reports (5 ms at 4 kHz) for as long as the motion continues**; coalesce drains it at once. Open: whether a
backlog ever forms in real use (`rxcoalesce`: behind / merged / max depth), then e2e and feel.

Design (precise):
* Motion (message type 2) is added to an accumulator `{dx, dy, buttons, mode, valid}` instead of becoming a ring entry.
* A button or mode change closes the accumulator: it goes out as its own report with the old button state's motion, then the change. Button edges
  keep their order and each keeps its own report (the rules `out/rx_coalesce_patch.py` already checks: equal buttons, sums fit the field, never
  merge across an edge).
* Endpoint idle (busy flag `0x23006D4C` clear): submit now, as stock does.
* Endpoint busy: nothing is queued for motion. When `hid_in_complete` runs, it submits what the accumulator holds, if anything.
* Result: at most "one on the bus + the accumulator". Counts are conserved exactly; with the accumulator empty and the endpoint idle, the bytes on
  the bus are stock's.
* Overflow: the HID report's delta field width is fixed; if a sum would not fit, close the accumulator into a report first (count the event).

Procedure:
1. Read `out/rx_coalesce_patch.py` whole (the post-pass pattern, ring semantics, the report layout, its model and checker), then the consumer
   `0x0E0C46B4`, the report builder `0x0E0C45B4`, `0x0E0C4920`, `report_submit 0x0E0C49A4`, `hid_in_complete 0x0E0C4554`. Answer Q8 in writing
   before any assembly: what else is put into ring 2, and by whom.
2. Decide where the accumulator lives so that only the two cooperative threads touch it (then no lock is needed, as for ring 2 today). If the
   dispatcher (IRQ 37) must write it, that needs a stated lock: prefer keeping the dispatcher as is and accumulating in the consumer.
3. Model first (extend `work/usb_phase_sim.py` or `work/feel_model.py`): frames, late frames, host stalls, button edges; show depth never exceeds
   one, counts conserved, button sequence equal to stock.
4. Build `out/rx_acc_patch.py` (`spec`, `check IN OUT --mutations`), feature `acc` (dongle, experimental, default off), a status word (reports
   merged, accumulator closes by reason, overflows) readable by `ko1 cfg`.
5. Checks on stock, RXABS, RXSERVO, RXFINE and with `coalesce` selected (it should then never act; or declare the conflict): the real consumer,
   ring, enqueue and IN-complete code against the model on random traces; byte-equal when the accumulator is empty and the endpoint idle; write
   guard; mutations (merge across an edge, drop a motion, double submit, skip the busy flag, lose the sign, overflow not closed).
6. Ledger rows for the consumer and the dispatcher.

Gate: all checks; the fullest dongle selection still builds with `--clock 128`. Hardware gate (user): after forced late frames the wait returns to
the no-backlog value at once; `e2e` late / missed no worse at 4 and 8 kHz; then feel.
D2 (arm in the USB interrupt's XferCompl path) only if stage stamps after D1 still show the tail costing polls at 8 kHz; it needs a proof that the
dwc2 driver's endpoint state is consistent when its thread does not do the arm. Do not start D2 without that proof on paper.

### WP4. The dropout (M2)

1. Confirm what it is (Q9): ask the user for `ko1 cfg stats` (`no_ack`, `hops`, `link_lost`, `link_up`, main legacy build) during `ko1 e2e smoke`,
   or `fine watch --raw` (`link_ups_seen`) on a fine dongle, and whether a gap's second shows a link loss. Also the same circles wired.
2. Static, meanwhile: the values written to `rf_cb_table + 4` (dongle) and `[0x2300A956]` (mouse) per rate; the sleep in the `RF_RX_RECV` loops
   (`0x0E0C63DC(0x20, 0)` on the dongle; the mouse's `0x0E088570`) in ticks and the tick length; what the mouse does between teardown and the
   next link start; the mouse's hop rule (4 slots without an exchange) against the teardown threshold: **which fires first, and by how much**.
3. Only then design. Candidates in order of cost: (a) raise the teardown threshold so a hop gets its chance (one value per end, a matched pair);
   (b) shorten the re-acquire (the thread's sleep, the 500 us start period); (c) the dongle follows the mouse's hops on its anchored grid.
   Independently: the dongle chooses the 5 link channels (the generator's location is U: it is the connect-frame builder whose bytes the mouse
   copies at `0x0E087DD2`); a set away from the busy Wi-Fi channel lowers how often any of this fires.
4. Everything here changes behaviour on the air: default off, both ends, a stated fallback, the full check kit.

Gate (user): `work/e2e_gaps.py` gap share per window down; no new event type.

**WP4 status (2026-11-13): step 2 partly done (static).** `chain_sync_static.md` section 11. Both ends tear down after 96 empty slots (12 ms) at 4 and 8 kHz,
hop after 4 (about 24 hops first), and the 24-slot path is only the rate-change drain. So gaps of 10.5..12 ms are not teardowns, candidate (a) is moot,
and the hop resynchronisation (c) moves up. Still open: the reconnect sleep, the channel step rule on both ends, and step 1 (the user's counters).
**Step rule traced (section 13):** both ends walk the same 5-channel list +1 mod 5, each on its own miss count, at about equal intervals. H: after an
asymmetric loss they chase each other until their timings slip (the gap). ~~Candidate fix: follow once, then dwell~~ **withdrawn**. The dongle copies the
mouse's count from every frame header, and a two-end model of the traced rules (`work/hop_sim.py`) recovers within 0.5 ms from every loss pattern tried.
The 10.75 ms gap (fixed length, no link-up, M) is a fixed-length event on one side. Next: the ruler's arrival-gap record says which side.

### WP5. The dongle's ruler on TIMER021 (M4). Needs WP2's answers

1. Replace TIMER131 as fine's ruler: SOF captures (in the USB interrupt's SOF branch, as RXABSSOF does today) and the arrival capture on TIMER021.
   If WP2 found a free RADIO publish: arrival by hardware (RADIO event -> DPPIC020 -> TIMER021 CAPTURE), which takes the radio interrupt's latency
   out of `d`. Otherwise a software capture at the same place as today.
2. Keep v8's estimator and gates unchanged; only the timestamps' source changes. The model and checker must be fed the new register layout,
   including full-width counts (no low-byte trick is needed on a 32-bit local timer; do not copy the `uxtb`).
3. Consequences to verify, not assume: `fine` holds without the dongle's `xtal`; `rxlog` can coexist with the servo; stage stamps for WP3 fit.
4. After WP3 is on hardware: re-derive the static set point (a miss now costs one poll once), from the measured processing percentile + guard.

Gate (user): estimate spread no worse than v8's (27.2..30.8 at set point 30); held at 4 and 8 kHz for 30 s each; then `e2e`.

**WP5 status (2026-11-13, emulation only, not flashed): built as the dongle feature `ruler`** (`out/rx_ruler_patch.py`, `tests/test_rx_ruler.py`, a post-pass on
RXFINE / RXFINEOFF right after the fine default variant). It has three edits:
* `rf_eval`: the 16 bytes that computed d and the gap from TIMER131 start with a b.w to `rr_eval`. It reads A = TIMER021 CC3 (ADDRESS) and a TIMER021 capture
  `now`, with age = now - A. K is the tracked mean of age (Q4, +-1/16 per sample, starting at 40 us). E = A + K, d = E - (the last SOF at or before E) and
  gap = CC1 - CC2, all at full width. Then it returns into v8 unchanged. A route not armed, lost RAM or an age outside 4..250 us returns with gap 0, so
  v8 finds the sample unusable after its stretch-in-flight block. (Jumping straight to rf8_inv skipped that block: caught by the equivalence check.)
* The USB SOF branch: `rr_sof` keeps CC1 / CC2 on TIMER021, then the old SOF function (TIMER131 still captures for stock's servo and v9).
* Group 6 cmd 0x6E: the status (`ko1 cfg rxruler`).
* d keeps v8's meaning (the evaluation against the SOF), so set points carry over. What leaves d is the interrupt's spread. Re-deriving the set point
  from the arrival itself is step 4 (after WP3).
* Check: the real radio interrupt on the ruler image against v8's model fed the same d and gap (3000 cases; 2221 reach the stub, through every branch),
  the stub model for TIMER021, RAM and the arming writes, the SOF stub and the command chain entered where the image's own calls go; 10 mutations
  caught. It stacks on the `--fine-setpoint` variant, relink and coalesce; `ko1 features build dongle --dongle-features=+fine,+ruler,+xtal --clock 128`
  passes. It conflicts with `rxprobe` (same timer and channel).
* H: the captured ADDRESS is the received frame's (the ACK's TXEN at `0x230020B8` precedes the evaluation, and its ADDRESS comes after the ramp-up). The
  age gate makes a violation an unusable sample; `rxruler` shows the age range and the rejects.
* **v1 used ADDRESS and crashed the link at 8 kHz (M):** stock enables channel 2 after a missed slot to re-align its slot timer on the next ADDRESS, and
  v1 had moved ADDRESS off channel 2. **v2 captures CRCOK** (`+0x32C`, never written by stock), and the check fails on any write to the ADDRESS word.
  The 4 kHz result below is v1's.
* **v2 on hardware (M, 2026-11-13):** no crash at 8 kHz. Armed, 3867 samples/s at 4 kHz and 6143/s at 8 kHz, 0 rejects, age (CRCOK -> evaluation) 5..39 us,
  mean 8.0 us. Steady state (t > 1 s of each 10 s watch): phi 28.4..30.9 us at 4 kHz and 27.75..30.97 at 8 kHz; locked 100 %, 0 jumps. **The WP5 gate
  passes at both rates.** Open: (1) single samples with d 6..7 us low at 8 kHz (22..24 against 30). H: shorter frames, since CRCOK's offset from the frame
  start follows the length; a length correction from the received length byte would remove it. Parked (2026-11-13): which buffer holds the
  received LENGTH at the evaluation is not settled. radio_isr base r4 = `0x23006E18`; the RX PACKETPTR is `+0x89` (`0x23006EA1`), the ACK `+0x149`
  (`0x23006F61`), and `+0x109` (`0x23006F21`) is copied into at `0x23001E34` and read as a length at `0x23001EE6`. Trace that first, then add -2 us per byte
  (4 Mbps, H) in rr_eval. (2) Every watch window starts with 0.1..0.25 s of phi
  18..23 that settles to 30 (v1 and v2 alike; H: an artefact of the watch's own start, not the ruler). (3) SOF-unusable 3.6 % at 4 kHz, 1.7 % at 8 kHz.
* **On hardware (M, 2026-11-13, 4 kHz, v1):** armed, about 3800 samples/s, 0 rejects, age 5..29 us (mean 27.2). In steady state phi stays in 28.6..31.0 us
  (v8: 27.2..30.8), d in 28..31. The gate passes at 4 kHz. Still to do: 8 kHz, and the 3.5 % SOF-unusable share (`chain_sync_static.md` section 12).
* Run protocol (user): `sudo ./ko1 install dongle --dongle-features=+fine,+ruler,+xtal --fine-setpoint 30 --clock 128 --skip-tests`, then
  `./ko1 cfg rxruler --seconds 10` (armed, samples about the report rate, rejects about 0, age range) and `./ko1 cfg rxservo fine watch --seconds 30 --raw`
  (gate: estimate spread no worse than v8's 27.2..30.8 at set point 30; held at 4 and 8 kHz), then `rlockstat` and `e2e`.

### WP6. `motion-edge` and the frame-phase detector (first half of M5; mouse)

**Status (2026-11-14): steps 1..4 built (tier B), emulated, not flashed.** Module `motion-edge` (out/modbuild.py `MotionEdge`, `me_check`, models
`me_model_*`; needs rlock, eager-wake, path). Differences from the text below: no on-mouse histogram (RAM): the mouse fills 34-entry snapshots of
(TIMER021 count at the edge, reads since the entry before) in STATS + 0..79 (plock's diagnostic block, free in rlock builds), the host reads each
(GET 0x96 codes 0xD0..0xD4) and restarts it (0xD8); 0xD9 stops. The stamp is CC5 (`TASKS_CAPTURE[5]` in the GPIOTE handler). The analyser
(`work/motion_phase.py`, self-test on synthetic edges: period error within 0.1 ppm, jitter, 13.3k's 3-read pattern) fits the period in grid time,
the beat against the read, the edge delay and spread. Static result worth testing first: at the user's `fps-fixed=13.3k-b` (75 us frames), a
frame period 20..40 ppm off the grid gives a beat of 2..4 s, the size of the user's "fixed blocks" (H until measured). Step 5 (tier A) not started.
First hardware run (2026-11-14): 80012 reads re-armed, 0 edges. Cause: eager-wake's CONFIG named P4.16 (eager_wake.md 13); fixed to 0x00020091. Second run (2026-11-15, corrected CONFIG): GPIOTE latches the edges (EVENTS_IN 1, MOTION toggles), but 0 interrupts reach IRQ 308's vector; the
NVIC / INTPEND readout (code 0xD6) is the next build (eager_wake.md 13). Third run: **IRQ 308 is not enabled in the NVIC while awake** (stock
enables it only around sleep: 0x0E0699CC / 0x0E0697EC). motion-edge now enables it for the run only (build 834562af). Fourth run (680e5af8): the
NVIC ignores the writes: **IRQ 308 is not connected on this core; no edge interrupt is possible.** WP6 now uses the strobe mode (MOTION level sampled
after each read's transfer, 544-bit snapshots, period fit on the low/all contrast; build f7f43ed8; eager_wake.md 13).
**Q12 answered (M, 2026-11-15, 13.3k-b, 4 kHz):** frames at ~13704 fps (72.97 us, 2.7 % faster than the preset's nominal), wandering ~950 ppm over
20 s (several hundred ppm within 3 s). The frame phase against the read is effectively uniform and moves every ~0.1 s: up to 73 us (mean ~36) of
fast jitter, **not** the user's multi-second latency blocks. WP7 / WP8 (a frame lock) would have to track ~1000 ppm of wander through an actuator
not yet found, to save at most that 36 us mean; a faster frame preset cuts the same term without a loop. Recommendation: park L3.
Measurement build: the daily selection plus `motion-edge`; `ko1 cfg motionphase --fps 13.3k-b --seconds 20 --raw run.json` while moving steadily.

Goal: one owner of the P0.09 GPIOTE channel that (a) serves `eager-wake` as today and (b) timestamps the edge on TIMER021, so the frame phase
against the read can be histogrammed. No actuator here.

1. Read `EagerWake` in `out/modbuild.py` and `out/analysis/eager_wake.md` sections 10..12. The vector hook on IRQ 308 (`WEWV`) is where the
   software capture goes (tier B): at its top, when our event is set, `TASKS_CAPTURE[4]` on TIMER021 and read CC4 (local domain: it lands at once, M).
2. The channel must fire while moving, not only after `eager-wake.idle` empty reads: today the interrupt is one-shot per pause. For the detector,
   keep the interrupt enabled on every read while the histogram is running (a diagnostic mode, live switch, default off): this costs one GPIOTE
   interrupt per read while on, so it is a measurement mode, never the default.
3. Phase = `(CC4 - count of the last read) mod frame period`, but the frame period is only nominal (RC, 3.7): histogram `CC4 mod R` in 2 us bins
   **and** keep the raw edge-to-read-fire distance in a small ring, so the analysis can fit the period afterwards. With rlock locked, the read
   fires at count `R - T`, so `CC4` alone is already the edge time in the read's frame.
4. Host: `ko1 cfg motionphase start|show --raw`, an analyser in `work/` tested on synthetic data (known period error, known jitter): it must
   recover the period error (ppm), the edge-to-frame offset and its spread.
5. Tier A (Q11), on a `probe` build, scripted and read-only first: can `GPIOTE130 PUBLISH_IN[ch]` be written (read back), DPPIC130 `CHENSET` for a
   channel inside its publish mask 0x3F, IPCT130 `SUBSCRIBE_SEND[n]`, radio IPCT `PUBLISH_RECEIVE[n]`, DPPIC020 enable, TIMER021 subscribe; then
   count captures while moving. A reset or zero read-backs = not grantable: stay on tier B. Do not build anything that requires tier A.
6. Measurement matrix for the user: `fps-fixed` at `16k` and `8k`, 4 and 8 kHz, fast steady motion and slow motion.

Gate: the tool and analyser tested; on hardware Q12 answered: offset, spread, edge availability at low speed, period error and how fast it moves.
Needs `rlock` and `path`. Stop if the edge's spread is larger than half a frame: report, do not build a loop on it.

### WP7. The L3 actuator (R1; research, host-driven once WP6 runs)

The question: is there a live sensor write that moves the frame phase or period without disturbing tracking? Test each candidate **against the
detector**, by `ko1 cfg poke` (host), only on the user's instruction, one register at a time, restoring the stock value after each.

| # | Candidate | What to record |
|---|---|---|
| a | `07:42` +-1 (the unit; 1.25 us x multiplier per frame) | does the measured period change, after how many frames, with or without a phase jump; any motion glitch |
| b | `06:53` / `06:62` multiplier +-1 for a short time, limits equal and unequal | does exactly one frame stretch; does the sensor pick its own length when the limits differ; stall |
| c | writes that may restart frame timing: the `0x40` performance byte, a re-write of the frame registers with the same values, a rest-state exit | a phase reset, and how long the sensor is blind |

Deliverable: `out/analysis/frame_actuator.md` with each candidate's transfer function (step size, delay, glitch), the stall conditions found, and
one of: a loop design (a slow frequency term through the coarsest register that holds it, a phase term by single-frame stretches, slew-limited,
sigma-delta below one unit, OFF / ACQUIRE / LOCKED / HOLDOVER / FAULT, stock registers restored on fault, a stall watchdog), or the written
statement "not safely controllable" with the evidence. Either result is a valid end. The cost of a write matters: 3 SPI writes (bank, value, bank
back) must fit between bursts and must not sit on the per-read path (rule 3); if holding a non-integer mean needs a write per read, say so and
give the ripple of the slower alternatives in numbers.

### WP8. The L3 loop (second half of M5). Only after WP7 delivers a design

Module `flock`, `needs: rlock, path, motion-edge`. Reference: TIMER021. Set point: frame end at `read fire - processing (Q12) - guard`. Operating
points to compare with tracking measured: 8k fps at 8 kHz (one frame per read), 16k at 4 and 8 kHz. Gate: frame-to-read phase constant within the
detector's noise; per-report frame count constant in a raw count stream (`ko1 e2e --raw`, state_review A1, still to build); the stall watchdog
never trips on the user's glass and cloth in a long session; no tracking regression against the same frame rate unlocked.

### WP9. Later, each only on a measured remainder

* Signed trim (Q14): the mouse reads the `0xAA` byte as signed behind a capability bit; a matched pair, default off.
* D2 (WP3). Read-path floor: split stage A (tick -> decode, ~30 us) into start / wire / end before deciding anything; SPI130 cannot be started by
  DPPI (3.2).
* `ko1 e2e --raw`, `ko1 abx` (state_review A1, A5); `ko1 cfg chain` (one status view for all stages); status-report pacing (the ~2 s tick at 8 kHz).

---

## 7. Traps (each cost time once already)

| Trap | Rule |
|---|---|
| Keystone silently mis-encodes an out-of-range `cbz` / `cbnz`, and can misplace an absolute `b.w` after a `.byte` | no `cbz`; `cmp` + `beq.w` / `bne.w` to labels; `sp.assemble` verifies absolute `bl` / `b.w` targets |
| Unicorn loses IT-block state across repeated runs | no `it` blocks in patch code; branch instead |
| Keystone's Thumb mode has no `udiv` | compare chains or the `.byte` form plock uses |
| A read straight after a capture on a **slow-domain** timer can return the old value | wait for the capture there. On TIMER020 / 021 captures land at once (M) |
| TIMER131 capture registers carry upper bits that are not the count | low byte only, on that timer only |
| NVIC priority is one byte per interrupt; a word write there changes four interrupts (IRQ 40 is the slot timer) | byte writes (probe op 2) |
| A mutation that crashes the checker is not a detection | every mutation must fail a named check |
| Two modules each pass their own write guard while sharing RAM | the allocation list in 5.3; add to it in the same change |
| The stock link teardown clears TIMER020's publish words | anything routed from TIMER020 must be re-armed after a link start (rlock does, every 16th stock tick while not locked) |
| The dongle clears its TIMER020 at every ADDRESS; the mouse does not | "same clock" on the dongle is a rate statement, not a fixed offset |
| `fwir.py touch` takes peripheral names, not addresses; its lift does not resolve accesses through driver objects | add a literal scan of the hex for the base address |
| A reply over the radio can be stale; the host resends on a bad reply | carry a tag (probe) or an echo; make writes idempotent |
| The mouse and dongle images were built with different DPPI masks | never transfer a "this core may" result from one to the other |
| `e2e` measures report regularity only | it cannot see absolute latency, counts, or a standing backlog; `missed` falling is not proof of a better link |
| An access the system controller refuses may fault and reset the device | put such steps last, report a lost reply as the answer |
| The lead at two slots per read is only meaningful below one slot | rlock clamps to S - 32; plock had R/2 - 8 |
| A closed-loop check with random latencies that passes on its one seed | rlock's late-interrupt case passed at seed 3 and fails at seed 9 (section 10). Run such checks over many seeds before trusting a timing path |
| The plan text's command names | the fallback is `ko1 cfg lock-off` / `lock-on` (not `lock off`) |

---

## 8. For the user (answers no agent can produce)

1. Is rlock accepted on feel at 4 kHz and at 8 kHz? (WP0 items 1, 2.)
2. Which dongle build was running during the 2026-11-13 `rlockstat` runs? (Q3.)
3. Does it survive sleep / wake and a cable plug / unplug? (Q4.)
4. Priority between WP3 (dongle accumulator, removes the backlog) and WP4 (the dropout): the state review ranks the dropout as the largest
   visible effect and the backlog as the largest latency term; both are dongle work and independent of each other.
5. For WP7: willingness to run live sensor register pokes on the mouse (reversible at the next mode change or power cycle; the article reports
   that such experiments can stall the sensor until then).
