# 58 -- the chip's global resource assignment (UICR / PERIPHCONF) read over SWD; what a hardware SPI start would take (2026-12-10)

Why: plan/57's best structural lever, the read timer starting the sensor's SPI in hardware (TIMER130 COMPARE -> DPPIC133 -> SPI130 START),
was found impossible in December (chainprobe `dppic133`: CHENSET left CHEN at 0). The user asked how dangerous changing that is. All
reads below are read-only, over the Teensy (radio core's AP1), 2026-12-10, on the user's mouse. Labels V / H / U, N (Nordic docs).

## What is on the chip (V)

* **UICR at 0x0FFF8000 is readable from the radio core's AP.** Word 0: `0x00020000` (format 2.0; N: NCS's latest wants >= 2.2 for its
  own builds). Words 1..25: `0xBD2328A8` each; then `0xFFFFFFFF 0x0E1FE000 0x00000200`; the rest to 0x0FFF81FF `0xBD2328A8`.
  * H: `0xBD2328A8` is IronSide's "disabled" value (not found in public docs: U) and the `FFFFFFFF 0E1FE000 200` triple is
    PERIPHCONF {enabled, address 0x0E1FE000, at most 512 entries}. If so: LOCK, APPROTECT, ERASEPROTECT, PROTECTEDMEM all disabled.
* **PERIPHCONF at 0x0E1FE000** (ordinary MRAM_11, not the UICR's NVR page): 174 (register, value) pairs, then erased words. IronSide SE
  writes them at every boot before the cores start (N). Groups:
  * SPU130 (0x5F920000) features: 60 entries `0x0003011x` / `0x0003010x` (owner field 3 = the radio core, N: Zephyr's owner IDs):
    DPPIC130 channels, groups, IPCT / GPIOTE130 channels and more.
  * PPIB / bridge wiring 0x5F923000 (32), 0x5F924000 (7), 0x5F925000 (6), 0x5F99D000 / 0x5F9BD000 (3 + 3).
  * GPIO 0x5F938000 / 0x5F939000: 38 pins' PIN_CNF = 0x2 (corrected 2026-12-13, plan/63: the reset value, input disconnected, CTRLSEL 0 =
    GPIO; not "control select 2").
  * **SPU133 (0x5F9A0000, the bus of TIMER130 and SPI130): only three PERIPH permissions** (0x508 = TIMER130, 0x510, 0x514 = SPI130,
    owner 3) and **no FEATURE.DPPIC entry**: no DPPIC133 channel is the radio core's. SPU132 and SPU134 (the neighbour buses) do give it
    DPPI channels 0, 2, 3 (`0x5F990680/688/68C`, `0x5F9B0680/688/68C` = `0x00030100`) and their bridges.
* SPU133's own registers fault on read from the radio core (secure only): ownership is visible only through PERIPHCONF.

## What the hardware SPI start would take

Two PERIPHCONF entries in the same format as SPU132's, e.g. `0x5F9A0680 = 0x00030100` (DPPIC133 channel 0 to the radio core), maybe
its group. TIMER130 and SPI130 are on the same bus, so no bridge. Then a reset: IronSide applies the table.

## Danger, honestly

* **What makes it plausible:** the table is plain MRAM at a known address with room for 338 more entries; the UICR appears unlocked
  (LOCK / ERASEPROTECT disabled: H); the radio core already writes MRAM_11 (OTA staging at 0x0E106000, the store at 0x0E1FB000).
* **What makes it dangerous:**
  1. IronSide checks each entry against an allow list "documented with each IronSide SE release" (N); a refused or failed entry aborts
     the configuration and is a boot error: "the secondary firmware" or the application CPU started halted (N). Whether the radio core
     then starts at all is U, and its debug AP "is only usable when the Radio domain has booted" (N). The way back (rewriting the table)
     would then need the application core's AP, or an ERASEALL.
  2. ERASEALL (`nrfutil device recover`) erases the application's MRAM and the UICR, everything after IronSide's recovery firmware
     (N). That is the vendor's app-core image, boot selector, bootloader, settings and factory data: we hold the radio app and the
     app-core update images, a partial dump of the selector and bootloader, not a verified full image of every region (U: what the
     factory data is). After an ERASEALL the mouse would need all of it put back, and the UICR rewritten by us.
  3. The exact SPU FEATURE.DPPIC value semantics (secure bit, lock bit) are inferred from the vendor's own neighbours, not documented.
* **Not dangerous:** every read done here; the address arithmetic (U only in meaning, not in safety).

## If ever attempted (order)

1. A full SWD backup of everything readable: both MRAMs as far as the radio AP reads, the UICR, PERIPHCONF, and, if reachable, the
   app-core AP's view. Verified by reading twice.
2. Find IronSide's allow list for this IronSide version (its version from the boot report / the secure firmware's header).
3. Prove the recovery path first: that the application core's AP can rewrite 0x0E1FE000 while the radio domain is not booted.
4. Only then: one entry, appended (never rewrite the existing 174), on the receiver or a spare device first if one exists.

Store note (plan/54): the mouse's planned store region 0x0E1FB800..0x0E1FD7FF ends 0x800 below PERIPHCONF (0x0E1FE000). Never extend
the store past 0x0E1FDFFF.

## Recovery path, proven parts (2026-12-13, V unless marked; plan/61 s12)

* **IronSide on the mouse: v22.2.0+14** (CTRL-AP BOOTSTATUS 0x0C070000: BOOTSTAGE 0xC, SEQNUM 14 = v22.2.0 in sdk-nrf's
  `abi_compatibility.rst` changelog). Its documented behaviour (N): "enables the CPU in halted mode if ... boot errors occurred ... or the
  DEBUGWAIT boot command was issued" (`ug_nrf54h20_ironside_boot.rst`); since v21.0.1 "the application core is now started in halted
  mode when IronSide SE detects errors in the UICR or BICR ... recovery ... by writing correct values using a debugger". The radio core
  is booted by the app core (CPUCONF service, v21.0.0): with the app core halted the mouse does not enumerate (seen) and AP1 is not usable.
  No UICR.SECONDARY is configured (all BD2328A8), so a boot error falls to the halted app core, not a secondary image (H from the docs).
* **AP0 in that halted state, emulated with DEBUGWAIT** (Teensy `debugwait yes`): MRAM_11 reads and **writes** at the table work,
  plain stores, 16-byte lines, no fault, no WAIT:
  * `mramtest yes`: pattern into the erased gap line 0x0E1FDFF0, read back, back to FFFFFFFF; FFFFFFFF written over the table's
    erased tail line 0x0E1FE800 (same content) without a fault.
  * Persistence: `mramtest set yes` -> full CTRL-AP reset (a second DEBUGWAIT) -> the line still holds the pattern -> `mramtest clr yes`
    -> another reset -> reads FFFFFFFF. Each time `appgo yes` released the app core and the mouse enumerated.
* Left: the real thing once -- a deliberately refused entry (step 4's rehearsal): BOOTSTATUS's BOOTERROR seen, the app core halted,
  the entry reverted through AP0, the mouse back. IronSide v22.2.0's allow list is still not found (N: "documented with each release").
* **The rehearsal, done (2026-12-13 ~12:50, V):** backup first (`mouse_upper_0e08c000.bin`, 0x0E08C000..0x0E200000, sha256 47680e4a..,
  0 unreadable; the PERIPHCONF part equal to the old dump). Then with the Teensy (`ko1_swdboot`): `debugwait yes` -> `pcadd yes` (AP0
  wrote {0x5F9A2510 TIMER130.PRESCALER, 4, FF, FF} at 0x0E1FE570, after the vendor's 174 entries) -> `ctrlreset yes` (no command):
  **BOOTSTATUS 0x0C07000A (BOOTERROR 0x0A), the app core held by IronSide itself (CPUWAIT 1), the mouse off USB**; the app boot report
  (0x2F88FD00, read through AP0) magic 4D69546F, IronSide 22.2.0+14 "live", **uicr_error type 4, description 0x68, 0x2, 0xAE (= 174, the
  refused entry's index)**. Then `pcdel yes` (AP0 wrote the line back to FF) -> `ctrlreset yes`: BOOTSTATUS 0x0C070000 (no error),
  CPUWAIT 0, the mouse enumerated; AP1 reads the table's end unchanged. **The way back from a refused PERIPHCONF entry is proven.**
  TIMER130 registers are not on v22.2.0's allow list (refused). Type 4 / 0x68 / 0x2 not decoded (U: probably "PERIPHCONF", a reason
  code, and a sub-code).
* **The real entry, applied (2026-12-13 ~13:05, V):** `debugwait yes` -> `pcadd dppi yes` (AP0: {0x5F9A0680, 0x00030100} at 0x0E1FE570,
  entry 174: SPU133 FEATURE.DPPIC.CH[0] -> owner 3, the vendor's own value for SPU132 / SPU134) -> `ctrlreset yes`: **accepted**
  (BOOTSTATUS 0x0C070000, BOOTERROR 0), the app core started, the mouse enumerated. Before / after, through AP1 (the radio core's
  view): DPPIC133 (0x5F9A1000) CHENSET bit 0 **ignored before** (CHEN stays 0), **after: CHEN = 1**, CHENCLR clears it; bit 1
  (channel 1, not granted) still ignored. **DPPIC133 channel 0 is the radio core's.** Way back: `debugwait yes` -> `pcdel yes` ->
  `ctrlreset yes` (pcdel takes this entry too).
