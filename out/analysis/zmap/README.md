# Stock firmware remap: quick status (2026-11-24)

The goal is to name every function in the two stock radio-core images. Each one is either Zephyr / Nordic code, which has source, or
the vendor's own code, which has to be read from the binary. That tells us what we must own (plan/24 step 0) and where stock is slow.
The full write-up is in `../zephyr_map.md`.

## What the images are
- Both are unmodified **nRF Connect SDK v3.1.0** on **Zephyr `ncs-v3.1.0`**, built with **GCC 12.2 (Zephyr SDK 0.17.1)**, according to
  their boot banners.
- **The radio protocol is the vendor's own.** It is not ESB and not Gazell: neither matched anything. The slot grid, ACKs, resends, the
  `0xAA` grid correction and hopping are all vendor code.

## Coverage
| Image | Functions | Named | Exact / near / anchored / similar | Vendor (unnamed) | Vendor already decoded in notes |
|---|---|---|---|---|---|
| mouse  | 1010 | 403 (41 KB) | 155 / 177 / 61 / 10 | 607 (107 KB) | 149 fn, 67 KB |
| dongle |  725 | 379 (37 KB) | 140 / 171 / 59 / 9  | 346 (55 KB)  | 74 fn, 34 KB  |

Checks: names landed where the notes had already decoded the code by hand: `usbd_thread` 0x0E075028, `nrfx_gpiote_init_check`
0x0E078AEC, `arm_irq_priority_set` 0x0E073814, and the GPIOTE allocator between the nrfx_gpiote functions.

## What it showed
- **Mouse, sensor to radio frame:** vendor code end to end. Zephyr only appears in the interrupt exit (about 13 instructions each), one
  `k_sem_give` and `nrf_gpio_pin_set`. The cost is in the vendor's structure, for example memcpy taking 76 of the frame build's 299
  instructions.
- **Dongle, radio to USB:** the vendor's radio interrupt (311) plus a dispatcher thread (151). The real cost is *between* stages: three
  thread hops (radio interrupt to ring, to dispatcher, to protocol thread, to USB thread), each a kernel hand-off plus a context switch.
- **Copies:** a 7-byte frame is memcpy'd once on the mouse and twice on the dongle, using picolibc's generic byte-loop memcpy.

## Tools (`work/`, run in the `/root/zref/venv` venv)
| Script | Does |
|---|---|
| `zref_kbuild.sh`, `zref_app/` | reference Zephyr builds for nrf54h20 cpurad (USB HID device_next, SOF, SPI, GPIOTE, timers, ADC, GRTC) |
| `zmatch.py` | finds reference functions in a stock hex. Linking is masked. Passes: exact / near, anchored between named neighbours, similarity; callee check; also matches against static libraries |
| `zmerge.py` | union of several references: best match per address, aliases kept, conflicts dropped |
| `zmap.py` | every function start (bl targets, vector table, RAM code mapped back to flash), named or vendor |
| `zannotate.py` | each function with the repo notes that mention it |
| `zpath.py` | hot-path ledger stages with every instruction attributed to its function |

References used: `kitchen`, `kitchen_sof`, `kitchen2` (linked without gc: poll / reboot / flash / ZMS / CRC), the ESB and Gazell samples
(no match), picolibc and libgcc. The ref tree lives at `/root/zref` (~1 GB, outside the repo; setup in `work/zref_README.md`).

## Outputs (this folder)
`names_<dev>.csv` (matches) · `functions_<dev>.csv` (every function) · `annotated_<dev>.csv` (+ notes) · `path_<dev>.md` (hot paths by function)

## Open
1. Name the rest of the Zephyr code: dwc2 ISR / transfer paths built with the vendor's options (0x0E075D14 is probably
   `udc_dwc2_isr_handler`, held back by the callee check), PM / nrfs, the system timer, settings, IPC.
2. Resource map in named terms for both devices: timers, IRQs and their levels, DPPI / PPIB, RAM ownership (plan/24 step 0).
3. Move the motion path into our C. Mouse: SPI-end handler, frame build / resend, ACK grid correction. Dongle: radio RX + ACK, dispatcher
   motion entry, USB arm / complete, SOF servo. Each goes in behind the stock entry points, with differential tests against stock.
4. Then the whole-chain simulator (plan/24 step 1).
