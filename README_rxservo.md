# The stock servo at 4 kHz (`RXSERVO`, `ko1 cfg rxservo`)

The main dongle build runs the stock host-SOF servo at 4 kHz, where stock never starts it from a cold link. **On from power-up, at the user's request for testing.** No logging, no RAM. The on-by-default build has only passed emulation; the earlier off-by-default build has run on a dongle, and its commands worked.

## Why

At 4 kHz the frame arrival sweeps the whole microframe, so the wait for the host's poll changes slowly from about 20 to about 170 us. At 8 kHz the servo holds it in a band. Measured at 8 kHz against 4 kHz: mean 75 against 101 us, p99 102 against 166 us. Whether 4 kHz gets the same is what this build tests. In the simulation the gain is **consistency, not mean**: the spread falls from about 137 to 55 us, the mean hardly moves. (`out/analysis/rxlog_results_20261031.md`)

## Build and flash

```
ko1 install dongle               # servo on from power-up
ko1 install dongle --servo off   # servo off from power-up
```

Keep the backup. The previous main build, `RXLAYOUTABSSOF`, is still available by hand: `ko1 patch RXLAYOUTABSSOF ...`, then `ko1 fw --device receiver flash`.

## Use

```
ko1 cfg rxservo status
ko1 cfg rxservo on              # at 4 kHz
ko1 cfg rxservo on --shift -5   # band 5 us earlier; -30..30
ko1 cfg rxservo off
```

* With it **off**, the build behaves like `RXLAYOUTABSSOF`, plus a few instructions at each SOF.
* `sof_state` in `status` goes 1, 2, 3 within about 10 ms of the link coming up, or of `on`. 3 means running.
* `on` and `off` here last until the next replug or power-off, then the installed default applies. They survive a link drop.
* It only acts at 4 kHz. Other rates behave as in your main build.

## What to watch

The mouse's slot grid starts moving at 4 kHz, about once a second on your setup, by about 40 us. **Your read lock sees each move as a phase step.** That is the risk, and the dongle cannot see it. Compare:

```
ko1 cfg rxservo off
sudo ./ko1 e2e smoke --label servo-off
ko1 cfg rxservo on
sudo ./ko1 e2e smoke --label servo-on
./ko1 e2e compare e2e_results/*servo-off*.json --vs e2e_results/*servo-on*.json
```

Run it three times each, swapping the order. If late reports or lost reports get worse, turn it off, whatever it feels like. If the dongle or mouse misbehaves, replug the dongle: `ko1 cfg rxservo off` or `ko1 install dongle --servo off` takes the servo out.

Do not raise `--shift`.

The sawtooth measured at 8 kHz (35 -> 79) most likely does not apply at 4 kHz: it needs a path that only runs at 8 kHz, so the servo here behaves differently, and where it sits is not known: the first fine-servo run suggests most frames at 4 kHz do not refresh its phase reading (`out/analysis/phase_alignment_sim.md`). First A/B, fast motion, 2 runs a side: late 0.94 -> 0.22 %, p99 375 -> 255 us. The fine servo, which holds a set point instead, is `README_rxfine.md`.
