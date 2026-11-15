# The stock host-SOF servo, decoded (deliverable A, 2026-10-31)

**The measured 8 kHz sawtooth is re-read in `phase_alignment_sim.md`: blind +50 when a frame beats `hid_sof_cb`, then `200 - d` onto 75 (H). The mouse's restore runs on EVENTS_COMPARE[3], the boundary itself (V, `0x23003250`), so a stretch of any size is kept, including a byte under 10.**

**First hardware run: `rxlog_results_20261031.md`.** Servo state 0 at 4 kHz and 3 at 8 kHz, the mouse fast against the host by about 18 ppm, and a sawtooth at 8 kHz, so the 116 moves/s case below is not this hardware's regime.

Labels: **V** read in the code and, where stated, run in emulation; **D** Nordic's `nrf54h20_radiocore.svd` (hal_nordic); **H** inferred, reason given; **U** unknown. Nothing here was measured on hardware.
Addresses are run addresses (dongle RAM = flash + `0x14F3C2E4`). Reference model and proof: `work/sof_servo_model.py`, `tests/test_usb_phase.py`.

```
python3 work/sof_servo_model.py check     # model == real code in Unicorn, with mutations
python3 work/sof_servo_model.py table     # d -> action
python3 work/sof_servo_model.py loop      # closed loop, model only
```

Checked in emulation (real `hid_sof_cb`, real radio interrupt from its entry, real ACK builder, real mouse apply and restore; model equal on every case): 36000 cases of the `d` grid (every timer value against nine SOF phases, every hit / pending / sequence state, ACK bytes included), 12660 gating cases (frame time against all four slot periods, CRC, special frame, latch), random SOF-callback states, random SOF/frame interleavings on the stock image and on RXABSSOF, the link-up gate for all seven polling codes, 4096 mouse cases (every byte value, four periods). Six deliberately wrong models all fail.

## Corrections to earlier notes

| Earlier claim | What the code does | Label |
|---|---|---|
| The servo runs at every rate; L4 "exists" | **The SOF state machine is started only when a link comes up with polling code `0x80` (8 kHz).** `sof_sm_start` `0x0E0B4A74` has one caller, `0x23001F4C`, behind `cmp [0x2300841D], #0x80`. At 4 kHz from a cold link `sof_state` stays 0 and the servo never evaluates | V, emulated for all 7 codes |
| Correction "moves the grid toward the host microframe"; 106..125 = "shift toward the next boundary" | A correction only ever **delays** the grid, by exactly the byte, for one slot. `200 - d` lands on `d = 75` (mod 125), not on a boundary | V |
| `hid_sof_cb` is "the servo" | The callback only stores SOF phases. The servo runs in the **radio interrupt** (IRQ 44, level 1), once per good frame | V |
| Dongle grid: "one bounded step of ~19 us per slot" | The radio interrupt **clears TIMER020 at the ADDRESS interrupt** (`+0xC` is TASKS_CLEAR, D) and runs the next slot as `period - 19`. A full re-anchor on every frame. `CC4` 17..21 means on time | V |
| IRQ 37 from "radio end -> DPPI -> EGU" | Software: `egu_trigger` `0x23000FEC` writes `EGU020` TASKS_TRIGGER[0] from the radio interrupt, after the ACK is prepared | V |
| RADIO `0x20C`/`0x218` unnamed | EVENTS_ADDRESS / EVENTS_END; `0xE0C` CRCSTATUS, `0xE10` RXMATCH, `0xED0` PACKETPTR | D |
| Slot period 125 us at 4 kHz "H"; two slots per report unknown | Table below | V |

## Rates

`link_set_rate` `0x23001700` (dongle) and `f230023D0` (mouse) agree.

| Polling | code | slot period | slots per report | report period |
|---|---|---|---|---|
| 1000 Hz | 1 | 500 | 2 | 1000 |
| 2000 Hz | 0x20 | 250 | 2 | 500 |
| 4000 Hz | 0x40 | 125 | 2 | 250 |
| 8000 Hz | 0x80 | 125 | 1 | 125 |

125, 250, 500 Hz (8, 4, 2): slot 1000 with 8, 4, 2 slots (V). Meaning of the second slot at 4 kHz (retry) is H.

## Units and sign

* Both timers tick in 1 us: the firmware itself accepts 123..127 ticks per SOF (V). TIMER131 (`0x5F9A3000`, D) has PRESCALER 4.
* `d` is `(arrival - SOF capture) mod 250` in us, compared as a byte: `a < b ? a - 6 : a`, minus `b`. Positive = frame end after the SOF.
* The byte is added to the mouse's CC3 for one slot: **unit us, sign later only** (V). Range in use 40, 50, 106..125.

## SOF side: `hid_sof_cb` `0x23001908`, thread `usbd`

Once per SOF (only hid_0's ops table `0x0E0C3950` has a `sof` entry; hid_1 and hid_2 have none: V). `enabled` `0x230083C5` is set at timer set-up.

| State | Does |
|---|---|
| 3 | `prev = cur; cur = low byte of a software capture of CC0`. RXABSSOF: `prev = CC2; cur = CC1`, taken in the interrupt |
| counting | count SOFs; past 0x40: state 1 clears the timer -> 2; state 2 reads CC0: 123..127 -> CC3 = 250, SHORTS = 8, state 3; 998..1002 -> CC3 = 1000, state 3; else back to 1 |

## Frame side: radio interrupt, state 6, EVENTS_END (`0x23001D90`)

`t = CC4 + CC5` is the time from the slot boundary to the frame end (CC4 kept at the ADDRESS interrupt, CC5 now). `special` = `(word & 0xFF00FF00) == 0x02000300`; it latches `0x23008419`. `crc` = CRCSTATUS 1 and RXMATCH expected.

| Condition | Effect on the servo | Address |
|---|---|---|
| `t <= 51` and `t < period` | **Only here is `arrival` refreshed**, if `sof_state == 3`. Then CC3 = period - 19 if crc | `0x23001DE0` |
| 51 < `t` < period - 80 | evaluate if crc, with the old arrival | `0x23001FA2` |
| period - 80 <= `t` < period, not special, latch clear | return: no ACK, no evaluation | `0x2300208C` |
| same, latch set | evaluate if crc, old arrival | `0x23002098` |
| `t >= period` (second slot) | evaluate if crc, old arrival | `0x230020FC` |
| special frame | never evaluates | `0x23001E48` |
| crc bad | never evaluates | `0x23001E08` |

Consequence (V): a retry that lands late is evaluated against the arrival phase of an **earlier** frame. Whether `t <= 51` holds in normal running depends on the frame's air time, **U**; if a frame took longer the capture would never happen.

## The evaluation (`0x23001E4A`, `0x2300215A..0x230021EA`)

Runs for a good, non-special frame in `sof_state 3`.

```
if pending and the frame's header bit 1 == (seq_down + 1) bit 0:   # the mouse took the correction
    pending = 0; hits = 0; no evaluation (cur stays)
elif cur == 0xFF:                                  # no SOF handled since the last evaluation
    byte = 50; pending = 1                         # at once, no hysteresis
elif (cur - prev) not in 120..130:                 # phase_diff, 250 circle
    cur = 0xFF
else:
    d = arrival - cur
    d > 124:   cur = 0xFF                          # hits and pending untouched
    d <= 74:   pending = 0; hits = 0; cur = 0xFF
    d 75..94:  hits += 1; if hits >= 2: byte = 200 - d; pending = 1; hits = 0;  cur = 0xFF
    d 95..124: hits += 1; if hits >= 2: byte = 40;      pending = 1; hits = 0;  cur = 0xFF
```

Hysteresis: two hits in a row of any out-of-band kind, cleared by one in-band sample; a rejected sample leaves it alone. `ack_payload_build` `0x230015C4`: `pending` puts `0xAA {byte}` in the ACK of this same frame, ahead of queued data and of the `0xA8` keep-alive. It repeats until the mouse's sequence bit shows it was taken.

**`cur = 0xFF` after every evaluation is the key to the gap check.** The check needs two SOFs handled since the last evaluation.

| Case | Result | Label |
|---|---|---|
| 4 kHz, frames 250 us apart | two SOFs fit between evaluations: the check passes | V logic, H cadence |
| 8 kHz, frames 125 us apart, stock | one SOF between evaluations, so `prev = 0xFF`. The test then passes only by accident, for `cur` in 125..135. Model: **94 % of samples rejected** | V (all 250 values run on the real code) |
| 8 kHz, RXABSSOF | `prev` comes from CC2, always valid: **no sample rejected** | V |
| `cur == 0xFF` at a frame | no SOF handled for a whole frame spacing: the blind +50 | V |

## Mouse side (`0x2300217C..0x230021E2`, `0x23002A32`)

An ACK whose header bit 1 equals the mouse's `0x2300B203` and whose payload starts `0xAA`: flip `0x2300B203`, CC3 = period + byte, CC2 = CC3 - 0x11, CC1 = CC3 - 0x10, CC0 = CC4 = 0, CC5 = CC3 - 0x2F, CC6 = CC3 - 0x0A, flag `0x2300B173` = 1. CC3 is moved in the running slot, the timer is not touched. At the slot end, `0x23002A32` puts CC3 back to the period. **One slot is stretched by exactly `byte` us; all later slots keep the period** (V, every byte value emulated; the restore was run in mode 1, mode 2's path `0x23002A7E` was read, not emulated).

## What the closed loop holds

`landing`: `d` 75..94 -> **75** (mod 125, all of them); `d` 95..124 -> 10..39. So `d = 75` is a set point written into the arithmetic, not a band edge by chance.

Since the grid can only be delayed, the regime depends on the sign of the mouse's clock against the host's (H: from the decoded logic plus the model; the sign is **U**).

| Mouse against host | Regime | Held arrival |
|---|---|---|
| Slow (frames later each slot) | climbs to 75, then +~125 us stretches, which change the phase by the small amount it overshot | ~75, tight |
| Fast (frames earlier each slot) | falls through 0 to 124, +40 back to ~39 | sawtooth ~39 down to 0, one +40 per ~40 us of drift |
| Within a few ppm | no correction for many seconds | wherever it is, inside 0..74 |

Model (`loop`; latency 8 +- 3 us, jitter 1 us, 6 s, four start phases). **Parameters unmeasured; shows the shape, not the size.**

| Rate | Drift | Capture | Moves/s | True phase p1 / p50 / p99 | Gap-rejected |
|---|---|---|---|---|---|
| 8 kHz | +20 ppm | thread (stock) | 8.9 | 56 / 85 / 116 | 94 % |
| 8 kHz | +20 ppm | ISR (RXABSSOF) | **116** | 71 / 74 / 77 | 0 |
| 8 kHz | -20 ppm | both | 0.4 | 18 / 45 / 68 | 94 % / 0 |
| 8 kHz | +-2 ppm | both | 0 | stays where it started | 94 % / 0 |
| 4 kHz (only if it was started) | +20 ppm | thread | 22 | 74 / 78 / 82 | 19 % |
| 4 kHz from a cold link | any | any | 0 | free run through 0..125 | not running |

Each move at `d ~ 75` is a stretch of about 123 us: at +20 ppm it would land on the read lock as a phase step many times a second. **So RXABSSOF, the current main dongle build, makes the servo work at 8 kHz, and in the mouse-slow regime that means many large grid moves where stock made few (H, model).** RXABSSOF did not touch the 4 kHz cold-link case.

## How it depends on the mouse's grid

Phase only: everything is mod 125, the slot period sets how often samples come. The set point does not depend on the rate. The grid offset of the slot boundary to the frame end (air time) is inside `arrival`, so `d` is the frame **end** at the radio interrupt, against the SOF at the capture (thread or USB interrupt). In stock the thread's latency shifts `d` down by that latency, which is why the true phase in the table sits above 74 at 8 kHz.

## The `syncstat` observation, re-read

`dongle_flow.md` records value-50 corrections at 4 kHz and none at 1 or 2 kHz, and blames late SOF events. New reading (**H, unproven**): at 4 kHz from a cold link the servo does not run, so a value-50 needs `sof_state == 3`, so an **8 kHz link earlier in that power cycle**. After it, the timer is stopped (`sof_timer_stop`) but `sof_state` stays 3; captures read a stopped timer, the gap check fails for every sample, and the only output left is the blind +50 whenever no SOF was handled between two evaluations. It predicts: value 50 only, and only after 8 kHz was used without replugging. The test is in `usb_submit_phase_design.md`.

## Open

* Whether `t <= 51` holds: air time, **U**. `rxlog` does not show it directly; RX phase does show the frames reach the ISR.
* Which is the sign and size of the drift, **U**. `rxlog --slow` shows it.
* Why stock's 8 kHz gap check rejects most samples: a bug or intended thinning, **U** (the behaviour is V).
