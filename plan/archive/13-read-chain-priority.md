# 13. Sensor-read chain at a higher interrupt level (system map R2)

Status (2026-10-31): **built and checked, not flashed, not measured.** `ko1 install mouse --irq-level 3`. Off by default (settings that change behaviour default to proven behaviour).

## Why
The read tick (IRQ 418) and the SPI-end interrupt (IRQ 421) are connected at the lowest hardware level, 7 (`irq_connect(irq, prio, flags)`: level = (prio + 0xB) & 7 unless flags bit 0; read from `0x0E073814`, confirmed by emulating it). A read starts only if the previous
transfer's end interrupt has run: `spi_burst` returns 0 while `@2300aac7` (in flight) is set, and two refusals in a row make `paw_tick_op` call the recovery routine `spi_abort` (TASKS_STOP, up to 100 x 1 us wait, SPIM reset). So an IRQ 421 held up for a whole read period costs reads,
and everything more urgent than 7 can run on top of both: the slot timer (0), radio (1), and the level 4..6 interrupts (EGU020, IRQ 434, USB when wired, five more).

## What it does
The read tick, the SPI-end interrupt **and the button interrupt (IRQ 308)** to level 3: the same level, so they still cannot preempt one another. **The button interrupt is in the set on purpose** (found 2026-10-31, after the first version): in stock the click edge, the read tick and the SPI-end interrupt all run at level 7, so their calls to `send()` (the radio queue, no lock seen inside it) never interleave. Raising only the read chain would have let IRQ 418 / 421 interrupt a `send()` made from the button interrupt, i.e. a corrupted or lost packet exactly when clicking. IRQ 308 being the button interrupt is `H`: its init function loads the button edge-handler pointers (the functions the debounce patch edits). IRQ 418: `mvn r1, #3` becomes `mov.w r1, #0` (in place). IRQ 421: its priority register is shared with the SPIM interrupt-enable write (`movs r1, #4 ... str r1, [spim, #0x304]`), so the call
becomes `bl stub` with an 8-byte stub (`movs r1, #0 ; b.w irq_connect`) at the first free word behind the image end, inside the first 800 bytes of the tail. Tool: `out/irq_level_patch.py spec|check` (levels 3..6), `ko1.build_irq_variant`, `tests/test_ko1.py::test_irq_level_patch_*`.

## Why level 3 and not lower (`V`)
The kernel's irq_lock raises BASEPRI to `0x60` (hardware level 3; 113 of 118 `msr basepri_max` sites in the image use it; the rest are 0x20/0x30/0 sections). Level >= 3 stays masked by it exactly like level 7 does today. A level below 3 would not be masked,
and these interrupts call kernel services (k_sem_give, k_msgq_put): refused by the tool. The independent check emulates the real `irq_connect` at the real call sites: stock writes NVIC priority byte `0xE0` for both IRQs, the variant `0x60`.

## Static evidence (FWIR, `H` for what it means)
`python3 work/fwir_analyze.py diff --ir out/ir/mouse_click.fwir out/ir/mouse_click_q3.fwir`: the contexts that can run on top of the chain drop from 9 to 2 (every level 4/5 interrupt leaves; the radio and slot-timer ISRs stay), worst-case interference 6953 -> 5290 instructions (-24 %).
Static counts are upper bounds, not time. The handlers behind the software ISR table (flash `0x0E08A6A0`, 471 `{arg, isr}` pairs, index = IRQ; `swisr` line in `work/fwir_symbols_mouse.txt`) are now analysed roots: 96 -> `0x0E0778F0`, 109 -> `0x0E078E74`, 386 -> `0x0E0799C0`, 420 -> `0x0E07919C`, 454 -> `0x0E085360`, 105 -> `0x0E078C58` (also the vector for 308).

## How to evaluate (needs the hardware; the user does it)
A/B on the main build: `ko1 install mouse` (plain) vs `ko1 install mouse --irq-level 3`, then `ko1 e2e compare` (late %, p99, stalls) over several minutes of real use at the usual polling rate. Expect a small tail effect, not a mean change. The LAT diagnostic build cannot take the stub (4 free tail bytes).
If the tail shrinks, `ko1 cfg set lock-lead` can follow (system map R1).

## Shared state and what is still open
Global variables touched by the sensor chain's application code (76) against those of each level 4/5 handler: EGU020, 96, 109, 386, 420, 454 share none. IRQ 434 shares five: `@2300a83c` and `@23009e9c` (read-write) are the kernel's interrupt-exit bookkeeping
(`f0e073844`, `f0e072d28`: called by the read-timer, SPI-end and IRQ 434 interrupts alike, built for nesting) and three are read-only (`V` for the sets, `H` for the reading of the two as kernel state). **Not covered (`U`):** state reached through pointers (object fields), timing assumptions inside those handlers,
and what IRQ 105 / 308 (same function) and 434 actually drive. Undo: `ko1 install mouse` without the flag.
