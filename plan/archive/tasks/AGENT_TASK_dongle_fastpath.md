# AGENT TASK: dongle fast path (frame received -> USB endpoint armed, shorter and with a short tail)

You are working on the **user's own CRDRAKO 8K dongle** (nRF54H20 radio core image `54H_dongle_Cpurad_App_v01.09.02.05.hex`). The dongle's radio core does
radio, protocol and the whole USB stack on one core (`out/analysis/dongle_flow.md`). This task shortens the path from a received mouse frame to the
moment the host can collect its report, and above all its tail. It does not touch the radio, the mouse or any thread priority.

## Why (M / V, read before anything else)

* The measured processing time, from the frame's evaluation in the radio interrupt to the mouse's endpoint being armed (RXFINE v9 hooks, M):
  * 4 kHz: 93 % at 30..40 us, **p99.9 71..72 us**.
  * 8 kHz: under 30 us 57 %, 30..40 12 %, 40..50 25 %, 50..60 1 %, 60..80 1.5 %, **80 or more 1.4 %, p99.9 ~119 us**.
* A report that is not armed when the host polls waits one more poll. At 8 kHz 1.45 % of reports take over 80 us, about the 1.1..1.4 % "missed"
  that `ko1 e2e` shows at 8 kHz with the fine servo on and off alike (H, `out/analysis/sof_sync_research.md`, "v9 on hardware").
* The tail also forces the fine servo's set point early: the arrival phase must leave room for the p99.9, so every report waits for the slack.
* The chain (V, `out/analysis/usb_poll_signal.md`, `dongle_flow.md`, `work/fwir_symbols_dongle_rad.txt`):

```
RADIO END, radio_isr 0x230019D8 (IRQ 44, hw level 1): evaluation (fine/servo), ACK armed (TXEN) before it, EGU triggered in software (0x23000FEC)
 -> rx_put_isr 0x0E0C4B88 (IRQ 37 EGU020, hw level 6): queue_put(queue 0), tail-call dispatcher 0x0E0C49F0 (inside the ISR)
      dispatcher: header decode, abs subtraction if built, 8-byte entry -> PUSH_MSG 0x0E0C44BC: alloc 0x18-byte block (0x0E0C63AC), k_queue append 0x23004124
 -> hid_msg_consumer 0x0E0C46B4 (cooperative, -13): type 2 -> report_builder(2) into HID ring 2 (0x23005DDC + 2 * 0x280, 25 entries)
      report_submit 0x0E0C49A4 if the busy flag 0x23006D4C is clear -> HID device API -> dwc2_ep_enqueue 0x0E0C0A8E: list put, k_event_post(bit 1)  [hop 1]
 -> dwc2_thread 0x0E0C13DC (cooperative, -8): dwc2_xfer_next 0x0E0C0CF4 programs DIEPTSIZ / DIEPCTL (the arm, at 0x0E0C1682)                  [hop 2]
 -> host IN token, data, ACK -> usbhs_isr (IRQ 134, hw level 4) XferCompl branch 0x0E0B817C
 -> dwc2_thread -> msgq -> usbd (-8): hid_in_complete 0x0E0C4554: pop ring 2, submit the next one
```
* Interrupts preempt both threads; the USB interrupt (level 4) preempts the receive ISR (level 6); radio (1) and slot timer (0) preempt everything.

## 0. Hard rules

1. **Never flash, never open a device** (`ko1 install`, `ko1 fw`, `ko1 e2e`, `ko1 cfg` against hardware). The user flashes and measures.
2. Read first, and only these unless a step needs more: `plan/AGENT_BRIEF.md`, `plan/15-hot-path-rules.md`, `plan/09-tooling-and-tests.md`,
   `out/analysis/dongle_flow.md`, `out/analysis/usb_poll_signal.md`, `out/analysis/sof_sync_research.md`, `out/analysis/state_review_20261111.md`
   (sections 3, 4.3), `out/rx_coalesce_patch.py` (the post-pass pattern and the ring semantics), `out/rx_fine_patch.py` (the v9 hooks at
   `0x0E0C1682` and `0x0E0B817C`), `README_rxlog.md`.
3. **Dongle thread priorities must not change.** No new kernel objects. The cooperative-only rule for HID ring 2 (only `hid_msg_consumer` and
   `usbd` touch it, so a merge can never interleave with a pop, V) must still hold, or be replaced by a stated and checked lock.
4. **RAM:** only the region already used on hardware at `0x23028000` (RXTIMELOG wrote 16 KiB there coherently, M; RXFINE v8/v9 owns
   `0x23028000..0x2302803F` behind a magic word). New state goes at `0x23028040` or later, behind its own magic word, and the status reports it.
5. **Count conservation** exactly; **button edges** each keep their own report; with the fast path not taken, every byte, submission and RAM write
   equals the base build.
6. Built as a **post-pass variant** like `relink` / `coalesce` / `xtal`: found by pattern, checked against the bytes it replaces, applied to
   whichever radio core is built, default **off** (a flash-time feature). The fullest selection must still build:
   `layout,abs,sof,servo,fine,xtal,relink,coalesce,<new>` with `--clock 128`.
7. Every claim labelled V / M / D / H / U. No gain claimed without a measurement. Every patch: a checker on the real code in Unicorn, a reference
   model, mutations (a deliberately wrong build must fail), a write guard. Register it in `ko1_features.py` / `feature_catalog.py`; regenerate
   `FEATURES.md` / `FEATURES.json`; tests under `tests/`.
8. **Credits:** run targeted tests only (`pytest tests/test_rx_fastpath.py`, then `tests/test_ko1_features.py -k dongle`); the full suite once at
   the end. Do not paste disassembly dumps longer than needed into notes.

## 1. Stage 1: where the time goes (measurement build) - gate F1

The stage split is **unmeasured**: RXTIMELOG's DISP / SUBMIT / ARM / DONE read 0 because TIMER131 has 6 capture registers and the log used CC6/CC7
(V, `rxlog_results_20261031.md`).

* Timestamp source, in order of preference:
  1. **DWT->CYCCNT** (Cortex-M33, CPU-local, one load, 256 MHz): check that the radio core implements DWT and that the image does not use it
     (`DEMCR.TRCENA`, `DWT_CTRL.CYCCNTENA`). Nothing crosses into the slow domain. U until read.
  2. A free capture register of a dongle timer; TIMER131's CC0..CC5 are in use (sof, servo, fine), so not TIMER131.
* Stamps (each a few instructions, through the existing hook style): evaluation (exists), IRQ 37 entry, PUSH_MSG, consumer dequeue, report_submit,
  dwc2_ep_enqueue, the arm at `0x0E0C1682` (exists in v9), XferCompl (exists). Per stage: a log ring at `0x23028040+` and a small histogram.
* `ko1 cfg` command to read it, like `rxlog`. A diagnostic build, never in the default selection.
* Deliverable: `out/analysis/dongle_fastpath.md` section 1 with the expected shape and the run protocol (4 kHz and 8 kHz, fast steady motion,
  3 runs each).

**Gate F1 (needs the user's run):** each stage's p50 / p99 / p99.9 / max at 4 and 8 kHz, and which stage owns the >80 us tail. If one stage
dominates, Stage 2 targets it; if the tail is preemption by the USB interrupt or the slot timer, say so: then no software reordering removes it.

## 2. Stage 2: design (models and emulation only) - gate F2

Rank the candidates against the measured split. For each: the model in `work/` (extend `work/usb_phase_sim.py` or `work/feel_model.py`), the real
code in emulation, count conservation, button edges, byte-equality when not taken, and what can go wrong.

* **A. Arm from the consumer (removes hop 2).** When ring 2 was empty before the put and the endpoint is idle (busy flag clear), program the
  endpoint for EP 0x81 from `hid_msg_consumer` through the driver's own arm function instead of posting to `dwc2_thread`. Argument to prove:
  both are cooperative, so `dwc2_thread` cannot be mid-arm; the USB interrupt sees the same driver state as when `dwc2_thread` arms. Show the
  driver's list / bit bookkeeping stays consistent (no double arm, no lost XferCompl, the next enqueue still works).
* **B. Lighter hand-off for motion (shortens hop 1).** Type-2 motion today allocates a 0x18-byte block and goes through `k_queue`. A single-slot
  mailbox for the newest motion entry plus a wake, with the motion of an unread slot summed into the new one (conservation), would skip the
  allocator and the queue walk. Prove no message type other than 2 is affected.
* **C. Arm from IRQ 37 (removes both hops).** Only if A + B cannot reach the target. Needs a proof that the driver's endpoint state cannot be
  touched by its thread or the USB interrupt at the same time (irq_lock sections, H), and touches ring 2 from an ISR, which breaks rule 3 unless a
  lock is added. Highest risk; design only unless the user asks.
* **D. Standing-backlog drain** (separate feature; build only if `state_review_20261111.md` A3 shows a standing depth-1 backlog on hardware).
  The armed entry cannot change on the bus, so: when `hid_in_complete` pops and the next entry was already waiting, defer arming it to a deadline
  just before the next poll (v9's poll position against the SOF capture, M) and merge any motion report that arrives meanwhile, with coalesce's
  rules. A missed deadline is an empty poll, never a lost count.

**Gate F2:** the chosen design, its model result (processing p99.9 and the 8 kHz miss share against the base, from the measured stage split), its
risk list, and the code sites with their stock bytes.

## 3. Stage 3: build - gate F3

`out/rx_fastpath_patch.py` (`spec`, `check IN OUT --mutations`, `asm`), feature `fastpath` (dongle, experimental, default off), status / counters
readable by `ko1 cfg` (fast path taken, not taken by reason, arm failures).

Checks (on stock, RXABS, RXABSSOF, RXSERVO, RXSOFSERVO, RXFINE, and with coalesce):
* the real consumer, ring, enqueue, dwc2 thread and IN-complete code against the reference model on random traces of frames, host polls, stalls
  and button edges: counts conserved, button-state sequence as stock, never two arms of one endpoint, every XferCompl matched;
* byte-equal to the base build when the fast path is not taken;
* write guard: RAM only its block and the driver / ring fields the design names; no register other than the endpoint's;
* mutations (at least): arm while busy, arm with the ring non-empty, skip the busy flag, merge across a button edge, drop a motion entry, wrong
  endpoint, leave the driver's xfer bit set.

**Gate F3:** all checks pass; the fullest selection builds with `--clock 128` (`ko1 features build dongle ...`, never flashes); ledger rows for the
consumer and `dwc2_thread` show the cost.

## 4. Stage 4: hardware protocol (the user) - gate F4

One change per flash; same mouse, surface, port, host; 3 runs each side, order swapped.
1. Stage-1 diagnostic build: the split at 4 and 8 kHz.
2. `fastpath` off vs on (on a fine dongle, static set point): `ko1 cfg rxservo fine status` (processing p99.9, `processing_hist`, reports and
   collects per second), `ko1 e2e smoke` at 4 and 8 kHz, `python3 work/e2e_gaps.py`.
Pass: processing p99.9 lower; 8 kHz missed share lower; late, lost and gap shares no worse. Then, and only then, re-evaluate the fine set point.

## 5. Out of scope

Thread priorities; the radio; the mouse; the HID report format; enumeration and descriptors.

## 6. Prompt to paste into Claude Code

```
Read AGENT_TASK_dongle_fastpath.md and do Stage 1 and Stage 2 only (measurement build design, then the
ranked design with models and emulation). Read only the files listed in its rule 2. Do not change any thread
priority or touch the radio. Never flash or open a device. Label every claim V/M/D/H/U, claim no gain without
a measurement, and run targeted tests only.
```
