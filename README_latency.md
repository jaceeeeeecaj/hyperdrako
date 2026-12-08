# End-to-end latency: where the time goes and what can be changed

The goal: the KO-ONE landing as cleanly "pixel by pixel" as an OP1 8K v2 (low and steady end-to-end latency),
without giving up its other behaviour. This page follows one movement from the sensor to the USB host, gives
the time each stage costs, and ranks the stages by how much can be won.

Sources:
* mouse firmware v01.09.02.05
* receiver firmware v01.09.02.05 (`official-firmware/54H_dongle_Cpu{rad,app}_App_v01.09.02.05.hex`)
* on-mouse counters from `ABLODSTATS`
* host timing from `ko1 cfg link`

Labels: **V** verified in the binary or by measurement, **H** inferred (with the reason), **U** unknown.

## The chain (1 kHz and 2 kHz, wireless)

| # | Stage | What happens | Time | Label |
|---|---|---|---|---|
| 1 | Sensor | The PAW3950 takes frames and accumulates motion. Frame timing is set by the sensor script (page `0x06`; CE/`C` differs from `B`). Motion Sync, if on, ties frames to the reads. | one frame period plus processing, tens of µs; Motion Sync can add up to about one read period | H (sensor internals are not documented) |
| 2 | Read trigger | Report timer `0x5F9A2000` (1 µs ticks) fires every 1000/500 µs, runs on the mouse's own clock and starts a 6-byte motion burst over SPI (8 MHz) | about 10 µs SPI plus ISR/thread hand-off | V (`0x0E06C0A8` → `0x0E07CC84` → `0x0E06BF3C`) |
| 3 | Queue | Decode → semaphore → sensor thread → motion callback → radio TX queue (8 deep) | a few µs | V |
| 4 | **Wait for the radio** | Frames are built only at the slot-end interrupt (`0x23002D10`, 10 µs before each slot boundary). The radio slots follow the **receiver's clock**, which is locked to USB frames, so the read and the slot boundary drift past each other. | **0 … one slot (500 µs at 1 kHz, 250 µs at 2 kHz), average half a slot, changing slowly** | V (structure); size measured by the new `read->frame` counter |
| 5 | Air | Timer020 → DPPI → radio. Slot boundary (CC3) → RADIO START, CC1 → TXEN, CC0 → DISABLE, CC2 → STOP (wiring at `0x0E0720D0`). The frame built at P−10 µs goes out at the boundary. | about 10 µs plus air time and ACK, tens of µs | V (wiring) / H (exact radio timing) |
| 6 | Retries | No ACK means a resend in the next slot; channel hop after 4 slots without an exchange | one slot per miss; measured 0.1–1.3 % of sends | V |
| 7 | Receiver | Radio ISR → FIFO → forwarding thread (cooperative priority −13, `0x23000998`) → `hid_device_submit_report` (`0x23000C88`); one USB report per packet, no merging | about 10–30 µs | V (structure) / H (time) |
| 8 | USB | High-speed, `bInterval = 1`: the host polls every 125 µs at every polling setting | 0 … 125 µs, average about 60 µs | V |
| 9 | Host | Windows input stack, game | outside the mouse | — |

Not the bottleneck:
* **CPU clocks:** the code paths take microseconds; timers run from 16 MHz (report timer, prescaled to 1 MHz) and
  32 MHz (radio timer) bases (`0x0E079B68`).
* **Radio retries:** too rare to matter on average.
* **Receiver and USB:** about 70–90 µs together, fixed by design.

## The big one: stage 4

The sensor read and the radio frame are timed by two clocks that are not tied together. Every report waits from
"motion read" until the next frame build:
* **1 kHz:** anywhere from 0 to 500 µs, about 250 µs on average.
* **2 kHz:** 0 to 250 µs, about 125 µs on average.

Because the two clocks differ by a few ppm, the wait slowly sweeps through its whole range, over seconds to tens
of seconds. Two things follow:
* **Extra latency,** on average half a slot.
* **Latency that changes slowly** from "fresh" to "one slot old". That is a likely source of "sometimes it lands
  clean, sometimes it doesn't".

8K mode shows the vendor knows this. At 8 kHz the report timer is set to 115 µs instead of 125 µs, faster than
the 125 µs radio slot, so every slot finds fresh data (`0x0E06C240`).

### Measuring it

`ABLODSTATS` now records, every time a new frame is built, how far the report timer is into its tick. That is
the age of the newest reading when it leaves. `ko1 cfg stats` shows `read->frame avg … max …`, and `--once`
shows an 8-bin histogram (128 µs bins: `ph_bin0` = 0–127 µs, …). Expect:
* **1 kHz:** a flat spread across 0–500+ µs, average about 250 µs (plus a few tens of µs for the read itself).
* **2 kHz:** a flat spread across 0–250 µs, average about 125 µs.

### Fixing it: phase lock (profiles `ABLODLOCK` and `ABLODSTATS`, on by default)

> **Newer (module builds, 2026-11-13): `rlock`.** The read moves to TIMER021, which counts the slot grid's own crystal, so it sits a fixed `lead`
> before every frame build with no control loop, at every rate up to 8 kHz. It replaces `plock` and the lock profiles below. See
> [`README_rlock.md`](README_rlock.md) (`ko1 cfg rlockstat`).

Build it as a patch profile like the others:

```
.\ko1 patch ABLODLOCK official-firmware\54H_mouse_Cpurad_App_v01.09.02.05.hex -o patched_ABLODLOCK.hex
.\ko1 fw flash patched_ABLODLOCK.hex
```

The lock is **on by default**, with an 80 µs lead. Controls (no reflash; saved on the mouse in ABLODDB /
ABLODLOCKDB, live only in ABLODLOCK / ABLODSTATS / ABLODSTATSDB):

```
.\ko1 cfg get lock             # on/off and lead
.\ko1 cfg set lock-lead 48     # change the lead (0..252 us, step 4; 0 = default 80)
.\ko1 cfg set lock off         # stock free-running read timer until the next power-up
.\ko1 cfg set lock on
```

`ABLODSTATS` contains the same lock (also on by default) plus the counters, so you can see what it does
(`read->frame`).

How it works: the radio wrapper sees every slot end. When a motion frame was just built after a completed
exchange (state 8 → 4, motion queue not empty), it reads how far the report timer is into its tick (φ) and
sets that tick's period so the next read fires `lead` µs before the frame build one report period later:
`CC0 = φ + R − lead`, where R is 1000/500/250 µs.

The first ABLODLOCK/ABLODSTATS builds (`cb83b224…`, `19d9b23d…`) could stop motion after about a second
(clicks kept working). Two causes:
* when φ was past R (normal right after a big retime, or when motion restarts), the old guard wrote `CC0 = R`
  while the count was already past R. The compare was missed, so the read timer ran on to its 32-bit wrap
  (about 71 minutes) without a single sensor read.
* the count was read straight after triggering the capture. That timer is in a slower clock domain, so the
  read could return an old value.

The build after that (`7488603a…`, `57a0824b…`) read the timer at every radio slot end, also while the link was still being set up. Each read waited for up to 64 polls of a slow timer register inside the radio interrupt. Reported result: the receiver could not connect to the mouse.

That build and the next one (`9d5f1c9e…`, `4d4da9a2…`) also stored the lock's "last count" halfword at `0x2300B866`, so every slot end overwrote `0x2300B867`, the first byte of radio TX queue 3. The receiver kept resetting (re-enumerating) while that mouse firmware was running. It is now at `0x2300B864`, and the checker hooks every RAM write made by the patch code and fails on any byte outside the block. Run against the old layout, it reports exactly those writes.

The current builds (`d7df8776…` ABLODLOCK, `b586de31…` ABLODSTATS, default lead 80 µs) do nothing at all until the link is up (connected before and after the slot, radio active), so pairing and reconnects run exactly as stock. The capture waits for at most 8 polls. Every write is safe by construction:
* **Fresh count:** CC[3] is set to a marker, the capture is triggered, and CC[3] is polled until the marker is
  replaced. If the capture never lands, nothing is written (`lock_skip`).
* **Retime:** `CC0 = φ + R − lead` for any φ. The new compare is always R − lead > R/2 ahead of the count.
* **Restore:** once the count has gone down since the last slot end (a tick happened), the period goes back to
  plain R. A retimed period lasts exactly one tick, and while the mouse is still the reads run at exactly R.
* **Rescue:** every slot end checks whether the count is past CC0, whatever the cause. If it is, CC0 = R and the
  tick restarts (TASKS_CLEAR). `ko1 cfg stats` shows `RESCUED n`; it should stay at 0.
* if `lead` ≥ R/2, nothing is retimed

In steady state CC0 is just R, so the reads keep the same rate. Only their phase is pinned to the radio, so they
also follow the receiver's clock instead of drifting against it.

* **Scope:** 1, 2 and 4 kHz. 8 kHz keeps its own 115/125 µs scheme, and ≤500 Hz (divided ticks) is left alone.
* **Default:** on after every power-up, lead 80 µs (a lead of 0 means the default). 80 was picked from on-mouse runs at 2 kHz: lead 64 put 19 % of frames one slot late (the read-to-queue path takes about 70–95 µs), 80 put 0.9 % late at an 86 µs average, 96 put 0.5 % late at a 101 µs average.
* **Cost:** inside the radio interrupt, 34 instructions before the firmware's slot-end handler (switch checks and
  snapshot). After it: about 60 instructions plus one timer capture (usually 1–3 reads of a timer register) per
  slot end.
* **Verify it with the counters:**
  * `stats` shows `read->frame avg/max` (should sit near the lead) and `lock on lead … retimed … skipped …`
  * if the lead is too short, reads miss their frame. `read->frame` then jumps by a whole slot (≈lead+500 µs at
    1 kHz, +250 µs at 2 kHz). Raise the lead until it no longer does.
* **Checked in emulation:**
  * Lock cases with a report-timer model in which the capture lands at once, late or never. They cover rates,
    dividers, slot states, queue state, count, previous CC0, previous count, lead, and lock and counting on/off.
    CC0, TASKS_CLEAR and the lock counters must match a reference model exactly, and no CC0 may ever be written
    at or behind the count.
  * A closed-loop run of the real wrapper over 6000 slot ends per setting: 1/2/4 kHz, ±40–80 ppm clock
    offset, lost ACKs, a motion pause, zero-motion reads and one injected missed compare. It asserts:
    * no stalls
    * the read rate stays within 2 % of 1/R
    * read→frame converges to the lead
    * the missed compare is rescued

    The output of each run is printed by `ko1 patch`.

Expected gain, to be confirmed on the mouse with `read->frame`:
* the average wait from read to radio drops from about half a slot to about the lead: roughly −190 µs at 1 kHz,
  −60 µs at 2 kHz, 0 at 4 kHz with the default lead
* the slow sweep disappears

## Timings that are independent of the polling rate

| Timing | Now | Tunable? |
|---|---|---|
| Read → radio frame | random 0 … one slot, drifting | **yes**: phase lock plus `set lock-lead` (above) |
| Sensor frame timing | set by the sensor setup (page `0x06`) | yes, by register (`poke-script C --pages 06`); not documented, test by feel and `track` |
| Motion Sync | panel setting | yes (`set motion-sync off`) |
| Frame build → air | 10 µs before the slot boundary, then START at the boundary | already tight |
| Receiver → USB | thread hop plus 0–125 µs USB poll | the thread hop needs a receiver patch; the USB poll is fixed by USB |
| Radio slot length | tied to the polling code on **both** mouse and receiver | only with a matching receiver patch (for example 4 kHz radio slots at a 1–2 kHz report rate) |

## Other levers, smaller

| Lever | Gain | How |
|---|---|---|
| Motion Sync off (if on) | up to about one read period less sensor-side delay, at the cost of more jitter | `.\ko1 cfg get motion-sync` / `set motion-sync off` |
| Higher polling rate | halves stage 4 and stage 1 hold times | 2 kHz+, but use a higher DPI (1600–3200) with lower in-game sensitivity, so each report still carries counts (see `README_e2e_polling.md`) |
| CE's frame timing without its accuracy changes | faster sensor frames (H) | page `0x06` of `C` (`poke-script C --pages 06`) at CE off; pages `0x05`/`0x09` hold the other changes |
| Receiver: send from the radio ISR instead of the thread | about 10 µs | needs a receiver patch pipeline (`plan/archive/tasks/AGENT_TASK_dongle_telemetry.md`) |

## What is still unknown

* Exact radio ramp-up and on-air time on this radio (H). The wiring is known; the µs values are not measured.
* How Motion Sync changes the PAW3950's frame timing (U). The register write is known (page `0x0D` reg `0x48`); its
  effect is not documented.
* OP1 8K v2 internals (U): its firmware is encrypted. It runs 8 kHz, where stage 4 is at most 125 µs, which
  alone makes it steadier than the KO-ONE at 1–2 kHz.


## Idle tracking (`ABLODLOCKDBTRACK`, experimental)

The lock above retimes the read only after a motion frame was built, so while the mouse is still the read phase drifts
against the radio slots (a few ppm) and the first frame after a pause has a random read -> frame time. The
`ABLODLOCKDBTRACK` profile (`ko1 patch ABLODLOCKDBTRACK 54H_mouse_Cpurad_App_v01.09.02.05.hex`) adds, behind a live
switch that is **off after every power-up**, a retime at idle slot ends from the measured phase error. Details,
budget (about 40-55 extra instructions per idle slot end, only while on) and the emulated first-frame results:
`out/lock_v2_report.md`.

```
./ko1 cfg lock-track on      # or: ko1 cfg set lock-track on / get lock-track
./ko1 cfg lock-track off     # or a power cycle
```

Status: checked in emulation (reference model, closed loop with 1-2 s pauses at +-60..80 ppm), **not run on a mouse**.

## Idle tracking as a saved setting (`ABLODLOCKDBTRACKCLICK`)

The single mouse firmware (`ABLODLOCKDBTRACKCLICKRX`, see `README_click.md`) keeps idle tracking as a saved mouse setting, on in a fresh
image: `ko1 cfg lock-track on|off`. The lead is unchanged (0..252 us in steps of 4, `ko1 cfg lock-lead`); both live in the build's own
settings block, not in the stock settings image. An adaptive lead was tried and dropped (`out/lock_v2_report.md`).
