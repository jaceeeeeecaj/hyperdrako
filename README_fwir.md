# FWIR: a dense intermediate representation of the firmware flow

`work/fwir.py` lifts a firmware image (mouse / dongle radio core) into a text IR that serves both high-level questions (who runs, in what context, what talks to what) and low-level ones (which instruction touches which register). It is static: it says what the code does, not what the program does at runtime.

```
python3 work/fwir.py build official-firmware/54H_mouse_Cpurad_App_v01.09.02.05.hex -o out/ir/mouse_stock.fwir --symbols work/fwir_symbols_mouse.txt
python3 work/fwir.py flow rdtimer_isr --depth 4 --ir out/ir/mouse_stock.fwir     # call tree, each node with its own reads/writes
python3 work/fwir.py path paw_poll_done send --ir ...                            # shortest static call chain
python3 work/fwir.py touch sem_poll_done --ir ...                                # who reads / writes / passes this variable or register
python3 work/fwir.py fn irq421 --ir ...                                          # blocks, successors, effects, callers, held-by
python3 work/fwir.py asm irq421 --image ...hex --symbols ...                     # instruction listing, each line annotated with its effect
python3 work/fwir.py roots|links|ctx F|stats --ir ...
```
`--image X.hex` in place of `--ir` lifts in memory first (2.5 s stock, 4.5 s patched). Patched images lift too (`patched_*.hex`).

## What is in the IR
One JSON line per function: `f` entry, `sz`, `c` execution contexts (the roots that reach it), `h` data words holding its address, `b` blocks `[addr, len, terminator, successors, ops]`. Ops are short strings in program order:

| op | meaning |
|---|---|
| `r ADDR` / `w ADDR[=VAL]` | load / store; `ADDR` is `NAME+off`, `[expr]+off` (through a pointer) or `aN+off` (through an argument); `.b`/`.h` for 8/16 bit |
| `call T(args)` / `tail T` | direct or resolved indirect call / jump; args are constants, `aN`, or `frame{+off:value}` for a struct on the stack |
| `icall EXPR` / `itail EXPR` | indirect and not resolved |
| `fp T` | a function address is materialised (callback registration) |
| `x ...` | barriers, wfi, cpsid/cpsie, msr/mrs (`basepri`), ldrex/strex, svc |

How values are resolved: forward dataflow over each function's blocks (join keeps a value only when all paths agree) with constants from literal pools and movw/movt, pointer chains (`[[0x23009d28]+0x40]`), stack slots, and argument fields; r0-r3 and r12 are dropped after a call. The RAM-resident block (`0x0E086AB4` -> `0x23000C58`, length `0x2BCC`) is lifted at its run address, `ldr.w pc` thunks are followed.

## Closing the gaps the static graph normally has
* **Vector table**: every entry that is not the default handler is an interrupt root (`irq421`, `hardfault` ...).
* **`link EXPR TARGET...`** (symbol file): every call through that pointer expression goes there. **`vtable G BASE`**: `[[G]+k]` is the pointer at `BASE+k` in the image (the sensor driver's ops table).
* **Auto-links**: a function stores `[aK+off]` into a global G and a caller passes a stack struct whose slot `off` holds a function pointer -> calls through `[G]` are linked (callback registration). `fwir.py links` lists them as `auto` / `user`.
* **Roots that are not interrupts** (threads) come from the symbol file; the mouse's `k_thread_create` call is not located.

Not resolved: values after calls except r4-r11, anything computed outside mov/movw/movt/add/sub/orr/and/lsl/ldr, calls through pointers that are neither linked nor in a vtable (324 of them in the stock mouse image), runtime state.

## What it found on the first run (stock mouse image)
* **The sensor read is asynchronous.** `paw_tick_op` (read-timer interrupt) calls `spi_burst`, which only programs EasyDMA and starts the transfer (with `basepri` raised) and returns, with no wait loop. The decode op runs from the **SPI end interrupt `irq421`** (vector 437), which clears the end event and calls the decode op through the driver vtable (`+0x44`); the decode gives the semaphore. `out/analysis/mouse_flow.md` had said tick, SPI read and decode all happen "synchronously inside the interrupt"; that was inferred, not read from the code, and is corrected there.
* So the read-to-queue latency contains a **DMA time plus the latency of a second interrupt**. The priority of IRQ 421 (and 418) is not yet known: the NVIC priority writes found are for IRQ 37 (4), 40 (0, the slot timer), 44 (1), 96 (7), 105 (4), 109 (5), 134 (2). Whether the slot timer can delay the decode depends on it.
* The motion callback registration is `paw_register_cbs`; the callbacks are stored by the glue in a stack struct, which the auto-link pass resolved (`[0x2300a864]` -> `spi_abort`, `[0x2300a860]`).

Tests: `python3 tests/test_fwir.py` (11 checks against facts read by hand; includes a cycle check that the SPI start has no wait loop and that the poll thread loop is detected).

## Analysis layer: `work/fwir_analyze.py` (ranked findings, one-page brief)
```
python3 work/fwir_analyze.py brief        --ir out/ir/mouse_stock.fwir [--json]     # ~1.7k tokens: interrupts, threads, top findings per pass, blind spots
python3 work/fwir_analyze.py findings     --ir ... [--kind irq|service|blocking|loop|critical|shared|flash|indirect] [--limit N] [--json]
python3 work/fwir_analyze.py irqs|interference NAME|cost NAME  --ir ...
```
Passes: **irq** (what can preempt the hot roots, using hardware priorities decoded from every `irq_connect` call), **service** (kernel/utility calls on hot paths), **loop** (busy-waits that read a peripheral register or call a blocking function), **critical** (code under a raised `basepri` / `cpsid`), **shared** (RAM variables written by contexts that can preempt each other), **blocking** (an interrupt that can reach a blocking primitive, with every hop's call site so the timeout argument is visible), **indirect** (unresolved calls on hot paths, each a `link` line to add), **flash** (instructions on hot paths that execute from MRAM, not RAM).

How to read the numbers (the honest part):
* All costs are **static upper bounds**: instructions on the longest acyclic path of the resolved call graph, branches not correlated, loops counted once (reported separately). Not time, not frequency. `app` = application code, `svc` = kernel/utility functions (reachable from 6+ concurrent contexts, costed separately so scheduler code does not drown the application path).
* A call the IR could not resolve counts zero, so a path cost is a **lower bound on the missing part** and an upper bound on the branches; the `indirect` pass lists what is missing.
* `hw` priority: `irq_connect` adds `0xB` unless flags bit 0 (zero latency) is set and keeps 3 bits, so priority 4 and -4 with flags 0 are both hardware level 7 (lowest); decoded from the instructions at `0x0E073814`. Equal level cannot preempt. Two connect sites that disagree (IRQ 40) are shown as such.
* `shared` hides variables touched only by contexts that cannot preempt one another, and kernel state touched by every context; it does not know about locks or `basepri` sections around the access, so each hit is "check the protection", not "bug".
* Nothing here says how often a path runs or how long an instruction takes (MRAM wait states at 64 MHz, caches). Take a candidate, then measure with the diagnostic builds.

## Using it from an LLM session
1. `fwir_analyze.py brief --ir out/ir/<image>.fwir` first. It states the blind spots; do not claim more than it does.
2. Pick one finding; drill down with the evidence it prints: `fwir.py fn NAME` (blocks and effects), `asm NAME --image X.hex --symbols FILE` (instructions with resolved effects), `flow NAME --depth 3`, `touch VAR`, `path A B`, `interference NAME`, `cost NAME --json`.
3. Whenever you learn a fact the IR could not (who a pointer is, which thread runs a function, what a variable is), write it into `work/fwir_symbols_mouse.txt` (`fn`, `var`, `link`, `vtable`, `thread`, `isr`, `hot`, `inactive`, `blocking`) and rebuild (3 s): the contexts, costs and findings of everything downstream improve. The symbol file is the long-term memory of the analysis.
4. Treat any claim as a hypothesis until it is checked at the instruction level (`asm`) and, for timing, measured. Two of this tool's own first-run outputs were wrong until checked that way (a function wrongly marked blocking; costs dominated by kernel code).
5. `--json` on `brief` and `findings` gives stable machine-readable output for scripted use.

## What the analysis shows on the stock mouse image (2026-10-31; static, unmeasured)
* **Hardware priorities**: read timer (IRQ 418) and the SPI-end interrupt (IRQ 421) both sit at the **lowest level, 7**, so they cannot preempt each other and everything else can run on top of them: slot timer IRQ 40 (level 0, zero-latency; one other connect site says 7), radio IRQ 44 (1), IRQ 37 and 434 (5). The poll thread (prio 6) sits below all interrupts and below the work queue and button threads.
* **`spi_abort` is an error-recovery routine, not a per-read cost** (first reading of it as a start routine with a busy-wait on every read was wrong; corrected 2026-10-31). `paw_tick_op` calls it only after two consecutive refused starts (`spi_burst` returns 0 while the previous transfer is still in flight, failure counter `@2300bd1f` > 1): TASKS_STOP, then up to 100 x 1 us waiting for STOPPED, then a SPIM reset on timeout. It matters for one reason: a read is lost whenever IRQ 421 is held up for a whole read period.
* **Kernel services dominate the hot chain, not application code**: read-timer interrupt 1104 application instructions vs up to 6479 in services (scheduler / `k_pend` / lock paths); SPI-end interrupt 193 vs up to 920 (the `k_sem_give` that wakes the poll thread, which runs with the interrupt lock raised, about 950 instructions worst case). The `path direct` setting already removes that semaphore round trip; the numbers suggest the rest of the cost sits in the same service calls.
* **MRAM-resident hot code**: 463 of the poll thread's 611 application instructions (`motion_cb` 111, `f0e072608` 86) and 1021 of the read-timer ISR's 1104 run from MRAM; the RAM-resident block holds only the radio side. Candidates for relocation, if instruction fetch at the 64 MHz global clock is a real cost (not measured).
* **`send` (RAM function) is entered from five contexts of different priority** (slot timer, read timer, poll thread, macro thread, radio) and updates shared queue state (`@2300b20a`); no `basepri` section is visible in `send` itself. Worth reading the function for its protection.

Not done: dongle radio / app images, a stock-vs-patched diff, thread entries registered through `k_thread_create`, work items and timers (907 functions have no context because only such pointers reach them).

## More images, comparisons and persistent review (2026-10-31)
```
work/fwir_build_all.sh                                            # every IR in ~15 s: mouse, dongle radio core, dongle app core (stub), patched mouse / dongle if present
python3 work/fwir_analyze.py diff --ir out/ir/mouse_stock.fwir out/ir/mouse_click.fwir      # what a patch changed: functions, hot-root costs, findings new / gone
python3 work/fwir.py twins --from-ir out/ir/mouse_stock.fwir --from-image M.hex --to-ir out/ir/dongle_rad_stock.fwir --to-image D.hex   # byte-identical functions across images
```
Dongle radio core: `fwir.py build ... --ram-block 0x0E0C44BC:0x230007A0:0x3B48 --symbols work/fwir_symbols_dongle_rad.txt` (symbol file from `dongle_flow.md`). `irq_connect` is byte-identical to the mouse's, so the same priority decode applies.

New in the lifter and symbol file:
* **`twins`**: names learned in one image transfer to another by matching code (prefix widened while ambiguous). First run confirmed, independently of the notes, the pairs `usbd`, `usbhs_isr`, `k_pend`, `k_sem_take`, `irq_connect`, `sysworkq` between mouse and dongle, and identified `k_msgq_put` and `k_queue_get` (timeout in r2:r3) in both.
* **`noblock NAME IDX...`**: a call whose listed argument positions are the constant 0 (K_NO_WAIT) cannot block; known-zero arguments are followed through wrappers. **Stack arguments** (5th and 6th, `strd` into the frame) are tracked, so `k_event_wait_all(..., 0xc35, 0x0)` shows its timeout.
* **`triage KIND:WHERE benign|real|open TEXT`**: a reviewed finding keeps its verdict across rebuilds; benign ones are hidden (`findings --all` shows them). Use it for every finding you investigate, so the next session does not repeat it.
* Lifter: a jump to an address below the function's own entry is a tail call (stub entries such as `k_event_wait_all`); call / jump targets reached only through resolved pointers become function starts, so a patch hook that jumps back into the middle of the original function no longer makes that function's cost vanish (it did: the first patched-image diff showed the read-timer ISR dropping from 7583 to 2548 instructions, an artefact).

## Dongle radio core, static (stock image; unmeasured)
* **Hardware priorities** (decoded from `irq_connect`): slot timer IRQ 40 = 0 (one other connect site says 7), radio IRQ 44 = 1, USB IRQ 134 = **4**, EGU receive IRQ 37 = **6**. So the USB interrupt can run on top of the receive interrupt and of everything the receive interrupt calls (dispatcher, queue put, then the message hop to `hid_msg_consumer`). `dongle_flow.md` had this as a hypothesis (with Zephyr numbers 1 and 3); the decoded levels confirm the order.
* **The USB interrupt is large**: up to 2108 application instructions plus about 10400 in 101 kernel/utility calls on its worst path (one utility called 50 times: per-event or per-endpoint processing), all in MRAM. The SOF part of it is a small fraction, but every SOF (8000 per second) and every IN-complete goes through it, at a priority above the receive interrupt. How long the real SOF path is, and how often it collides with a receive, is the measurement to take (the `syncstat` counters or a toggle-pin diagnostic).
* **Review done**: the USB interrupt reaches a `k_event_wait_all` with a 3125-tick timeout, but behind a guard on an argument that the interrupt passes as 0 (read in `f0e0c1124` at `0x0E0C1278`); triaged benign in the symbol file.
* The cooperative threads behave as in the notes: `hid_msg_consumer` (-13) is preempted only by interrupts, `usbd` (-8) cannot run until it blocks.

## What our own patches do to the static picture (mouse main build CLICKRX vs stock; dongle RXABSSOF vs stock)
* **Mouse**: the SPI-end interrupt IRQ 421 grows from 193 to 768 application instructions: the motion callback now runs there (`path direct`), at the lowest hardware level and preemptible by the slot timer and radio. The slot-timer ISR (hardware level 0, which preempts everything) grows from 2077 to 2252: the phase-lock hooks. The read-timer ISR is essentially unchanged (1104 to 1050 application instructions). The debounce timer period changes from 1000 to 32 in four places. These are static counts of the code, not of a configuration: both the direct and the thread path are present in the image.
* **Dongle**: one new 28-byte function in the USB interrupt (captures the SOF timer into CC1, `SOFTIMER+0x44`); `hid_sof_cb` now reads the capture registers `+0x544` / `+0x548` instead of `+0x540`; `rx_dispatcher` gains one call into the tail area (the totals hook). The USB interrupt's worst path grows by 8 instructions.

## System model: one map of the whole pipeline (2026-10-31)
`work/system_facts.py` (curated: domains, stages, timings with their basis, clocks, servo loops, latency budget, constraints, revision candidates) joined with the FWIR images by `work/fwir_system.py` (addresses, hardware priorities and static instruction counts for stock and patched code).
```
python3 work/fwir_system.py text                 # whole system in reading order (out/ir/system_model.txt is a saved copy)
python3 work/fwir_system.py show m_spiend_isr    # one stage / loop (L1..L4) / revision (R1..R10) in full
python3 work/fwir_system.py budget | clocks | revisions | check
python3 work/fwir_system.py html -o map.html     # the visual map (fragment; --standalone for a local file)
```
Every timing carries a basis: V read in code, M measured, D datasheet, H inferred, U unknown. Nothing is upgraded from the notes it was taken from, and the budget leaves unmeasured terms out instead of guessing (air time and ACK handling). Absolute end-to-end latency is not measured anywhere; `ko1 e2e` measures regularity.
When a fact changes (a measurement lands, a hypothesis is settled), edit `system_facts.py`, rebuild, and the text, JSON and map follow. Revision candidates R1..R10 are model estimates, none built or measured. Tests: `tests/test_fwir_system.py`.
R2 (sensor-read interrupts to hardware level 3) is built as `ko1 install mouse --irq-level 3`: `plan/archive/13-read-chain-priority.md`. R3 (phase the dongle's USB submit to the host poll): decoded and simulated, fine servo built (`README_rxfine.md`, `out/analysis/phase_alignment_sim.md`), not flashed: `out/analysis/sof_servo.md`, `usb_poll_signal.md`, `rxlog_build.md`, `usb_submit_phase_design.md`; `work/sof_servo_model.py`, `work/usb_phase_sim.py`, `tests/test_usb_phase.py`, `README_rxlog.md`.
