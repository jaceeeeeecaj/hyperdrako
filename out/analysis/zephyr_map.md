# Zephyr map: which stock code is Zephyr / Nordic, which is the vendor's (plan/24 step 0a, 2026-11-21)

## Provenance (V)
Both radio-core images are unmodified **nRF Connect SDK v3.1.0** (`sdk-nrf` 6c6e5b32496e = the v3.1.0 tag) on **Zephyr `ncs-v3.1.0`**
(`sdk-zephyr` 1612683d4010), built with **GCC 12.2.0 (Zephyr SDK 0.17.1)**: the boot banners (`*** Booting nRF Connect SDK v3.1.0-6c6e5b32496e
***`, `*** Using Zephyr OS v4.1.99-1612683d4010 ***`; the dongle: `ncs-v3.1.0`). So every Zephyr / nrfx / USB function has its source.

**The radio protocol is the vendor's own (V):** Nordic's ESB matched nothing in either image; Gazell's libraries exist only for nRF52 /
nRF5340. The slot grid, ACKs, resends, the `0xAA` grid correction, the hop list are vendor code, to be read from the binary.

## Method
* Reference builds of the same sources and compiler for nrf54h20dk/nrf54h20/cpurad (`work/zref_README.md`): USB device_next HID on the
  radio core's usbhs (high speed, SOF processing on), kernel objects, SPI130, GPIOTE130, TIMER130/131, SAADC, GRTC; logging off as in the
  vendor images. ESB samples with sdk-nrf as a module.
* `work/zmatch.py`: (1) instruction sequences with linking masked (branch targets outside the function, literal loads, movw / movt), exact or
  >= 90 % position-wise; (2) anchored: an unnamed function between two named neighbours against the reference functions between the same two,
  sequence similarity >= 0.75; (3) large functions anywhere, mnemonic similarity >= 0.75 with a long identical run. Passes 2 and 3 require the
  callees to agree (a call to a named function the reference does not make rejects the candidate) and repeat until nothing new.
* `work/zmap.py`: every function (bl targets, vector table), named or vendor. `work/zannotate.py`: each function with the repo notes that
  mention addresses inside it.

## Second pass (2026-11-24): see zmap/README.md for the current numbers
Function starts through pointers and tail calls (`work/zfuncs.py`), references with the vendor's peripherals (`zref_app/ext.overlay`) and
PM / -O2 variants, an ordered pass, and the error rate measured on known builds (`work/zcheck.py`): mouse 538 of 1335 named, dongle 503 of
956. The table and the 0x0E075D14 guess below are the first pass (superseded); the corrections are listed in the README. Resource map in
named terms: `zmap/resources_<dev>.md` (`work/zres.py`).

## Result (first pass, out/analysis/zmap/)
| Image | Functions | Zephyr-named | Vendor | Vendor already discussed in the notes |
|---|---|---|---|---|
| mouse | 1010 | 403 (41 KB) | 607 (107 KB, incl. data blocks) | 149 functions, 67 KB |
| dongle | 725 | 379 (37 KB) | 346 (55 KB) | 74 functions, 34 KB |

References: two Zephyr app builds (USB HID + peripherals; the second linked without dropping unused sections, with poll / reboot / flash /
settings ZMS / CRC), the ESB samples (nothing matched), picolibc and libgcc from the Zephyr SDK (memcpy, memset, the printf core, soft-float),
merged per address (`work/zmerge.py`: the most confident row; aliases kept; conflicting names dropped).

Independent checks (names landing where the repo had decoded the function by hand): `usbd_thread` = 0x0E075028 (mouse_flow.md's `usbd`
thread entry); `nrfx_gpiote_init_check` = 0x0E078AEC (called before the GPIOTE interrupt's priority set-up); `arm_irq_priority_set` =
0x0E073814 (the priority helper read 2026-11-20); the GPIOTE allocator 0x0E078B30 sits between the named nrfx_gpiote functions
(`nrfx_gpiote_channel_alloc`). A similarity-only name that contradicted the repo (0x0E07BB90 as `z_thread_prio_set`; the notes trace it as
the pend primitive) is what the callee check now rejects.

Files: `names_<dev>.csv` (matched names, how: exact / near / anchored / similar), `functions_<dev>.csv` (every function),
`annotated_<dev>.csv` (every function with the notes that discuss it).

## The hot paths in named terms (`out/analysis/zmap/path_<dev>.md`, `work/zpath.py`)
The hot-path ledger's stages run in the emulator with every instruction attributed to its function:

* **Mouse, sensor -> radio frame: vendor code end to end.** Read interrupt 143 instructions (vendor: the sensor driver's tick op, the read
  dispatcher, the wheel decoder, the SPI burst start), SPI end 113 (the decode, the chip-select pin), motion send 73 (the motion callback),
  frame build 299 (the slot-end handler 134, **memcpy 76** copying the frame, the frame builder 65), resend 130, button edge 129. Zephyr's
  share is the interrupt exit (`_arch_isr_direct_pm` + `z_arm_exc_exit`, 13 per interrupt), `nrf_gpio_pin_set` (9) and one `k_sem_give`.
  So on the mouse, Zephyr is not where the time goes; the vendor's own code and its structure are.
* **Dongle, radio -> USB:** the radio interrupt 311 (vendor handler 213, **memcpy 68**, the ACK builder 19), the dispatcher 151 in a thread
  (vendor, **memcpy 34**). Zephyr's cost here is not in these stages but **between** them: the frame crosses three thread hops (radio
  interrupt -> ring -> dispatcher thread -> protocol thread -> USB thread, `dongle_flow.md`), each a kernel hand-off plus a context switch and
  a scheduling wait the ledger's per-stage runs do not include; `chainstat`'s rx_to_sub / sub_to_arm measure them on the hardware.
* Copies: the frame is memcpy'd in the mouse's frame build (76) and twice in the dongle (68 + 34) for a 7-byte payload; the per-call cost
  is picolibc's generic memcpy (byte loop for small unaligned copies).

## Next
The open list is kept in `zmap/README.md`.
