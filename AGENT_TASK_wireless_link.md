# AGENT TASK: channel management on both ends (scan, blacklist, hopping strategies)

You are working on firmware for the **user's own mouse and receiver** (CRDRAKO KO-ONE, mouse radio core
`54H_mouse_Cpurad_App_v01.09.02.05.hex`; receiver `54H_dongle_Cpuapp_App_v01.09.02.05.hex` and
`54H_dongle_Cpurad_App_v01.09.02.05.hex`, all in `official-firmware/`). Triage and the other tasks:
`AGENT_TASKS_NEXT.md`. Rates, packet sizes and receiver latency are a separate task:
`AGENT_TASK_link_rates.md`.

## The requests (verbatim, condensed)

> improving wireless algorithm with selectable channel hopping strategy … It also interrupts the wireless while
> channel hopping that's why you sometimes see 2x refresh rate spikes

> Implement an on boot channel scan and between idle channel scan, channel scan and hopping should never
> interrupt or delay mouse data transmission

> On boot black list the worst channels and prioritize hopping to healthy channels and stagger the black list
> timer so it can re scan bad channels occasionally

> Also implement a selectable channel hopping strategy
>
> Static channel selection where it shows you all possible channels and their quality and lets you select what
> you find is best in poweshell.
>
> Dynamic channel hopping with 2 strategies a pseudo random where it hops through known good channels that were
> checked during idle for example best of 16 out of the maximum channels supported by the radio, 2nd is
> predictive where it jumps to the known good channel immediately on a miss where it doesn't get an ack from
> the dongle in the expected time frame

What gets built, as one system:
1. **Channel quality table** on both ends, filled by:
   * a scan at boot
   * scans in idle slots only, never delaying a motion or click frame
   * live link statistics (misses per channel)
2. **Blacklist:** the worst channels are excluded; each blacklisted channel gets a re-scan timer with a
   staggered (randomised) period, so bad channels are re-checked occasionally and come back when healthy.
3. **Strategies,** selectable with `ko1 cfg`:
   * `stock`
   * `static`: one channel the user picks from a quality table shown in PowerShell (`ko1 cfg channels`)
   * `good-random`: pseudo-random hopping through the best N known-good channels (N = 16 by default)
   * `predictive`: on a missed ACK in the expected window, jump at once to the next known-good channel
4. **Hops never cost a slot:** the hop decision and the retune happen in the gap between slots, on both ends,
   so a hop is invisible in the report timing (the "2× spikes").

## 0. Hard rules

1. **Never open a device.** Host tools are tested only against `tests/fake_hid.py`.
2. **Label every claim** `V` / `P` / `H` / `U`.
3. **Stock files are not modified.** Mouse and receiver patches are same-size edit specs, checked in emulation.
4. **Receiver safety gate** (`AGENT_TASKS_NEXT.md`): no functional receiver build before task 3's gate G2
   (flash, verify, recovery), a `dump` backup and a verified canary.
5. **Pairs and fallbacks.** Both ends must agree on the strategy, the good list and the next channel:
   * a patched mouse with a stock receiver (or the reverse) keeps the stock link behaviour
   * pairing and reconnects work as stock in every combination
   * when the two ends lose agreement (lost sync, stale list), both fall back to the stock rule until they
     agree again

   Prove each case in the link simulation.
6. **Radio limits:** stay inside the channel set stock already uses and stock TX power. A scan listens (energy
   or RSSI measurement); it never transmits on a channel stock does not use.
7. **No delay to data:** a scan or retune runs only in a slot where neither end has a frame to send or expects
   one. The link simulation asserts that no motion or click frame is ever delayed by a scan or a hop.
8. **Timing paths:** anything in the radio interrupt on either end has an instruction budget (task-2 harness).
   Nothing new runs before the link is up that stock does not run.
9. **RAM** on both ends proven unused, every write guarded. Mouse: `0x2300B867` is never written.

## 1. Inputs

* Mouse radio, V (`README_latency.md`, `README_stats.md`, `out/stats_patch.py`):
  * slot timing and slot-end handling
  * states 4/6/8
  * hop after 4 slots without an exchange, idle slots included (channel index `0x2300A95C`)
  * retransmission in the next slot, no give-up
  * counters `acked`, `no_ack`, `hops`, `max_miss_run`
* Receiver: task 3's map (`analysis/dongle_rx_path.md`): RX path, ACK generation, duplicate detection, its own
  hop logic.
* Measurements: `AGENT_TASK_lock_v2.md`, stage 4 (hops and retries against report timing at 4 kHz).

## 2. Work plan (in order; each stage ends with a gate)

### Stage 1: the hopping protocol, both ends

* Channel set: how many channels, which frequencies, how the sequence is derived (fixed table, pairing
  address, counter).
* How the receiver follows a hop: its own miss count, a missed exchange, a field in the frame?
* How the two find each other after a loss (search pattern, time to re-acquire).
* What the radio offers for measuring a channel without transmitting (RSSI / energy detect on this part: P,
  datasheet), and how long one measurement takes against the slot length at 1/2/4/8 kHz.
* Where idle time exists: slots with nothing to send on either end, at each rate.

**Gate W1:** `out/analysis/link_protocol.md` with a sequence diagram per case (normal, lost frame, lost ACK,
hop, re-acquire), the channel set, the measurement capability and the idle-slot budget, every step labelled.

### Stage 2: link simulation

* Use the task-2 harness's two-ended link level (gate T3b):
  * the real mouse slot-end code and the real receiver RX code
  * a channel model per channel: loss rate, burst losses, a Wi-Fi-like interferer on a block of channels
* Reproduce in simulation:
  * the stock spike pattern around hops
  * the bunching after retries
* Calibrate against the human's `ko1 cfg link` captures and both ends' counters.

**Gate W2:** the simulation reproduces the measured spike and bunch rates within a stated tolerance.

### Stage 3: design (simulated, before any build)

* **Quality table:** what is stored per channel (RSSI or energy, miss rate, last measured), on which end, and
  how the two ends exchange it (a field piggybacked on frames or ACKs, sized against the packet budget in
  `AGENT_TASK_link_rates.md`).
* **Scans:** boot scan (how long it may delay link-up; state the number), idle scans (rate, which slots),
  and the proof that no data frame waits.
* **Blacklist:** threshold, minimum good-channel count, staggered re-scan timers (random period in a range),
  how a recovered channel re-enters.
* **Strategies:**
  * `static`: the user's channel; what happens when it goes bad (fall back to `good-random` after K misses,
    or stay and report; the user chooses at design time)
  * `good-random`: the best N channels; a shared pseudo-random sequence both ends compute; the list version
    both ends agree on
  * `predictive`: the expected ACK window per rate; jump on the first miss; how the receiver knows where the
    mouse went (it must compute the same next channel), and the cost of jumping on a miss that was not the
    channel's fault (a single miss is often noise)
* **Hop without a lost slot:** the retune time of the radio against the inter-slot gap, on both ends.
* For each strategy: spikes, bunches, re-acquire time and miss rate in simulation (clean, one interferer, a
  moving interferer); code size and RAM on both ends; behaviour with a stock partner.

**Gate W3:** a comparison table and a recommended default. The user's choice is recorded before building.

### Stage 4: build and check (after the receiver safety gate)

* Mouse spec on top of the current mouse builds; receiver spec on top of task 3's receiver build.
* `ko1_cfg.py`:
  * `ko1 cfg channels`: the quality table (channel, frequency, quality, blacklisted, last scanned), from
    both ends
  * `ko1 cfg set link-hop stock|static|good-random|predictive`
  * `ko1 cfg set link-channel N` (for `static`)
  * `ko1 cfg set link-good N` (size of the good list)

  The command goes to both ends; the mouse switches only once the receiver confirms. Simulator tests for every
  command.
* Checks:
  * `stock` selected: bit-identical to stock behaviour
  * all four stock/patched combinations pair and link in emulation
  * no data frame delayed by a scan or a hop (link simulation assertion)
  * radio interrupt budgets on both ends
  * the W3 numbers met

**Gate W4:** all checks pass; README section with build order (receiver canary first), the pair rule, the
strategies and recovery.

## 3. Test plan for the human

1. Back up the receiver with `dump`; flash and verify the canary (task 3).
2. Flash the receiver build, then the mouse build.
3. `ko1 cfg channels` at home and next to a busy Wi-Fi router; send both tables.
4. For each strategy: `ko1 cfg link --rate 4000` for 60 s while moving, plus `stats` and `rx-stats`.
5. Fallback check: the patched mouse with the stock receiver still links (reflash the backup).

## 4. Gates summary (record each in `out/wireless_link_report.md`)

| Gate | Passed when |
|---|---|
| W1 | protocol, channel set, measurement capability, idle budget mapped |
| W2 | link simulation matches measurements |
| W3 | strategy comparison, user's choice |
| W4 | builds checked in every combination |

## 5. Stop conditions

* The receiver safety gate cannot be met: stop after W3 (design only).
* The hop sequence is fixed by something neither end can change compatibly: report what can still change
  (idle counting, blacklist within the fixed sequence) and stop there.
* The radio cannot measure a channel within the idle time without delaying data: scanning falls back to live
  link statistics only; report.
* Any strategy needs channels or TX power beyond stock: drop it.
