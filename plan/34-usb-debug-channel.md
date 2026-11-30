# 34. A privileged debug channel over USB / the receiver (to outlive the SWD wires of plan/33)

Goal: what SWD gives (reading anything, watch / break, crash records, bootloader entry) over the existing vendor command channel,
wired and through the receiver, so the test pads can be closed again. Everything that has to run at start-up is proven over SWD
first (CLAUDE.md brick rule), with `dfu2` / the button combo as the way back.

| Step | What | Runs | State |
|---|---|---|---|
| 1 | `peek`: GET 0x96 length 13 'D', up to 3 words per request, bus faults ignored (FAULTMASK + CCR.BFHFNMIGN), secure MRAM refused; `work/ko1_dbg.py` peek / snap / diff | protocol thread, on request | built, emulator-tested |
| 2 | crash log: `fw/mouse/fault.c`, every fault -> a record in retained RAM + reset; two in a row each within 5 s of boot -> the bootloader | at any fault, boot included | **done, proven on the device 2026-11-30** (below) |
| 3 | `watch` / `break`: the core's comparators routed to a debug-monitor handler that logs PC, caller, arguments, cycle count to a ring | when a comparator hits, boot included | to prove over SWD (DEMCR.MON_EN allowed?) |
| 4 | `poke` behind an unlock; `reset` / `bl` | on request | later |

Step 1's snapshot (`ko1_dbg.py snap`): IRQ levels and enables of the interrupts in plan/32's table, the five timers' set-up,
DPPIC020's channels, the DPPI links of TIMER020/021/130 and RADIO, the reset reason, the retained words, VTOR. `diff` over
snapshots taken after several boots lists the set-up that differs (compare values apart: they move while the timers run).

The conversion batch of 2026-11-29 (plan/26: wheel, read_disp, boot_mode, ...) ran fine on the user's mouse before the boot
recorder was flashed: the brick was the recorder alone. `src/mouse_build.py` UNPROVEN keeps a way to leave future unproven C
replacements out of source builds until they have run on a device (`KO1_VENDOR_C=1` puts them in).

## Step 2: the crash log (2026-11-30)

`fw/mouse/fault.c`, in every source build (not with module crashlog, which it replaces). Nothing of it runs at start-up or in normal
operation: it is five vector words (3..7: HardFault, MemManage, BusFault, UsageFault, SecureFault, stock: Zephyr's z_arm_fault, whose
end was the halt for ever) and the call in k_sys_fatal_error_handler (0x0E08288C: Zephyr's software fatal errors, k_oops / k_panic /
asserts). Both: interrupts off, MSPLIM off, the MPU off, a private stack (0x2302FE00..0x2302FEFF), every read of the faulting context
range-checked; no call out of the handler. Then a 32-word record at 0x2FC0FE00 (retained RAM; the one before moves to 0x2FC0FE80):
cause, PC, LR, xPSR, r0..r12, frame address, EXC_RETURN, CFSR / HFSR / MMFAR / BFAR / SFSR / SFAR, uptime, a checksum. Then a
software reset (AIRCR, as the firmware's own NVIC_SystemReset).

Boot loop: a fault less than 5 s after boot (uptime: GRTC SYSCOUNTER[5], 1 MHz, measured: back to 0 at every reset of the core) is
"early"; two early faults in a row also write the bootloader magic (0x2FC0FFFC = 0xA55AA55A) before the reset, and the selector starts
the bootloader (plan/33): `ko1` can flash, `ko1_flash.py --yes exit-bl` goes back to the app. A later fault resets the count.

Reader: `work/ko1_dbg.py crash` (the peek), `crash clear`, `crash test N` (the debug channel's 'F': 2 UsageFault, 3 BusFault, 4 wild
stack (PSP below PSPLIM: STKOF, the frame is not stacked: the reader says so), 5 kernel panic through SVC).

Proven on the user's mouse (SWD wires on as the way back, not needed): each of the four tests left a correct record and the mouse came
back by itself; two early faults (1.85 s and 2.19 s after boot) -> the bootloader, both records intact after it and after exit-bl.
Emulator: `fl_record` / the entries through six cases (late, early, early again -> magic, wild frame, software fatal, a counter at 0).

Not covered: a fault inside the handler (lockup: a reset that is not a software reset, so no bootloader), a hang with no fault (a
watchdog would be the next step), the record across a power cut (retained RAM only). A false bootloader entry is possible after an
early fault followed much later by another early one with only crash-free resets in between (the radio <-> wired switch resets): one
`exit-bl` brings it back.
