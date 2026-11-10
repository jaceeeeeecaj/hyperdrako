# The chain on the host's SOF clock: audit, simulation, RXFINE v4 (AGENT_TASK_xhci_clock_sync.md, 2026-11-07)

Labels: **V** read in the code or run in emulation; **M** measured on the user's hardware; **D** `nrf54h20_radiocore.svd`; **H** inferred, reason given; **U** unknown. **Every wait, miss and hold figure here is a simulation. No gain is claimed.**

```
python3 out/rx_fine_patch.py check official-firmware/54H_dongle_Cpurad_App_v01.09.02.05.hex patched_RXFINE_RAD.hex --mutations
python3 work/usb_phase_sim.py converge --seconds 4 --trace 24      # results: xhci_clock_sync_sim_results.txt
python3 work/usb_phase_sim.py gates --seconds 10 --runs 4
```

## A. What each build servos against today

The chain the request asks for, host SOF → dongle timer → mouse grid → mouse read timer, **exists** (V). The open questions are at which rates it holds, and how the SOF reaches it.

| Build | 4 kHz | 8 kHz | SOF reference at the evaluation | Label |
|---|---|---|---|---|
| stock | **not running**: the SOF state machine starts only for polling code `0x80` (`0x23001F48`) | coarse: band d 0..74, `200 - d` lands on d 75, +40 above 94, blind +50 when no SOF was handled | `cur`, a software capture in the `usbd` thread, after the queue hop | V |
| RXABSSOF (`sof`) | as stock | as stock | the USB interrupt captures the SOF (`0x0E0B80CE`, CC1; CC2 = previous). `hid_sof_cb` in `usbd` still copies them into `cur` / `prev` | V |
| RXSERVO (`servo`, main build) | coarse, as stock's 8 kHz law, on from power-up | stock | as RXABSSOF | V |
| RXFINE v3 (`fine`, off by default) | 1 us steps at a set point; blind +50 skipped and counted | stock | as RXABSSOF; a frame that beats `usbd` finds `cur = 0xFF` and is skipped | V |
| **RXFINE v4** (this task) | 1 us steps | **1 us steps** | **CC1 / CC2 read at the evaluation**: no dependence on `usbd` | V (emulation) |

On hardware (M): RXFINE v3 never held until the dongle's `xtal` feature (TIMER131 on the crystal instead of FLL16M in open loop); with it, d held at 20..32 around set point 30, 18.8 corrections/s, which is the measured drift of 18 ppm at 1 us per correction.

### The original request's mechanisms, checked

| Request | Finding | Label |
|---|---|---|
| DPPI from `USBHS->EVENTS_SOF` to a timer capture | No such event: USBHS publishes `EVENTS_CORE` only, the OR of every unmasked dwc2 interrupt, cleared in the ISR (`usb_poll_signal.md` row 5). An edge per SOF cannot be told from an edge per transfer, and a cause during a pending one gives no edge | D, V |
| Capture into CC2 / CC3 | CC0 stock + fine capture, CC1 / CC2 SOF pair, CC3 the period compare (`SHORTS` clear at 250), CC4 / CC5 servo state. Six registers, all used | V, M |
| `phi_usb_commit`: arm the endpoint at a phase | `report_submit` only queues; the dwc2 thread (cooperative -8) arms the endpoint. No hook can time it. Hold-and-release lost to immediate submit in every model run | V, H |
| `sof_parity` at 4 kHz | The timer period is 250 ticks = two microframes. Holding the phase mod 125 holds the parity, because the grid only moves by stretches and the largest fine stretch is 1 us | V, H |
| Signed PI | The byte is unsigned and only delays the grid (every value emulated, `sof_servo.md`). See B for the law | V |
| `RXSERVO` / `RXFINE` already PI? | RXSERVO: stock's bang-bang with hysteresis (two hits) and fixed bytes. RXFINE: a sigma-delta on the clamped proportional error, threshold 64. Because a correction moves the grid permanently, the plant integrates, so this is a type-1 loop on phase with no deadband | V (code), H (loop type) |

## The benchmark symptoms

**4 kHz, 850 ms band of 0.125 / 0.375 (H).** A report that misses its poll is collected one microframe later (375) and the next one on time (125). From the measured miss curve the zone between 3 % and 97 % misses spans RX about 75..92, roughly 17 us. At the measured 18 us/s that takes about 0.9 s to cross, which matches the band. The capture therefore ran with the arrival phase **not held**: a stock dongle, `rxservo off`, or RXSERVO not yet in state 3. The model's free run gives late 1.1 % and missed 1.1 % at 4 kHz.

**4 kHz, spikes every 1..1.6 s (H).** README_rxservo.md: "the mouse's slot grid starts moving at 4 kHz, about once a second on your setup, by about 40 us" under the coarse servo. Each move is a phase step for the read lock: one report with a late read. The fine servo replaces these with 1 us steps at about 18/s.

**8 kHz, late 5.5 %, bunched 6.2 %, missed 0.32 % (H, mostly not the arrival phase).**
* The model with the stock 8 kHz servo gives late 0.01 %, so the sawtooth alone does not produce 5 %.
* **Bunched** means two reports under 62.5 us apart. A High Speed interrupt endpoint with `bInterval 1` carries at most one transaction per microframe, so two reports cannot leave the device less than about 125 us apart. A bunched pair must be timestamped close together **on the host**: xHCI interrupt moderation or DPC batching would do it (H). Firmware cannot change that.
* The other candidates are RF: empty slots (about 3 % at 4 kHz, M), retries, and a dongle without `xtal`, whose TIMER131 wanders by about 2000 ppm (M on the mouse's same clock). Each is a measurement, not a servo change.
* To tell them apart: both `ko1 cfg link` and MousePlotter timestamp on the host (Windows raw reports, with scheduling jitter: README_e2e_polling.md), so neither can show what left the device. The baseline is the same capture **wired at 8 kHz** (no radio, no servo): bunching that is there too is host-side. Then the stock dongle, then the fine servo.

## B. Simulation

`usb_phase_sim.py` with the measured parameters (drift 18 ppm fast, miss curve, RX offset 10, 3 us jitter), dongle on `xtal`, 3 % of SOF interrupts late by 8..14 us.

### Convergence (set point d 40)

| Rate | Law | From 25 us early: mean within 1 us after | Steady bias, firmware's d | rms | corrections/s |
|---|---|---|---|---|---|
| 4 kHz | firmware (P, sigma-delta) | **88 ms** | **-0.32** | 3.04 | 18.0 |
| 4 kHz | PI, ki 1/64 | 338 ms | +0.16 | 3.12 | 18.0 |
| 4 kHz | PI, ki 1/16 | 562 ms | +0.45 | 3.20 | 18.0 |
| 8 kHz | firmware (P, sigma-delta) | **62 ms** | **-0.11** | 3.06 | 18.0 |
| 8 kHz | PI, ki 1/64 | 413 ms | +0.34 | 3.16 | 18.0 |

From 8 us late every law takes about 410 ms: only the drift can bring the phase down (8 us at 18 us/s). The trace from below (4 kHz, 25 ms windows, mean error in us): -21.0, -12.3, -5.0, -0.9, -0.1, +0.1, +0.9, -0.2, 0.0, +0.2, … It decays to zero and stays there; there is no deadband to bounce in.

**Decision: no PI.** The firmware's bias is -0.32 us at 4 kHz and -0.11 at 8 kHz. That is a third of a timer tick and a tenth of the jitter, and it matches drift / gain (18 us/s against 4000/64 per second: 0.29). A PI removes that bias only when its integral can go negative, and with a delay-only byte it cannot. Clamped at zero it overshoots (+0.16..+0.61), settles 4 to 7 times slower and adds rms. The PI law exists in the model only (`Fine.ki`).

### Host-side figures (`gates`, 4 runs of 10 s, every slot carries a frame)

| | 4 kHz late / bunched / missed % | 4 kHz ivl p99 | 4 kHz wait / p99 | 8 kHz late / bunched / missed % | 8 kHz ivl p99 | 8 kHz wait / p99 |
|---|---|---|---|---|---|---|
| free run | 1.10 / 1.12 / 1.09 | 375 | 106 / 169 | 0 / 0 / 0 | 128 | 214 / 299 |
| coarse (RXSERVO 4k, stock 8k) | 0 / 0 / 0 | 253 | 94 / 116 | 0.01 / 0 / 0.01 | 128 | 197 / 223 |
| fine v4, d 30 | 0 / 0 / 0 | 253 | 88 / 96 | 0 / 0 / 0 | 128 | 88 / 95 |
| fine v4, d 40 | 0 / 0 / 0 | 253 | 78 / 86 | 0 / 0 / 0 | 128 | 78 / 85 |
| fine v4, d 50 | 0.01 / 0.01 / 0.01 | 253 | 68 / 76 | 0 / 0 / 0 | 128 | **193 / 200** |
| fine v4 d 40, mouse **slow** 18 ppm | 5.2 / 4.9 / 5.0 | 377 | 63 / 175 | 0.25 / 0 / 0.25 | 128 | 171 / 182 |

What it says, tail first:
* **At 8 kHz the intervals do not show the problem, the wait does.** Free run and coarse look clean in the intervals but carry a standing one-poll backlog: wait about 200 us instead of about 80. Once one report misses its poll, every later one queues behind it, and with no empty slot nothing drains the queue (H; real links have about 3 % empty slots, which drain it). The fine servo at d 30..40 removes the backlog in the model. **At d 50 the backlog returns at 8 kHz**, so the 8 kHz set point must stay at or under 40 until measured.
* At 4 kHz the coarse servo already meets the interval gates in the model. The fine servo's gain is in the wait (p99 116 → 86) and in replacing about 0.4 large grid steps per second with 1 us ones.
* **A slow mouse** (drift of the other sign) cannot be held: the byte only delays, so the phase rises through the set point into stock's regime. At 4 kHz that regime is worse than the coarse servo in the model. The user's mouse is fast (M); another mouse may not be.

Unmeasured: the arrival jitter at 8 kHz with the servo on, the late-hook rate at 8 kHz, the RX offset (10 is a fit), and whether host-side batching explains "bunched".

## C. RXFINE v4 (`out/rx_fine_patch.py`, profiles RXFINE / RXFINEOFF, feature `fine`)

Two changes over v3, both in the tail (no new RAM, no change in the RAM block):

1. **`rf_eval`**: with the fine servo active, after taking its own arrival capture, it loads CC1 (latest SOF) and CC2 (previous) and stores their low bytes into `cur` (`0x230083C1`) and `prev` (`0x230083C0`), then returns as the two replaced instructions would (r2 = &cur, r3 = cur). Stock's evaluation runs unchanged on that pair:
   * the 120..130 gap check now rejects exactly the late or still-pending interrupts. A rejected pair is counted in CC4 16..23 (`sof_rejected`, which counted blind +50s in v3);
   * if the radio interrupt runs ahead of a pending USB interrupt, CC1 is one SOF old: d reads 125 or more, stock marks it invalid, and nothing moves;
   * the blind +50 path is unreachable while the servo is active (CC1's low byte is a timer value 0..249, never 0xFF). v3's skip code is gone.
2. **Rate gate**: `rf_eval` and `rf_band` accept polling codes `0x40` and `0x80`. At 8 kHz stock's own servo already sends 0xAA (M: the sawtooth); v4 only changes the bytes.

Off (set point 0), or at any other rate: exactly v3's off path, which is RXSERVO's.

Code: 536 bytes (v3: 510), 3102 bytes free behind it. Radio interrupt, one evaluated frame with the servo on: 94 instructions in the tail at 4 kHz, 98 at 8 kHz (v3: 84; counted in emulation).

Keystone encoded the two absolute `b.w` exits into RXSERVO's tail 2 bytes off at v4's alignment, and the checker's branch rule caught it. They are now encoded by hand (`b_w_bytes`) and assembled again at the same size.

### Checked (V, emulation on the real image; `check --mutations`)

111 324 cases, PASS; 17 mutations, all caught (new: `isr`, the reload left out, 30 failures; `rej`, the gap bound off by one, 2; `rate8`, 8 kHz refused, 6830).
* every d × set point × integrator × state class at rates 0x20 / 0x40 / 0x80 against the model;
* thread behind (`cur = 0xFF`) with a valid interrupt pair at 4 and 8 kHz: judged on CC1, no +50. Fine off or another rate: stock's +50;
* interrupt pairs 113, 137 and 0 apart are counted and change nothing else; a pending SOF (d 145) is invalid; the 250 wrap both ways;
* closed loop on the real interrupt at both rates, with the thread behind on every third frame: held 20..32 around 26, no correction above the set point, no blind +50;
* write guard on `rf_eval`: RAM only arrival, cur, prev; on TIMER131 only the capture task, CC0, CC4, CC5; r1, r4..r8 kept;
* **the mouse keeps a 1 us stretch for exactly one slot in slot modes 1 and 2** (`0x23002A32`, `0x23002A7E`; mode 2 is emulated for the first time).

Not checked: anything on hardware.

## D. Mouse side

* The mouse applies the byte to its slot timer in the running slot (CC3 = period + byte, `0x2300217C..0x230021E2`) and restores it at that slot's end, in both modes (V).
* **`LOCK_SKIP` cannot count because of a stretch (V, `out/stats_patch.py` `_lock_block`).** It counts exactly two things: a capture that never landed (`_capture` → `lskip`), and a lead of R/2 or more. Neither reads the slot length. A stretch of 1 us, or stock's 123, only moves the slot end, so the next retime captures a later count. A read that has already been missed is the rescue path, a different counter (`LOCK_RESCUE`).
* What a stretch does cost: the read was scheduled on the old grid, so for one report it lands `byte` us earlier against its frame (H, README_latency.md: the lock re-converges in one report). 1 us at 18/s against 40..123 us at about 0.4/s under the coarse servo.
* The lean lock (`plock` module) has a deadband of 8 us; a 1 us grid step stays inside it (H, from the deadband; not run together).
* Nothing to build on the mouse. The two loops act on different timers: the dongle on the slot grid, the lock on the read timer, which follows the grid. The measurement is in README_rxfine.md.

## Open, for the user

1. Flash RXFINE v4 with `xtal` (`--dongle-features=+fine,+xtal`); `fine watch` at 4 and at 8 kHz, set point 30, then 40.
2. Same session: `ko1 cfg link` and MousePlotter, fine off against on, at both rates, plus the mouse **wired at 8 kHz** as the host-side baseline. Bunching that the wired run shows too is not the link's.
3. `lock_skip` from `ko1 cfg stats --once` with the fine servo on against off (expected: both 0).

## Hardware run of v4, and v5 (2026-11-07)

**M, `v4_4k.json`, `v4_8k.json` (10 s each, set point 30, dongle on `xtal`):**

| | 4 kHz | 8 kHz |
|---|---|---|
| samples in d 27..33 (after pull-in) | 88 % | 90 % |
| corrections/s | about 19 | 18.75 |
| `sof_rejected`, quiet | about 73/s (1.8 % of evaluations) | about 98/s (1.2 %) |
| bursts | 1 (t 6.3..6.6 s) | 2 (t 2.2 s, 9.1 s) |

The 4 kHz pull-in from d 14 took about 100 ms; the simulation gave 88 ms from 25 us early. 8 kHz held for the first time on any build. The quiet reject rate is below the 3 % assumed in B.

Every excursion is a burst: most SOF pairs rejected for 50..100 ms (50..135 per 40 ms sample), d to 71..74, integrator at its floor, corrections stopped for 0.5..1 s. Cause of the bursts: U (the 20 ms status polling of `watch` itself is a suspect).

**Mechanism (H, reproduced in the model with bursts in which the SOF interrupt runs 0..80 us late):** a late SOF capture makes d read low and wrap into 95..124. A frame judged while the USB interrupt is still pending reads the SOF before, so d reads high: in the model this single sample is what set off the large moves. Two out-of-band samples in a row are stock's whole hysteresis, which then sends +40 or `200 - d`.

**v5 (emulation only).** With the fine servo active **and holding**:
1. `rf_eval` reads the NVIC pending and active bits of IRQ 134 (USBHS, SVD; the image's sw ISR table holds `usbhs_isr` at index 134, beside EGU 37, timer 40, radio 44). If either is set, prev = cur: stock's gap check rejects the pair, and `sof_rejected` counts it.
2. The hysteresis compares of the late and target branches (`0x230021A4`, `0x230021C8`; `uxtb; cmp #1` replaced by `bl` to the veneer, dispatched by lr in `rf_entry`) use 16 instead of 2.
3. **Holding** is CC4 bit 7 (the integrator is 7 bits, -64..63). `rf_band` sets it on an in-window sample (d <= sp + 12) and clears it above. Link-up and `fine on` clear it.

Not holding means stock's rules: a slow mouse rises above the window and keeps v4's behaviour. A hit threshold without the flag made a slow mouse worse at 4 kHz (late 4.8 → 9.5 % at 16 hits in the model), which is why the flag exists.

**Unmasking, as asked:** `last_d` records every sample stock evaluates, the out-of-band ones too (stock's own d, its byte quirk included). The status adds `hits`, `last_byte` (40 / 50 / 106..125 marks a large move) and `holding`; `watch` reports `out_of_band_pct`, `large_moves_seen`, `hits_max`, `holding_pct`, and saves all of them with `--raw`.

Model (bursts 0.15/s, 80 ms, 0..80 us late, 2 % ordinary late hooks; 10 runs of 20 s): large moves after acquisition 0.28 → 0 /s at 4 kHz and 0.38 → 0 /s at 8 kHz. Slow mouse identical to v4 (4.83 % and 0.22 % late). `gates`: 4 kHz interval p99.9 314.6 → 254.4; 8 kHz wait p99 218 → 95.

Checker: 111 716 cases, PASS; 23 mutations all caught (new: `hits`, `hits-gate`, `last`, `hold`, `hold-gate`, `pending`). Cost: 112 / 116 tail instructions per evaluated frame at 4 / 8 kHz (v4: 94 / 98), plus about 25 on an out-of-band sample. Code 746 bytes, 2892 free behind it.

### v5 on hardware, v6

v5 ran on the user's dongle (M, 3 s right after `fine on`, so mostly pull-in): `last_byte` 1 and `holding` confirm the build; `hits_max` 13 (< 16); `out_of_band_pct` 23 %, now visible; **`sof_rejected` 1480/s, about 37 % of evaluations** against about 73/s on v4. The pending check was too broad: IRQ 134 is pending or active for every dwc2 event (transfer complete and the rest), not only SOF (H, from the rate; no other cause adds 1400/s).

v6 rejects a sample only when the interrupt is pending or active **and** GINTSTS.SOF (`0x2F700014` bit 3, V: core base `0x2F700000` from the device's static config `0x0E0C3CC0 + 0x10`; `usbhs_isr` tests the same bit at `0x0E0B80AC`) is still set. The core is read only when the NVIC shows the interrupt, so a suspended core is never accessed. One window is left: `usbhs_isr` clears the flag at `0x0E0B80B8`, 8 instructions before the capture at `0x0E0B80CE`. A radio interrupt that preempts exactly there sees a stale CC1 with the flag clear. With an on-time previous SOF that reads d + 125, which stock already marks invalid, so it is harmless. Inside a burst the 16-sample rule covers it.

Checker: 111 764 cases, PASS; 24 mutations caught (new: `sofbit`); write guard extended to the USB core and NVIC pages. Cost: 112 / 116 per evaluated frame, +4 while the interrupt is pending.

### v6 on hardware, v7

v6 (M, 10 s at 4 kHz): `sof_rejected` 108/s (v5: 1480), hold at 29..31, 18 corrections/s. One large move: `last_byte` 50 (stock's no-SOF branch, the only writer of 50; every path into the evaluation passes the CC1 reload), d 30 → 55, integrator 0 and `holding` off in the same sample. That fits a radio relink (arbitrary new phase, the link-up reset, the servo briefly not running) better than a SOF fault (H). v7 counts link-ups on the dongle (CC5 22..23, set point narrowed to 6 bits) instead of needing the mouse's stats build. Checker: 111 764 cases, PASS, 25 mutations caught (new: `links`). v4 is kept as flashable files in `out/archive/rxfine_v4/`.
