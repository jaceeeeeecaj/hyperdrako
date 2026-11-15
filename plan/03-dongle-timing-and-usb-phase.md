# 3. Dongle timing log and USB-phase alignment

**Status 2026-10-31:** step 1 is built, not flashed (`RXTIMELOG`, `README_rxlog.md`), with the log in a different RAM block than planned below (`out/analysis/rxlog_build.md`). Step 2 as written is withdrawn: holding a report cannot shorten the wait. See `out/analysis/usb_submit_phase_design.md`. First data: `out/analysis/rxlog_results_20261031.md`. The 4 kHz servo is built, not flashed: `RXSERVO`, `README_rxservo.md`.

## Why
The model (out/analysis/pipeline_model.md) has one stage nothing synchronises: the wait between a frame arriving at the dongle and the host's next USB poll (high speed, every 125 us). Estimated 0 to 125 us, average ~62 us, with a slow
sweep if the mouse's slot clock and the host's USB clock differ. Plus the dongle's own thread chain (radio ISR -> ring queue -> dispatcher -> protocol thread -> forwarding thread -> USB submit), estimated 10 to 30 us.
Both are hypotheses (H). Old notes claimed the dongle's radio cycle is locked to the USB frame. Reading the dongle (2026-10-27, `out/analysis/sync_map.md`): it measures the host SOF phase and sends the mouse a grid correction (`0xAA` in the ACK payload) when out of bounds, and nudges its own slot timer about 19 us per slot from each received frame. So some SOF-to-radio locking exists; what is missing is whether the USB submit is aligned, which the log is to show.

## Step 1: timing log (measurement only, no behaviour change)
* Same pattern as `radiolog` and `pinlog`: a ring in the unused ring-queue area (queues 2..6, 5 x 0x280 bytes), a few cave commands to start / stop / dump, `ko1 cfg rxlog start|show`.
* What to timestamp (a free-running hardware timer; the dongle already captures the host SOF with timer `0x5F9A3000`): SOF, frame received (radio end), dispatcher start, report submitted (`0x23000C70`), report-done callback (`0x23000838`, the moment the host collected it).
* Outputs: histogram of frame-arrival phase within the 125 us microframe; submit-to-collect wait; ISR-to-submit time; whether the phase sweeps over seconds.
* Space: dongle tail has ~4000 bytes; first-run rule: put new code behind the dispatcher hook (runs on motion frames), not at boot.
* Needs the dongle pair flash (RXLAYOUT + patched Cpurad) with the user's backup at hand.

## Step 2: align the submit to the poll
* The report-done callback tells the dongle when the host collected the previous report, so the dongle can learn the poll phase within the microframe without any outside measurement.
* Then submit the next report just before the expected poll instead of immediately (or immediately when it would be early enough). Gain: removes ~62 us on average and the 0 to 125 us spread; cost: a held report adds at most the wait it would have had anyway.
* Open: poll phase stability (does the host controller's schedule move?), what happens when a report arrives after the poll (wait a full microframe), multiple interfaces (the dongle has several HID interfaces).

## Risks
Dongle radio-core crash before USB is up has no known host recovery (only the SoC debug port); keep all new code behind the motion path; flash the log first, alignment after it is understood.
