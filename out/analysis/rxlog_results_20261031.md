# First RXTIMELOG results (2026-10-31)

**Re-read from the raw logs: `phase_alignment_sim.md`.** It corrects the miss curve (the 7 % at 65 and 6 % at 75 are late SOF hooks, not missed polls), the sawtooth (four jumps; most likely blind +50 then a landing on d = 75, not d wrapping) and the 34 us RX offset (about 10). The data below stand; those readings do not.

Source: `run_4k.json`, `slow_4k.json`, `run_8k.json`, `slow_8k.json`, about 4080 records each, from the user's dongle and PC. Labels: **M** measured here, **H** inferred, **U** unknown. One session, one host, one port: not yet shown to repeat. Logged on a build that adds hook cost. Whether the user's two `probe` sums matched is not recorded in the files.

## Log defect

DISP, SUBMIT, ARM and DONE all read 0: they use CC6 and CC7, and TIMER131 has only 6 capture registers. RX (CC5) and COLLECT (CC4) are good, and so are the phases against the SOF interrupt. So the stage split (dispatch, submit, arm) is **not measured**; the total is, through the miss curve below. Phases are relative to the RXABSSOF SOF hook, not the SOF edge.

## Results

| Quantity | 4 kHz | 8 kHz | Label |
|---|---|---|---|
| `sof_state` | 0: servo not running | 3: running | M, confirms the start gate |
| Poll, COLLECT after the SOF hook | 3..5 us in most frames, sweep 3..9 | modes 4..5 and 8..9, up to 14 | M |
| Arrival phase in the short run | 19..21 | 45..54 | M |
| Arrival over seconds | sweeps the whole microframe | stays in 32..85 | M |
| Wait, RX to collected, over the sweep | mean 101, p1 45, p99 166, max 175 | mean 75, p1 52, p99 102, max 181 | M |
| Mouse grid against host | falling 18 us/s: mouse about 18 ppm **fast** | same direction | M at 4 kHz; H at 8 kHz from the falling segments |
| TIMER131 against host | runs about 0.18 % slow per RX spacing (249.5 ticks per 250 us report) | | H: from RX spacing, sets `timer_ppm` near 1800, not 5 |
| Slots without a frame, 4 kHz | about 3 % in the short run | | M |

## The miss curve (`slow_4k`, 5 us bins, about 15..34 frames each)

Missed = collected one poll later than this microframe's.

| RX phase | 60 | 65 | 70 | 75 | 80 | 85 | 90 | 95+ |
|---|---|---|---|---|---|---|---|---|
| Missed % | 0 | 7 | 3 | 6 | 10 | 48 | 94 | ~100 |
| Mean wait | 69 | 64 | 61 | 57 | 61 | 104 | 154 | 157 falling |

So from RX to collectable takes about 40 us at the median (129 - 88), with a tail reaching at least 60 us (H: derived from the curve, not a direct timing). README_latency's 10..30 us is too low, partly by hook cost. Small samples: a bin's 3 % or 7 % is one or two frames.

## The servo at 8 kHz

`slow_8k` is a falling sawtooth: 35 -> 79, 34 -> 78, 35 -> 80, plus smaller steps (+18..+35), six jumps in about 5.5 s, no ~123 us moves. It matches the decoded mouse-fast regime in shape. It bottoms at RX phase 34, not 0, which fits the firmware's `d` wrapping if RX is logged about 34 us after the arrival capture (H: RX fires after the ACK is prepared). The small steps are unexplained (U: decimation can hide a part of a jump). **The 116 moves/s prediction is the mouse-slow regime and does not apply here**, on this mouse and this host.

## What this changes

* Poll position: about 4 us after the SOF hook, not the 15 assumed.
* Moving the band later is not useful: the sawtooth's top already reaches 85, the edge of the cliff.
* **The measured gain case is the servo at 4 kHz**: 8 kHz with the servo has p99 102 against 166 for 4 kHz free-running, and mean 75 against 101. Different rates, so this is evidence, not a result for 4 kHz.
* Possibly a small move *earlier*, 5..10 us, to bring the top of the sawtooth off the edge.
* Mouse fast means step 3 works with a stock mouse: stretches of 1..2 us could replace the +40 sawtooth and hold one phase near RX 60.

## Next

1. Repeat `slow_4k` on another run or port for poll stability.
2. Rebuild the log with valid stage timing only if the split matters; the design above does not need it.
3. Build step 1 as a setting, default off.

## RXSERVO, simulated with these values (2026-10-31; built, not flashed)

`usb_phase_sim` with poll 4, processing 25..50 plus a 5 % tail to +40, drift -18 ppm, timer 1800 ppm, 4 kHz, 16 runs. Wait from frame end, us. Still a model; the processing split is inferred.

| | mean | p1 | p99 | spread | moves/s |
|---|---|---|---|---|---|
| free run (today) | 106 | 32 | 170 | 137 | 0 |
| servo, shift 0 | 105 | 72 | 127 | 55 | 0.5 |
| servo, shift -5 | 109 | 75 | 132 | 57 | 0.7 |
| servo, shift +10 | 97 | 64 | 119 | 55 | 0.5 |

The servo's gain here is **consistency, not mean**: the spread falls by more than half, the mean does not move at shift 0. The model puts arrival at the firmware's `d`; the measured sawtooth tops out near the cliff in RX terms, which the model does not reproduce, so its +10 row is not a reason to shift later. Shift starts at 0 and any change comes from measuring it.
