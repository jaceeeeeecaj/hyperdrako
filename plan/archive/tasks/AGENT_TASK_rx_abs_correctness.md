# AGENT TASK: absolute positions correct end to end (mouse totals -> dongle baseline -> USB report)

You are working on firmware for the **user's own KO-ONE mouse and 8K dongle** (nRF54H20 radio cores). Absolute positions already exist on both ends: the mouse module `abs` (`out/abs_patch.py`) sends 16-bit running totals in every frame, and every dongle build with `abs` (RXABS, RXABSSOF, RXSERVO, RXFINE, RXTIMELOG) turns them back into `delta = total - baseline`. This task audits that chain against the original request (below), fixes what is actually wrong, and says plainly which requested mechanisms do not exist on this hardware.

The original request, condensed: totals instead of deltas so a lost frame costs nothing; RF retries off (`ARC = 0`) for motion; ACKs only on every Nth frame (`NOACK` on the rest) plus every button edge; the dongle coalescing several frames per microframe into one report at a `phi_usb_commit` deadline; a resync guard after more than 50 ms without packets. Its evidence: the 8 kHz benchmark (late 5.53 %, bunched 6.19 %, missed 0.32 %, worst gap about 1.8 ms), read as retry stalls.

## 0. Hard rules

1. **Never flash and never run anything that opens a device** (`ko1_flash.py`, `ko1_cfg.py` against hardware, `ko1 install`, `ko1 e2e`, `ko1 fw`). The user flashes and measures.
2. Read first: `plan/AGENT_BRIEF.md`, `plan/02-absolute-positions.md`, `plan/06-gated-listening-and-redundancy.md`, `plan/08-code-space-and-safety.md`, `plan/09-tooling-and-tests.md`, `plan/15-hot-path-rules.md`, `README_rx_abs.md`, `out/analysis/abs_position.md`, `out/analysis/radio_window.md`, `out/analysis/dongle_flow.md`.
3. Constraints:
   * **Out of scope: PAW3950 frame-rate registers, and any coupling of sensor fps to polling rate** (`AGENT_TASK_framesync.md`). Do not change how the totals wrap or how often the sensor is read.
   * Count conservation must hold exactly: no change may lose or duplicate a count.
   * The hot path must not grow without a measured reason (plan/15). Never add an MRAM call to the slot end or the radio interrupt.
   * Dongle: backup first, always the **pair** (patched app + patched radio core). **Dongle thread priorities must not change.** No new dongle RAM.
   * Dongle variants are post-passes like `xtal` (`out/xtal_patch.py`): found by pattern, checked against the bytes they replace, applied to whichever radio core is built. **The fullest selection must still build** (`layout,abs,sof,servo,fine,xtal` + the new variant, with `--clock 128`).
   * A change in behaviour that is not yet proven is a flash-time feature that defaults off.
4. **Label every claim**: `V` read in the code or run in emulation, `M` measured on the user's hardware, `D` datasheet, `H` inferred (say why), `U` unknown. No latency or consistency gain may be claimed without a measurement.
5. Every patch: an emulation checker on the real stock code, a reference model, mutations (a deliberately wrong build must fail), a write guard. Register it in `ko1_features.py` / `feature_catalog.py`, regenerate `FEATURES.json` / `FEATURES.md`, add tests under `tests/`.

## 1. The request against the code

| Request | What the repo shows | Label |
|---|---|---|
| Mouse keeps wrapping totals, every SPI read updates them, the queue always carries the freshest position | Built (module `abs`): the stock sums `0x2300A94E` / `0x2300A94C` are never cleared on the radio path; the motion queue (queue 2, empty flag `0x2300B73E`; the request's `0x2300B73D` is off by one) holds one token at most; the frame builder loads the live totals into every frame it builds, button and wheel frames included | V |
| `ARC = 0`, hardware `NOACK` flag | Neither exists. This is not Nordic ESB: a frame without an ACK is resent by the mouse firmware in the next slot (state 6, `0x0E087E90`), so a retry costs one slot, never a stall. The dongle builds an ACK for every frame it accepts (`ack_payload_build` in the radio interrupt) and no header bit asks it not to | V |
| A dropped retry is covered by the next frame | True for position. The open part: a resend carries the totals from build time, one slot old (the module dropped the legacy refresh `WRTX` to keep the slot end +0) | V |
| Duplicates after a lost ACK | Already dropped by stock: a 1-bit uplink sequence (`seq_up`, `0x23008415`, header bit 0 of `0x23006F22`) in the radio interrupt; a resend of a received frame never reaches the dispatcher | V |
| Decimated sync-ACKs (listen on 1 in 16) | This is gated listening (plan/06), very high risk: the receive window (DPPI channel 4) is not fully mapped, and the mouse's hop detection (4 slots without an exchange), link state and the `0xAA` grid corrections all ride on listening. With totals it saves power, not latency or consistency. **Not this task** | V (mechanism), H (benefit) |
| Coalesce at a `phi_usb_commit` deadline | No such deadline: the dwc2 thread arms the endpoint, and hold-and-release lost to an immediate submit in every model run (`usb_submit_phase_design.md`). Merging a new report into a *queued* one is a different, smaller change: built as `coalesce` (section 2) | V, H |
| Resync after more than 50 ms without packets | Wrong as a timer: with the link up the totals are continuous, so a pause is no reason to resync, and resyncing would drop the first frame's counts every time motion starts. The real defect is narrower: **the dongle's baseline survives a mouse reset** (totals restart at 0; the first frame hands on `new - old baseline`, `out/abs_patch.py dongle`) | V |
| 8 kHz late / bunched / missed are retry stalls | A retry costs one slot. "Bunched" (< 62.5 us apart) cannot leave the device with one IN transaction per microframe: it is in the host's timestamps (H, `xhci_clock_sync.md`). The standing one-poll backlog at 8 kHz is the arrival phase (the fine servo's job) | V, H |

## 2. What is done

* **`relink`** (dongle, experimental, off unless selected; `out/rx_relink_patch.py`, `tests/test_rx_relink.py`). The radio interrupt's link-up block (`0x23001F24`, once per link) reaches the sof_sm_start veneer `0x23002610`. A stub appended behind the image end clears the baseline's valid byte there, then does what the veneer did before: stock's 8 kHz gate (RXABS, RXABSSOF, RXTIMELOG) or RXSERVO's / RXFINE's own function (told apart by lr `0x23001F51`). The radio interrupt is level 1 and the receive interrupt level 3, so the first frame of the new link only sets the baseline. Cost: about 8 instructions once per link, nothing per frame.
  * Emulation (V): the real radio interrupt at every rate and servo setting on all six abs tiers: baseline invalid after link-up, all other RAM and the SOF timer as the base leaves them; an ordinary frame end never touches the baseline (RXFINE's evaluation uses the same veneer). The reset scenario on the real dispatcher: 16 of 16 trials jumped without it, 0 with it, exact counts afterwards. Four mutations caught.
  * Not shown (H): that every mouse reset goes through a link loss and a new link on the dongle.

* **`coalesce`** (dongle, experimental, off unless selected; `out/rx_coalesce_patch.py`, `tests/test_rx_coalesce.py`). HID ring 2 (`0x23005DDC + 2 * 0x280`, 25 entries, init `0x0E0B2220`) keeps the report on the bus as its oldest entry until `hid_in_complete` pops it, so every newer entry waits one poll per entry ahead of it, and a full ring **drops** reports and their counts (V). The 14 bytes of the consumer's type-2 case (`0x230009CE`) call a 174-byte stub appended behind the image end. It merges the new `{buttons, wheel, dx, dy, 0, 0}` into the **newest** entry only when the ring holds two or more (so never the one in flight), the button bits are equal (an edge keeps its own report), bytes 6..7 are 0 and the sums fit int8 / int16. Otherwise it calls `report_builder` as stock does. Only the two cooperative threads touch ring 2 (V: the other `report_builder` caller `0x0E0B1DF8` does types 5 and 7, ring 4). Cost: 18..26 instructions per motion report, about 65 on a merge, consumer thread only, no RAM. A checked variant of whichever radio core is built (the stock one too), after `relink` and before `xtal`.
  * Emulation (V): the real consumer, ring and IN-complete code against a reference model on random stall / burst traces: counts conserved, button-state sequence as stock, the in-flight report never changed, and byte-for-byte equal to stock (submissions, ring, RAM, wake calls) while the host is on time. A write guard on the stub. Six mutations caught (merge into the in-flight entry, across a button edge, no overflow test, overwrite instead of add, no wake call, wrong ring). Passes on stock, RXABS, RXABSSOF, RXSERVO, RXSERVOOFF, RXSOFSERVO, RXFINE and RXTIMELOG.
  * Backlog on the real code (V, `rx_coalesce_patch.py backlog`): after a 20-poll host stall with one report per poll afterwards, stock keeps a standing backlog of 20 reports, coalesce 1. A 30-report stall drops 5 reports' counts in stock and none with coalesce.
  * Not shown (H): how often the user's host misses polls, so whether any of this is felt. No gain is claimed.

## 3. Deliverables still open, in order

**A. Hardware check of `relink`** (the user). Flash `ko1 install dongle --dongle-features=layout,abs,sof,servo,relink` (add `fine,xtal` if used). Move the mouse, switch it off and on mid-move, ten times, with and without `relink`. Pass: no jump on the first report after power-on with it; the old behaviour (a jump in about a third of resets or more) without it.

**B. Resend freshness (mouse, analysis first).** Measure how often resends reach the dongle (as opposed to being dropped as duplicates): `ko1 cfg stats` no-ACK share against the dongle's frame count. Build a same-size refresh of the resent frame's totals in the RAM-resident slot end only if the share is significant and the ledger row stays +0 or the user accepts the cost. Gain bound: one slot of position age on resent frames (3.5 % of frames at 4 kHz, M).

**C. Hardware check of `coalesce`** (the user; built, see section 2). One change per flash: the current dongle selection plus `coalesce`. Pass: everyday use as before (clicks, double clicks, drags, scroll, no stuck or lost button). Then compare `ko1 e2e` at 8 kHz with and without it: the late and bunched shares and the worst gap after a stall should not get worse, and runs with a host stall (a busy system) should recover sooner. It cannot remove the 8 kHz standing one-poll backlog (that is the arrival phase); it can only stop growth after a stall. The timing log's queue depth after a missed poll (`README_rxlog.md`) says how often it acts.

**D. Gated listening** stays in plan/06, with its own gates. Do not start it here.

## 4. Verification (definition of done)

* `python3 out/rx_relink_patch.py asm`, `check IN OUT --mutations` pass on every abs tier; `tests/test_rx_relink.py`, `tests/test_ko1_features.py` pass; `tests/test_feature_catalog.py` passes apart from failures that predate the change (name them).
* `python3 out/rx_coalesce_patch.py asm`, `check IN OUT --mutations` pass on every radio-core tier; `tests/test_rx_coalesce.py` passes.
* The fullest dongle selection builds and every check in it passes: `layout,abs,sof,servo,fine,xtal,relink,coalesce` with `--clock 128` (`ko1 features build dongle ... --clock 128` builds the post-passes too, never flashes).
* `out/abs_patch.py check` (the mouse module, including its end-to-end link run with loss and resends) still passes: count conservation under drops.
* The report says what was verified (emulation), what was inferred, and what the user must measure. No gain is claimed.

## 5. Prompt to paste into Claude Code

```
Read AGENT_TASK_rx_abs_correctness.md and do section 3 in order. Section 1 checks the
original request against the code: totals and the freshest-position queue already exist
(mouse module abs), there is no ARC or NOACK on this link (retries are a next-slot resend,
duplicates are dropped by the dongle's 1-bit sequence), decimated ACKs are plan/06, and the
resync guard is a link-up event, not a 50 ms timer. relink and coalesce are built (section 2). Do not touch
PAW3950 fps or couple it to the polling rate. Never flash or open a device. Keep the fullest
dongle selection building (with xtal and --clock 128). Label every claim V/M/D/H/U and claim
no gain without a measurement.
```
