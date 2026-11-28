# 30 -- A deterministic report path: motion as state, the HID IN endpoint armed on the USB clock (2026-11-28)

**Why.** Chain sync wants each hand-off at a computed place with a stated margin. Measured on the user's dongle (work/dongle_trace.py with the arm
point, 2026-11-28): frame -> IN endpoint armed median 28..29 us at 4 and 8 kHz, but p99 49 us (4 kHz) and **95 us (8 kHz)**, max 113; the host
collects 11..16 us after its SOF; 6.9 % of 8 kHz reports miss a poll (+125 us). Stock's servo keeps reports ~55 us ahead of the poll to cover that
tail. A static shift took 30..34 us off at 4 kHz (`ko1 cfg rxservo on --shift`), but it is tuned, not derived; this plan removes the tail instead.

## Where the tail comes from (V: Zephyr ncs-v3.1.0 drivers/usb/udc/udc_dwc2.c, and the stock dongle's code)

Per report, four contexts:
1. radio interrupt -> EGU -> **message thread**: our rx_dispatch / report_build / report_submit -> `hid_dev_submit_report` (0x0E0BFF3C)
2. -> `udc_dwc2_ep_enqueue`: the buffer queued, `xfer_new` bit, `k_event_post` -> **dwc2 thread**: `dwc2_handle_xfer_next` -> `dwc2_tx_fifo_write`
   (the stock image's 0x0E0B768C: DIEPTSIZ, DIEPCTL |= EPENA | CNAK, then the report into the endpoint's FIFO word by word)
3. the host's IN token at its poll -> USB interrupt: `dwc2_handle_iepint` XFERCOMPL -> `xfer_finished`, `k_event_post` -> dwc2 thread again
   (`dwc2_handle_evt_din`, the buffer dequeued) -> **usbd thread** -> HID class -> our hid_in_complete -> the next report
4. a missed poll = a whole microframe more.
The stock dongle runs the controller in **completer (FIFO) mode** (V: no DIEPDMA write in 0x0E0B768C; its byte-packing FIFO loop at 0x0E0B77FE): an arm is
a few register writes and two FIFO words for an 8-byte report, which an interrupt can do in a few us.

## The design

1. **Radio interrupt -> accumulator.** A received frame adds dx / dy (and the wheel), sets buttons, marks "changed". No queue, no message thread on
   the motion path. Missed polls cost nothing: the next report carries the sum.
2. **Arm on the USB clock.** A compare on the SOF-synced timer (TIMER131, the servo's) fires at T_arm in the microframe (every 1 / 2 / 4 / 8
   microframes for 8 / 4 / 2 / 1 kHz). Its interrupt: if EP1 IN is active (DIEPCTL.USBACTEP), idle (our flag, cleared at XFERCOMPL; DIEPCTL.EPENA
   0), the core not hibernated, and the accumulator changed -> build the report, arm EP1 (DIEPTSIZ, DIEPCTL, FIFO). Deterministic: a fixed few us.
3. **EP1 IN is ours; everything else stays Zephyr's.** Enumeration, EP0 (SET_IDLE, GET_REPORT, descriptors), configuration and endpoint
   activation, reset, suspend / hibernation, the other interfaces. Our hook at the USB interrupt's entry takes EP1 IN's DIEPINT (XFERCOMPL,
   NAK-effective) before `dwc2_handle_iepint` sees DAINT; nothing calls `hid_dev_submit_report` for the mouse interface any more.
4. **T_arm computed, not tuned.** The poll's place is measured from EP1's XFERCOMPL time against the SOF capture (the host's own schedule, per host
   controller); T_arm = poll - (arm duration + margin), the margin a few us because step 2 is fixed-length. Telemetry: poll place, arm-to-poll,
   misses, accumulator merges.
5. **The radio grid servoed to T_arm.** A frame's ADDRESS captured in hardware (DPPI -> timer capture: the earlier `ruler`) + the fixed
   radio-interrupt time must land before T_arm with the same small margin; the servo holds that computed point (replaces stock's band servo).
6. The mouse is unchanged (reads phase-locked to its slots; the slots follow the dongle).

Expected, from today's numbers: the 55..90 us a report now waits after it is armed becomes the margin (a few us) at 4 kHz, and the 8 kHz misses
(6.9 %) go to ~0, at every rate.

## What we still need (the gaps)

| | | |
|---|---|---|
| USB interrupt entry hook | ours to add (the SOF hooks already sit in Zephyr's USB interrupt, fw/dongle hooks.S) | V needed: the entry site |
| Zephyr's private state | `hibernated`, EP1's busy / queue, from `struct udc_dwc2_data` (source) mapped onto the binary's layout | V needed: offsets in the stock image |
| HID report format of the mouse interface, EP 0x81 | from our report_build (fw/motion) and the descriptors | V partly |
| what else uses EP1 | GET_REPORT on EP0 reads the class's state; HID OUT on another endpoint | V needed |
| a register-level model | chain2 models USB as times; it needs DIEPCTL / DIEPTSIZ / FIFO / DIEPINT / DAINT and the host's poll at a phase, to develop step 2..4 without the hardware | to build |

## Order
1. The gaps above (static reading, no flash).
2. chain2's dwc2 EP1 + host poll model; the takeover in C (fw/dongle), behind `--usb-direct`, against it.
3. Hardware with the dongle trace: arm phase, arm-to-poll, misses; then the servo in C (5).

## Status (2026-11-28): built, simulated, checked; first hardware run next

`ko1 install dongle --from-source ... --usb-direct` (fw/dongle/usbdirect.c; drops chainstat). Gaps answered: the USB interrupt wrapped
(udc_dwc2_isr_handler, its software-ISR entry); no hibernation flag needed (the arm is scheduled only from a SOF); the endpoint learned from Zephyr's
first TX start (IN, interrupt, 8-byte packet = the boot-mouse interface, the stock image's descriptors); the other HID interface (ring 4, device at
0x2300296C + 0x5C) stays Zephyr's; IRQ 41's software-ISR entry (table 0x0E0C6C9C) ours; the state at 0x23028600 (stock's RAM layout unchanged:
a .bss of ours moved stock's no-init RAM and broke the simulator and the check), cleared at boot from xtal_start.

Simulator (chain2 with the endpoint at register level): the dongle's processing tail is gone (frame -> host collection p99 - p50 ~1.5 us);
sensor -> host age equal or better at every rate (8 kHz seed 2: 287 -> 172 us mean; 4 kHz p99 327 -> 202). Found on the way: a rate gate counted
from the last arm locks into a late phase (every report one microframe late at 4 kHz, three at 1 kHz): removed, the mouse paces the reports.
The remaining cost is the radio's phase to the arm point (8 kHz seed 1: frames land just after it, a microframe each): step 5, the servo held to
it, is to be built on the hardware's measurements (the simulator's servo model is not faithful with the sof module: the capture in the USB
interrupt is not modelled, and adding it changed the stock path's results).
Checks: dongle_native_check passes against a patched reference without chainstat (usbdirect's own state block masked); tests/test_usbdirect.py.

First hardware run: `ko1 cfg usbdirect` (endpoint learned, on, armed = collected), the dongle trace (events 12 arm, 14 collected, 15 SOF; the
reader's "usbdirect:" lines: the arm's and the poll's place after the SOF interrupt, frame -> collected).

## First hardware run (2026-11-28): one report, then none; fixed

`ko1 cfg usbdirect`: endpoint 1, on, armed 1, collected 0, busy for good: the mouse dead. The arm set `busy` after the FIFO words. The USB
interrupt (Zephyr's priority 1) is above the arm's (IRQ 41, priority 2), and the host polled at once after the arm (at SOF + 118 us). So the
completion was handled before `busy` was set, our check skipped it, and Zephyr's handler took it (no buffer: an error event). Then `busy` was
set and never cleared. The simulator had the two priorities the wrong way round and polled only at a fixed time after the SOF.
Fixed: the arm takes the report, clears DIEPINT, sets `busy`, then writes DIEPTSIZ, DIEPCTL and the FIFO, all with interrupts off, so the USB
interrupt sees the transfer only once it is whole and marked busy. Any XFERCOMPL on our endpoint is ours while the takeover is on. A watchdog
in the SOF branch frees `busy` if the transfer has left the endpoint (EPENA clear) but no completion was seen for 64 SOFs (counted, "lost
completions" in `ko1 cfg usbdirect`). The simulator now has USB above IRQ 41, and `ud_poll_now` polls the instant the FIFO is written;
tests/test_usbdirect.py reproduces the hardware failure on the old code (2 reports delivered) and passes on the fixed one.

## Second hardware run (2026-11-28): "2 fps"; the report path taken from Zephyr entirely

`ko1 cfg usbdirect`: armed 2049, collected 239, lost 1810. Trace: the arm at SOF + 61 (not 118) and no completion seen by us. Two causes:
- TIMER021's clock is 32 MHz: prescaler 0 halved the offset (chainstat uses prescaler 1).
- The host polls a few us after the SOF, while the USB interrupt is still in its SOF pass. Zephyr's handler loops, re-reading its status,
  and took our XFERCOMPL (no buffer: an error event to the stack). Each report then waited for the 8 ms watchdog.
Now nothing of the mouse's report path goes through Zephyr:
- SOF: read by our wrapper of the USB interrupt (GINTSTS & GINTMSK bit 3) before Zephyr's code; the hook inside Zephyr's SOF branch is no
  longer used for it. If a SOF is missed (it came during a Zephyr pass for something else), the arm timer runs on a microframe at a time,
  at most 8 times (no SOFs = suspend: it stops).
- Completion: read from the endpoint at the next arm (EPENA clear; PKTCNT 0 = sent, else counted as lost). The endpoint's interrupt is
  masked in DAINTMSK while ours (re-masked each SOF: Zephyr sets it at a configuration); a latched XFERCOMPL is cleared before Zephyr's handler.
- A Zephyr write to the endpoint while it is ours is refused (-EBUSY: Zephyr returns the buffer with an error, the endpoint not left busy).
Zephyr keeps enumeration, EP0, the other interfaces, reset and suspend. The simulator's stand-in for Zephyr's handler now also takes the
endpoint's XFERCOMPL, as on the hardware; 250 of 250 armed collected, the arm at SOF + 121.

## Arm on arrival, and step 5: the phase loop (2026-11-28)

Arm on arrival (c1f761a), 4 kHz hardware: frame -> endpoint 1.66 us median, p99 3.7, max 4.3; armed = collected (39 808); lost 0; Zephyr
writes refused 0. Left: the wait in the endpoint for the host's poll, set by where the frames land in the microframe, and stock's servo locks
anywhere in a band (shift -50: 112 one run, 91 the next).
The phase loop (usbdirect.c phase_loop, with the servo module): each frame's arrival on TIMER021 against our SOF capture; per 32 frames, the
mean error to the target (default 112 us; the host polls at ~128..133 in this measure) moves stock's shift (TIMER131 CC5 bits 8..15) by 1 us,
deadband +-1, only while stock's servo runs (state 3). It owns the shift: `ko1 cfg rxservo --shift` is overwritten while it is on.
`ko1 cfg usbdirect --phase US|off|default`; status: target, last mean, shift, steps.
