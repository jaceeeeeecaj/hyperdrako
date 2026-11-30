# 33. SWD access and the mouse's boot selector (recovery from a dead-before-USB image)

Found while recovering the mouse bricked by plan/32's boot recorder (2026-11-29 .. 30). All V (read on the device over SWD).

## The radio core's MRAM, as programs

| Address | Program | In the official update file / written by `ko1` |
|---|---|---|
| 0x0E000000..0x0E02FFFF | Nordic secure firmware (IronSide): FAULT on every read | no |
| 0x0E030000 | application core program (SP 0x2F002B40) | no |
| **0x0E048000** | **boot selector** (radio core, SP 0x23002278), runs at every radio-core reset | **no** |
| 0x0E053000 | vendor bootloader `373E:B06A` (its info reply `B0 6A B2 00 05 01 ..`, erase / program) | no |
| 0x0E067000 | the app (`54H_mouse_Cpurad_App_*.hex`, every `ko1` build) | yes |

Dumps (words, by address): `out/analysis/bootsel/mouse_mram_dump.json` (all of the selector, parts of the others).

## The selector's decision (0x0E048990..0x0E048A7E)

1. If `0x5301E4A4` bit 2 (reset reason: software reset) **and** `*(0x2FC0FFFC) == 0xA55AA55A`: clear the word, clear the bit,
   start the bootloader (`0x0E048982: ldr r0, =0x0E053000; bl 0x0E04AB5A`).
   (The 0xB0 command's magic. Written over SWD and followed by an AIRCR reset it was **not** honoured: the reset reason bit
   was not set by that reset. The word itself survives the boot loop's resets.)
2. Else pins 0x27, 0x29, 0x45 (**P1.07, P1.09, P2.05**: buttons 5, 6, 4 = side, side, wheel click) as inputs with pull-up,
   wait 50 ms, read: **all three low -> bootloader**. Verified on the device.
3. Else retained words at `[r4]`: 0x13572468 -> the app; `[r4+8]` 0x5AA55AA5 -> copy an update (0x9F000 bytes in 0x800
   blocks); `[r4+4]` 0xA5A55A5A -> bootloader; then an image check, then the app at 0x0E067000.

## SWD from a Teensy 4.1 (`tools/teensy/ko1_swdboot`)

Pads: TP4 VDD 1.77 V (not connected), TP5 SWDIO (pull-up ~6 k), TP6 GND, TP7 SWCLK (pull-down ~13 k), TP1 reset (pulses
low on every reboot). Levels: SWCLK from a 3.3 V pin through a divider (high 1.3..1.6 V with the chip's pull-down in it);
SWDIO driven only low (1 k) or released, read with the ADC at 0.9 V (a 1N400x diode read path was too marginal).
* DP: DPIDR 0x6BA02477 (ARM SW-DP v2), woken by JTAG -> dormant -> SWD (not by the old JTAG -> SWD sequence).
* AP0 application core, AP1 radio core (AHB-AP, DeviceEn 1), AP2 secure domain and AP3 aux disabled, AP4 Nordic CTRL-AP.
* Retained RAM 0x2FC0F000 is secure-only: the AP's CSW bit 30 must be 0 (secure debug is enabled: DHCSR S_SDE).
* The chip's resets (boot loop: every 875 ms) reset the DP and the AP's CSW: every access reconnects and retries.
* Halting: breakpoints / vector catch set before a reset are lost (pin reset); `dfu2` waits for TP1's release, reconnects,
  halts the core inside the selector's 50 ms button wait, sets PC to 0x0E048982 and resumes: the bootloader starts. Verified.
