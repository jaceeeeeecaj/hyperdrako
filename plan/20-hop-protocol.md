# 20. Hop protocol: low-latency, low-jitter channel use (design, 2026-11-16)

Status: **design only, nothing built.** Labels as in `out/analysis/link_telemetry.md`: **V** read in the code, **M** measured, **D** vendor
data, **P** public source, **H** inferred (reason given), **U** unknown. Rules as in plan/15 and plan/17. One change per flash; the user flashes.
Every patch gets the real-code emulation check, a model, mutations, a write guard and a ledger row in plan/17 §1b.

## 1. Goal

What matters for a mouse is the **worst-case delay of one report, and how much that delay varies**, not throughput or average loss. The design
target, in order:

1. **No multi-slot outage from interference.** One lost exchange costs exactly one slot (250 us at 4 kHz, 125 us at 8 kHz), never a burst.
2. **No search after a hop or after idle.** The first frame after a pause (a click from rest) goes through on its first slot.
3. **Zero cost when the band is clean.** No extra air time, no extra slot, and no ISR growth beyond a stated gate.
4. Channel choice adapts to the room (the busy Wi-Fi channel, USB 3 noise near the dongle) **before** it causes losses, not after.

## 2. What stock does (V/M, plan/19, link_telemetry.md 3)

* Five channels per link, from the dongle's connect frame (generator **U**). The same five came back after a dongle replug (M, run 2), so the set
  is fixed per pairing (H), not chosen for the room.
* Each end steps to the next channel after a run of slots without an exchange: the mouse after 4, the dongle with its weighted miss count
  (`0x23006FA8`, +1 or +2 per empty slot, threshold `0x23006FA4`).
* **Why it works at all (H):** neither end can tell "the other side had nothing to send" from "the frame was lost". So the stock rule makes
  silence a shared clock: both ends see the same silent slots and hop together. A loss that only one end sees (a lost ACK: the mouse sees a miss,
  the dongle a good frame) breaks that clock. The ends then sit on different channels until the search path brings them back together.
* Measured: 127..278 hops/s on clean channels (errors 0.006 %, RSSI about -40 dBm). The hops come from idle silence, not from losses.

Correction to my earlier answer: "never hop on silence" cannot be a one-sided or small change. The dongle cannot tell silence from loss, so
removing the silence rule needs a shared slot clock (section 4), which is the real change.

## 3. Options weighed

| Scheme | Used by | Clean band | Narrow interferer (one Wi-Fi channel) | Wi-Fi burst (one PPDU is up to 5.484 ms, P) | Needs |
|---|---|---|---|---|---|
| A. Stay on one channel, move when it degrades (dongle-commanded) | Gazell "use successful" style; Lightspeed is described as "the strongest interference-free channel" (P) | perfect | every frame on that channel lost until detected | **burst loss: up to ~22 slots at 4 kHz in one block** | a command + an instant |
| B. Per-slot pseudo-random hopping, fixed set | TSCH, IO-Link Wireless (a new frequency every sub-cycle, P) | perfect | 1/N of slots lost, forever | the retry lands on another frequency: **one slot** | a shared slot counter |
| **C. Per-slot hopping over an adaptive map (B + AFH)** | Bluetooth LE (AFH, map updated at an instant, P), IO-Link Wireless (blacklisting, P) | perfect | bad channel dropped from the map: back to ~0 | **one slot** | shared slot counter, map + instant |
| D. Stay + retry on a fixed backup channel | plan/06 idea | perfect | one slot | one slot | **does not work here:** the dongle has one radio and cannot know that a retry is coming (it cannot tell silence from loss), and the mouse cannot know that its ACK was lost |
| E. Stock (hop on silence) | - | 100..280 hops/s for nothing, desync risk | slow: needs 4 misses | burst | - |

**Chosen: C.** The jitter target (1) decides it. Interference in this band comes in bursts: one Wi-Fi PPDU can occupy its 20 MHz for up to
5.484 ms (802.11n/ac aPPDUMaxTime, P). On a single channel (A) that is about 22 lost slots in a row at 4 kHz, which is a 5 ms stall. With
per-slot hopping, consecutive slots are more than 20 MHz apart, so the retry is outside the busy Wi-Fi channel and the stall is one slot. On a
clean band C costs nothing (H, to check in S5): the radio already ramps up every slot, and FREQUENCY is written before the ramp, so a different
value costs no time. The adaptive map removes the one weakness of B (a constantly bad channel costs 1/N of slots). The proactive part (section 6)
keeps the map ahead of the room.

## 3b. Revised choice (user, 2026-11-16): sticky single channel first

The user reported that one fixed channel feels better than stock, and the data agrees: `chanset` at 2478 ran 20,600 frames with 0 errors at about
-38 dBm and 0.0 hops/s. The user's rule: the link does not switch unless it finds out that it must. **The default becomes "sticky"**: one
channel, held, moved only on evidence, with hysteresis and a cooldown. Per-slot hopping (§4) stays as the later option for rooms where no single
channel holds. Stock hop-on-silence is neutralised by the single-channel table (§6c `single`): the index walks, the frequency never changes.

**Evidence (dongle, where the interference is):**
* errors on the channel: CRC and address errors per frame (linkstat already counts them);
* the **noise floor on the channel while nobody sends**: an RSSI sample at the end of an empty slot. The dongle's receiver stays on across
  slots (hop_static.md S5), so this needs no retune. It shows Wi-Fi or USB 3 noise on the channel before it costs frames. That is the proactive part.
* later, the mouse's own view (sends with no ACK) through the uplink, with the mouse-side patch.

**Rule (constants from physics and standards, §6b, not from the user's room):** a 500 ms window is "bad" when frame errors exceed 1 % or the
noise floor is above -75 dBm in more than 25 % of the empty-slot samples. Two bad windows in a row trigger a move. At most one move per 10 s; a
channel moved off is barred for 60 s.

**Where to move:** candidates in the Wi-Fi gaps first: 2402..2403, 2423..2426, 2448..2451, 2473..2480. These lie outside 802.11 channels
1 / 6 / 11; in the EU, Wi-Fi channel 13 covers 2462..2482, so the top gap is not free there. Then the rest, best noise floor first (a candidate scan,
H1, ranks them; before it exists, a fixed order alternating low and high band).

**How both ends move:**
* Stage S1 (dongle only, no mouse change): the dongle puts the new channel into its table, its own next stock hop takes it there, the mouse
  loses its ACKs, goes through link loss and search, and its connect request gets the new table (0xAD, S1). Cost: one re-link outage per move. It
  is acceptable only if the outage is short and moves are rare. **The outage is measured first** (`ko1 link channels switch`).
* Stage S2 (matched pair): a downlink command "move to B at the next N-th slot", sent with the stock sequence-bit handshake (S2, S4: only to a
  mouse that announced it), so a move costs a slot, not a re-link. Built only if the S1 outage is too long or moves turn out common.

**Built first instead (user, 2026-11-16):** `--channels auto`, a scan at power-up that picks the quietest channel and holds it, with no switching
at run time. The automatic move (steps 2..4) waits until that build shows whether it is needed.
**Steps:** (1) `switch` op: the move by hand, and the outage measured. (2) The noise-floor sample + the error windows in linkstat (read-only).
(3) The automatic rule on the dongle (S1). (4) S2 if (1) says so.

## 4. The protocol (matched mouse + dongle, feature `hop` on both)

### 4.1 Shared slot number (SN)
* The dongle owns a 32-bit slot number, +1 at every slot end (its slot timer already fires every slot, M: 4019 slot ends/s with the mouse idle
  or busy). The mouse keeps its own copy, +1 at each of its slot ends. The dongle already retimes its grid to the mouse's frames (V,
  sync_map.md), so the two grids stay locked while frames flow.
* SN is set and checked over the downlink: a downlink frame `0xAB` (next to stock `0xAA` grid correction and `0xA8` keep-alive, sof_servo.md)
  carries the low 16 bits of SN plus a map version, with the stock "repeat until the mouse's sequence bit shows it was taken" handshake (V:
  `0xAA` uses it). The mouse takes the high bits from its own count (nearest value).

### 4.2 Channel for a slot
`ch(SN) = map[(SN * STEP) mod N]`, with N = 5..8 used channels and STEP coprime to N. The map is ordered so that **neighbours in the sequence
are at least 22 MHz apart** (they never fall in the same Wi-Fi channel, so a retry always escapes). A table lookup in the slot ISR on each end
replaces the stock miss-count hop: about 6 instructions (gate in section 7).

### 4.3 Map change at an instant (the Bluetooth LE pattern)
* The dongle sends `0xAC {version, instant SN low 16, new map}` (or a delta: a slot index plus a channel) with the same repeat-until-taken
  handshake. The instant is at least 32 slots ahead (8 ms at 4 kHz). Both ends switch maps at the slot whose SN equals the instant.
* If the dongle has not seen the confirm by instant - 8, it **cancels**: it sends a new instant and does not switch. If the mouse has the
  command but its confirm was lost, the dongle's repeat tells the mouse which instant still holds (the newest version wins). Both ends keep the
  previous map for 64 slots after a switch, for recovery (4.5).

### 4.4 Idle and wake: the anchor channel (target 2)
* After `T_IDLE` without an exchange (proposed 16 slots, 4 ms; both ends measure the same silence), **both ends drop to the anchor**: map[0],
  the best-scored channel. The dongle listens there. The mouse's first frame after a pause goes there. Its ACK carries `0xAB` (SN). Hopping
  resumes from the next slot. A click from rest therefore never waits for a search, and the first exchange after idle carries the resync.
* A mouse that sent and got no ACK for `T_IDLE` slots also goes to the anchor, the same rule from its side. A real loss burst and a pause end in
  the same place.
* The dongle's slot grid keeps running while the mouse is idle (M). The mouse's grid may stop in sleep (**U**, S3). Whether it does or not, the
  anchor rule makes the wake path independent of it.

### 4.5 Recovery and fallback
* The mouse loses ACKs for K = 4 slots while hopping: it retries on ch(SN-1) and ch(SN+1) (an off-by-one SN), then goes to the anchor after
  `T_IDLE`. The dongle never changes its own SN.
* Both ends still have the stock search path (dongle `0x23002EAB` alternation, V) if the anchor also fails for 64 slots. That is the last resort,
  as today.
* **Mixed pair:** a `hop` dongle sends `0xAB` only after a capability check (S4). A stock mouse, or one without the feature, keeps stock hopping.
  The dongle sees no confirm and stays in stock mode. A `hop` mouse that never receives `0xAB` stays stock.

## 5. Channel quality (dongle; feeds the map)

* **Map channels:** per channel, from the counters `linkstat` already keeps (V, out/rx_linkstat_patch.py): good, CRC, address errors, RSSI of good
  and bad frames. Plus "expected but empty" slots, which become measurable once SN exists: a slot that the mouse's recent activity says should
  carry a frame. Score = a short exponential average of the error rate (window about 256 frames per channel), with RSSI as a second key.
* **Channels outside the map (the proactive part):** a background check of one candidate at a time, in the slot tail after the ACK has gone (the
  exchange takes ~100 us of the 250 us slot, H, radio_link_capabilities.md 1): retune, RX ramp ~40 us (P), one `RSSISTART` sample (no 128 us ED
  needed), retune back before the next slot's RX. One candidate every 8 slots covers the 2402..2480 band (79 channels; only the ~16 spots 5 MHz
  apart need checking) every ~32 ms at 4 kHz. Keep a peak-hold plus an average per candidate, because Wi-Fi is bursty and the average alone hides it.
  Must not delay the next slot's RX: the scheduler checks the slot timer and skips the check when the time left is short (**S6**).
* **Map policy:** keep N used channels. Replace the worst when a candidate beats it by a margin (hysteresis: 6 dB in noise, or 2x fewer errors)
  for 2 consecutive passes. At most one change per 250 ms. Keep the 22 MHz neighbour rule, at least 3 distinct Wi-Fi regions, and the anchor = the
  best by score. Bluetooth LE requires at least 2 used channels (P); this design keeps 5 or more.
* **Trend, not threshold:** a channel whose noise peak or error average rises over 3 passes is replaced before its error rate crosses the limit.
  That is the "knows when to switch" part. The user's power-on deep scan (plan/04) becomes the initial pass at link-up: the dongle scans all
  candidates once (with the mouse idle, 79 x ~60 us < 5 ms) and builds the first map.

## 6. Expected numbers (H, to be measured by T3/T4)

| | stock | C (this plan) |
|---|---|---|
| hops/s on a clean band | 127..278, on silence | a frequency change every slot, but no searches and no desync |
| worst delay from one Wi-Fi PPDU | up to ~5.5 ms (burst on one channel) plus a re-acquire | one slot (250 us at 4 kHz) |
| first frame after idle | depends on what the ends did while idle (U, T4) | first slot, on the anchor |
| a constantly bad channel | 1 in 5 slots until 4 misses push it on | dropped from the map within ~0.5 s |

## 6b. What the measurements are for (user rule, 2026-11-16: no tuning to one room)

The goal is resilience, consistency and performance in **any** environment, so nothing is tuned to the user's desk. The design adapts at run time,
and its constants come from physics and standards (the 20 MHz Wi-Fi channel, a 5.484 ms PPDU, slot lengths), and from the model with standard
interference patterns. Hardware runs are only for three things:
1. **Facts about the firmware that hold everywhere:** whether a hop costs a slot, whether the ends drift apart, what the mouse does on idle and
   wake, and the free time in a slot. These settle S3, S5, S6 and the H3 design. They do not set any tuning value.
2. **Baselines:** stock vs each milestone under the same conditions, to show that a change helps and does not regress.
3. **Stress, not the daily room:** the same runs under deliberately bad conditions, which stand in for other people's rooms (the matrix
   below). A milestone passes only if it is no worse than stock in every row.

| Condition | How |
|---|---|
| quiet | 2.4 GHz Wi-Fi off, dongle on an extension |
| a saturated Wi-Fi channel, each of 1 / 6 / 11 in turn | a sustained download on the 2.4 GHz router, set to that channel |
| USB 3 noise | the dongle next to an active USB 3 drive |
| distance and body | 2 m, hand over the mouse, and the dongle behind the PC |
| other 2.4 GHz links | a second wireless mouse or headset, and Bluetooth audio playing |

H2 (a better fixed set) is therefore a set chosen **by the dongle's own scan at every link-up**, not a set picked from the user's runs.

## 6c. Channel modes: a static path next to the adaptive one (user request, 2026-11-16)

**Built 2026-11-16 (not flashed):** feature `chanset` (`stock` and `static`: `--channels` built in, `ko1 link channels set|clear` at run time). `auto` comes with H1's scan.

The dongle's channel choice becomes a setting with three modes. All three are dongle-only up to H2, because the mouse takes whatever set arrives
in the `0xAD` reply (hop_static.md S1):

| Mode | Set | Hopping | Use |
|---|---|---|---|
| `stock` | the pairing-address generator (S1) | stock | the default and the fallback |
| `static:F1,F2,F3,F4,F5` | exactly these 5 channels (MHz), in this order | stock in H2; `ch(SN)` over this fixed map in H3+, with no map changes | a known environment, A/B tests, an escape hatch if the adaptive logic misbehaves |
| `single:F` (`--channels F`, `ko1 link channels set F`) | F five times: every stock hop lands on F | none: the link never switches (the search mode after a link loss still uses the search pair) | user's choice; no frequency diversity (scheme A of §3: a Wi-Fi burst on F stalls the link) |
| `auto` | the dongle's own scan at every link-up (H2), then the adaptive map (H4) | as above | everyone else |

Validation in `ko1` and again in the dongle (a bad setting falls back to `stock`): 5 distinct channels in 2402..2480; none within 2 MHz of the
two search channels (S1, the stock rule; the dongle checks at run time, since the search pair depends on the pairing address); a warning, not an
error, when neighbours in the order are closer than 22 MHz. The setting is stored with the dongle's other settings and read at link start.
`static` does not contradict §6b: it is the user's explicit choice, not a value the plan tunes.

## 7. Static reads still needed (no device, all before any build)

Done 2026-11-16 (out/analysis/hop_static.md): **S1** (seeded generator, one channel per sub-band, the set sent in `0xAD`; dongle-only change), **S2** (one downlink item of up to 5 bytes per ACK), **S4** (a stock mouse hands unknown codes to its message layer: the new codes need a capability mark first, S4b), **S8** (the threshold depends on the polling rate: 12/8/6/4 slots; frames slow the count, they do not reset it). S7 is done for the dongle.

| # | Question | Where |
|---|---|---|
| S1 | The dongle's link-channel generator and the connect frame layout (bytes 0x49.. on the mouse) | dongle connect-frame builder; mouse `0x0E087DD2` |
| S2 | Downlink capacity: payload length, how `0xAA`/`0xA8` are dispatched, room for `0xAB`/`0xAC` | dongle `ack_payload_build` `0x230015C4`; mouse ACK handler `0x0E087FEA..` |
| S3 | Does the mouse's slot grid run while idle or asleep? What does it send on idle slots? (`0xA8/0xA9` keep-alives are mentioned in abs_position.md, but run 1/2 show 20..27 % empty slots) | mouse slot ISR, sleep path |
| S4 | What a stock mouse does with an unknown downlink type (ignore? misparse?) | mouse ACK handler |
| S5 | Does every slot re-ramp (TXEN/RXEN from DISABLED)? Then a per-slot FREQUENCY change is free | both slot ISRs, SHORTS writes (link_telemetry.md 2) |
| S6 | The dongle's slot timeline: when RX is armed (CC values), the free time after the ACK | dongle slot timer CCs (sof_servo.md) |
| S7 | Every place that hops or writes FREQUENCY on each end (all must follow `ch(SN)` in hop mode) | `set_freq` callers (link_telemetry.md 3) |
| S8 | The meaning of the dongle flag `0x23008418` (+1 vs +2 per miss) and the run-time threshold `0x23006FA4` | dongle IRQ 40 path |

## 8. Milestones (each one flash, the user measures)

| # | What | Ends | Risk | Decides |
|---|---|---|---|---|
| H0 | **Measure stock.** T3 tracer (plan/19 §9) + T4 mouse side: hop desync events, re-acquire time after a hop, first frame after idle, loss in the slot after a hop. Add `0x23006FA4`/`0x23008418` to the linkstat pages | dongle, then mouse (diagnostic) | none | how much of the "feel" is hops |
| H1 | **Scan, read-only.** The dongle's slot-tail RSSI check of candidates (5) + `ko1 link scan` (a band chart: noise peak/average per MHz, the current set marked). No behaviour change | dongle (diagnostic) | low: the gate is "never delays the next RX" (S6) | where the busy Wi-Fi channel is; whether the stock set sits in it |
| H2 | **Channel modes, dongle only** (§6c): `stock` / `static:...` / `auto` (scan at link-up). Replace `hop_table[0..4]` after the generator `0x23000E90` (S1). The mouse copies whatever it receives (V), so stock hopping is kept, just on better channels | dongle (production candidate) | low, recoverable | whether channel choice alone changes the feel |
| H3 | **Shared SN + per-slot hopping over a fixed map**, with the anchor and recovery (4.1, 4.2, 4.4, 4.5). Map = the H2 set. No map changes yet | both, matched | medium: both ends must agree. Fallback to stock search | the protocol core; hops/s, desync, first-frame-after-idle vs H0 |
| H4 | **Map changes at an instant** (4.3) driven by the section 5 scores, plus the trend rule | both | medium | adaptation under a deliberately busy Wi-Fi channel (a download on the 2.4 GHz router) |
| H5 | Optional, only with data: CRC-24, +10 dBm (radio_link_capabilities.md items 5, 6) | both | | |

Checks per milestone (plan/09 kit): H3/H4 get a **two-ended model**: a mouse and a dongle state machine driven by a loss pattern (independent loss,
Wi-Fi-like bursts on given channels, lost ACK only, lost frame only, long idle, sleep). It asserts the same SN and the same channel on both ends
after every recovery, a bounded worst delay, and no search unless the anchor is jammed. The real code runs in emulation at both ends' hooks;
mutations include an off-by-one SN, a missing cancel, the wrong instant, and the anchor rule on one end only.

## 9. Sources

* Bluetooth LE AFH, channel map at an instant, minimum channels: https://docs.silabs.com/bluetooth/6.0.0/bluetooth-fundamentals-system-performance/afh ,
  https://docs.silabs.com/bluetooth/11.0.0/bluetooth-fundamentals-system-performance/le-channel-classification ,
  https://e2e.ti.com/support/wireless-connectivity/bluetooth-group/bluetooth/f/bluetooth-forum/252581/ll_status_error-instant-passed
* TSCH (slot-number channel function, a retry on another frequency): https://en.wikipedia.org/wiki/Time_Slotted_Channel_Hopping ,
  https://arxiv.org/pdf/1710.10033
* IO-Link Wireless (a new frequency per sub-cycle, blacklisting, 5 ms deterministic): https://iis.fraunhofer.de/en/ff/lv/net/io-link-wireless.html ,
  https://automationresources.mouser.com/iiot/advancing-deterministic-wireless-communication-industrial-iot
* Nordic Gazell (hop table, timeslots per channel, out-of-sync policies): https://devzone.nordicsemi.com/f/nordic-q-a/22446/gazell-timeslot-configuration-timeslot_period-vs-timeslots_per_channel ,
  https://docs.nordicsemi.com/r/bundle/nrf5_sdk_v11.0.0/page/gzll_02_user_guide.html
* Logitech Lightspeed ("strongest interference-free channel"): https://at-web1.www.anandtech.com/show/12769/logitech-unveils-g305-mouse-with-lightspeed-wireless-tech-hero-12000-dpi-sensor
* nRF54 energy detect (EDPERIOD fixed at 128 us): https://docs.nordicsemi.com/r/bundle/ps_nrf54l15/page/radio.html-ieee802154_ed
* Wi-Fi PPDU maximum duration 5.484 ms: https://www.mathworks.com/help/wlan/gs/packet-size-and-duration-dependencies.html
