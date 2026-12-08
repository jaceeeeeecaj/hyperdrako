# 21. Integration architecture: one owner per resource, services, extension points (design spec, 2026-11-19)

Status: **design, nothing built.** Labels as in plan/17: **V** read in the code or run in emulation, **M** measured on the user's hardware,
**D** vendor data, **P** public source, **H** inferred (reason given), **U** unknown.

This spec replaces the way modules are combined today. It is written because the combination rules have stopped scaling: more and more
modules share one interrupt, timer or hook site, every new pair needs a hand-written rule, and the last new combination (rlock with today's
selection) froze the mouse's link on hardware in a way no check caught.

---

## 1. Where we are (V, from the code on 2026-11-19)

### 1.1 Shared stock sites: who patches what

Generated from `out/modbuild.py` (each module composed alone with its needs, sites named by the edit's `fn`). Sites with more than one
claimant are the problem; every one of them is resolved today by a hand-written rule or an ad-hoc chain.

| Stock site | Claimants | Resolved by |
|---|---|---|
| GET 0x96 reply site `0x0E06F66C` | crashlog, clicklog, plock, probe, rlock (+ the manifest reader in front of all) | pairwise refusals, plus chains WRGT -> WCRR -> WCLR, added one by one |
| software ISR entry 105 (GPIOTE130) `0x0E08A9E8` | click-irq, eager-wake (motion-edge through eager-wake) | click-irq's WCIQ tail-calls WEWV if present |
| vector 41 (TIMER021) `0x0E0670E4` | rlock, pin-poll, probe (sw entry), eager-wake request-on-rlock (WERQ in front of WRIQ) | refusals; Rlock.hooks rewrites its own edit when eager-wake is on |
| vector 42 (TIMER022) | crashlog hang catcher; click-irq when a TIMER021 owner is present | refusal (added 2026-11-18) |
| vector 418 / read ISR tick call `0x0E06C0C2` / read-timer stop `0x0E06C1E0` | eager-wake (WERT on 418), rlock (tick, stop), plock (period, start) | refusals |
| sensor tick word `0x0E086494` | crashlog.hang, pin-poll | refusal |
| frame builder / motion send / plug / state 7 | abs, live-delta | refusal (they rewrite the same instructions) |

### 1.2 Hardware resources, claimed by fixed numbers

| Resource | Claimants |
|---|---|
| TIMER021 (radio domain) | rlock, probe, pin-poll, motion-edge, clicklog, click-irq (unless an owner above is present: then TIMER022) |
| TIMER022 | click-irq (moved), crashlog.hang |
| TIMER130 (stock read timer) | stock; plock, eager-wake retime / request |
| DPPIC020 channel 10, TIMER020 PUBLISH_COMPARE[6], TIMER021 CC3 | rlock |
| GPIOTE130 channels | eager-wake (MOTION), click-irq (two NO contacts): taken from the **stock allocator** (good) |
| STATS RAM | fixed offsets per module, documented in docstrings: plock 0..83 + 176..190, motion-edge 0..85, clicklog 0..80, click-irq 86..90, relfb 93..94, click-core 96..102, WPIN 103, anti-slam 104..111, eager-wake 136..139 (+176..179 counters with crashlog), probe 140..143, live-delta 144..147, rlock 148..183, crashlog hang 148..181 (40..73 next to rlock since 2026-11-18), pin-poll / eager-busy 138..139 |

### 1.3 Consequences

* `compose()` holds **20 hand-written refusals**, `ko1_features` **40 conflict lists**. Each new module adds rules against every module it
  meets; nothing derives them from what a module actually touches. The two lists already disagreed once (2026-11-18: crashlog + rlock).
* Chains are implicit: WCIQ "knows" WEWV, WRGT "knows" WCRR, WCRR "knows" WCLR. A module's code changes with which other modules are on,
  so the checked unit is the permutation, not the module.
* Timers are swapped by special cases (click-irq: TIMER021 or TIMER022 depending on the selection).
* **No module models the stock lifecycle around it.** rlock's checks covered the locked read in continuous operation; the stock firmware also
  stops and restarts the read timer (the sequence at `0x0E06B884`: stop the read timer, re-init, SPI abort; and the start function), tears
  the link down and rebuilds it, and sleeps. On hardware rlock locked once, let go through that path (1 hand-over, 0 faults, M), and the
  wireless link never came back; no fault was recorded (M, 2026-11-18). The bug is in how a *second* read owner hands back and forth with
  stock's lifecycle, which no check exercised.

---

## 2. What the established practice is (P)

* **One handler per vector; sharing through a dispatcher.** Zephyr keeps one entry per IRQ line; when two drivers register the same line
  it replaces the entry with a shared dispatcher that walks a second table of (ISR, arg) pairs (`CONFIG_SHARED_INTERRUPTS`,
  `shared_isr`, `CONFIG_SHARED_IRQ_MAX_NUM_CLIENTS`). The owner of the vector is the dispatcher, never a client.
  ([Zephyr interrupts](https://docs.zephyrproject.org/latest/kernel/services/interrupts.html),
  [shared_irq.c](https://pigweed.googlesource.com/third_party/github/zephyrproject-rtos/zephyr/+/0330ff1ac03aa84f271e103ea3fbaebb5d09732c/arch/common/shared_irq.c))
* **Direct ISRs have rules.** No parameters; the PM exit hook (`ISR_DIRECT_PM`) and the reschedule decision belong to the one direct ISR
  on the vector; zero-latency ISRs must not touch the kernel.
  ([Zephyr ISR APIs](https://docs.zephyrproject.org/latest/doxygen/html/group__isr__apis.html))
  Our direct handlers (WERT, WRIQ, WERQ) each re-implement that exit by calling the stock exit steps. A dispatcher does it once.
* **Allocate hardware channels, do not hard-code them.** nrfx hands out GPIOTE channels and (G)PPI/DPPI channels per domain through
  allocators (`nrfx_gppi_channel_alloc(domain)`); the DPPI driver was folded into GPPI in nrfx 4.
  ([nrfx GPPI](https://nrfconnectdocs.nordicsemi.com/ncs/latest/nrfx/html/group__nrfx__gppi.html),
  [nrfx 4 migration](https://nrfconnectdocs.nordicsemi.com/ncs/latest/nrfx/html/md_doc_2nrfx__4__0__migration__guide.html))
  We already use the stock GPIOTE allocator; DPPI channel 10 and the timers are hard-coded.
* **One owner per peripheral, consumers through an API; the ISR only signals.** The Zephyr PMW3610 input driver: the MOTION interrupt
  submits work, one owner does the read (eager_wake.md section 16).
* **Hybrid motion scheduling, as shipped by Razer (user-supplied disassembly notes, Viper V3 Pro):** the MOTION pin's GPIOTE interrupt
  (falling edge, also a SYSTEMOFF wake source via PIN_CNF.SENSE) is enabled only while idle or at low polling; the first edge starts a burst
  read and switches to timer + PPI scheduled reads; while tracking at high rates the GPIOTE interrupt is disabled (INTENCLR) to avoid an
  interrupt per frame, and re-enabled when motion stops and an idle timer expires. That is **one scheduler with two modes**, not two
  competing read paths, which is the shape eager-wake request mode already has and rlock does not.

---

## 3. Principles for hyperdrako

| # | Principle | What it replaces |
|---|---|---|
| P1 | **One owner per resource**: each vector, timer instance, DPPI channel, GPIOTE channel, hook site and RAM byte has exactly one owner, a **service**. Features never own hardware. | modules grabbing TIMER021, vector 41, GET 0x96 |
| P2 | **Features attach through extension points** that the service defines, with a fixed calling convention (section 4.3). The composer generates the dispatcher from the selection. | WCIQ -> WEWV, WRGT -> WCRR -> WCLR, WERQ in front of WRIQ |
| P3 | **The stock lifecycle stays the master.** A service may change *when* the stock thing happens (the read's phase, an extra read) but not create a parallel owner that must hand over at every stock event. | rlock's second read timer |
| P4 | **Declared, not pairwise**: a module declares the services, extension points, RAM sizes and hardware it uses; conflicts and RAM offsets are derived by the composer. | 20 refusals + 40 conflict lists |
| P5 | **Lifecycle events are first-class**: boot, link up / down, wired / wireless, rate change, sleep entry / exit, the stock read-timer stop / start (sensor re-init `0x0E06B884`), lift. Each service states what it does per event; the emulation drives every event (section 6). | checks that only ran steady state |
| P6 | **Levels and budgets are a table**: every extension point has a fixed interrupt level and an instruction budget per call, checked by the ledger. | per-module ledger rows |

---

## 4. Architecture

### 4.1 Mouse services

| Service | Owns | Extension points (clients) | Replaces / absorbs |
|---|---|---|---|
| **S-READ**, read scheduler | TIMER130 (stock read timer), vector 418, the read ISR's tick call, the stop / start functions | `read_due` (before the tick: phase decision), `read_done` (after the decode: path, eager arming, frame-phase sample), `request_read()` API (pend 418 with a request flag), `stretch_once(d)` API (one period of R + d), `skip_next()` | eager-wake retime / request (WERT), plock's period edit, rlock's purpose (read placed `lead` before the frame build) |
| **S-EDGE**, GPIOTE130 on this core | software ISR entry 105, the stock shim call | `edge(ch)` per allocated channel: MOTION (S-READ idle wake), NO contacts (click-irq); channels from the stock allocator | WCIQ / WEWV chain |
| **S-TIME**, microsecond timebase | TIMER022 (free-running 1 MHz, 32 bit), vector 42 | CC channels allocated per client (`at(us, fn)`): click-irq fast-press timing, hang-catcher sampling, clicklog stamps, eager spacing | the TIMER021 / TIMER022 swap, crashlog.hang's own timer |
| **S-RADIO** | the slot-start / slot-end / frame-builder / ACK-handler sites | `frame_build` (one builder: stock / live-delta / abs as variants, not competing patches), `slot_end`, `ack(payload)`, `listen_gate` (section 5c) | abs vs live-delta site clash |
| **S-CMD**, host commands | the GET 0x96 reply site | a table `(request length, code range) -> handler`, generated; unknown requests get the stock reply | WRGT / WCRR / WCLR / manifest chains |
| **S-RAM** | the STATS block | `alloc(module, size)` at compose time; a generated map file and a status page that lists it | hard-coded offsets |
| **S-DIAG** | MRAM record, the fatal handler | fault / hang / dump records; uses S-TIME for sampling and S-CMD for reading | crashlog wiring special cases |

TIMER021 becomes free again (no owner in the target design). It stays available as a second timebase if S-TIME runs out of CC channels.

**S-READ modes (the Razer shape):**

```
            MOTION edge (S-EDGE), idle
   IDLE  ─────────────────────────────▶  ACTIVE
 (edge armed;                            (timer reads at the report period, phase-placed
  timer reads continue as stock;          before the frame build; edge interrupt off)
  later optional: stop the timer)  ◀──── idle-ms without motion (counted in read_done)
```

* The wake read is `request_read()`: the read's own interrupt does it (eager_wake.md section 16; request mode, hardware-run since
  2026-11-18 with live-delta: works with lifts, M).
* **Phase to the radio slot without a second timer.** With `xtal` both TIMER130 and TIMER020 count the same crystal (D, M: trim 0), so the
  read and the slot do not drift; only the stock servo's grid stretches move them (~1/s, ~40 us, README_rxservo). S-READ measures the
  read-to-build phase once per period from the slot-end side (plock's measurement, run on hardware since 2026-11-05) and applies
  `stretch_once(d)`. No hand-over, no second lifecycle: the stock timer is the only read owner, at every stock event.
  This replaces rlock (section 7).

### 4.2 Dongle services

| Service | Owns | Clients |
|---|---|---|
| **R-USB**, report submit scheduler | the HID report ring, the submit call, the IN-complete callback, the SOF timebase (TIMER131 or the ruler on TIMER021) | motion accumulator (coalesce), button events (never merged), the deadline submit (section 5a) |
| **R-LINK** | radio ISR wrappers (vector 44 / 40 shim literals) | linkstat, chanset, chainstat, ruler capture |
| **R-SERVO** | the SOF servo state, the `0xAA` downlink | stock servo at 4 kHz (RXSERVO), fine |
| **R-CMD** | the group-6 handler | display relay, linkstat / chainstat / chanset / manifest commands |

### 4.3 Extension-point calling convention

Fast and native: the composer emits a **straight-line dispatcher** per extension point, no table walk at run time:

```
ext_<point>:                 ; entered by bl from the owner's hook, owner's live registers documented per point
    push {r4, lr}
    bl   client_a            ; each client: r0..r3 per the point's contract, r4..r11 preserved,
    cbnz r0, 1f              ;   returns r0 = 0 (pass on) or 1 (consumed: stop the chain)
    bl   client_b
1:  pop  {r4, pc}
```

* Order = a priority number in the client's declaration (e.g. S-EDGE: click-irq 10 before eager-wake 20).
* A point with one client compiles to a tail call; with none, the hook site is left stock.
* Each point declares: interrupt level, registers in / out, the budget per call (ledger), and whether a client may call the kernel
  (thread-level points only).
* Clients are checked **alone** against the point's contract in emulation (the dispatcher is generated and checked once), so a
  module's check no longer depends on which other modules are on.

### 4.4 Interrupt levels (target; with `--irq-level 4` as today)

| Level | What runs |
|---|---|
| 0 | radio slot timer (IRQ 40, stock), S-TIME (vector 42: short, timestamps and deadlines only) |
| 1 | RADIO (IRQ 44, stock) |
| 4 | S-READ (418), SPI end (421), S-EDGE (105): one level, so the read chain never preempts itself |
| threads | S-CMD handlers, sensor thread, button thread |

---

## 5. The new work, on this architecture

### 5a. Dongle: arm the USB endpoint just before the host's poll, merge what arrives meanwhile (R-USB)

* Facts: the host polls every 125 us at every setting (V/M: `bInterval = 1`); the poll lands ~4 us after the dongle's SOF hook (M); a
  frame needs ~40 us median (tail >= 60) from RX to collectable (M, miss curve). A report that misses its poll waits one more poll, and in
  continuous motion every later report queues behind it: a **standing one-poll backlog** (V semantics; state_review 4.3), which is what the
  375 us (8 kHz) / 500 us (4 kHz) intervals look like on the host (H, to confirm in a capture).
* Design: motion goes into an accumulator (dx, dy summed; coalesce's rules); buttons / wheel edges are events and are submitted at once,
  never merged. The endpoint is armed by a **deadline** from the SOF timebase (an S-TIME-like compare on TIMER131: SOF + poll offset -
  margin), in interrupt context, with whatever the accumulator holds. Depth can never exceed one on the bus + the accumulator, so the
  standing backlog is impossible by construction (plan/16 D1).
* Risk: arming happens in Zephyr's dwc2 driver thread today (V, dongle_flow.md); arming from an interrupt bypasses its queue. Stage 1 keeps
  the driver: merge before submit and submit only on the deadline (from the SOF callback); stage 2 (only if stage 1's tail still misses)
  the interrupt-context arm.
* Cost: one poll of extra latency is the bound for a report that just missed; in steady motion, mean unchanged (state_review A4).
* Gate: `ko1 chain` (chainstat) arm-to-collect and rx-to-col histograms; host `e2e raw`: the 375 / 500 us intervals gone.

### 5b. Sensor frame phase: capture the MOTION edge on the read timer, then steer the frame period (S-READ + S-EDGE)

* Facts: MOTION (P0.09, active low) asserts when delta registers are non-zero and releases on the read (D, paw3950 notes, motion sync off);
  so after each read the next falling edge marks the end of the first frame with motion: its phase against the read. The sensor's frame
  clock is an RC: ~13.7k fps on the 13.3k preset, wandering ~950 ppm (M, WP6). The frame period register `07:42` is in 1.25 us units x a
  multiplier (V/M); a 75 us frame steps by ~1.7 % per unit.
* Route (all in the global domain, no bridge: the radio-domain route through IPCT failed on hardware, M, tier A): GPIOTE130 IN[motion
  channel] publishes on a DPPIC130 channel (allocated), TIMER130 SUBSCRIBE_CAPTURE[n] on a free CC (CC4 / CC5; CC0..CC3 are stock's or
  S-READ's: **check every writer first**, U). Zero CPU per edge; S-READ's `read_done` reads the capture (one register) and keeps a phase
  estimate.
* Control: steer the frame phase so a frame completes just before each read: the period alternates between two `07:42` values (dither)
  with the duty from a slow phase loop. Each write is an SPI transaction: only from `read_done`, right after a burst, never near the next
  read (one owner of the SPI: S-READ).
* Stage 1: measure only (phase histogram per read, `ko1 cfg` page). Stage 2: control, only if stage 1 shows the phase drifting through
  the read (expected from 950 ppm) and a live `07:42` write is glitch-free on hardware (U: one write + a phase capture before / after).
* Value (H): read age from 0..75 us down to a fixed few us, and per-report frame counts without the beat; staying near 75 us per frame as
  asked. Risk: frame-period writes upset the sensor's exposure / tracking on some surfaces (XBAB's warning, state_review A10).

### 5c. Gated listening: skip the ACK receive window on most slots (S-RADIO)

* Facts: after every TX the radio turns around and listens for the ACK (hardware turnaround via DPPI ch 4, radio_window.md); the ACK path
  carries the dongle's `0xAA` grid corrections and setting changes; the mouse hops after 4 slots without an exchange (V).
* What it needs, all of it:
  1. **Loss-proof motion without ACKs**: totals (abs, receiver side `delta = total - baseline`), because without an ACK the mouse cannot
     know whether to resend; deltas (stock, live-delta) would lose or double motion. Buttons as state.
  2. **A listen slot every N** (N settable, e.g. 9 as suggested), always right after a button change, after a hop, and while the link is
     not settled; the hop counter fed "acked" on skip slots (force-ACK, radio_window.md design 1), or the plan/20 single channel.
  3. `listen_gate` in S-RADIO decides per slot, before the slot start enables DPPI channel 4.
* Value: power (no RX ramp + window per slot) and less air time from the dongle; no latency gain. Lower priority than 5a / 5b unless
  battery life matters.

### 5d. The hybrid motion path itself

Eager-wake request + live-delta is that path today (IDLE: edge armed after idle-ms; the edge requests a read through the read's own
interrupt; ACTIVE: timer reads; the edge interrupt off). Under the architecture it becomes S-READ's two modes instead of a module wrapping
three vectors. Optional later: stop the read timer in IDLE (power), which then needs P5's lifecycle tests because it is a stock-lifecycle
change.

---

## 6. Verification, changed

1. **Contract checks per client** (section 4.3), not per permutation; the generated dispatchers checked once per point.
2. **Lifecycle harness** (new, P5): the emulation drives the real stock functions for every event (read-timer stop `0x0E06C1E0` inside the
   re-init sequence `0x0E06B884`, the start function, link teardown `0x0E072150` / setup `0x0E0720D0`, wired / wireless switch, rate
   change, sleep entry / exit), with every service in the image, and checks the invariants: exactly one read owner, the read interrupt
   enabled exactly when the stock timer runs, every service's RAM consistent, no interrupt left pending without an owner, the radio's DPPI
   channels as stock left them.
3. **Composition from declarations**: every pair of modules that the declarations allow is built and checked in CI (cheap once checks are
   per client); refusals are generated text.
4. **Hardware gate per milestone**: wireless with pauses, lifts and a sleep / wake, 5 minutes, with the crash and hang catcher in the build
   (S-DIAG works next to everything by construction).

---

## 7. rlock

Retired as a read owner. What it was for (the read a fixed `lead` before the frame build, following the dongle's stretches) moves into
S-READ on the stock timer (4.1). Reasons: a second read owner duplicates the stock read lifecycle and must hand over at every stock event
(P3); on hardware it froze the link after the first pause in every selection tested (M, 2026-11-18); with `xtal` the two clocks no longer
drift, so a separate crystal-domain timer buys nothing the stock timer cannot do. Its hardware capture of the frame build (DPPIC020 ch 10)
can return later as an S-READ input if the software phase measurement proves too noisy.

---

## 8. Milestones (one flash each; edits, builds and tests as separate steps)

| # | What | Image change | Gate |
|---|---|---|---|
| M0 | Composer: resource / service / RAM declarations for every module; conflicts and RAM offsets derived; a resource map per build | **none**: every current selection builds byte-identical | the existing suite + byte-identity on all test selections | **done 2026-11-19** (declared, derived; offsets not yet allocated) |
| M1 | S-CMD: one GET 0x96 dispatcher, generated table | the command path only | every code answered as before (emulation, per code); hardware: `ko1 cfg` commands, crash read | **done 2026-11-19** (C, `fw/core/s_cmd.c`; on hardware) |
| M2 | S-EDGE: one IRQ 105 dispatcher; click-irq and eager-wake as clients | GPIOTE path | per-client contracts; hardware: clicks + eager wake | **done 2026-11-19** as a tail-call extension point (`EXT_POINTS`, byte-identical images) |
| M3 | S-TIME on TIMER022; click-irq timing, hang sampling, clicklog stamps as CC clients | timer users | contracts; hardware: fast clicks, hang catcher, clicklog |
| M4 | S-READ: request read, stretch_once, phase to slot on TIMER130 (plock's measurement), lifecycle harness | read path | lifecycle harness all events; hardware gate with pauses / lifts / sleep |
| M5 | 5b stage 1: MOTION edge -> DPPIC130 -> TIMER130 capture, phase page | measurement | phase histogram on hardware |
| M6 | 5b stage 2: frame-period steering | sensor writes | phase held; no tracking regressions on surfaces |
| D1 | 5a stage 1: R-USB accumulator + deadline submit | dongle USB path | chainstat histograms, e2e raw |
| L1 | 5c gated listening (needs abs end to end) | radio | battery, link counters |

Order: M0 first (no behaviour change, removes the permutation problem), then M1..M3 (pure restructuring of what already runs), then the new
work. D1 is independent of the mouse milestones and can run in parallel.

## 9. Open questions

| Question | Blocks | How |
|---|---|---|
| Which TIMER130 CC registers does stock write besides CC0 (period) and CC3 (= 0 in start)? | M5 | **answered (V, `fwir.py touch RDTIMER`, 2026-11-19):** CC0..CC3 only (start 0x0E06C138, stop 0x0E06C1E0, period 0x0E06C240); no PUBLISH / SUBSCRIBE word. CC4 / CC5 are free (eager-wake uses CC3 by TASKS_CAPTURE[3], plock CC0..CC2) |
| Can TIMER130 capture from DPPIC130 (the MOTION edge's controller)? | M5 hardware route | **answered: no (M, 2026-11-19, `probe` build, wired).** TIMER130 PUBLISH_COMPARE[0] (+0x1C0) and SUBSCRIBE_CAPTURE[4] (+0xD0) both on DPPIC130 channel 5 (enabled, CHEN 0x25): CC4 never captured. The devicetree puts DPPIC133 at 0x5F9A1000 next to TIMER130 and GPIOTE130 near DPPIC130, so the route crosses controllers through a PPIB bridge, which the system controller configures (U). Not probed further: an unowned DPPIC133 access could fault the mouse. **M5 changes to a software capture**: the GPIOTE interrupt (S-EDGE client, re-armed once per read, as motion-edge did) takes TASKS_CAPTURE on TIMER130 into CC4; ISR entry jitter is ~1..2 us against a 75 us frame |
| Is a live `07:42` write glitch-free (no lost frame, no exposure jump)? | M6 | hardware: write during motion with the M5 capture running |
| Which DPPIC130 channels are free on this core (stock enables 0 and 2, M) and does the allocator hand them out? | M5 | static + the stock allocator's mask |
| Can the dongle arm the endpoint from interrupt context without the dwc2 thread? | D1 stage 2 | static read of the dwc2 arm path |
| Where exactly rlock's hand-back broke the link | nothing (rlock retired) | only if its capture route is revived |

---

## 10. Code representation: new code in C, patches as data (decision, 2026-11-19)

**Problem.** Module code today is ARM assembly written as Python string lists (`["ldrb r1, [r0, #138]", "cbz r1, ewqw", ...]`), with
mutations as `if br == "noevt"` branches inside them. It works and is checked, but a 60-line handler takes an hour to read, register
allocation is manual, every reuse is copy-paste, and the services of section 4 (dispatchers, schedulers, a phase loop) would be thousands
of such lines.

**Decision.** New services and features are written in **C**, compiled for the Cortex-M33, and linked against the stock image's
addresses; assembly stays only for hook trampolines and for a path where the compiled code measurably misses its budget.

* **Precedent (P):** NexMon patches closed Broadcom Wi-Fi firmware this way: patches in C, every function and variable in its own section,
  a generated linker script that places sections at fixed firmware addresses and gives stock functions as symbols, placement metadata kept in
  the C source. ([NexMon](https://www.seemoo.tu-darmstadt.de/nexmon/), [cookbook paper](https://ar5iv.labs.arxiv.org/html/1601.07077))
* **Toolchain:** clang + lld from the `ziglang` PyPI package (0.13.0, pinned), installed into `.tools/` (gitignored): one download, no system
  toolchain, the same wheel on Linux / Windows / macOS for `ko1`. Flags: `-target thumb-freestanding-eabi -mcpu=cortex_m33 -Os
  -ffunction-sections -fdata-sections -ffreestanding -fno-builtin -Wall -Werror`. The compiler version goes into the build manifest; the same
  source must give the same bytes (checked in CI).
* **Layout:**

```
fw/
  stock/         generated: stock.h (functions, RAM variables, constants from out/analysis), periph.h (registers from the
                 nRF54H20 radio-core SVD), stock.ld (PROVIDE(stock_tick_op = 0x0E07CC84); ...)
  core/          ext.h (the extension-point ABI: section 4.3), hook.h (HOOK_BL / HOOK_VECTOR / HOOK_WORD macros: each emits a
                 record into a .hooks section: site, kind, expected old bytes, target symbol)
  services/      s_read.c, s_edge.c, s_time.c, s_cmd.c ... (one file per service, one header per extension point)
  features/      eager_wake.c, frame_phase.c ... (clients: only ext points and service APIs, never stock sites directly)
```

* **Build:** compile each file -> objects -> the composer reads sections and `.hooks` records, places code with the existing placer (caves,
  tail, the extension region), allocates `.bss` from S-RAM, links with lld and a generated script, then applies hooks exactly as today
  (old bytes verified). No compiler plugin is needed: hook records are plain data in the object.
* **Verification does not change:** the Unicorn checks, models, ledger and lifecycle harness run on the linked bytes, as now. Mutations
  become compile-time switches (`-DMUT_NOEVT`) instead of string edits, and each one builds a real variant.
* **Migration:** existing assembly modules stay as they are (hardware-proven); a module is rewritten in C only when a milestone touches
  it (M1 S-CMD, M2 S-EDGE, M3 S-TIME, M4 S-READ are the first). Hot paths are compared instruction for instruction against the assembly
  version in the ledger before the switch.
* **Blocked on:** running the compiler in the agent's container needs a permission rule for `.tools/ziglang/ziglang/zig` (the user's
  call); nothing else.
