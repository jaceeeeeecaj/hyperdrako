# 22. Converting the modules to C: what the test conversion showed, and the plan (2026-11-19)

Status: **six modules converted as a test** (eager-wake, path, xtal, anti-slam, click-core, click-irq), selectable per module with
`<module>.impl=c` (default still asm). This file records what the conversion taught and the plan for the rest. Labels as in plan/17.
Precedent and toolchain: plan/21 section 10 (`out/cbuild.py`, clang 18 from `ziglang` 0.13.0 in `.tools/`).

## 1. What was converted, and how it was verified

| Module | C file | Functions in C | Kept in assembly (glue into the middle of stock code) |
|---|---|---|---|
| eager-wake | `fw/features/eager_wake.c` | WEWI, WEWA, WEWV, WERT, WERQ (retime; request on the stock, plock and rlock layouts; crashlog's counters) | direct mode and motion-edge's hooks (diagnosis only) |
| path | `path.c` | WPTH | - |
| xtal | `xtal.c` | WXCO, WXON, WXOF | (with plock: plock's WXCO, assembly) |
| anti-slam | `anti_slam.c` (+ its change path in `click_change.c`) | WLND, WLFT | - |
| click-core | `click_core.c`, `click_change.c` | WCKR (the core: fast / safe filters, release fallbacks, fastguard, the timed press), WPIN | WCLK, WEDG, WDSP, WTSK (each ends by redoing a stock prologue and jumping into the stock function) |
| click-irq | `click_irq.c` | WCIQ, WCIA, WCTQ | - |
| s-cmd | `fw/core/s_cmd.c` | the GET 0x96 dispatcher (M1, on hardware) | - |

Each C module had to pass, in the user's daily selection and in variant selections (safe buttons, relfb, fastguard, pair veto, lifted,
fast-us 0, both safe):
1. **its module checks unchanged** (the reference models in out/modbuild.py and the patch modules);
2. **a differential test against its assembly** (`out/difftest.py`, new): the same random states through both, comparing every peripheral write
   in order, the module RAM, every stock call, the exit (target, r4..r11, sp); 800..1500 trials per function. **Result: 0 differences in every
   function and every selection.** The harness was shown to catch a one-line mutation (WEWV without its INTENCLR) in its first trials;
3. **every mutation**, now a `MUT_*` compile switch (behaviour) or left in Python where it is about hooks or values (nowert, rising, modes,
   window, ticks);
4. **the cost rule** (section 3).

## 2. Insights

### 2.1 The C was not the problem; the module interaction was (found by reading the code for the translation)
* "Retime with the C version skips filtering" (user, 2026-11-19) is not a translation difference: C and assembly eager-wake are identical
  under the differential test. Reading the click core for the translation shows why the user can feel it with both:
* **click-core's filters count read ticks, and eager-wake changes the reads.** WCKR runs from the SPI burst hook (WCLK), i.e. at every read.
  Its fast filter is `r8 = (TPMS * fast_us >> 10) + 2` reads, the release fallback relfbf counts reads, the release filter `(TPMS >> 2) + 1`
  reads. eager-wake request mode runs the tick op from vector 418 for an extra read: one more filter step inside the period. Retime moves the
  read's compare to now: the next step comes early. With idle-ms 4 this happens at almost every press-then-move, i.e. while a filter is
  counting; with filters of 2 reads, one lost step is half the filter.
* Fix (plan/21 S-READ): the click poll belongs to the regular read grid (`read_due`), not to every SPI burst; or the filters count time
  (TIMER021 / S-TIME stamps) instead of reads. Not built yet.

### 2.2 Cost: the compiler is at least as good as the hand-written code
| Path (user's selection) | Assembly | C |
|---|---|---|
| click core, unchanged tick, without anti-slam | 82 instructions | **60** |
| click core, unchanged tick, with anti-slam (pair veto 5 by default) | 82 | **66** |
| eager-wake per read (SPI end / sample rows) | 209 | 209 (after one fix, 2.3d) |
| path per read | - | -1 against the assembly |
| code size, eager-wake (edge / read ISR / per read) | 180 / 72 / 76 bytes | 156 / 64 / 72 |

### 2.3 What a compiler changes in how we must write and check the code
a. **Relative "+0" budgets are the wrong rule for compiled code.** anti-slam's gate ("+0 on an unchanged tick against the selection without
   it") failed by +3..+6 although the C core is 16..22 instructions *cheaper* than the assembly in both builds: without anti-slam the compiler
   computes the filter length lazily, with the pair veto it needs it on the change path and computes it at once. **New rule (in ledger_gate):
   a C build costs no more than the same selection in assembly on every measured path, with the same peripheral accesses; the relative gates
   run on that assembly build, where they were defined.**
b. **Whole-file optimisation leaks across functions.** Code that only one variant has (anti-slam's change path) changed how the hot path
   in the same file compiled. Rule: **variant-dependent cold code goes in its own file** (`click_change.c`), called through a plain extern.
c. **Chained interrupt handlers**: `[[clang::musttail]] return next();` gives the assembly's tail branch with lr and the registers as
   entered (WEWV, WCIQ, WERT, WERQ, WPTH, WXOF, WLND).
d. **Base-relative addressing**: the assembly reaches two RAM words from one base register; the compiler loads two 32-bit constants. An empty
   asm on the base (`__asm__("" : "+r"(st))`) makes it a register value and the addressing base-relative (WEWI: +2 -> +0).
e. **Non-standard register contracts** stay in tiny naked wrappers (WCKR keeps r0..r3 for click-irq's timer ISR, WPIN keeps r0..r3, ip).
f. **Glue that jumps into the middle of a stock function cannot be C** (WEDG, WDSP, WTSK, WCLK: they redo the stock prologue and branch
   behind it). They stay assembly, each a few instructions; the logic they call is C.
g. **-Werror with variants**: labels and helpers a variant does not use need `__attribute__((unused))`; `cold` functions land in
   `.text.unlikely.*`; constant tables in `.rodata.*` (the build places every section, named or not).
h. **The differential test is the acceptance test of a conversion.** The model checks can be loose; two implementations of the same module
   must agree on everything observable. Its normalisations: a stock call followed by the return equals a tail call of it; a function whose
   caller hands it registers (WCIA: r4, r5) is run with them.

### 2.4 Other findings on the way
* The stock profile loader called by WLND takes no arguments (it loads its own r0), so WLND's clobbered r0..r3 on the window-timeout path are
  harmless (checked in the stock code).
* click-irq's WCIQ acts only on its own channels' events: a MOTION edge on the shared GPIOTE interrupt does not reach the click logic.
* eager-wake request mode is broken on wireless in the assembly too (user): not a C issue; open (section 5).

## 3. The cost rule, as built
`ledger_gate`: with any `<module>.impl=c`, the image's rows (work/hotpath_ledger.py) against the same selection with every `.impl` removed:
C total <= assembly total and equal peripheral accesses on every row; then every relative gate on the assembly build. anti-slam's own
per-tick check (AntiSlam.check) applies the same rule: the C core may not cost more than the assembly core on any tick.

## 4. Plan for the remaining modules

### 4.1 Inventory (bytes = generated code, user-relevant selections)
| Module | Code | Kind | Plan |
|---|---|---|---|
| fix-a, fix-b, lod, sds, ce-static, debounce-fixed, fps-fixed | - | data edits in stock code (sensor scripts, constants) | stay as data (nothing to compile) |
| abs, live-delta | - | same-size instruction rewrites inside stock code | stay assembly (they are edits of stock instructions, not code of ours) |
| crashlog | 1556 B: WFLT 442, WCRR 338, WHRT 164, WHNG 612 | logic | **next**: WCRR (command path, easy), WHNG / WHRT (timer ISR, budgets), WFLT (fault handler: exception frame access, naked entry + C body) |
| clicklog | 330 B: WCLG, WCLR | logic | with crashlog (its reader is an S-CMD client) |
| btn-resync | 98 B | logic | small, with click-core |
| plock | 1336 B: WRAD 624, WGET 414, WXCO, WXTL, WPER, WAPL | logic, hardware-proven, hot (radio slot ISR) | after the cost rule has held on the above; its own differential test on the slot-end path |
| rlock | 1620 B | logic | **parked** (broken on hardware since 2026-11-14; plan/21 section 7) |
| pin-poll, eager-busy | 390 / 228 B | logic, experimental / rejected | pin-poll only if it is revived; eager-busy not |
| probe, spaceprobe, motion-edge | 406 / - / 108 B | diagnostics | last, or never (they leave the daily build) |
| s-cmd | done | | |
| dongle modules (rx_*) | | logic in the receiver image | separate plan: same toolchain, a `fw/dongle/` tree, its own stock symbols; first the R-USB service (plan/21 D1) written in C from the start |

### 4.2 Per module, the steps
1. C file in `fw/features/`, one entry per assembly function, every option a -D, every behaviour mutation a `MUT_*`.
2. `<module>.impl=c` in modbuild; hooks and checks unchanged.
3. Checks + mutations + differential test (`out/difftest.py`) in the daily selection and in the variants the module's options allow.
4. The cost rule.
5. Hardware: the daily build with the module in C, a day of normal use; for interrupt / timing modules a `ko1 e2e` and `clicklog compare`
   against the assembly build.
6. Then the default flips to C for that module; the assembly generator stays one release for A/B, then is deleted with its mutations moved.

### 4.3 Order
1. Hardware run of the six converted modules (the daily selection all in C: `--<module>.impl c` for each). **Next step, needs the user.**
2. crashlog + clicklog + btn-resync.
3. plock (if it stays in use; it is the locked read without a second timer).
4. Flip defaults module by module; delete the assembly generators.
5. New code (plan/21 services S-TIME, S-READ, the frame phase, R-USB) is written in C from the start.

### 4.4 Infrastructure still to do
* `ko1 install` needs the toolchain: `ko1_setup` installs `ziglang==0.13.0` into `.tools/` (Linux / Windows / macOS wheels), and a missing
  toolchain is a clear error (today: cbuild's message). The compiler version goes into the build manifest.
* The stock symbols are passed per module as linker symbols from Python; move them into one table (`fw/stock/symbols.py` ->
  generated `stock.ld` + `stock.h`) so a C file names `stock_click_report` once for every module.
* Long -D lists become a generated per-build config header (`build/<module>_cfg.h`), kept with the build for reproducibility.
* CI: every C file compiled in every variant the options allow (the `-Werror` variant failures above were found only by building them).

## 5. Open items found during the conversion
| Item | What | Next |
|---|---|---|
| click filters on eager reads | 2.1 | S-READ `read_due` for the click poll, or time-based filters |
| eager-wake request broken wireless (asm too) | user report | instrument: count WERT extra reads that start an SPI transfer and that end in a decode with motion (eagerstat page) |
| anti-slam pair veto on by default (5 ms) | it is why the C core differs with / without anti-slam | intended? it is the documented default; confirm with the user |

## 6. Target: the sensor and click path owned in C (user, 2026-11-19)

Today every module patches the stock path (read timer ISR -> dispatcher -> PixArt driver tick op and its state machine -> SPI burst -> SPI end
ISR -> decode -> semaphore -> driver thread -> motion callback -> radio queue / USB; buttons: GPIOTE -> stock debounce engine -> report) in
10..15 places, each working around a design it does not own. The direct-mode freeze came from that driver's single-owner assumption.

**Target:** the steady-state path is ours, in C, with one owner each for the sensor read and for the two main buttons. Stock keeps
initialisation and configuration (sensor power-up scripts, DPI / LOD / angle-snap writes, sleep, lift handling); it reaches the sensor
through the same SPI, so our read path shares the bus with a lock instead of contending for it.

**What collapses into plain logic:** eager-wake (a `read_now(eager)` call), path and live-delta (the decode feeds the frame directly),
click-core / click-irq / anti-slam (one button service with time-based filters), the read lock (the read is placed against the slot by its
owner), and sensor-paced reads (the owner reads per sensor frame when it wants to).

**Steps** (each a flash, each with the checks, the differential test where an old path exists, and a hardware run before the next):
1. (built 2026-11-19, waiting on a hardware run) S-READ counters on top of the stock driver: edges, requests, eager reads run, eager bursts, eager decodes, eager decodes with motion,
   regular reads (`eager-wake.stats=on`, `ko1 cfg eagercount`). Finds why request mode fails wireless.
2. S-READ owns the read schedule (regular + eager) and is the only caller of the driver's tick op; eager-wake and the click poll become
   its clients (`read_done(kind)`).
3. S-READ owns the read transaction: our SPI burst, SPI end and decode, feeding the stock motion callback; the tick op is no longer used in
   steady state; stock's configuration accesses take the bus lock.
4. The motion hand-off goes into the radio frame directly (live-delta's role), without the semaphore and the thread hop.
5. The two main buttons end to end: GPIOTE -> time-based filters (S-TIME) -> the report, the stock debounce engine retired for them.

**Risk:** lifecycle (sleep, lift, sensor re-init, DPI changes from the app, wired / wireless, rate changes). The plan/21 lifecycle harness
becomes mandatory from step 3.
