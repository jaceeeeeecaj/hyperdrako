# The fine servo (`RXFINE`, `ko1 cfg rxservo fine`)

Holds the frame arrival at a set point with 1 us corrections, instead of the coarse servo's large steps. Dongle radio core only, on top of RXSERVO, 4 kHz only. **It changes behaviour on the air, so it is off after every power-up, and it is not in the main build.** No new RAM.

**Status: the first version ran on the user's dongle and did not hold** (`d` 0..74 at set point 22, `age` median 212: it steered on stale data). The second version took its own fresh capture and proved that (`stale_pct` 97.7..99); it held `d` for about 100 ms at a time, then something threw it off about 9 times a second. The third version skipped stock's blind +50 and the jumps did not change, so that was not the cause. **It does not hold and is worse than the coarse servo: keep it off.** No gain is claimed: every number in `out/analysis/phase_alignment_sim.md` is a simulation.

## Build and flash

```
ko1 install dongle --dongle-features=+fine      # RXFINE: the servo on, the fine servo off
ko1 cfg rxservo fine status
```

Back up first, and flash the pair, as always. `ko1 install dongle` goes back to the main build.

## Use

```
ko1 cfg rxservo fine on --setpoint 30    # hold d = 30
ko1 cfg rxservo fine watch --seconds 10  # move the mouse: where d sits, corrections per second
ko1 cfg rxservo fine status
ko1 cfg rxservo fine off
```

* The set point is in `d` units: a capture taken in the radio interrupt, minus the SOF, in us. It should sit close to RX phase, within `age`-sized error. Range 15..50, enforced in the firmware. Below 15 it does not hold in simulation: noise wraps `d` and stock's +40 brings the sawtooth back. Above 50 is too near the miss cliff.
* A replug or power-off turns it off. `rxservo on` and `rxservo off` turn it off too, so set it last. It needs shift 0.
* When it is set, each link-up clears the servo's stale state, so an 8 kHz link followed by 4 kHz cannot leave blind +50 corrections behind. With it off, link-up is exactly RXSERVO's.

| Status field | Meaning |
|---|---|
| `setpoint`, `last_d`, `error` | Set point, latest sample, their difference |
| `integrator` | The running sum; a correction goes out at 64 |
| `corrections` | Count, wraps at 256 (`watch` handles that) |
| `blind_skipped` | Blind +50s skipped, wraps at 256: moments no SOF had been handled since the last evaluation |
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
