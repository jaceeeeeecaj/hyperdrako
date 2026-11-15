# AGENT TASK: phase the dongle's USB submit to the host poll (system map R3)

You are working on firmware for the **user's own KO-ONE mouse and 8K dongle**. This task is the one stage of the end-to-end pipeline that nothing aligns: the wait between a motion report
being ready on the dongle and the host's next USB poll. It is estimated at **0..125 us, mean ~62 us (`H`)**, the largest single unaligned term in the model
(`out/ir/system_model.txt`, "Time budget"). Your job is to turn that estimate into data, understand the stock mechanism that already steers it, and design (and only then build) a change.

Order matters: **decode, then measure, then design, then build the measurement, and only after the user has data, an alignment.** Do not skip to alignment.

## 0. Hard rules

1. **Never flash and never run anything that opens a device** (`ko1_flash.py`, `ko1_cfg.py` commands against hardware, `ko1 install`). You may read and import them, write scripts, patches, checkers and
   tests. The user flashes. Say plainly what is safe to flash and what you could not verify.
2. Read first: `plan/AGENT_BRIEF.md`, `plan/03-dongle-timing-and-usb-phase.md`, `plan/08-code-space-and-safety.md`, `plan/09-tooling-and-tests.md`, `README_fwir.md`. Constraints that bind you:
   * Dongle: backup first (`receiver_backup_*.hex`), always the **pair** `patched_RXLAYOUT_APP.hex` + the patched radio core. Wired USB mode stays stock.
   * **Dongle thread priorities must not change.** The HID report ring (queue 2, `0x23005DDC`) has no locks on peek/pop and is safe only because both users are cooperative threads (`out/analysis/dongle_flow.md`).
   * Settings that change behaviour on the air default to proven behaviour. Consistency over raw speed: judge a change by its tail and loss rate before its mean.
   * Start-up code stays in the stock-image caves; tail code (behind the image end, `0x0E0C8010..`, proven executable by RXHOOK0/RXABS) holds only code first run by a user action or a motion frame.
3. **Label every claim**: `V` read in the code or measured, `D` datasheet, `H` inferred (say why), `U` unknown. Never promote `H` to `V` without a test. Keep the label next to the claim.
4. Every patch needs a checker in emulation, a reference model, a mutation check and a write guard (plan/09). Reuse `out/rx_link_patch.py` / `out/rx_layout_patch.py` patterns and the Unicorn harnesses there.
5. Write notes under `out/analysis/`, tools under `work/` or `out/`, tests under `tests/`. Do not edit the stock hex. Keep what you learn in `work/fwir_symbols_dongle_rad.txt` (names, links, `triage`)
   and rebuild with `work/fwir_build_all.sh`: that file is the analysis's memory.

## 1. Inputs and tools

* **Start with `out/analysis/usb_submit_phase_background.md`**: the compiled R3 pack (model extracts, the dongle stages with code facts for stock and patched, hardware levels and who can preempt whom, static call trees, the annotated listing of the servo range, the USB/SOF registers touched, our patch's diff, open questions, glossary).
  Regenerate it after you improve the symbol file: `work/fwir_build_all.sh && python3 work/r3_pack.py`.
* Images: `official-firmware/54H_dongle_Cpurad_App_v01.09.02.05.hex` (radio core: everything happens here), `...Cpuapp...` (IPC stub, ignore), the current patched `patched_RXABSSOF_RAD.hex` (+ `patched_RXLAYOUT_APP.hex`).
  RAM-resident code block: flash `0x0E0C44BC` -> RAM `0x230007A0`, length `0x3B48` (RAM = flash + `0x14F3C2E4`).
* **FWIR** (instruction-level IR of the images): `python3 work/fwir.py fn|flow|path|touch|asm NAME --ir out/ir/dongle_rad_stock.fwir` (`asm` needs `--image HEX --ram-block 0x0E0C44BC:0x230007A0:0x3B48 --symbols work/fwir_symbols_dongle_rad.txt`).
  `work/fwir_analyze.py brief|findings|interference|diff`, and the system model: `python3 work/fwir_system.py show d_usbd` (also `d_sof_timer`, `d_usb_isr`, `d_consumer`, `host_usb`, `L4`, `R3`).
* Notes: `out/analysis/sync_map.md` (clocks, the stock host-SOF servo), `dongle_flow.md` (receive path, USB event path, thread table), `dongle_ram.md`, `README_latency.md`, `plan/03-...md`.
* Deps: `pip install capstone unicorn keystone-engine`.

## 2. What is known

### Receive and submit path (`V`, `dongle_flow.md`, FWIR)
Radio end -> EGU020 -> **IRQ 37** (`rx_put_isr`, hardware level 6) -> `queue_put` + tail-call of `rx_dispatcher` through `rf_cb_table+0x30` -> `push_msg` (one thread hop) -> **`hid_msg_consumer`**
(cooperative -13, entry `0x0E0C46B4`): `report_builder`, `ring_put`, submits straight away when USB is idle. Otherwise `hid_in_complete` (`0x0E0C4554`, runs in thread **`usbd`**, cooperative -8) pops the ring and
submits through `report_submit` (`0x0E0C49A4`, HID device API, guarded by the busy flag `0x23006D4C`).

### USB side (`V`)
USB interrupt (**IRQ 134, hardware level 4: above the receive ISR**), `usbhs_isr` `0x0E0B8034`: builds a type-5 SOF event and calls `usbd_event_carrier` (`k_msgq_put`, NO_WAIT) into queue `0x2300405C`; the `usbd` thread
runs the HID callbacks: SOF -> `hid_sof_cb` (`0x0E0C5624`), endpoint-done -> `hid_in_complete`. High speed, `bInterval 1`: the host polls every 125 us whatever the mouse's rate (`lsusb`, `V`).

### The stock host-SOF servo (`V` for the structure, `H` for the units and intent; `sync_map.md` Result 2)
Timer `0x5F9A3000` (1 us ticks, 250 us period) is captured at each SOF (in `hid_sof_cb`, **after the queue hop**: the capture includes interrupt-to-thread latency) and when a mouse frame is processed (slot-end code).
`d` = frame-arrival phase minus SOF phase mod 250. Servo at `0x0E0C5E76..0x0E0C5F06`: two SOF captures must be 120..130 apart; `d` > 124 invalid; `d` <= 74 "in band", nothing sent; 75..94: after two hits correction byte `200 - d` (106..125);
95..124: after two hits byte `0x28`; no valid SOF capture (0xFF): byte `0x32` at once. The byte rides in the next ACK as `0xAA {byte}` (builder `0x0E0C52E0`); the mouse sets its slot timer CC3 = nominal period + byte (`0x0E087FEA..0x0E08803E`, flag `0x2300B173`).
**Unknown (`U`): the units and sign of the byte, the full logic of `0x0E0C5B88..0x0E0C5F06`, how often it fires in steady state, and what arrival phase it holds.**

### Patched (`RXABSSOF`, `V`)
A 28-byte hook in the USB interrupt (`0x0E0C8080`) captures the SOF-sync timer into CC1 (`SOFTIMER+0x44`) at ISR entry; `hid_sof_cb` reads CC1/CC2 (`+0x544`/`+0x548`) instead of CC0. So the reference is at the interrupt, not after the queue hop.

### The reasoning behind the task (`H`)
A report that is ready `p` us after a SOF is collected at the next poll, `125 - p` us later (if `p` + submit completes before it; otherwise a full microframe more). Mean wait is therefore `125 - (arrival phase) - (dongle processing)`;
**the best arrival phase is as late as the processing tail allows, not early.** The stock band ("arrival 0..74 us after a SOF") may therefore be holding the wrong target for latency, or may be there for robustness against missing the poll. The task is to find out which.

## 3. Deliverables, in order

**A. Decode the servo (static, no new code).** `out/analysis/sof_servo.md`: every branch of `0x0E0C5B88..0x0E0C5F06` with addresses, the exact bounds, units (us? timer ticks? sign), the hysteresis (two hits), what it does with the correction byte on the mouse side
(the mouse's `0x0E087FEA..0x0E08803E`), and a **reference model** (`work/sof_servo_model.py`, Python) that reproduces it. Validate the model against the code by emulation (Unicorn) on the real routine for a grid of `d` values: model output == emulated output for all of them.
State the steady-state arrival phase the closed loop holds and how that depends on the mouse's grid.

**B. Find the poll-phase signal.** What does the dongle observe that tells it when the host collected a report? Candidates: the IN-complete callback (`hid_in_complete`) time relative to SOF; the USBHS SOF/frame-number registers (`+0x808`); whether the USBHS publishes a SOF event to DPPI (would give a hardware capture with no CPU latency).
Read the USB driver (`usbhs_isr`, the event paths) and report which signals exist, their latency, and their jitter risk. `fwir.py touch` on the USBHS base and `flow usbhs_isr` are the starting points.

**C. Reference simulation (`work/usb_phase_sim.py`).** Model: arrival process (the mouse's slot grid, jitter, retries), the dongle's processing time distribution (parameterised; measured values replace the placeholders later), the 125 us poll schedule, the stock servo from A.
Compare strategies on mean, p99 and the miss-the-poll rate: (1) stock (submit immediately, servo band as decoded); (2) a different servo target phase; (3) hold-and-release just before the predicted poll with margin `m`. Report the trade-off curve; **state which parameters are unmeasured**. The consistency criterion (C5) decides, not the mean alone.

**D. The measurement build (a patch; you do not flash it).** A dongle timing log in the style of `radiolog` / `pinlog` (plan/03 step 1): ring in the unused ring-queue area, tail code first run on a motion frame, a start/stop/dump command and `ko1 cfg rxlog start|show`.
Timestamps (free-running hardware timer): SOF, frame received (radio end), dispatcher start, report submitted, IN-complete. Outputs: histogram of frame-arrival phase within the microframe, submit-to-collect wait, ISR-to-submit time, whether the phase sweeps over seconds.
**Open problem you must solve or report as blocked: there is no known runtime command / counter channel from the host to the dongle** (`Protocol cmd process Thread`, entry `0x0E0B2D94`, prio 10, is the likely candidate; find how the host reaches it and how existing dongle patches expose data, if any).
Deliver: patch spec + checker + mutation tests + write guard, the `ko1` command, and a short "how to run it and read it" for the user. If no channel exists, deliver the design of the cheapest one and stop before building the log.

**E. Alignment design (do not build before the user has data).** `out/analysis/usb_submit_phase_design.md`: the recommended change with its reference-model results from C, the exact hook points (FWIR names and addresses), code-space estimate, failure modes (poll phase stability, a report arriving after the poll, several HID interfaces, USB suspend/resume), how it degrades (it must fall back to stock behaviour on any doubt), and the A/B test plan the user can run with `ko1 e2e compare`.

## 4. Definition of done

* A and C are complete and reproducible (scripts + tests), B answers its questions with evidence labels, D is delivered or its blocker is documented precisely, E is written.
* `python3 tests/test_fwir.py`, `tests/test_fwir_system.py` and your new tests pass; `work/fwir_build_all.sh` still builds; `work/system_facts.py` R3 text updated with what you learned (and `python3 work/fwir_system.py check` passes).
* Your report says what you verified, what you did not, and what the user must measure next. Do not claim a latency gain: nothing here can be measured without the hardware.
