# 36. The debug channel answered in the USB interrupt (parallel access to a hung mouse, wired)

Goal: peek, "where are you" (a PC sample) and reset / bootloader on a mouse whose threads are stuck, with nothing between the request and the
answer but the USB interrupt. Today (plan/34 step 1) a request goes USB interrupt -> dwc2 thread -> usbd thread -> HID -> the vendor's protocol
thread -> our handler; any of them stuck, or anything below the USB interrupt spinning, and nothing answers.

## Facts (V: read in the image and Zephyr ncs-v3.1.0's udc_dwc2.c, the version the boot banner names)

| | |
|---|---|
| USB interrupt | IRQ 134, vector 150 = `_isr_wrapper` (0x0E073960), software ISR table entry at 0x0E08AAD4 = `udc_dwc2_isr_handler` (0x0E075FE4), arg the device 0x0E0854F0 |
| its priority | `udc_dwc2_irq_enable_func_0` (0x0E080456): `movs r1, #1` at 0x0E08045C -> hardware level 4 (0x80), the sensor reads' level with `--irq-level 4` |
| levels | prio n -> hardware (n + 3) & 7. irq_lock = BASEPRI 0x60, so hardware level 3 (prio 0) is the highest a kernel ISR may have. The radio's IRQ 40 / 44 sit at 0 / 1 (zero-latency style) and stay above |
| DWC2 core | base 0x2F700000 (config + 0x10), `priv` = data(+0x10) + 0xAC, `hibernated` = priv + 0x36A bit 4 (the ISR's own test) |
| mode | **Completer** (GAHBCFG = 0x1, DMAEN 0, read on the mouse 2026-12-01; the reference build's Buffer DMA default is not what the vendor built): EP0 always takes a SETUP; the ISR pops it from the RxFIFO (GRXSTSP status 6) into `priv->setup` (priv + 0x370) and on DOEPINT0.SETUP posts the SETUP event: `k_event_post(&priv->drv_evt, 4)` at **0x0E076502** (`drv_evt` = priv + 0x90) |
| first try | assumed Buffer DMA (SETUP at DOEPDMA0 - 8, EP0 re-armed by the interrupt after 100 ms): on the mouse nothing matched (the vendor's requests were STALLed by usbd), the re-arm pointed an unused DMA register at our buffer, harmless in Completer mode. Replaced |
| SOF | the ISR handles SOF (`CONFIG_UDC_ENABLE_SOF`): an interrupt every 125 us at high speed while the bus is up |
| `_kernel` | 0x2300A828 (PendSV's literal); `_kernel.cpu.current` at + 8 |

## Design (`fw/mouse/usbdbg.c`, `ko1 install mouse --from-source --usb-isr-debug`)

* **Priority:** the USB interrupt to hardware level 3 (`movs r1, #0`). The whole stock ISR runs there (it is a normal kernel ISR at a higher
  level, so no split into a top and a bottom half is needed): above the sensor reads and every thread, below the radio's two levels.
* **ud_vec** (vector 150): records EXC_RETURN, MSP, PSP, then `_isr_wrapper` unchanged (it dispatches by IPSR).
* **ud_setup_post** (the call at 0x0E076502): the SETUP is in `priv->setup`; ours (bmRequestType 0xC0, bRequest 0xD0..0xD3) -> the reply
  written to EP0's TxFIFO (DIEPTSIZ0, DIEPCTL0 EPEna|CNAK, the words at the FIFO window), EP0 OUT armed with CNAK for the status stage, and
  **not posted**: the threads never hear of it. Anything else -> posted as stock does.
* **ud_isr** (wraps the table's `udc_dwc2_isr_handler`), before stock's handler, while a transfer is ours: the status OUT's RxFIFO entries
  (EP0 OUT data of 0 bytes, its done) popped, DOEPINT0 XferCompl / StsPhseRcvd (with the IN NAK cleared, as the driver) and DIEPINT0 XferCompl
  cleared (stock would report "no buffer" errors to usbd for them); the next SETUP ends the claim. Nothing while the driver is hibernated.
* **Requests** (`work/ko1_usbdbg.py`, usbfs, wired): 0xD0 peek (address in wValue / wIndex, up to 15 words, a bad-word mask; the windows of
  plan/34's peek, bus errors ignored at FAULTMASK), 0xD1 where (the interrupted frame's PC / LR / xPSR / r0 / r1 / r12, EXC_RETURN, MSP, PSP,
  BASEPRI, ICSR, `_kernel.cpu.current`, the channel's counters), 0xD2 reset and 0xD3 bootloader (the boot selector's magic): both after the
  reply's IN has completed, 8 SOFs later.

## Covers / does not

Covers: stuck threads (any of the four on the request path, or all), deadlocks, storms of anything at level 4 and below (the sensor reads,
GPIOTE, timers), a protocol thread that never answers. Does not: code holding interrupts off (irq_lock at BASEPRI 0x60, PRIMASK), a hang in
the USB interrupt itself (ours or stock's), the radio's levels 0 / 1 spinning, the receiver path (it goes through the radio code), a hibernated
(suspended) bus. A cost: the stock USB ISR now preempts the sensor reads (before: the same level, no preemption but the same blocking time).

## State

| Step | What | State |
|---|---|---|
| 1 | `fw/mouse/usbdbg.c`, build switch, host tool | done; `tests/test_usbdbg.py`: the C linked alone against a Completer-mode DWC2 model (RxFIFO status / pop / data, TxFIFO): answered at the post and not posted, the status stage and completions hidden, a SETUP behind left to the driver, refusals / length, other requests posted untouched, hibernated, reset / boot after the reply, `where` from a PSP frame |
| 2 | the source build's checks with it | pass (start-up copies, chain simulator) |
| 3 | on the mouse, SWD attached (Teensy `/dev/ttyACM0`, flashed with `/app/teensy_loader_cli --mcu=TEENSY41 -sv` from `tools/teensy`'s `pio run`) | **done 2026-12-01**: enumerates, panel / ko1 / ko1_dbg as before; `where`, `peek` (secure MRAM refused) answer. `ko1_dbg.py crash test 6` (the protocol thread spinning for ever): the vendor channel dead, `where --n 50` 48 of 50 in the spinning thread 0x23008410 at 0x0E0831FC..0x0E0834C8 (the test loop and its clock read), `reset` -> back, crash log clean. `boot` -> the vendor bootloader (373e:b06a), `ko1_flash.py --device mouse --yes exit-bl` -> back |
| 4 | the same on the dongle (its USB interrupt, the receiver's debug view of the mouse stays through the radio) | later |

Brick rule: this changes code that runs before USB has enumerated (the USB interrupt itself and its priority). It has run on one mouse
(step 3); there is still no emulated boot from reset for whole images, so it stays opt-in (`--usb-isr-debug`), not in the default build.
