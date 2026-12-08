# 45 -- a wireless algorithm against interference that cannot make things worse (proposal, 2026-12-04)

The user: "a proper wl algo because we need to stop interference getting in the way, but we also can't have a stupid algo that makes it
worse". This builds on plan/20 (the hop protocol design, 2026-11-16, nothing of its section 4 built), plan/38 (what interference does to
the link today) and today's 8 kHz numbers (plan/39). Labels: V verified, P published, H inferred, U unknown.

## Where we are

* The link runs on **one sticky channel** (`--channels 2478`, or `auto`: the quietest at dongle start, held). On a clean band it is perfect
  (plan/20 3b: 20,600 frames, 0 errors). V.
* **A single channel cannot escape a burst** (V, plan/38): bursts of resends on 2478, one motion report 1.39 ms late behind 11 resends. One
  Wi-Fi PPDU holds its 20 MHz for up to 5.484 ms (P): **44 slots in a row at 8 kHz**. No timing work on the chain can hide that.
* At 8 kHz every slot carries a frame: a resend takes the next read's slot too (plan/39). A loss costs two reports a slot each, today.

## The rules that keep it from making things worse (each is a hard gate, not a goal)

1. **The metric is the late report, not the loss rate.** What is judged: reports late by 1, 2, 3+ slots and the longest stall, per minute,
   at p99 / p99.9, measured end to end (e2e stream mode, and the dongle's own counters for long runs). An algorithm that lowers the average
   loss but adds stalls fails.
2. **A clean band costs nothing.** No extra air time, no extra slot, and no new work inside the 8 kHz read window (the radio interrupts at
   TX +75 / +85 already preempt the read, plan/39): per-slot work goes where the slot has room (the slot timer interrupt before the build,
   a precomputed table), checked on the hardware trace before and after.
3. **Never worse than the sticky channel, in any condition.** Every mode has the sticky channel as its floor: a desync, a map with fewer than
   3 good channels, or a supervisor that sees the new mode doing worse than its own baseline drops back to sticky on the best channel, at once,
   and says so in the telemetry. The pass criterion for any milestone: no worse than sticky in every row of the stress matrix (below), better
   in the burst rows.
4. **No tuning to one room** (plan/20 6b): constants from the 20 MHz Wi-Fi channel, the 5.484 ms PPDU, the slot length; the room only
   decides at run time.
5. **Proven before flashing.** The dongle's radio core is recovered by SWD on demand (the Teensy, wired up when needed: plan/33 mouse, plan/48 receiver); still, every step runs in the chain simulator against interference models
   first, with the emulated boot, and the matched mouse change in the same simulation.

## The design: three layers, each useful alone

| Layer | What | Against | Cost on a clean band |
|---|---|---|---|
| **L1 merge on resend** (both ends) | a resend carries the new motion too; the receiver, already holding the original, delivers only the difference (no new frame format) | the 2-for-1 at 8 kHz: a loss costs one report a slot, not two | none |
| **L2 move on evidence** (sticky, dongle-commanded, at an instant) | per channel: errors and the noise floor in the slot's free tail; two bad windows -> move to the best candidate at a shared slot instant, with hysteresis and a bar on the old channel | a channel that stays bad (a Wi-Fi network moved onto it, USB 3 noise) | none (measurement in the free tail) |
| **L3 per-slot hopping over an adaptive map** (plan/20 scheme C) | a shared slot number; `ch(SN) = map[(SN * STEP) mod N]`, N = 5..8, neighbours >= 22 MHz apart; bad channels leave the map, candidates are checked in the free tail | **bursts**: a Wi-Fi PPDU on one 20 MHz channel hits at most 1 slot in N, never two in a row | one table lookup per slot (gate: in the slot interrupt, not the read window) |

With L1 + L3, the 5.5 ms PPDU that stalls a single channel for 44 slots costs ~9 isolated slots at N = 5, each one report one slot late.
That is the whole point: **interference becomes a few +125 us reports instead of a multi-ms stall**.

L3's risks and their floors (plan/20 4.4, 4.5): the two ends' slot numbers drift apart (both re-sync on the anchor channel after T_IDLE of
silence; the mouse retries ch(SN +- 1); the stock search as the last resort); a map change half-taken (the BLE instant pattern with cancel);
a stock mouse (capability check, stays sticky). Downlink codes: plan/20's 0xAB / 0xAC / 0xAD are now the PLL's (pll.c): new codes needed.

## The supervisor (rule 3 made concrete)

The dongle keeps, per 1 s window, the late-report counts by slot, the longest stall and the per-channel scores. Dropping to sticky:
* L3 desync (no frame on the expected channel for T_IDLE while the mouse was active) twice in 10 s;
* fewer than 3 map channels with a good score;
* the window's late-report rate above the sticky baseline (the anchor channel's own rate over the last minute) for 3 windows in a row.
Back to L3 after 30 s on sticky, with the backoff doubled each time it drops (up to 10 min). Everything visible in `ko1 link live`.

## What to measure first (no behaviour change)

1. **The baseline under stress**, with e2e stream mode and the dongle's counters over minutes: the late-report histogram and the longest
   stall on the sticky channel, in each row of the matrix. This is what every layer must beat.

   | Condition | How |
   |---|---|
   | quiet | 2.4 GHz Wi-Fi off |
   | a busy Wi-Fi channel on top of the link's channel, then beside it | a sustained download on the 2.4 GHz router set to that channel |
   | USB 3 noise | the dongle next to an active USB 3 drive |
   | distance and body | 2 m, hand over the mouse, the dongle behind the PC |
   | other 2.4 GHz links | another wireless mouse or headset, Bluetooth audio |

   Most rows need the user's hands (the router, a drive, a headset): one session, guided, the tools run unattended around it.
2. **Facts for 8 kHz** (plan/20 S3, S5, S6 again, now at 125 us slots): whether every slot re-ramps (then a per-slot frequency change is free),
   the free time after the ACK at 8 kHz (~25 us, H), the retune time with fast ramp-up.
3. **An interference model in the chain simulator** (chain2): Wi-Fi bursts (20 MHz wide, PPDU lengths up to 5.484 ms, duty cycles from
   beacons to a saturated download), a frequency-hopping neighbour, wide-band USB 3 noise; then sticky against L1, L1 + L2, L1 + L3 on the
   same seeds, judged by rule 1.

## Order of work

1. L1 merge on resend (both ends; it helps everything after it, and alone fixes the 8 kHz 2-for-1).
2. The stress baseline (1 above) and the simulator's interference model (3).
3. L3 in the simulator with the supervisor, then on the hardware behind a flag (`--hop`), the stress matrix against the baseline.
4. L2 only if the data shows channels that stay bad while L3 runs (L3's map already drops them; L2 may be unnecessary).

## Sources

* plan/20 (the hop protocol design, sources there: BLE AFH and instants, TSCH, IO-Link Wireless, 802.11 aPPDUMaxTime), plan/38, plan/39,
  out/analysis/radio_link_capabilities.md, out/analysis/hop_static.md.
