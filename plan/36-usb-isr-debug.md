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
| mode | Buffer DMA (`CONFIG_UDC_DWC2_DMA=y`, internal DMA): a SETUP lands at DOEPDMA0 - 8, flagged by DOEPINT0 XferCompl + StupPktRcvd |
| EP0 re-arm | done by the dwc2 **thread** (`dwc2_ctrl_feed_dout` posts an event; `dwc2_prep_rx` writes DOEPTSIZ0 / DOEPDMA0 / DOEPCTL0). With that thread stuck EP0 OUT stays disabled and no SETUP reaches the interrupt at all |
| SOF | the ISR handles SOF (`CONFIG_UDC_ENABLE_SOF`): an interrupt every 125 us at high speed while the bus is up |
| `_kernel` | 0x2300A828 (PendSV's literal); `_kernel.cpu.current` at + 8 |

## Design (`fw/mouse/usbdbg.c`, `ko1 install mouse --from-source --usb-isr-debug`)

* **Priority:** the USB interrupt to hardware level 3 (`movs r1, #0`). The whole stock ISR runs there (it is a normal kernel ISR at a higher
  level, so no split into a top and a bottom half is needed): above the sensor reads and every thread, below the radio's two levels.
* **ud_vec** (vector 150): records EXC_RETURN, MSP, PSP, then `_isr_wrapper` unchanged (it dispatches by IPSR).
* **ud_isr** (wraps the table's `udc_dwc2_isr_handler`), before stock's handler:
  * a SETUP that is ours (bmRequestType 0xC0, bRequest 0xD0..0xD3): its DOEPINT0 bits cleared, the reply sent on EP0 IN from our buffer,
    EP0 OUT armed (CNAK) for the status stage; the transfer's later events (SETUP phase done, StsPhseRcvd with the IN NAK cleared as the driver
    does, the status OUT's XferCompl, EP0 IN's XferCompl) are hidden from the driver until the next SETUP, which ends any claim;
  * every SOF: EP0 OUT disabled for 800 frames (100 ms; a healthy driver re-arms within a transfer) -> armed here for a SETUP, without CNAK
    (the driver's own rule: CNAK there can lock the DMA up during a data OUT). A stock SETUP that lands in our buffer is still read by stock
    at DOEPDMA0 - 8;
  * nothing while the driver is hibernated.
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
| 1 | `fw/mouse/usbdbg.c`, build switch, host tool | built; `tests/test_usbdbg.py`: the C linked alone against a DWC2 register model (7 cases: answered and hidden, refusals / length, other requests untouched, the 800-SOF arm, hibernated, reset / boot after the reply, `where` from a PSP frame) |
| 2 | the source build's checks with it (`ko1 install ... --usb-isr-debug --dry-run`) | to run with every build |
| 3 | on the mouse, **with SWD attached** (the hang to test against: `ko1_dbg.py crash test 6`, the protocol thread spinning for ever; `ko1_usbdbg.py where` should show it, `reset` end it) (Teensy, `/dev/ttyACM0`, `tools/teensy`: `pio run -t upload`; `dfu2` is the way back): enumeration, the panel / ko1 as before, `ko1_usbdbg.py where / peek`; then with a thread stuck on purpose (a test command that spins the protocol thread) | not done: start-up path (the USB interrupt runs from enumeration on) |
| 4 | the same on the dongle (its USB interrupt, the receiver's debug view of the mouse stays through the radio) | later |

Brick rule: this changes code that runs before USB has enumerated (the USB interrupt itself and its priority). No emulated boot from reset
exists for whole images yet; until step 3 has run with SWD attached, it is not a normal install.
