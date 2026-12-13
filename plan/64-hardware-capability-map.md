# 64 -- what the hardware lets us do: ownership, routing, register maps (reference, 2026-12-13)

A reference, not a plan: what the nRF54H20 on the KO-ONE mouse lets each side touch, how events and pins route, and every register map we
read or derived (the app-core disassembly, the CTRL-AP, IronSide's boot interface). Labels: V (read on the mouse), N (Nordic's sources),
H (inferred). Tools: `work/hw_survey.py` (step 1 below), `work/swd_dump.py`, the Teensy sketch `tools/teensy/ko1_swdboot` (apregs, apread1,
debugwait, appgo, mramtest, pcadd / pcdel, bootrep, ctrlreset), `out/analysis/hw_survey.json` (raw results).

## 1. Ownership: one read of offset 0 of every global-domain peripheral, per debug port (V, 2026-12-13)

AP1 reads as the radio core (the mouse running), AP0 as the application core (held by DEBUGWAIT). OK = the access is allowed (SPU), FAULT =
not this side's. Offset 0 is TASKS (write-only: no side effect; GPIO: OUT). No access stalled this time (TEMP stalled the bus once earlier,
2026-12-13 morning; now it faults on both ports: IronSide owns it).

| base | peripheral(s) | AP1 (radio) | AP0 (app) | owner |
|---|---|---|---|---|
| `0x5F086000` | USBHS | OK | FAULT | radio |
| `0x5F092000` | MRAMC110 | FAULT | FAULT | neither (secure) |
| `0x5F093000` | MRAMC111 | FAULT | FAULT | neither (secure) |
| `0x5F095000` | EXMIF | FAULT | OK | app |
| `0x5F099000` | SECDOMBELLBOARD | OK | OK | both |
| `0x5F8C2000` | CANPLL | FAULT | OK | app |
| `0x5F8C5000` | OTPC | FAULT | FAULT | neither (secure) |
| `0x5F8C8000` | VPR120 | FAULT | FAULT | neither (secure) |
| `0x5F8D1000` | IPCT120 | OK | OK | both |
| `0x5F8D4000` | VPR121 | FAULT | OK | app |
| `0x5F8D8000` | CAN120 | FAULT | OK | app |
| `0x5F8D9000` | MVDMA120 | FAULT | OK | app |
| `0x5F8DA000` | RAMC122 | FAULT | OK | app |
| `0x5F8E1000` | DPPIC120 | OK | OK | both |
| `0x5F8E2000` | TIMER120 | FAULT | OK | app |
| `0x5F8E3000` | TIMER121 | FAULT | OK | app |
| `0x5F8E4000` | PWM120 | FAULT | OK | app |
| `0x5F8E5000` | SPIS120 | FAULT | OK | app |
| `0x5F8E6000` | SPIM120/UARTE120 | FAULT | OK | app |
| `0x5F8E7000` | SPIM121 | FAULT | OK | app |
| `0x5F908000` | VPR130 | FAULT | OK | app |
| `0x5F921000` | IPCT130 | OK | OK | both |
| `0x5F922000` | DPPIC130 | OK | OK | both |
| `0x5F923000` | PPIB(0x5F923000) | FAULT | FAULT | neither (secure) |
| `0x5F924000` | IRQMAP(0x5F924000) | FAULT | FAULT | neither (secure) |
| `0x5F925000` | PPIB(0x5F925000) | FAULT | FAULT | neither (secure) |
| `0x5F928000` | RTC130 | FAULT | OK | app |
| `0x5F929000` | RTC131 | FAULT | OK | app |
| `0x5F92B000` | WDT131 | FAULT | OK | app |
| `0x5F92C000` | WDT132 | FAULT | OK | app |
| `0x5F92D000` | EGU130 | FAULT | OK | app |
| `0x5F934000` | GPIOTE130 | OK | OK | both |
| `0x5F938000` | P0 | OK | OK | both |
| `0x5F938200` | P1 | OK | OK | both |
| `0x5F938400` | P2 | OK | OK | both |
| `0x5F938C00` | P6 | OK | OK | both |
| `0x5F938E00` | P7 | OK | OK | both |
| `0x5F939200` | P9 | OK | OK | both |
| `0x5F981000` | DPPIC131 | OK | OK | both |
| `0x5F982000` | SAADC | OK | FAULT | radio |
| `0x5F983000` | COMP/LPCOMP | FAULT | OK | app |
| `0x5F984000` | TEMP | FAULT | FAULT | neither (secure) |
| `0x5F985000` | NFCT | FAULT | OK | app |
| `0x5F991000` | DPPIC132 | OK | OK | both |
| `0x5F992000` | TDM130 | FAULT | OK | app |
| `0x5F993000` | PDM | FAULT | OK | app |
| `0x5F994000` | QDEC130 | FAULT | OK | app |
| `0x5F995000` | QDEC131 | FAULT | OK | app |
| `0x5F997000` | TDM131 | FAULT | OK | app |
| `0x5F99C000` | GRTC | OK | OK | both |
| `0x5F99D000` | PPIB(0x5F99D000) | FAULT | FAULT | neither (secure) |
| `0x5F9A1000` | DPPIC133 | OK | OK | both |
| `0x5F9A2000` | TIMER130 | OK | FAULT | radio |
| `0x5F9A3000` | TIMER131 | FAULT | OK | app |
| `0x5F9A4000` | PWM130 | OK | FAULT | radio |
| `0x5F9A5000` | SPIM130/SPIS130/TWIM130/TWIS130/UARTE130 | OK | FAULT | radio |
| `0x5F9A6000` | SPIM131/SPIS131/TWIM131/TWIS131/UARTE131 | FAULT | OK | app |
| `0x5F9B1000` | DPPIC134 | OK | OK | both |
| `0x5F9B2000` | TIMER132 | OK | FAULT | radio |
| `0x5F9B3000` | TIMER133 | FAULT | OK | app |
| `0x5F9B4000` | PWM131 | FAULT | OK | app |
| `0x5F9B5000` | SPIM132/SPIS132/TWIM132/TWIS132/UARTE132 | FAULT | OK | app |
| `0x5F9B6000` | SPIM133/SPIS133/TWIM133/TWIS133/UARTE133 | FAULT | OK | app |
| `0x5F9BD000` | PPIB(0x5F9BD000) | FAULT | FAULT | neither (secure) |
| `0x5F9C1000` | DPPIC135 | OK | OK | both |
| `0x5F9C2000` | TIMER134 | FAULT | OK | app |
| `0x5F9C3000` | TIMER135 | FAULT | OK | app |
| `0x5F9C4000` | PWM132 | FAULT | OK | app |
| `0x5F9C5000` | SPIM134/SPIS134/TWIM134/TWIS134/UARTE134 | FAULT | OK | app |
| `0x5F9C6000` | SPIM135/SPIS135/TWIM135/TWIS135/UARTE135 | OK | FAULT | radio |
| `0x5F9D1000` | DPPIC136 | OK | OK | both |
| `0x5F9D2000` | TIMER136 | FAULT | OK | app |
| `0x5F9D3000` | TIMER137 | FAULT | OK | app |
| `0x5F9D4000` | PWM133 | FAULT | OK | app |
| `0x5F9D5000` | SPIM136/SPIS136/TWIM136/TWIS136/UARTE136 | FAULT | OK | app |
| `0x5F9D6000` | SPIM137/SPIS137/TWIM137/TWIS137/UARTE137 | FAULT | OK | app |

Reading: the radio core has TIMER130 / TIMER132, PWM130, SPIM130 (the sensor) and the 0x5F9C6000 serial instance (SPIM/UARTE/TWIM 135),
GRTC, GPIOTE130, all GPIO ports, IPCT120 / 130, USBHS, SAADC, the DPPICs (their registers; channels are owned separately, section 3).
Everything else of the global domain is the app core's by IronSide's default (v21.x: "owner ID APPLICATION by default"); PPIBs, IRQMAP,
IPCMAP (0x5F923000, not in the scan), MRAMC110 / 111, OTPC, VPR120, TEMP: neither (the secure domain's).

## 2. The vendor's PERIPHCONF, decoded (V: 0x0E1FE000, 174 entries + ours at 174)

SPU registers: PERIPH[n] at 0x500 + 4n (the bus's peripheral slot n = base + n x 0x1000); FEATURE at 0x600: IPCT CH[n] 0x600, DPPIC
CH[n] 0x680 / CHG[n] 0x6E0, GPIOTE[0] CH[n] 0x700, GPIO[port] PIN[n] 0x800 + 0x80 x port + 4n (SPU130), GRTC CC[n] 0x800 + 4n (SPU132).
Values: 0x000P01S0 style -- bits 16..19 the owner (3 = radio core, 2 = app core), bit 8 enable / permission, bit 4 secure (H from the
pattern; 0x30130 on PERIPH slots, 0x30110 / 0x30100 on features).

| entries | register(s) | meaning |
|---|---|---|
| 0 | SPU110 PERIPH[6] = 0x30130 | USBHS (0x5F086000) -> radio |
| 1-8 | SPU130 FEATURE.IPCT.CH[0..7] = 0x30110 | IPCT130 channels 0..7 -> radio |
| 9-14 | SPU130 FEATURE.DPPIC.CH[0..5] | DPPIC130 channels 0..5 -> radio (1, 4, 5 with bit 4) |
| 15-22 | SPU130 FEATURE.GPIOTE[0].CH[0..7] | GPIOTE130 channels 0..7 -> radio |
| 23-60 | SPU130 FEATURE.GPIO[p].PIN[n] | pins -> radio: P0.0-10, P1.0-7, P1.9, P2.0-11, P6.0-1, P9.1-4 |
| 61-92 | IPCMAP (0x5F923000) CHANNEL[0..15].SOURCE / SINK | inter-core message routing (16 channels) |
| 93-99 | IRQMAP (0x5F924000) IRQ[n].SINK = 0x300 | global IRQs 134, 386, 418, 420, 421 (SPIM130), 434, 454 -> radio core |
| 100-105 | PPIB @0x5F925000 SUBSCRIBE_SEND[11, 27], PUBLISH_RECEIVE[8, 10, 24, 26] | event bridge on bus 130 |
| 106-143 | GPIO PIN_CNF (P0, P1, P2, P6, P9) = 0x2 | reset value, CTRLSEL 0 = GPIO (plan/58 corrected) |
| 144 | SPU131 PERIPH[2] = 0x30130 | SAADC (0x5F982000) -> radio (the battery) |
| 145-147 | SPU132 FEATURE.DPPIC.CH[0, 2, 3] | DPPIC132 channels 0, 2, 3 -> radio |
| 148-159 | SPU132 FEATURE.GRTC.CC[4..15] | GRTC compares 4..6 -> app, 7..15 -> radio |
| 160-162 | PPIB @0x5F99D000 SUBSCRIBE_SEND[0, 2], PUBLISH_RECEIVE[3] | bridge bus 132 <-> 130 |
| 163-165 | SPU133 PERIPH[2, 4, 5] | TIMER130, PWM130, SPIM130 -> radio |
| 166 | SPU134 PERIPH[2] | TIMER132 -> radio |
| 167-169 | SPU134 FEATURE.DPPIC.CH[0, 2, 3] | DPPIC134 channels 0, 2, 3 -> radio |
| 170-172 | PPIB @0x5F9BD000 SUBSCRIBE_SEND[0, 2], PUBLISH_RECEIVE[3] | bridge bus 134 <-> 130 |
| 173 | SPU135 PERIPH[6] | 0x5F9C6000 serial (135) -> radio |
| **174 (ours)** | SPU133 FEATURE.DPPIC.CH[0] = 0x30100 | DPPIC133 channel 0 -> radio (V: CHEN bit 0 settable, bit 1 not) |

PPIB register map (N): TASKS_SEND[n] 0x000, SUBSCRIBE_SEND[n] 0x080, EVENTS_RECEIVE[n] 0x100, PUBLISH_RECEIVE[n] 0x180, OVERFLOW 0x400.
IRQMAP (N, zephyr uicr.h): IRQ[n].SINK at 0x400 + 4n, PROCESSORID bits 8..11. IPCMAP: CHANNEL[n] {SOURCE, SINK} at 0x400 + 8n.

## 3. Event routing the radio core can use today (V / N)

* DPPIC020 (radio domain, 0x53022000): channels 0..4 the radio link's, 5 free (plan/60).
* DPPIC130 channels 0..5, DPPIC132 / 134 channels 0, 2, 3, **DPPIC133 channel 0** (ours): global; 132 / 134 bridged to 130 by the vendor's
  PPIB entries (send 0, 2; receive 3).
* Bus 133 (TIMER130, SPIM130, DPPIC133) has **no bridge**: its events stay on bus 133 (TIMER130 -> SPIM130 works, plan/63 s7; a MOTION
  edge from GPIOTE130 (bus 130) cannot reach TIMER130 without a PPIB entry for bus 133).
* SPIM130 drives P2.07 as its hardware chip select when PSEL.CSN is written with the SPIM **disabled** (plan/63 s9, A / B on the wire);
  the earlier 0x1FF was a write while enabled.

## 4. Register maps found or derived this session

### CTRL-AP (AP4, revision 2, debugger side; N: nrfutil-device 2.24.0's register table, V: BOOTSTATUS at 0x38 decodes)
| offset | register |
|---|---|
| 0x00 | RESET (1: the reset IronSide's boot commands use) |
| 0x04 | ERASEALL |
| 0x08 | ERASEALLSTATUS |
| 0x0C | APPROTECT.STATUS |
| 0x10 / 0x14 | MAILBOX.TXDATA / TXSTATUS (rev 2) |
| 0x18 / 0x1C | ERASEPROTECT.STATUS / DISABLE |
| 0x20 | **MAILBOX.BOOTMODE** (rev 2): bit 7 DEBUGWAIT, 5 SECONDARYMODE, 4 SAFEMODE, **3..1 OPCODE (1 ERASEALL, 2 DEBUGWAIT: write 0x4, never 0x2)**, 0 MODE; retained across resets |
| 0x24..0x2C | mailbox (rev 1 names) |
| 0x30 | 0x16 (22 = nRF54H20 in Nordic's device db) -- unnamed |
| 0x34 | 2 -- unnamed |
| 0x38 | **BOOTSTATUS**: 27..24 BOOTSTAGE (0xC IronSide >= 20), 21..15 SEQNUM (14 = v22.2.0), 14..12 CMDOPCODE, 11..9 CMDERROR, 8 SECONDARYMODE, 7..0 BOOTERROR (0x0A seen for a refused PERIPHCONF entry) |
| 0xFC | IDR (0x22880000) |
CPU side (CTRLAPPERI, N): MAILBOX at 0x400 (RXDATA 0x400, RXSTATUS 0x404, TXDATA 0x480, TXSTATUS 0x484, BOOTMODE 0x488), INFO 0x500, BOOTSTATUS 0x50C.

### IronSide boot report (N: zephyr boot_report.h; V on the mouse)
App core's at 0x2F88FD00 (readable through AP0 only), radio core's at 0x2F88F980: +0x00 magic 0x4D69546F, +0x04 IronSide version
(seqnum, patch, minor, major bytes: 0x1602000E = 22.2.0+14), +0x08 extraversion ("live"), +0x14 recovery version, +0x24 UROT update status,
+0x28 UICR error type (4 for a refused PERIPHCONF entry), +0x2C.. its description (0x68, 0x2, then **the refused entry's index**).

### Debug access points (V)
AP0 application core (AHB-AP, IDR 0x84770001), AP1 radio core, AP2 / AP3 (CSW 0x43000002: other domains, not used), AP4 CTRL-AP.
The app core's CPUCONF.CPUWAIT: 0x5201150C (1 = held; DEBUGWAIT sets it; AP0 write 0 releases). AP0 is usable while the app core is held;
on a running, sleeping app core an AP0 memory access can stall the debug bus until a power cycle.

### The application core's firmware (V: out/analysis/factory/mouse_appcore.dis)
* pm_system_suspend 0x0E030E90, pm_policy_next_state 0x0E034E8E, pm_policy_state_is_available 0x0E031028 (state index 0 = suspend-to-idle,
  substate 2 / 0xFF; index 1 = suspend-to-RAM, substate 0 / 0xFF).
* PM lock counters 0x2F0009D8 / 0x2F0009DC, availability mask 0x2F0000A4 (0x3), forced-state pointer 0x2F0009B0.
* pm_state_set 0x0E031E58: clears LRCCONF010 (0x5201E000) +0x494 bits 0 / 4 and +0x4A4 / +0x4C0 before WFI; MEMCONF +0x500 retention
  (0x0E031DF8). Locking the PM states (counters = 1) did not keep AP0 usable (plan/61 s12).

### The sensor path (V)
* TIMER130 0x5F9A2000 (16 MHz): TASKS_CAPTURE[n] 0x040, EVENTS_COMPARE[n] 0x140, PUBLISH_COMPARE[n] 0x1C0, SHORTS 0x200 (= 1: COMPARE0 ->
  CLEAR), CC[n] 0x540 (CC0 = 4000: 250 us, the read period; CC1 the lock's "now", CC2 the MOTION edge, CC3 onset).
* SPIM130 0x5F9A5000: TASKS_START 0x000, STOP 0x004, SUBSCRIBE_START 0x080, EVENTS_STARTED 0x100, STOPPED 0x104, END 0x108, SHORTS 0x200,
  IFTIMING 0x5AC.. (CSNDUR 0x5B0 = 2), CSNPOL 0x5B8, PSEL 0x600 (SCK P0.02, MOSI P0.10, MISO P0.07, CSN off), DMA RX 0x704 (PTR) / 0x708
  (MAXCNT) / 0x70C (AMOUNT), TX 0x73C / 0x740. Its buffers in global RAM: TX 0x2FC0E800, RX 0x2FC0E814. Its IRQ: 421.
* DPPIC133 0x5F9A1000: CHEN 0x500, CHENSET 0x504, CHENCLR 0x508.
* Chip select P2.07: GPIO P2 0x5F938400 (OUTSET 0x404 up, OUTCLR 0x408 down). GPIO port bases: P0 0x5F938000, P1 +0x200, P2 +0x400,
  P6 +0xC00, P7 +0xE00, P9 0x5F939200; PIN_CNF[n] at +0x80 + 4n, CTRLSEL bits 28..30 (0 GPIO, 1 VPR / GRC, 2 secure domain / PWM / I3C,
  3 serial / HSSPI, 4 radio core / EXMIF, 6 DTB, 7 TND; N: zephyr uicr.h).
* GRTC 0x5F99C000 (the counter the firmware reads at +0x770); GPIOTE130 0x5F934000 (the MOTION edge: IRQ 105 on the radio core).

### MRAM / UICR (V)
UICR 0x0FFF8000 (+0x68: PERIPHCONF enable, +0x6C address 0x0E1FE000, +0x70 max entries 0x200; the rest 0xBD2328A8 = disabled);
PERIPHCONF table 0x0E1FE000 (MRAM_11, plain stores in 16-byte lines, writable through AP0 with the app core held); the store 0x0E1FB000..;
OTA staging 0x0E106000; the app-core image 0x0E030000 (vector 0x2F002B40 ...). Factory backups: out/analysis/factory/ (not committed).

## 5. Pin reach (step 2, V: PSEL.SCK write / read-back on disabled instances through AP0, restored; `hw_survey.py --pins`)

| instance | P0 | P1 | P2 | P6 | P7 | P9 |
|---|---|---|---|---|---|---|
| SPIM131 (bus 133), SPIM132 (134), SPIM134 (135), SPIM136 (136) | yes | yes | yes | yes | yes | yes |
| SPIM120 (bus 122, high speed) | yes | no (port dropped) | no | no | no | no |

Pin ownership (radio / app) made no difference to the register. Write PSEL only with the peripheral disabled (plan/63 s9).

## 6. Pending

* Step 4: IronSide v22.2.0's allow list by experiment (one entry per class, the cook-and-revert loop).
* Decode IRQMAP's other sinks and the IPCMAP channels; the GRTC / IPCT owner bits' exact meaning (bit 4 / bit 8).
