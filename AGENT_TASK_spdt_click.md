# AGENT TASK: two-contact (SPDT) click modes, if the hardware allows

You are working on firmware for the **user's own mouse** (CRDRAKO KO-ONE, nRF54H20 radio core image
`54H_mouse_Cpurad_App_v01.09.02.05.hex`). Triage and the other tasks: `AGENT_TASKS_NEXT.md`. The button path
is mapped in `out/analysis/button_path.md`; the debounce work in `AGENT_TASK_click_debounce.md` and
`README_debounce.md`.

## The requests (verbatim)

> Implement sub tick interrupt based clicks (I believe the MCU has a internal timer that can run at 1us) not
> sure double check this

> sub tick interrupt based clicks and speed click-fast = SPDT reverse throw actuation registers as soon as the
> leaf loses contact with the top contact. speed click-safe= spdt standard, requires the leaf to disconnect from
> the top contact and hit the bottom contact before it sends click signal to PC. this should work even with 0
> debounce

What this means:
* **Sub-tick interrupt clicks: half done already.**
  * **Edges (V):** buttons are GPIO edge interrupts with no scan; with press debounce 0 the press is
    reported at the edge, with no tick in between.
  * **Timers (V):** the debounce *timers* (defers, lockouts) are Zephyr timeouts on the 32 µs kernel tick
    (`ceil(ms × 31.25)` ticks). Sub-ms values on that path made the mouse hitch and drop its link on hardware,
    hence today's 1 ms floor.
  * **The 1 µs timer (V):** the MCU does have µs timers. The report timer `0x5F9A2000` counts 1 µs ticks (16 MHz
    prescaled), and the radio timer runs from 32 MHz (`README_latency.md`).
  * **What is left:** time the debounce in hardware instead of kernel ticks. One free hardware timer (or a free
    compare channel of the system timer) raises its own interrupt at the µs deadline, and that interrupt does
    what the work item does today. No kernel timeouts, so it should not hitch the way sub-ms kernel timers did
    (H: the hitch mechanism itself is not proven).
  * **Only needed for non-zero sub-ms debounce.** Safe mode below needs no timer at all.
  * → stage 5.
* **Fast mode:** the switch has a resting contact (top, normally closed, NC) and a pressed contact (bottom,
  normally open, NO). Report the press as soon as the leaf leaves NC.
  * **Release:** report it when the leaf is back on NC (or has left NO). Pick one in the design and document
    the trade-off.
* **Safe mode:** report the press only when the leaf has left NC **and** reached NO; report the release only
  when it has left NO **and** reached NC.
  * This is a set/reset latch: a bounce on one contact cannot produce a second event, because the state only
    changes when the *other* contact closes. No timer is needed, so it works with 0 debounce.
  * It also avoids the sub-ms timer hitches seen on hardware.

Both modes need the NC contact on a GPIO. If it is not wired, this task ends at stage 1 with that answer.

## 0. Hard rules

1. **Never open a device.** Host tools are tested only against `tests/fake_hid.py`.
2. **Label every claim** `V` / `P` / `H` / `U`.
3. **Stock files are not modified.** New behaviour is a setting; `stock` must stay available without reflashing.
4. **RAM** proven unused, every write guarded, `0x2300B867` never written.
5. **No kernel timers below 1 ms** (`FINE_MIN_US` in `out/debounce_patch.py`): sub-ms Zephyr button timers
   made the mouse hitch and drop its link on hardware. The latch needs none; sub-ms timing only through a
   dedicated hardware timer (stage 5).
6. **No GPIO configuration change unless proven safe for sleep and wake** (wake sources are GPIO sense
   settings).

## 1. Leads (H)

* `0x0E068664` reads a pin level through a 10-entry table at `0x0E085B8C` (index checked `≤ 9`). Five
  buttons plus two wheel encoder signals is 7. Left/right NC contacts (2) plus one more input would explain
  10.
* The panel's Speed Click (group 0 cmd `0x1A`, profile `+0x12`/`+0x13`) moves the left/right buttons to
  alternate timer handlers (`0x0E06869A`, `0x0E0686D2`, `0x0E06870A`, `0x0E068742`). What these do
  differently is not mapped; they may already watch a second contact.
* GPIOTE handlers `0x23001058` (falling edge), `0x23001130` (rising edge) and the port sense path
  `0x23001208` dispatch per channel. Their channel → button mapping gives the full input list.

## 2. Work plan (in order; each stage ends with a gate)

### Stage 1: inputs and wiring

* Decode the pin table and every GPIOTE / sense channel: port, pin, pull, polarity, which handler, which
  logical input.
* Map what Speed Click changes exactly (handlers, pins, timers).
* Answer: does each main button have two inputs (NO and NC)? (V from the binary.)
* Write a short hardware check for the human: continuity between switch pins and MCU pads (photos of the PCB
  are enough to start).

**Gate S1:** the input map in `out/analysis/button_path.md`, and a yes/no on NC wiring (V or, if only the
hardware can tell, H with the check).

**Stop here if NC is not wired.** Document that fast/safe modes are impossible on this hardware, and what
Speed Click does instead.

### Stage 2: design (only if NC is wired)

* State machine per button over (NC level, NO level), for both modes; invalid states (both closed, both
  open for long) and what each does.
* Where it runs: in the existing edge handler, no new interrupt, no added work in the radio or sensor path.
* Setting: a per-button or global mode `stock | fast | safe`, saved like the debounce bytes (free bit or byte
  in the saved settings tail at image `0x28A..0x28F`, see `README_debounce.md`; prove any new byte unused).
* Interaction with the existing debounce settings (pre/post/lockouts): define it, simplest first (for
  example, safe mode ignores pre/post).

**Gate S2:** written design, state table, RAM and settings layout.

### Stage 3: build and check

* Extend the button model in `out/debounce_patch.py` (`model()`, the bounce traces) to two contacts:
  * bounce on NC only, bounce on NO only, both
  * a very fast click, partial travel (leaf leaves NC, never reaches NO), held press
* The emulated real code must match the model on every trace, as the debounce checker does today.
* Interrupt-injection timeline (task 2): edges arriving inside the radio interrupt and the work queue.

**Gate S3:** all traces match; `stock` mode identical to stock firmware on all traces.

### Stage 4: tooling and docs

* `ko1 cfg set click-mode stock|fast|safe` (and per button if designed), `get`, shown in `cfg show`.
* `README_debounce.md`: what each mode does, the trade-off (fast: earliest, sensitive to a leaf leaving NC
  without a full press; safe: bounce-proof, needs full travel).

**Gate S4:** tests against `tests/fake_hid.py`; docs updated.

### Stage 5: µs debounce timers in hardware (independent of stages 2–4; runs even if NC is not wired)

* Find a hardware timer instance, or a system-timer compare channel, that nothing in the image uses (V: every
  peripheral base the image touches, every interrupt it enables). Prove its interrupt line is free.
* Find out why sub-ms kernel timers hitched (H: work-queue load at tick rate, or timeout-list churn in the
  kernel). Use the task-2 thread-loop or timeline level if it can show it; otherwise record the hypothesis and
  the hardware test.
* Design: per button, a deadline in µs; the hardware timer interrupt runs the existing timer handler
  `0x23000F3C(btn, level)` path at the deadline, at the same priority the work item has today or with a proven
  hand-off. Debounce codes below 1 ms become allowed again only on this path.
* Checks: the button model at µs resolution (traces at 50, 100, 250, 500 µs); interrupt injection against the
  radio interrupt; the 1 ms floor stays in force for the kernel-timer path.

**Gate S5:** a free timer proven, the design written, the model matches the real code at µs resolution. Ships
as an experimental setting (`ko1 cfg set debounce-timer kernel|hw`), off by default.

## 3. Gates summary (record each in `out/spdt_report.md`)

| Gate | Passed when |
|---|---|
| S1 | input map; NC wiring answered |
| S2 | design |
| S3 | model and real code match on two-contact traces |
| S4 | CLI and docs |
| S5 | hardware µs debounce timer (experimental) |

## 4. Stop conditions

* NC not wired: stop stages 2–4 after S1 (this is a valid result). Stage 5 still runs.
* No free hardware timer or interrupt line can be proven: stop stage 5 and report.
* The NC input exists but is a wake source or is shared with something else: report before changing it.
