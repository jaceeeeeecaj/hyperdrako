# What tells the dongle when the host collected a report (deliverable B, 2026-10-31)

Labels: **V** read in the image; **D** `nrf54h20_radiocore.svd` from `zephyrproject-rtos/hal_nordic` (path `nrfx/bsp/stable/mdk/nrf54h/nrf54h20/`; `radio_access.md` recorded this file as not found, it exists); **H** inferred, reason given; **U** unknown. Latencies are unmeasured.

## The USB stack is Zephyr's `udc_dwc2`

USBHS is a wrapper at `0x5F086000` (TASKS_START/STOP, EVENTS_CORE, PUBLISH_CORE, D) around a Synopsys DWC2 core at `0x2F700000` (D). FWIR's `usbhs_isr` is the dwc2 interrupt handler, and the "unnamed" -8 thread at `0x0E0C13DC` is its driver thread, waiting in `k_event_wait` on a word at `priv + 0x90` (V).

**New: `report_submit` does not arm the endpoint.** `dwc2_ep_enqueue` `0x0E0C0A8E` puts the buffer on a list, sets the endpoint bit and posts event bit 1. `dwc2_thread` then calls `dwc2_xfer_next` `0x0E0C0CF4` (at `0x0E0C1682`), which programs the endpoint (V). That is the second thread hop `dongle_flow.md` listed as open. The driver thread is cooperative at -8, like `usbd`; neither runs before the -13 consumer blocks.

```
Radio END (IRQ 44, level 1)
  -> EGU, software (IRQ 37, level 6): queue_put, dispatcher, push_msg
  -> hid_msg_consumer (-13): report built, report_submit if idle
  -> dwc2_thread (-8): endpoint armed            <- the report can be collected from here
  -> host IN token, data, ACK
  -> USB interrupt, level 4: XferCompl
  -> dwc2_thread -> msgq -> usbd (-8): hid_in_complete: next report
```

## Masks

`0x0E0C08E2` writes DIEPMSK = `0x43`, DOEPMSK = `0x0B` (V). In DWC2 terms `0x43` is XferCompl, EPDisbld, INEPNakEff (bit names H, from the DWC2 programming model: the SVD gives register names here; check the field list before relying on a bit). **INTknTXFEmp (bit 4), "IN token with an empty FIFO", is not enabled.**

## Candidates

| # | Signal | Exists | Latency | Jitter risk | Verdict |
|---|---|---|---|---|---|
| 1 | SOF interrupt, GINTSTS bit 3 | V, every microframe | Interrupt entry + branch; the USB interrupt runs at level 4 | Masked by every `irq_lock` (BASEPRI 0x60 masks levels >= 3); radio (1) and slot timer (0) run on top | Best reference; RXABSSOF already captures it. Gives the **microframe**, not the poll |
| 2 | XferCompl, IN branch of the USB interrupt (GINTSTS bit 18), `0x0E0B8170` | V | Interrupt, like 1 | As 1. Only fires when a report was sent; any IN endpoint (bit 18) | **The poll signal.** Timestamps the moment after the host took the data. RXTIMELOG event COLLECT |
| 3 | `hid_in_complete` in `usbd` | V | Two thread hops after 2 | Whatever the cooperative threads are doing, unbounded in principle | What plan/03 proposed. Worse than 2 in every way; RXTIMELOG logs it as DONE to measure the difference |
| 4 | DSTS frame number, `+0x808` bits 8..21 | V | Read at will | None for the count | A counter, no phase. Useful to spot a lost SOF |
| 5 | Hardware capture: `PUBLISH_CORE` -> DPPI -> TIMER131 | D, unused (no write to `+0x180` in the image, V) | None from the CPU | **No SOF event exists**: only EVENTS_CORE, the OR of every unmasked core interrupt. The event is cleared in the ISR (`0x0E0B808A`), so a second cause during a pending one would give no edge (H). Route between the USB domain and TIMER131's DPPIC133 needs a PPIB link, **U** | Possible for SOF with care, not for the poll. Not worth doing before 2 is measured |
| 6 | INTknTXFEmp (unmask DIEPMSK bit 4) | H (DWC2 feature; DIEPMSK exists, D) | Interrupt | Fires on **every** poll with no data: up to 8000 extra interrupts per second at level 4 | The only signal that shows the poll while idle. A real cost; only if 2 proves insufficient |
| 7 | NAK-related, GINTSTS bit 13 is the wrong one | not applicable: the bit 13 hit in the ISR is a reset/enum branch (V) | | | Dropped |

## Answer

* **There is no hardware SOF event** (D). The closest is EVENTS_CORE.
* **The best signal is XferCompl in the USB interrupt**, read against the SOF capture in the same interrupt: `poll phase ~ COLLECT - SOF`, both at level 4, so their common latency cancels in part. Latency and jitter are **U**; RXTIMELOG measures the spread directly.
* A report's own `XferCompl` needs a report: the signal exists only while the mouse moves. That is enough, since a phase only matters while reports flow. After idle the first report has no fresh estimate; the poll position must be remembered. Its stability is **U**.
* XferCompl is the **end** of the packet plus the ACK, some microseconds after the IN token (H: 8 bytes at 480 Mbit/s is under 2 us, plus core latency). The offset is small and constant if the host is regular.

## What this does not answer

* Where in the microframe the host polls: `poll_offset` in the simulation is a placeholder until COLLECT is measured. It decides everything downstream.
* Whether the host polls at the same place each microframe, on this PC and with other traffic on the bus.
* How often the USB interrupt collides with the radio interrupt.
