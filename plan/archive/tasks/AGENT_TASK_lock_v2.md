# AGENT TASK: phase lock v2 (keep tracking while idle) and radio measurements

You are working on firmware for the **user's own mouse** (CRDRAKO KO-ONE, nRF54H20 radio core image
`54H_mouse_Cpurad_App_v01.09.02.05.hex`). Triage and the other tasks: `AGENT_TASKS_NEXT.md`. The current lock
is documented in `README_latency.md` ("Fixing it: phase lock").

## The requests (verbatim, condensed)

> improving wireless algorithm with selectable channel hopping strategy … It also interrupts the wireless while
> channel hopping that's why you sometimes see 2x refresh rate spikes … I don't think it does proper ack
> packets from the dongle or retries in time because it's always out of sync. That's why it looks like shit on
> the graphs at 4khz without lock lead

> Sensor > mouse MCU > wireless TX > dongle MCU > PC USB

> Razer does it by having the sensor package do the timings internally … just sync MCU to dongle and dongle to
> PC … ko-one should be able to do 4khz flat if you get the firmware to sync timers

> You can do re-sync between perfect transmissions and idle periods you need to constantly re-sync because it
> always slowly drifts

> Implement dynamic lock lead by running an independent re-sync algorithm between transmission and
> retransmission down times, the sync timers should sync sensor to MCU, MCU to dongle and dongle to PC USB.

What this task covers (the triage is in `AGENT_TASKS_NEXT.md`, sections B and F):
* **In scope (mouse only):**
  * a lock that keeps the read phase pinned while the mouse is still, so the first report after a pause is
    already in phase
  * **dynamic lead:** the lead adapts to the measured read → queue time instead of a hand-picked 80/96 µs
  * measurement of what hops and retries do to report timing at 4 kHz
* **The full chain the user asks for** (sensor → MCU → receiver → USB), and who owns each link:

  | Link | Today | Owner |
  |---|---|---|
  | sensor frames → MCU reads | free-running, unknown phase | `AGENT_TASK_framesync.md` (Motion Sync) |
  | MCU reads → radio slots | LOCK (motion-gated) | this task (idle tracking, dynamic lead) |
  | radio slots → receiver | the mouse radio follows the receiver's timing (V) | `AGENT_TASK_wireless_link.md` checks it, stage 1 |
  | receiver → USB | receiver slots locked to USB frames (H: stated in `README_latency.md` from the mouse side; verify on the receiver) | `AGENT_TASK_link_rates.md`, stage 1 |

  When all four hold, the whole chain is phase-locked to the host's USB clock.
* **Handed on:** hopping and channels to `AGENT_TASK_wireless_link.md`; rates, packets, retries and receiver
  latency to `AGENT_TASK_link_rates.md`. This task is mouse-only; its stage 4 measurements are the input to
  both.

## 0. Hard rules

1. **Never open a device.** Host tools are tested only against `tests/fake_hid.py`.
2. **Label every claim** `V` / `P` / `H` / `U`.
3. **Stock files are not modified.** This task changes the mouse only; receiver work is in tasks 6 and 7 (`AGENT_TASK_link_rates.md`,
   `AGENT_TASK_wireless_link.md`).
4. **RAM** as in every task: proven unused, every write guarded, `0x2300B867` never written.
5. **The lock's safety properties stay** (`README_latency.md`):
   * nothing before the link is up
   * a fresh capture or nothing
   * no compare at or behind the count
   * the rescue path
   * a retimed period lasts one tick
   * `lead ≥ R/2` disables retiming
6. **Radio interrupt budget:** the current wrapper adds 34 instructions before the stock slot-end handler and
   about 60 after it. State the new numbers. The task-2 harness instruction budget is the check.

## 1. Current behaviour (V, from `README_latency.md` and `out/stats_patch.py`)

* The read timer runs at R (1000/500/250 µs). At a slot end where a motion frame was just built after a
  completed exchange (state 8 → 4, motion queue not empty), the lock captures the read timer's phase φ and sets
  `CC0 = φ + R − lead` for one tick.
* **While no motion is queued, nothing is retimed.** The reads keep running at R on the mouse's clock and
  drift against the receiver's (a few ppm). After a long pause the first motion frame carries a reading of
  random age (0 … one slot) until the lock retimes.
* The radio hops after 4 slots in a row without an exchange; idle slots count.
* Retransmission happens in the next slot, with no give-up.

## 2. Work plan (in order; each stage ends with a gate)

### Stage 1: map the idle radio behaviour

* What does the mouse send while still: keep-alives, nothing, or empty frames? At which slots?
* Is there a slot end in a known state (exchange completed) while idle that the lock can use as a reference?
* What happens to the read timer while still (does it keep reading the sensor every tick)?

**Gate L1:** the idle slot pattern and the available reference points, with addresses (V).

### Stage 2: design idle tracking

* Retime from any slot end with a completed exchange, motion or not. Or, if idle slot ends are rare: retime
  at a lower rate, but often enough that drift stays under a set bound (state the bound: drift of a few ppm
  over the idle interval).
* Retimes that change nothing (|error| under a deadband) are skipped, to keep the steady state at exactly R.
* Optional modes, behind the existing lock setting byte (`set lock on|off`):
  * `on` (current: motion-gated)
  * `track` (idle tracking)
  * `off`
* Optional while here: a slew-limited retime (move the phase by at most X µs per tick) as a "smooth"
  variant. Only if it costs nothing in the radio interrupt.
* **Dynamic lead:**
  * measure, per motion frame, the time from the read trigger to the frame being queued (the stats build
    already measures read → frame; on-mouse it was about 70–95 µs)
  * keep a running high percentile (a small histogram or a max with slow decay; no division in the interrupt)
  * set lead = that percentile + a margin, clamped to a range (for example 48–160 µs)
  * update it only in idle or retransmission-free slots, so a change never lands in the middle of a burst
  * `ko1 cfg set lock-lead auto` selects it; a number keeps today's fixed lead

**Gate L2:** written design with the radio-interrupt instruction budget and the RAM it uses.

### Stage 3: build and check

* Build on `ABLODLOCKDB` (saved settings) and `ABLODSTATS` (counters).
* Checks:
  * the existing lock cases
  * the closed-loop run extended with long motion pauses (seconds) at ±40–80 ppm
  * assert: read→frame of the **first** motion frame after a pause is within the lead plus the drift bound
* Interrupt-injection timeline from task 2: the wrapper fired at random points of the stock radio and motion
  code.

**Gate L3:** all checks pass; first-frame-after-pause error is bounded in the closed-loop run.

### Stage 4: hop and retry measurement (mouse side)

* Add to the STATS build (if RAM allows):
  * time since the last hop at each send
  * a small histogram of report intervals around hops: slots lost per hop, frames sent bunched after a hop
* Host side: `ko1 cfg link` (`README_e2e_polling.md`) marks gaps, bunches and stalls; correlate them with
  `hops`.
* Write up the measured effect at 4 kHz: how much of the "2× spikes" is hops, how much retries.
* Hand the numbers to `AGENT_TASK_wireless_link.md` (stage 2 calibrates its link simulation with them).

**Gate L4:** a measurement procedure for the human, and the write-up in `README_latency.md`.

## 3. Test plan for the human

1. `ABLODSTATS` with `set lock track` vs `set lock on`, 4 kHz.
2. Use: still for 5 s, move; repeat 50 times.
3. Compare `read->frame` of the first frames after a pause, and `max`.
4. `set lock-lead auto` vs `set lock-lead 96`: `read->frame` average and the share of late frames (frames one
   slot late show as read->frame ≈ lead + one slot).
5. `ko1 cfg link --rate 4000` at 4 kHz: count spikes and bunches; compare with `hops`.

## 4. Gates summary (record each in `out/lock_v2_report.md`)

| Gate | Passed when |
|---|---|
| L1 | idle radio behaviour mapped |
| L2 | design with budget and RAM |
| L3 | checks, closed loop with pauses, interrupt injection |
| L4 | hop/retry measurement documented |

## 5. Stop conditions

* No usable reference point exists while idle: report; ship measurements only.
* Idle tracking would add work before the link is up, or break the radio-interrupt budget: report.
