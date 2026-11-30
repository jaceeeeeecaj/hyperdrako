# 34. A privileged debug channel over USB / the receiver (to outlive the SWD wires of plan/33)

Goal: what SWD gives (reading anything, watch / break, crash records, bootloader entry) over the existing vendor command channel,
wired and through the receiver, so the test pads can be closed again. Everything that has to run at start-up is proven over SWD
first (CLAUDE.md brick rule), with `dfu2` / the button combo as the way back.

| Step | What | Runs | State |
|---|---|---|---|
| 1 | `peek`: GET 0x96 length 13 'D', up to 3 words per request, bus faults ignored (FAULTMASK + CCR.BFHFNMIGN), secure MRAM refused; `work/ko1_dbg.py` peek / snap / diff | protocol thread, on request | built, emulator-tested |
| 2 | crash -> bootloader: a fault handler that saves registers to retained RAM and enters the bootloader itself (magic + software reset: the selector honours it after a software reset, plan/33) | at any fault, boot included | to prove over SWD (a planted fault) |
| 3 | `watch` / `break`: the core's comparators routed to a debug-monitor handler that logs PC, caller, arguments, cycle count to a ring | when a comparator hits, boot included | to prove over SWD (DEMCR.MON_EN allowed?) |
| 4 | `poke` behind an unlock; `reset` / `bl` | on request | later |

Step 1's snapshot (`ko1_dbg.py snap`): IRQ levels and enables of the interrupts in plan/32's table, the five timers' set-up,
DPPIC020's channels, the DPPI links of TIMER020/021/130 and RADIO, the reset reason, the retained words, VTOR. `diff` over
snapshots taken after several boots lists the set-up that differs (compare values apart: they move while the timers run).

The conversion batch of 2026-11-29 (plan/26: wheel, read_disp, boot_mode, ...) ran fine on the user's mouse before the boot
recorder was flashed: the brick was the recorder alone. `src/mouse_build.py` UNPROVEN keeps a way to leave future unproven C
replacements out of source builds until they have run on a device (`KO1_VENDOR_C=1` puts them in).
