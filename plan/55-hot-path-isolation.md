# 55 -- the hot path kept apart from everything else: tiers, code rules, gates, attribution (2026-12-10)

Why this exists. The user, 2026-12-10: from 0.5.2-alpha.6 to beta.4 the mouse and receiver felt worse than alpha.5 ("too much"), and no
one can say which change did it. Between alpha.5 and beta.4 each release carried several changes together, and some of those were changes
to the hot path itself:
* changes to the hot path: the read lock's frequency term (pl_trim, 181a243), the receiver's HRT report path (a16271a), the USB
  interrupt in two passes and the SOF split (583f767), and the radio's keep-alive answer timing (B173, OTA builds);
* tangential features running in contexts that share a level with the hot path, or that can hold it up: the button net, the boot log
  and the reset snapshot from stock's 1.024 ms tick, the extra trace argument on every receiver frame, the OTA flag checks in the radio
  and slot interrupts, and the store's MRAM writes on dev.

alpha.6 changed four of these at once. beta.3 had to throw the receiver back to alpha.5's image, because nothing smaller could be pulled out.
Measurements alone do not prevent this: the jitter from a feature shows up at the host as noise among other noise, weeks later. So this is a
code discipline first and a measurement gate second, in the same spirit as plan/53. Labels V / H / U as elsewhere.

## 1. Tiers: every function belongs to exactly one

| Tier | What | Mouse | Receiver |
|---|---|---|---|
| **H0** hot path | the chain from the event to the host, and anything it waits on | read timer IRQ 418 -> spi_burst -> SPI end IRQ 421 -> paw_decode -> motion_cb -> frame_build; slot timer IRQ 40, radio IRQ 44 (slot_timer, radio_irq, ack_linked); left / right click chain (GPIOTE 105 -> click core -> report) | radio IRQ 44 (rx_window), slot IRQ 40 (slot_next), rx_dispatch, the report path to the endpoint (USB IRQ 134, the HRT IRQ 41 when built), SOF handling, the PLL's per-frame step |
| **H1** hot-level | anything that runs at the same or a higher hardware priority than some H0 piece, so it can delay it (equal levels do not preempt: a level-4 tick holds back a level-4 read) | stock's 1.024 ms tick (0x0E06BFFC, k_timer expiry: its level vs `--irq-level 4` is **U**, to be decoded), GPIOTE for the middle / side buttons, NMI | the EGU receive IRQ 37 (level 6) under USB 134 (level 4) |
| **B** background | threads below the hot threads, the idle loop | settings threads, battery | the keep-alive thread (where the store writes) |
| **X** on demand | runs only when the host asks or on a fault / reset | OTA, bulk, trace dump, crash / boot / reset logs (the writing at the fault or reset itself) | the same, plus the crash log at boot |

**Hot functions are listed in one place:** `src/hotpath.py` (to write: §4.1). It holds the H0 and H1 function names and addresses per device.
Today the list is spread across `HOT_RAM`, the hotpath_ledger rows and fwir's roots. Everything below reads that one list.

**A feature is either a hot-path feature or a tangential one.**
* **Hot-path features** change what H0 does or when it does it: algorithms, radio timing, interrupt levels, queueing.
* **Tangential features** must not: OTA, logs, tracers, the store, stats, debug channels.

The registry (§4.2) says which kind each feature is. That classification is a review item, not a guess made later.

## 2. The rules

**T1. Tangential code adds nothing inside an H0 function except one declared gate.**
* A gate is `HOT_GATE(flag)`: one byte load from RAM, a compare, and a branch marked unlikely.
* The body is a separate `COLD` function: noinline, kept in MRAM, never in the hot RAM block. Nothing is inlined into the H0 function.
* With the feature idle, the cost is the gate alone: at most 3 instructions per site, counted by the ledger.
* No `#ifdef` blocks with real work in them inside H0 bodies, ever.
* Today's offenders: the OTA checks in slot_timer / radio_irq are gates in spirit, but use a long_call through a volatile, inline. The
  receiver's TR(3) argument packing and the phantom trigger sit inside rx_dispatch.

**T2. Tangential code does no work in H1 contexts.**
* An H1 context (today: stock's tick) may only set a flag or bump a counter, then hand the work to a B context.
* In bn_tick: the boot log's uptime write and the reset snapshot (16 ADC loads every 100 ticks) move to a B context. The button net and
  sbtn are input, which makes them hot-path features. They stay, under T3.

**T3. Hot-path features carry a budget and evidence, one at a time.**
* A change to H0 or H1 behaviour (an algorithm, timing, priority, what the radio sends when) ships:
  * behind its own switch;
  * off by default until it has a hardware A/B against the build without it, using the §3 protocol;
  * never in the same release as another hot-path change.
* The release notes give its ledger delta and its A/B result.
* (Broken in alpha.6, where pl_trim, HRT, the reboot log and the stall triggers all shipped together. Also by B173, a radio timing change
  that shipped as part of "OTA".)

**T4. Tangential code never holds the hot path up through a shared resource.** For each resource, the rule and what checks it:
* **Interrupt masking:** no `cpsid` / `basepri` section longer than 2 us in tangential code. Checked by fwir's `critical` pass over the
  registry's tangential functions.
* **MRAM writes and erases:** only when H0 does not fetch from MRAM. That means H0 runs from RAM (`--hot-ram`), proven by fwir's `flash`
  pass showing zero MRAM fetches on H0 paths. Otherwise the writer runs only while the hot path is idle (no link, or motion idle over
  50 ms).
  * Whether an MRAM write stalls code fetch from MRAM is **U** on the 54H20. Until it is measured, assume it does.
  * This applies now to the receiver's store (st_idle) and to OTA staging.
* **Peripherals H0 uses** (the radio, the SPIM, TIMER020, the report timer, GRTC compare channels): untouched by tangential code, except
  bulk mode, which takes the radio over whole and declares it.
* **Busy-waits:** none in H1 or H0. In B, only with a timeout.
* **Queues H0 puts into** (radio queues, msgq): tangential code does not fill them while motion is flowing. Relay and OTA traffic go out
  at idle slots only.

**T5. The radio schedule is H0.** When the mouse answers, which slot carries what, keep-alive timing, ACK handling: any change to these is a
hot-path change under T3, however small and whatever feature it is filed under. (B173 changed when keep-alives go out to speed up the OTA
relay.)

**T6. Isolation is proven mechanically, not argued.**
* For every tangential feature, the H0 functions in a build with it are byte-identical to a build without it (code and the RAM layout of
  H0 data), apart from the declared gate sites.
* The check is `work/hotdiff.py A.hex B.hex --device mouse|dongle`. It disassembles the registry's H0 functions in both images and
  compares them after masking the gate sites. Any other difference fails.
* Moved addresses are a difference too: a cache-line or RAM-placement shift changes timing.

**T7. Instruction budgets, per row, against a baseline.**
* `work/hotpath_ledger.py` counts the instructions each H0 / H1 row executes. Rows to add: stock's tick (bn_tick), and the receiver's
  report path with HRT.
* `out/hotpath_budget.json` holds the baseline (alpha.5's numbers, then each release's) and the allowed growth per row. The allowance is
  0 for tangential features: their gates are listed per site.
* `tests/test_hotpath_budget.py` fails when a row grows past it. Growing the budget is a commit of its own, citing the T3 evidence.

**T8. Every feature can be turned off without changing version.**
* Each tangential feature has a `--no-X` (as `--no-hrt` / `--no-sof-split` / `--no-reset-log` do today), and so does each hot-path feature.
* A "lean" profile (`--lean`: every tangential feature off) always builds. It is the bisect baseline: when something feels off, A/B
  lean against full on the same version first, then halve the feature set. No more bisecting across versions that differ in ten ways.

**T9. Hooks are attributable.**
* Every gate site, wrap and tick hook is written `HOOK(feature, site)`.
* The macro emits a record into a non-loaded section (`.hotreg`: the feature's name, the site's address, its tier).
* `ko1 hotpath IMAGE.hex` lists who hooks H0 / H1 and what each costs (the ledger per feature). A hook without a record fails the build.

**T10. Measurements follow one protocol and say what they cannot see (plan/53 R9).** The ledger counts instructions, not cache, wait states
or preemption. The hardware layer is what the user feels. §3.

## 3. The gate, in layers (each catches what the one before cannot)

1. **Static, every build:**
   * hotdiff for each tangential feature against its `--no-X` twin (T6);
   * fwir `irq`, `critical`, `flash`, `loop` passes over the registry (T4);
   * the `.hotreg` table complete (T9).
2. **Emulated, every build:** the ledger rows against `out/hotpath_budget.json` (T7). For a single image: the ledger against the lean
   build of the same version.
3. **Hardware, for hot-path changes (T3) and before each release:**
   * `work/jitter_ab.py` (interval std / p99, error p99, drift) and `ko1 e2e compare`;
   * full against lean, and with and without the change;
   * same channel, same host port, the mouse on the same pad;
   * at least 3 interleaved runs per build (A B A B A B), so drift over time and the host's state do not decide it;
   * the result written into the release notes with its spread. A difference smaller than the run-to-run spread is "no difference
     seen", not a win.

## 4. Implementation, in order

1. `src/hotpath.py`: the tier table (H0 / H1 functions per device, by symbol and address, stock's and ours), with HOT_RAM, the ledger and
   fwir reading it.
2. The feature registry: each build switch gets a kind (`hot` / `tangential`), its contexts, its hooks and its `--no-X`. It extends the
   existing feature lists in src/mouse_build.py and src/dongle.py.
3. `fw/common/hot.h`: `HOT_GATE`, `COLD`, `HOOK`. Then move today's sites onto them: OTA, PL_CODE, TR(3), the phantom trigger, bn_tick's
   log work to B (T2).
4. `work/hotdiff.py`, then a test that builds twin pairs. A pair takes minutes, so the test runs at release and on demand, not in the
   quick suite.
5. Ledger rows for the tick and the receiver report path. `out/hotpath_budget.json` from alpha.5 and from the current build, and the
   budget test.
6. `--lean` and the missing `--no-X` switches.
7. Decode the hardware level of the k_timer / GRTC interrupt that runs bn_tick (H1 or not, against `--irq-level 4`). Measure whether an
   MRAM write stalls fetches (T4).

## 5. alpha.6 .. beta.4 classified (what to check first)

| Change | Where | Kind | Tier hit | Rules broken | Status in dev |
|---|---|---|---|---|---|
| read lock frequency term pl_trim (181a243) | mouse paw_tick / pl_step | hot | H0 | T3 (shipped with three others) | on in every --pll build: **first suspect for the mouse's feel** |
| HRT report path, IRQ 41 (a16271a) | receiver | hot | H0 | T3 | receiver back to alpha.5 in beta.3; `--no-hrt` |
| USB interrupt in two passes, SOF split (583f767, 341fab3) | receiver | hot | H0 | T3 | SOF split off by default; out of the beta.3 receiver |
| keep-alive answered next slot, B173 (eece7d8) | mouse ack_linked | hot (filed as OTA) | H0 radio schedule | T5 | --ota builds |
| PL_CODE length gate (eece7d8) | mouse ack_linked | hot (a fix) | H0 | T1 (inline) | --ota builds |
| OTA bulk flag in slot / radio IRQs | both | tangential | H0 gate | T1 (long_call, not a declared gate) | --ota builds |
| button net (8a0b9dc), sbtn | mouse bn_tick | hot (input) | H1 tick | T3 | sbtn replaces the net |
| boot log (1038538), reset snapshot (129f5ee) | mouse bn_tick | tangential | H1 tick | T2 | on |
| reboot log wraps, watchdog NMI record | mouse reset paths, NMI | tangential | X (NMI only on a hang) | none known | on |
| TR(3) packing, phantom trigger | receiver rx_dispatch | tangential | H0 | T1 | trace builds |
| crash log | receiver boot, fault | tangential | X | none known | on |
| the store's writer (dev) | receiver keep-alive thread | tangential | B, MRAM writes | T4 (fetch stall U) | on in dev |

The first hardware question, in the §3 protocol: a dev mouse with `--pll`, with and without the frequency term (PL_FMAX 0), against
beta.5. Then lean against full on dev.

## 6. Review checklist (added to plan/53 §2)

* Which tier does each function I touch belong to (src/hotpath.py)? If H0 or H1: is this a hot-path feature with its own switch and
  evidence (T3), or a tangential one using only a gate (T1 / T2)?
* Does it touch the radio schedule (T5), mask interrupts, write MRAM, use an H0 peripheral or fill an H0 queue (T4)?
* hotdiff against the `--no-X` twin clean? Ledger within budget? `.hotreg` entry added?
* Is this the only hot-path change in this release?
