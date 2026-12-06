# 48. The receiver: SWD, its boot selector, and a way back without SWD (2026-12-06)

The receiver had no known recovery from an image that dies before USB (CLAUDE.md's brick rule). Now it has two. All V (on the user's
receiver, read over SWD or measured).

## SWD to the receiver (Teensy 4.1, `tools/teensy/ko1_swdboot`)

The same chip and the same wiring as the mouse's (plan/33): DPIDR 0x6BA02477, AP1 = the radio core, retained RAM 0x2FC0F000 secure-only.
SWDIO idles at 1.78 V. TP1 (reset sense) was not on a valid level in the user's wiring: only `why2` / `dfu2` / `bpower` need it, and those
are the mouse's.

The radio core's MRAM, as programs (`probe2 E030000 E200000 800`):

| Address | SP | Program |
|---|---|---|
| 0x0E030000 | 0x2F002880 | application core program (as on the mouse) |
| 0x0E03A800 | 0x2F007B60 | the receiver's application core (the dock screen; `ko1` writes it) |
| **0x0E092800** | 0x230022C0 | **boot selector** (radio core), runs at every radio-core reset |
| **0x0E09D000** | 0x230161C0 | **vendor bootloader** (USB 373E:B06B "KO-ONE DFU") |
| 0x0E0B1000 | 0x23013E80 (stock) | the radio app (`54H_dongle_Cpurad_App_*.hex`, what `ko1` flashes) |

Dumps (words by address, like the mouse's): `out/analysis/bootsel/receiver_mram_dump.json` (the selector and the bootloader, complete).

## The selector's decision (0x0E093382..0x0E0934C8; the mouse's is the same code from 0x0E0488FA)

Reset reason = RESETINFO.RESETREAS.LOCAL (0x5301E4A4): bit 0 WDT0, bit 2 SREQ (software reset), bit 3 LOCKUP (nrfx nrf54h20_types.h).

1. A lockup reset, or a WDT0 reset while 0x2FC0FFF0's upper 24 bits are 0xA55A5A: count in 0x2FC0FFF8's low byte (base 0xA55A5A00);
   the third in a row clears the image's valid flags in a settings area and starts the bootloader. Any other reset sets the count back.
   (The receiver's app clears 0x2FC0FFF8 at start: 0x0E0B20EE.) Not reachable by hand: a fault in Zephyr ends in a halt (receiver) or a
   software reset, not a lockup.
2. A software reset with 0x2FC0FFFC = 0xA55AA55A (the 0xB0 command's magic, `ko1 fw enter-bl`): clear it, start the bootloader.
3. **No button check** (the mouse's selector reads its three buttons here, plan/33).
4. The image's retained flags (0x13572468 app, 0x5AA55AA5 copy an update, 0xA5A55A5A bootloader), the image check, the app.

## Way back 1: SWD -> the bootloader, nothing written to MRAM

`rxbl yes` (the sketch): halt the radio core, write the magic to 0x2FC0FFFC, set PC to the bootloader's own NVIC_SystemReset
(**0x0E09FB10**, byte for byte the mouse's 0x0E053D70; the sketch checks those 24 bytes on the device first) and run: the core resets
itself (a software reset, which an AIRCR write from the debugger is not), the selector starts the bootloader. Proven on the user's healthy
receiver: 006B -> B06B in ~4 s, `ko1 fw --device receiver --yes exit-bl` -> the app, the same image. Works whatever the app does, as long
as SWD connects (it does through the app's boot loop on the mouse, plan/33).

## Way back 2, without SWD: the crash log (fw/dongle/crashlog.c, in every source build)

The mouse's crash log (fw/mouse/fault.c, plan/34) on the receiver: the fault vectors 3..7 (the image's words at 0x0E0B1000; stock copies
0x79C bytes of the table to 0x23000000 and points VTOR there, 0x0E0B5BB8) and k_sys_fatal_error_handler's call at 0x0E0C26C4 (stock:
arch_system_halt, a halt for ever: a receiver that faulted stayed dead until unplugged). Every fault now leaves a record in retained RAM
(0x2FC0FE00, the one before at 0x2FC0FE80) and resets the radio core; **two faults in a row, each within 5 s of boot, write the selector's
magic: the receiver comes up in its bootloader**, where `ko1` flashes it. The private stack is in retained RAM (0x2FC0FD00..0x2FC0FDFF),
not the receiver's RAM (the modules' and the trace's above stock's). Nothing of it runs at start-up or in normal operation.

* Reader / tests: `python3 work/rx_crash.py [clear | test N]` (group 6 cmd 0x7E: page / clear / the mouse's tests 2..6).
* Emulator: `work/rx_crashlog_check.py` (8 cases on a source build of the user's modules: the vectors, a late fault, early on PSP, early
  again -> the magic, a wild stack, a Zephyr fatal error through the moved handler, the records through 0x7E, other commands untouched).
* Hardware (the user's receiver, 2026-12-06): UsageFault, BusFault, a wild stack (recorded as STKOF, frame not stacked), a kernel panic:
  each recorded and the receiver back by itself in ~1 s. Three planted faults ~1 s after each boot: the third came up as B06B, the records
  (#3 early 1, #4 early 2 -> bootloader) intact after exit-bl. 4 kHz after the PLL's warm-up as before (interval std 7.2 / 9.1 us).
* Not covered: a hang with no fault (`test 6`: no watchdog runs on the receiver's radio core), a fault in the handler itself (a lockup:
  the selector's own count of three, way 1 above), a crash before the vector table is copied (stock's own start-up code only).
* `fw/mouse/fault.c`: FL_STACK became a build parameter; the mouse's code is byte-identical (checked).

## Sketch additions (read-only unless named)

`probe2 A B S` (program starts anywhere), `pcs N` (PC samples without halting: DEMCR.TRCENA set and restored), `half N` (SWD clock),
`rxbl yes`. Upload: `/app/teensy_loader_cli --mcu=TEENSY41 -s -w -v tools/teensy/.pio/build/teensy41/firmware.hex` (`pio run` builds;
its upload hung). Over the serial port send lines ending in CR only: a trailing LF reads as "stop" for dump / probe2 / pcs.

## The receiver's ~13 us dispatch stalls: found (2026-12-06, V)

Trace builds now time every frame's dispatch against its CRCOK (TIMER021 CAPTURE[3]) and, past 22 us, record the interrupted thread's stacked
PC / LR and fire the slip trigger with reason 4 (fw/motion/dongle_motion.c late_probe; work/dongle_trace.py events 23..26; the reader now
keeps the ring's full 24-bit arguments). At 8 kHz: CRCOK -> dispatch median 15.2 us, a tail to ~30 us; **all 21 late dispatches had
interrupted the same instruction**, the one after `msr basepri, 0` in Zephyr's arch_swap (0x0E0BC1DC in that build), called from
z_tick_sleep (k_sleep / k_usleep): a thread's sleep holds the interrupt lock (BASEPRI 0x60) through z_add_timeout's timer reprogramming.
The sleepers: stock's USB app loops, k_sleep(63 ticks, ~2 ms) at seven sites, one of 32 ticks; a ~2 ms loop beating against the 125 us
frame grid gives the irregular ~33 ms spacing seen at the host.

NVIC (radio core, read over SWD): IRQ 37 (EGU020, the frame dispatch) 0x60 = exactly the lock's level; 40 0x00, 44 RADIO 0x20, 109 the
system timer (GRTC) 0x80, 134 0x80, 41 usbdirect's timed arm 0xA0, 96 0xA0.

**Not a fix: the dispatch above the lock.** Raised live to 0x40 (SWD `poke E000E424 60604000`) the receiver faulted within seconds: a
BusFault at address 0 in IRQ 109, Zephyr's remove_timeout in sys_clock_announce, the timeout list corrupted (the crash log caught it, the
receiver came back by itself). The EGU's channel-0 callback also puts a message into a stock queue under the lock (0x23001284).
(The "0x40" captures after that ran at 0x60 again: the reset restores the NVIC.)

**At 4 kHz the stalls cost nothing measurable** (60 s of motion, the PLL's own counters): 0.01..0.02 % of reports missed a poll, penalty
0, target 99..100, host interval std 1.1..2.5 us. The margin (5 us of safety) already holds; a late dispatch still makes the same poll.
At 8 kHz a stall can push a report a microframe late, but the host's skipped polls dominate there (plan/48 above; the receiver on the other
xHCI is the test). A fix for 8 kHz if wanted: a wrapper on z_tick_sleep (thread context only) that starts the sleep outside the ~30 us
around the next expected frame while the PLL is locked; not built.
