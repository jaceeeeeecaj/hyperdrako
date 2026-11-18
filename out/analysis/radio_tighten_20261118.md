# Radio chain, measured state and what to tighten (2026-11-18)

Run: `radio_runs/20261118-195407` (`radio_runs/measure.sh`). Mouse: 0.4.2 daily (eager-wake request, idle 4 ms, no rlock, no live-delta).
Dongle: RXSERVO on (sof_state 3 at 4 kHz), chanset single channel 2478 MHz; **no linkstat / chainstat / manifest in the flashed build**
(their commands get no reply), so the dongle-side split is not measured. 20 s of steady circles per rate, `ko1 e2e raw` (kernel timestamps).

| | 4 kHz | 8 kHz |
|---|---|---|
| reports delivered | 80017 / 20 s (none missing) | 159422 / 20 s (0.36 % of report slots empty: 529 x 250 us) |
| intervals exactly one period | 99.65 % | 99.67 % |
| drift against the host | -0.3 ppm (servo locked) | 0.0 ppm |
| delivery microframe | **switched twice** (at 4.0 s and 12.0 s: the whole stream 125 us later / earlier), 8 hopping episodes, 15.9 % of the time near a switch | locked, residual std 1.4 us |
| resend-like delays | 1.7/s (23 x 125 us, 9 x 250 us, 2 longer) | (not separable at 8 kHz) |

Reading (M for the numbers, H for the causes):
1. Delivery to the host is already regular: the servo holds the grid on the host's clock at both rates.
2. At 4 kHz the frames arrive near a microframe edge: the servo's band sits at the poll cliff (rxlog_results: miss rate jumps at RX phase 85..90),
   so the stream steps by a microframe every few seconds. Test: `ko1 cfg rxservo on --shift -10` (live, no flash) against `--shift 0`.
3. The mouse read is not tied to the grid (no rlock): every servo correction (~1/s, ~40 us, README_rxservo) moves the slot build against the
   read, so the read's age per frame steps, and near the build edge reads alternate 0 / 2 per frame. rlock removes this (its read follows the
   grid on TIMER021); eager-wake cannot run with it today -> build eager-wake request on rlock's timer (pend IRQ 41) with live-delta.
4. 1.7/s first exchanges lost (retry slot carries them). Cause U: linkstat (not in the flashed dongle) separates air loss from a periodic task.

Next: (a) shift A/B, live; (b) dongle = current build + linkstat + chainstat (visibility, one flash); (c) mouse rlock + live-delta + eager-wake
request on TIMER021.

Built 2026-11-18 (0.4.4): (c), eager-wake request on rlock (WERQ on vector 41, WEWV captures TIMER021 into CC5). The daily selection with it
cannot keep crashlog / clicklog (both own the GET 0x96 reader that rlock owns).
