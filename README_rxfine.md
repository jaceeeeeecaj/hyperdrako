# The fine servo (`RXFINE`, `ko1 cfg rxservo fine`)

**v8 (2026-11-09): one gated phase estimator owns the servo decision; stock's servo does not run while it is set.** Design and reasoning: `out/analysis/sof_sync_research.md`. Model results: `out/analysis/v8_sim_results.txt`. Emulation only: not yet run on hardware. Earlier versions are kept as flashable files in `out/archive/rxfine_v4/` and `out/archive/rxfine_v7/`.

## On by default (2026-11-10)

Flash it and it runs: at the first link-up after power-up the dongle sets v8 up with the **adaptive** set point (starting at 30, walking to the measured target) and the measurement on. No `fine on` needed.
* **Choose the default at install:** `--fine-setpoint D` makes the power-up default a **static** set point D (15..50), no adaptive, measurement hooks idle. Add `--fine-adaptive` to start adaptive from D instead. Without either, the default is adaptive from 30. It is two checked bytes of the built radio core (`out/rx_fine_patch.py variant`), applied before xtal and the clock:
  ```
  sudo ./ko1 install dongle --dongle-features=+fine,+xtal --fine-setpoint 45 --clock 128 --skip-tests --no-backup
  ```
* `./ko1 cfg rxservo fine off` turns it off and it stays off until the dongle is replugged (status `switched_off: True`).
* `./ko1 cfg rxservo fine on --setpoint N` holds a fixed set point; add `--adaptive` to walk from N, `--measure` to measure without moving it.
* `./ko1 cfg rxservo off|on` (the coarse servo's own switch) rewrites the same register: after it, the next link-up applies the default again.
* With plain `fine on --setpoint N` (no `--adaptive` / `--measure`) the measurement hooks do nothing beyond a check (about 12 instructions per report); with the default or `--adaptive` they measure every report.

## v9: the set point from measured stage times (adaptive, 2026-11-09; emulation only)

v9 adds two hooks that measure the two things the set point depends on:
* **Processing:** from the frame's evaluation to the mouse's endpoint being armed, so collectable (dwc2 thread). Its 99.9th percentile is tracked, plus a 6-bin histogram.
* **The poll:** where in the microframe the host takes the report, against the SOF capture (USB interrupt, IN endpoint 1 transfer complete), signed: on the user's 4 kHz run it was about 1 us *before* the next SOF capture (-1). A running median.

With `--adaptive` the dongle walks the set point, 1 us per 256 reports, toward `125 + poll - processing p99.9 - 8 us`, clamped to 15..50 at 4 kHz and 15..40 at 8 kHz. Without it the set point stays where you put it, and the measurements still run (also with v8 off, once `fine on` has run since power-up), so you can read them either way.

```
./ko1 cfg rxservo fine on --setpoint 30 --adaptive
./ko1 cfg rxservo fine status        # adaptive, target, processing_p999_us, poll_us, reports, collects, waited_behind, processing_hist
./ko1 cfg rxservo fine watch --seconds 30 --raw v9_4k.json      # setpoint_min / max over the run, reports_per_s, collects_per_s
```

What to expect (model, from the processing tail measured with the timing log): p99.9 about 61 us and the poll about 4 us give a target near 60, so the ceiling decides: 50 at 4 kHz, 40 at 8 kHz. That is about 20 us less wait than set point 30 (H). The adaptive part matters when your tail is longer, or moves with load: the target then drops, and climbs back at about 1 us/s.

**First hardware run (8 kHz):** the hooks worked (reports and collects about 7000/s each), but the poll value was garbage (a firmware bug, fixed: the capture registers' upper bits). The processing tail is real and long at 8 kHz: 1.4 % of reports over 80 us, p99.9 about 119 us. With the fix, expect the 8 kHz target at the 15 floor: more wait, but it should remove most of the ~1.2 % missed reports smoke shows at 8 kHz.

Things to check on the first run:
* **`reports` must count up while you move.** If it stays 0, the endpoint filter (address 0x81, H) is wrong for your dongle's configuration: tell me, and do not use `--adaptive`.
* **`collects` should be about as many as `reports`.**
* **`waited_behind`:** reports whose processing took 125 us or more, i.e. that waited behind another. They are left out of the percentile and should be rare.

## v8 in short

* Each evaluation measures d: a capture now, minus the USB interrupt's SOF capture.
* **Inside an 8 us gate** around the estimate `phi`, it moves `phi` and drives 1 us stretches (the same sigma-delta as before, now on the estimate).
* **Outside the gate** it changes nothing but a shadow estimate. 16 samples that agree with each other move `phi` there: that is both acquisition and a real grid move. Random bad samples never agree.
* **More than 15 us from the set point, either side:** one computed stretch, `(sp - phi) mod 125`, lands on it. Stock lands on 75, at the miss cliff.
* **Unusable SOF pairs** (gap check failed, or the newest SOF still pending in the USB core) are counted and change nothing.
* **Stock's +40, `200 - d` and blind +50 cannot happen while it is set:** the evaluation leaves through stock's do-nothing exit.
* **State:** 32 bytes of dongle RAM at `0x23028000`, behind a magic word. `fine on` writes it. A wrong magic means off, and `magic_ok` in the status says so. The set point lives in TIMER131 as before, so a power cycle turns it off.

## Build, flash, use

```
sudo ./ko1 install dongle --dongle-features=+fine,+xtal --clock 128 --skip-tests --no-backup
./ko1 cfg rxservo fine on --setpoint 30      # 15..50, d units; at 8 kHz stay at or under 40
./ko1 cfg rxservo fine status
./ko1 cfg rxservo fine watch --seconds 30 --raw v8_4k.json
./ko1 cfg rxservo fine off
```

| Status field | Meaning |
|---|---|
| `state` | acquiring / locked / stretch in flight |
| `phi_us`, `shadow_us` | the estimate and the shadow, in d units (us) |
| `last_d`, `last_error_us` | the last usable sample and its distance from the estimate |
| `integrator` | the sigma-delta sum (Q8; a 1 us stretch goes out at 16384) |
| `rejected`, `sof_unusable` | samples outside the gate (locked) / unusable SOF pairs; 16-bit counts |
| `corrections`, `jumps`, `moves` | 1 us stretches, computed stretches, estimate moves (acquisition or a real grid move) |
| `evaluations` | evaluations v8 handled (stock's servo did none of them) |
| `link_ups`, `channel` | the dongle's link-up count (mod 4) and its radio channel now |
| `last_byte`, `pending` | stock's correction byte and pending flag: 1 = a fine stretch, 1..124 otherwise a computed one |
| `magic_ok` | the RAM block is intact; false means v8 is acting as off |

`watch` adds per-second rates and shares: `locked_pct`, `corrections_per_s`, `jumps`, `moves`, `rejected_pct`, `sof_unusable_pct`, `link_ups_seen`, `channel_changes`, `magic_bad_samples`.

## What to look for on hardware (v8)

1. **The hold:** `phi_median` near the set point, `locked_pct` near 100, `corrections_per_s` about 19 (your drift). Expected at both rates.
2. **Jumps and moves** should match real events. Each move is the grid moving by itself (a hop, a relink: compare `channel_changes` and `link_ups_seen` in the same second of the trace). Each jump is one stretch onto the set point.
3. **`rejected_pct` and `sof_unusable_pct`:** the bad samples, all counted and none acted on. Bursts show here and should no longer move anything.
4. **`magic_bad_samples` must stay 0.** Anything else means something else writes `0x23028000`: stop and tell me.
5. **Then the host's view:** `ko1 cfg link --seconds 10 --rate 4000` and `--rate 8000`, fine off against on, three runs each, without `watch` running.

---

# Earlier versions (v1..v7), for the record



Holds the frame arrival at a set point with 1 us corrections, instead of the coarse servo's large steps. Dongle radio core only, on top of RXSERVO, **at 4 and 8 kHz** (v4; earlier versions 4 kHz only). **It changes behaviour on the air, so it is off after every power-up, and it is not in the main build.** No new RAM.

**Status:** v1 ran on the user's dongle and did not hold (`d` 0..74 at set point 22, `age` median 212: it steered on stale data). v2 took its own fresh capture and proved that (`stale_pct` 97.7..99), but was thrown off about 9 times a second. v3 skipped stock's blind +50 and the jumps stayed, so that was not the cause. **v3 held for the first time with the dongle's `xtal` feature** (2026-11-05: set point 30, `d` median 30, 20..32, 18.8 corrections/s): the SOF-sync timer had been counting FLL16M in open loop. **v4** judges each frame against the USB interrupt's own SOF capture instead of the `usbd` thread's copy, and runs at 8 kHz too. **It held at both rates on hardware (2026-11-07, M):** d 29..31 for about 90 % of samples, 19 corrections/s, except for 1..2 bursts per 10 s in which most SOF pairs were rejected and d jumped to 71..74 (stock's large moves on bad samples). **v5 (emulation only)** guards those moves and shows more, not less (`out/analysis/xhci_clock_sync.md`). No gain is claimed: every number in `out/analysis/phase_alignment_sim.md` and `xhci_clock_sync.md` is a simulation.

## Build and flash

```
ko1 install dongle --dongle-features=+fine,+xtal      # RXFINE on the crystal clock: the servo on, the fine servo off
ko1 cfg rxservo fine status
```

Back up first, and flash the pair, as always. Use `xtal` with it: without it the fine servo never held. `ko1 install dongle` goes back to the main build.

## Use

```
ko1 cfg rxservo fine on --setpoint 30    # hold d = 30
ko1 cfg rxservo fine watch --seconds 10  # move the mouse: where d sits, corrections per second
ko1 cfg rxservo fine status
ko1 cfg rxservo fine off
```

* The set point is in `d` units: a capture taken in the radio interrupt, minus the SOF the USB interrupt captured, in us. It should sit close to RX phase, within `age`-sized error. Range 15..50, enforced in the firmware. Below 15 it does not hold in simulation: noise wraps `d` and stock's +40 brings the sawtooth back. Above 50 is too near the miss cliff.
* **At 8 kHz keep it at 40 or below** (start at 30). In the simulation d 50 at 8 kHz brings back a standing one-poll backlog (wait about 190 us instead of 80): one missed poll and every later report queues behind it. Not enforced in the firmware; H until measured.
* It acts at 4 and 8 kHz. At other rates it is RXSERVO.
* v5: the integrator is 7 bits (-64..63) and bit 7 of that status byte is `holding`. `ko1 cfg` decodes it for v5; with a v4 dongle `holding` is meaningless.
* A replug or power-off turns it off. `rxservo on` and `rxservo off` turn it off too, so set it last. It needs shift 0.
* When it is set, each link-up clears the servo's stale state, so an 8 kHz link followed by 4 kHz cannot leave blind +50 corrections behind. With it off, link-up is exactly RXSERVO's.

| Status field | Meaning |
|---|---|
| `setpoint`, `last_d`, `error` | Set point, latest sample, their difference |
| `integrator` | The running sum; a correction goes out at 64 |
| `corrections` | Count, wraps at 256 (`watch` handles that) |
| `sof_rejected` | Wraps at 256. Evaluations whose USB-interrupt SOF pair failed the 120..130 check (a SOF interrupt that ran late), and, v5, those taken while the USB interrupt was pending or active (CC1 one SOF old). Measured on v4: about 73/s at 4 kHz, 98/s at 8 kHz, bursts of 50..135 per 40 ms. v3 counted blind +50s skipped here |
| `last_d` | v5: **every** evaluated sample, d 75..124 included (earlier versions showed in-band samples only, so a bad sample above 74 was invisible) |
| `hits` | v5: stock's count of out-of-band samples in a row. While holding, a large move needs 16 (stock: 2) |
| `last_byte` | v5: the last correction sent: 1 is the fine servo; 40, 50, 106..125 are stock's large moves. `watch` counts changes to a large byte as `large_moves_seen` |
| `holding` | v5: the last in-band sample was at or below set point + 12, so the fine servo is in charge and the 16-sample rule applies. Off when the phase sits above the set point (a slow mouse, or right after acquisition): stock's 2-sample rule, as before |
| `age` | Ticks from stock's arrival capture to the servo's own capture, on frames stock captured. `None` means stock did not refresh arrival for this frame |

If the mouse is slow against the host, `corrections` stops and `last_d` climbs: the fine servo cannot act above its set point and stock's branches take over, by design.

## Measurement plan, in this order

Same mouse, surface and port, unless a step says otherwise. Move the mouse steadily at 4 kHz.

**(a) A/B the coarse servo first.** It decides whether grid moves are visible at all. Three runs each, order swapped, on the main build:
```
ko1 cfg rxservo off ; sudo ./ko1 e2e smoke --label servo-off
ko1 cfg rxservo on  ; sudo ./ko1 e2e smoke --label servo-on
./ko1 e2e compare e2e_results/*servo-off*.json --vs e2e_results/*servo-on*.json
```

**(b) Repeat the miss curve on another port and on another host.** On RXTIMELOG, `README_rxlog.md`: `ko1 cfg rxlog start --slow 64` at 4 kHz, send the JSON. Replug first. This answers whether the poll position and the cliff move.

**(c) Hold, at three set points.** Flash RXFINE. For each of d = 20, 30, 40:
```
ko1 cfg rxservo fine on --setpoint N
ko1 cfg rxservo fine watch --seconds 30
sudo ./ko1 e2e smoke --label fine-N
```
Note `d_min`, `d_median`, `d_max`, `stale_pct`, `age_max`, `corrections_per_s`. Three things to read, the first two needing only one run:
1. **`stale_pct` and `age_max`.** A high `stale_pct` confirms the diagnosis of the first run: most 4 kHz frames do not refresh stock's arrival. `age_max` then bounds how far the capture sits from the frame end.
2. **`corrections_per_s`.** Expected about 18 if the mouse is fast by 18 ppm and a 1 us stretch moves the grid by 1 us. About 3 would mean a hidden overhead per stretch. Zero with `d` above the set point means the mouse is slow here.
3. **Hold:** `d_max - d_min` should be small; jitter of a few us is expected.

**Deviation from the task:** it asks for `rxlog` at the set points. That is not possible: `rxlog` and the servo need the same two timer registers, so no build has both. `watch` shows the hold, `ko1 e2e` the late and missed share. The arrival phase in RX terms and the miss curve under the fine servo stay unmeasured until a combined build exists, which is worth building only after (c).

**(d) A/B the fine servo.** At the best set point from (c), on RXFINE, three runs each, order swapped, `fine off` against `fine on`, `ko1 e2e compare`. Pass needs: late share no worse, lost reports no worse, then p99. Any regression in tail or loss rejects it, whatever else improved. `ko1 e2e` shows regularity, not latency, so it can reject this but cannot prove a lower wait.

If the dongle or mouse misbehaves, replug the dongle, which turns it off. `ko1 install dongle` removes the code.

## v4: 4 and 8 kHz on the interrupt's SOF (AGENT_TASK_xhci_clock_sync.md)

Flash `--dongle-features=+fine,+xtal`. Same mouse, surface, port. Each step is short; send the output.

**(e) Hold at 4 kHz, then 8 kHz.** Set point 30, then 40:
```
ko1 cfg rxservo fine on --setpoint 30
ko1 cfg rxservo fine watch --seconds 30 --raw fine30_4k.json
```
Switch the mouse to 8 kHz and repeat with `--raw fine30_8k.json`. The set point lives in the dongle's timer and should survive the new link (a replug clears it); `fine status` shows it, and if it reads 0, set it again. Read:
1. **`d_min..d_max`** around the set point, as v3 with `xtal` (20..32 at 30). At 8 kHz this is new: stock's sawtooth (35 -> 79) should be gone.
2. **`corrections_per_s`** about 18 at both rates (the drift does not depend on the rate).
3. **`sof_rejected_per_s`**: a few percent of the evaluations (4000 or 8000 a second). Far more means the USB interrupt is often late or pending behind the radio interrupt: report it, do not raise the set point.

**(f) The host's view, both rates, off against on.** `ko1 cfg link --seconds 10 --rate 8000` (and `--rate 4000`), three runs each, order swapped, fine off against fine on at the best set point from (e). Also run it once with the **mouse wired at 8 kHz**: no radio, no servo. Bunching that the wired run shows too comes from the host's timestamps, not from the link, and no dongle change can remove it. The task's gates (4 kHz: late and bunched < 0.05 %, missed 0, p99 <= 255 us; 8 kHz: late and bunched < 0.30 %, missed < 0.05 %, p99 <= 135 us) are read here.

**(g) The read lock.** On the main mouse build: `ko1 cfg set stats on`, `ko1 cfg stats-reset`, one minute of motion with fine off, `ko1 cfg stats --once`; again with fine on. `lock_skip` should stay 0 both times: it counts only a capture that never landed and a lead of half a period or more, never a slot stretch (`out/stats_patch.py`).

## v5 / v6 / v7: the burst guard (2026-11-07)

On v4 (M, `v4_4k.json`, `v4_8k.json`): about 90 % of samples at d 27..33 at both rates, and every excursion came out of a burst. Most SOF pairs were rejected for 50..100 ms (50..135 per 40 ms sample against 3..4 normally), d jumped to 71..74, the integrator sat at -64, and corrections stopped for 0.5..1 s while the drift brought the phase back.

What happens (H, reproduced in the model): during a burst the USB interrupt runs late or is still pending when a frame is judged. A late SOF makes d read low and wrap to 95..124. A pending one leaves CC1 on the SOF before, so d reads high. Two such samples in a row are enough for stock's large moves.

v5, the fine servo on and holding:
* a sample taken while the newest SOF is still unhandled is rejected and counted in `sof_rejected`; CC1 is one SOF old then. **v6:** that means the USB interrupt (IRQ 134) pending or active **and** the dwc2 core's SOF flag (GINTSTS bit 3, `0x2F700014`) still set. v5 used the interrupt bits alone and rejected about 1480 samples/s on hardware (37 % of evaluations), because every USB event raises the same interrupt. The core register is read only when the interrupt shows, so a suspended core is never touched;
* stock's large moves need 16 out-of-band samples in a row instead of 2. In-band samples reset the run, rejected ones leave it. A real displacement still gets its move, 2..4 ms later;
* not holding (phase above set point + 12: a slow mouse, or after acquisition from above): stock's rules unchanged, so a slow mouse behaves as on v4 (model: identical figures).

Nothing is hidden: `last_d` now shows every sample, out-of-band ones included; `hits`, `last_byte` and `holding` are new in the status and in `watch --raw`. In the model with bursts like yours, large moves go from 0.28..0.38/s (v4) to 0.

Test: flash `--dongle-features=+fine,+xtal`, then at 4 and 8 kHz:
```
ko1 cfg rxservo fine on --setpoint 30
ko1 cfg rxservo fine watch --seconds 30 --raw v5_4k.json
```
Read `large_moves_seen` (want 0 after the first second), `out_of_band_pct` (the bad samples, now visible), `holding_pct` (near 100 with your fast mouse), `sof_rejected_per_s` (bursts should still show here: v5 refuses them, it does not remove them).

**v7** adds a link-up counter on the dongle (CC5 bits 22..23, mod 4; the set point now uses 6 bits, it never exceeds 50): `fine status` shows `link_ups` and `channel` (the dongle radio's FREQUENCY register, read only), `watch` counts `link_ups_seen` and `channel_changes` (hops). On v6 one large move (`last_byte` 50, d 30 -> 55, integrator and `holding` cleared at once) looked like a relink rather than a SOF problem: if `link_ups_seen` matches `large_moves_seen`, the jumps are radio relinks, link work rather than servo work. `rxservo on|off` rewrites CC5 and resets the count.

v4, kept as flashable files: `out/archive/rxfine_v4/README.md`.

**v7 on hardware (M, 10 s at 4 kHz):** one large move again, `link_ups_seen` 0, so not a relink. The grid jumped 30 -> 75 between two samples with no correction sent; the guard held stock's target move for 16 samples, then `200 - 75` landed it on 75. On v6 the jump was to about 124 (31 us early), then a +50. Different sizes point at the mouse restarting its slot timing, most likely at a channel hop (H). `channel_changes` against `large_moves_seen` tests that.
