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

## Result (out/analysis/zmap/)
| Image | Functions | Zephyr-named | Vendor | Vendor already discussed in the notes |
|---|---|---|---|---|
| mouse | 989 | 358 (37 KB) | 631 (110 KB, incl. data blocks) | 151 functions, 68 KB |
| dongle | 721 | 354 (35 KB) | 367 (57 KB) | 62 functions, 33 KB |

Independent checks (names landing where the repo had decoded the function by hand): `usbd_thread` = 0x0E075028 (mouse_flow.md's `usbd`
thread entry); `nrfx_gpiote_init_check` = 0x0E078AEC (called before the GPIOTE interrupt's priority set-up); `arm_irq_priority_set` =
0x0E073814 (the priority helper read 2026-11-20); the GPIOTE allocator 0x0E078B30 sits between the named nrfx_gpiote functions
(`nrfx_gpiote_channel_alloc`). A similarity-only name that contradicted the repo (0x0E07BB90 as `z_thread_prio_set`; the notes trace it as
the pend primitive) is what the callee check now rejects.

Files: `names_<dev>.csv` (matched names, how: exact / near / anchored / similar), `functions_<dev>.csv` (every function),
`annotated_<dev>.csv` (every function with the notes that discuss it).

## Next
1. More reference variants for the Zephyr code still unnamed: the dwc2 interrupt / transfer paths with the vendor's options (0x0E075D14 is
   `udc_dwc2_isr_handler` at 79 % mnemonic similarity, held back by the callee check), PM / nrfs, the system timer, settings storage, IPC.
2. The motion path in named terms: which Zephyr and which vendor functions sit between the sensor and the radio frame (mouse), the radio
   frame and the USB poll (dongle), with their cost from the hot-path ledger. The input for the ownership step (plan/24 step 0).
