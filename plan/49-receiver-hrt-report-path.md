# 49. The receiver's report path above the kernel's lock (HRT), the endpoint's one owner (2026-12-06)

Why (plan/48): the report path went radio interrupt -> EGU (NVIC 0x60 = Zephyr's irq_lock level) -> a stock queue under the lock ->
rx_dispatch -> ud_put -> the arm. Any locked section (stock's 2 ms k_sleep loops) delayed it ~13 us; raising the EGU above the lock
corrupted Zephyr's timeout list (the stock queue and its callback need the lock). And the endpoint had three writers at three priorities.

## The design (MOD_HRT, on with usbdirect; `KO1_DONGLE_HRT=0` builds the old path)

* **Radio interrupt (0x20)**, a fresh motion frame with the link up and the endpoint ours: decode, abs, the dock's activity count, into
  usbdirect's state (`ud_hrt_frame`), pend IRQ 41. No EGU, no stock queue, no kernel. Other frames: stock's EGU path, unchanged.
* **IRQ 41 (0x40, its own vector `hrt_entry` in the image's table, copied to RAM at start-up like the rest)**: the endpoint's owner, no
  kernel calls, above the lock, below the radio. The arrival arm, then the PLL's frame measure (pl_frame), then the timed arm and the set
  point's probe as before. Endpoint writes stay inside `cpsid i`.
* **Zephyr's own endpoint writes**: `ud_txw` (its TX start, which writes under irq_lock) raises a flag; an arm due meanwhile waits and is
  pended again when Zephyr is done ("held" counter).
* **The wedge** (seen on hardware with HRT, as plan/39's inline arm did; read over SWD while it held: DIEPCTL1 EPENA, DIEPTSIZ1 PKTCNT 1
  XFERSIZE 8, DIEPINT1 INTKNTXFEMP | NAK: armed, FIFO empty, every token NAKed; TX FIFO 1 is 2 words deep; GRSTCTL showed Zephyr's last
  flush, of FIFO 3): (a) no arm while a TX FIFO flush is in progress (the dwc2 rule; bounded wait, "fwait" / "fskip"); (b) a SOF that
  finds the endpoint armed since before the last SOF, no arm since, and an IN token in this microframe that found the FIFO empty, marks it
  stuck: IRQ 41 disables the endpoint the dwc2 way (SNAK, EPDIS, each with its event, bounded), flushes its FIFO, and queues the same
  report again at the head ("unstuck"). A report the endpoint drops unsent (PKTCNT left after a disable) is requeued whole the same way.
* Status: group 6 cmd 0x7C op 6 (frames, held, flushes, unstuck, fwait, fskip).

## Verification

* `work/ud_ep_model.py`: the owner's real code (a source build) against a register model of the dwc2 IN endpoint (EPENA / PKTCNT /
  XFERSIZE / DIEPINT / the TX FIFO / its flush / SNAK / EPDIS), randomized: host polls at random phases, skipped, inside an arm; frames and
  button changes; Zephyr writes; endpoints dropped unsent; Zephyr flushes in progress; the core losing an arm's FIFO words; the RAM vector
  table written (an error). Every count delivered exactly once, buttons in order, nothing stale, the endpoint drains. 250+ runs pass;
  mutations caught (no FIFO flush 5/5, no Zephyr-write guard 3/3, no stuck recovery 5/20 of the runs that lose words).
  The model found two bugs before the hardware did: a dropped report's buttons lost (fixed: requeue whole) and its own timing mistakes.
* `tests/test_setpoint.py` 5/5 (chain2: IRQ 41 pended and prioritised as on the hardware; the simulator does not model the EGU hop's
  cost or the lock, so it shows equivalence there, not the gain). `work/rx_crashlog_check.py` 8/8. Install checks pass.
* Hardware found one more: writing IRQ 41's RAM vector at run time faulted (Zephyr's MPU, MemManage at 0x230000E4); the crash log
  recorded it and its boot-loop exit put the receiver in its bootloader by itself; now the vector is in the image.

## Result (hardware, BAAB, 4 visits, 60 s of motion per rate, the PLL's own counters)

| | CRCOK -> arm, mean | 15/16 quantile | set point (target) | missed polls, 4 kHz |
|---|---|---|---|---|
| EGU (A1, A2) | 15.7 / 16.1 us (8 kHz 16.2) | 17.0 us | 99.06 / 98.88 us | 0.017 / 0.030 % |
| **HRT (B1, B2)** | **13.1 / 13.1 us** (8 kHz 13.1) | **13.3 us** | **102.75 / 102.69 us** | 0.042 / 0.019 % |

Every report is armed ~3 us sooner and ~4 us tighter at the tail; the derived set point moved ~3.7 us later, so the mouse reads that much
closer to the host's poll: every report ~3.7 us fresher at the same miss rate. Host-side interval jitter is the same (the host's polling
dominates it: 4 kHz std 1.5..5.6 us both).

Stress: 680 config reads over 3 minutes of 4 kHz motion on HRT: armed = collected throughout, no stuck, no crash. In the BAAB run the
stuck recovery fired once (B2) and the stream went on.

Open: one software reset (reset reason SREQ, no crash record) ~60 s into 8 kHz motion in visit B1; not seen again. The receiver now keeps a
reboot log (fw/dongle/crashlog.c: stock's three NVIC_SystemReset copies and its locked reboot wrapped; `work/rx_crash.py` prints it): the
next one names its caller.
