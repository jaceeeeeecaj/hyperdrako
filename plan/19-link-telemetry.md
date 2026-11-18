# 19. Link telemetry: counters, a tracer and a live reader for the radio (design, 2026-11-15)

For a fresh session: read plan/17 (the chain, the build ledger in section 1b) and `out/analysis/radio_link_capabilities.md` first. Standing user rules
(unchanged): the agent never flashes or opens a device, the user flashes and measures; one change per flash; hot paths must not grow without a stated
gate; every patch gets checks on the real code in emulation, a model, mutations, a write guard and a ledger row (production vs diagnostic); run
edits, builds and tests as separate steps.

Labels: **V** read in the code, **M** measured on the user's hardware, **D** vendor data, **H** inferred (reason given), **U** unknown.

**Goal (user, 2026-11-15): a high level of observability of the RX / TX traffic and its behaviour in general**: every exchange, hop, loss and
its timing visible on both ends, live and in traces, as a lasting tool. The questions in section 1 are the first uses, not the scope. Work continues
step by step until that tool exists; the agent stops only where a flash is needed.

## 0. Why now, and what changed

* The user's complaint: performance and feel differ between runs and replugs in a way nothing in the chain explains yet. The radio is the prime
  suspect: hop activity differs ~50x between sessions (M, radio_link_capabilities.md section 3), most fine-dongle captures lose one exchange in 1..2
  report slots of 8 (the **2 ms cycle**, M, plan/17 "L1 blocks"), an isolated glitch repeats every **2.048 s** (M), and the hop set is redrawn per
  link and sits mostly inside Wi-Fi 1/6/11 (M). Decision wanted (user): **is the radio worth reworking, and where?** This plan builds the instrument
  that answers that, before any change to the link itself.
* **Code space is no longer the limit on either end (M, 2026-11-15).** Mouse: 0x0E08C000..0x0E09F020 (spaceprobe, 2026-11-14). Dongle radio core:
  written and executable to at least 0x0E0DE020, 86 KB past the old PAGE_END 0x0E0C9000 (`rxspaceprobe`, 5 of 5 markers); erased to 0x0E0E2000,
  where the bootloader stops answering reads. Before this, a dongle tracer would have had 1..3 KB.
* **RAM.** Dongle: 0x23028000..0x2302C000 (16 KB) proven by RXTIMELOG (M); fine / ruler / coalesce use its first 0x78 bytes. 0x23020000..0x23030000
  has no static reference (V) and the MPU covers it (V); 0x2302C000..0x23030000 and 0x23020000..0x23028000 are unproven (T0 proves them).
  Mouse: the STATS block (0x2300B7A8, offsets up to 190 in use) only; a mouse ring needs a RAM survey of its own (T0, **U**).

## 1. The questions the instrument must answer (each maps to a measurement in section 3)

| # | Question | Decides | Answered by |
|---|---|---|---|
| R1 | Per run / replug: which 5 channels were drawn, and how good is each (RSSI, CRC errors, losses)? | whether "bad runs" are bad hop sets (-> dongle-chosen channels, radio_link_capabilities item 3) | per-channel counters, both ends |
| R2 | When an exchange is lost, which leg failed: the frame never arrived (no ADDRESS at the dongle), arrived corrupt (CRC error), or arrived and the ACK was lost (mouse saw no ACK)? | air / interference vs dongle RX vs ACK path | tracer records joined across ends by slot |
| R3 | The 2 ms cycle: in which slot of 8 do losses fall, on which end is something busy in that slot, and does it follow a replug? | which periodic task to find (mouse or dongle) | slot-of-8 histograms per outcome + "late handler" stamps |
| R4 | The 2.048 s glitch: what happens at those instants on each end? | same | tracer freeze on a gap, event stamps |
| R5 | Is the link limited by signal (low RSSI) or by interference (CRC errors at good RSSI), and how much margin is there? | TX power (+2 dB), CRC-24, placement | RSSI distribution vs error rate |
| R6 | Hops: how often, why (the 4-silent-slots rule), how long until the next good exchange, and whether a dropout (10.7 ms, state_review) is a hop re-acquisition | hop policy (radio_link_capabilities item 7) | hop events with cause and re-acquire time |
| R7 | Does the host side (USB backlog, coalesce, 60 Hz display rhythm) explain what the radio does not? | where not to look | arrival -> USB records + `ko1 e2e raw` joined |
| R8 | Wi-Fi / USB 3 noise: energy on each channel while the link runs, and on all 78 channels at link-up | channel choice | energy-detect scan (T4, optional) |

## 2. Architecture: three layers, each usable alone

```
 mouse radio ISR / slot end ──┐                                  ┌── host: ko1 link live   (counters at ~10 Hz, a TUI table)
   counters (C-M), ring (T-M) ├── read over the radio (GET 0x96) ┤
 dongle radio ISR (IRQ 44)  ──┤                                  ├── host: ko1 link trace  (freeze + dump the rings, JSON)
   counters (C-D), ring (T-D) ├── read over USB (group 6 cmds)   ┤
 dongle USB path            ──┘                                  └── host: ko1 link report (analysis; joins mouse + dongle + e2e)
```

* **Layer C, counters (accumulators).** Per channel and per outcome, both ends: cheap enough to stay in a daily build (production candidate, gated by
  the ledger). Answers R1, R5 and the slot-of-8 part of R3 on its own, live.
* **Layer T, tracer.** A ring of fixed-size records, one per slot (mouse) and one per radio event (dongle), with a freeze trigger (a gap, a hop, a
  CRC burst, or a host command), so the minutes before an event survive. Diagnostic: never in the final build. Answers R2, R4, R6.
* **Layer H, host tools.** `ko1 link live` (counters, refreshing table), `ko1 link trace` (arm, wait for a trigger or N seconds, dump), `ko1 link
  report` (per-channel table, slot-of-8 histograms, loss legs, hop timeline, joined with an `e2e raw` capture of the same run when given).
* The dongle is the main instrument: it is on USB, so reading it costs the link nothing. Reading the mouse goes over the radio itself (GET 0x96
  exchanges), which perturbs what is measured: mouse counters are read at a low rate, the mouse ring only after it is frozen.

## 3. What is recorded

### 3.1 Dongle (the main instrument; radio interrupt IRQ 44, level 1, V)

Hook points (V unless noted): the frame side of the radio interrupt (`0x23001D90`, EVENTS_END: CC4 kept at ADDRESS, `crc` = CRCSTATUS 1 and RXMATCH as
expected, the special-frame test `(word & 0xFF00FF00) == 0x02000300`, sof_servo.md); the slot-timer interrupt's missed-slot path (`0x2300226A`, which
re-enables ADDRESS -> TIMER020 clear, rx_ruler_patch.py); the ACK build and `egu_trigger` (`0x23000FEC`); FREQUENCY (`0x5302C708`) for the channel.

Counters (layer C-D), per channel slot of the hop table (5) plus one "other":
* frames with CRC OK, frames with CRC error, slots with no ADDRESS (missed), special (button / status) frames;
* RSSI of good frames: sum, sum of squares, min, max (RSSI via `SHORTS.ADDRESS_RSSISTART`, read `RSSISAMPLE` at END; D: valid after ADDRESS in RX;
  **U** whether stock's SHORTS write at each RX start would clear our bit: T1 reads every SHORTS write site);
* per slot-of-8 (the report slot index, from the frame-build / boundary count): good, CRC error, missed. This is R3's histogram;
* hops seen (FREQUENCY changed between two frames), link-ups, the longest run of missed slots, gaps over 2 ms / 5 ms (the ruler already keeps the
  longest gap: reuse it);
* whole-link: frames, USB arrivals that found the endpoint busy (coalesce has it), the servo's stretches applied.

Tracer (layer T-D), two rings:
* **Frame ring**, one 8-byte record per radio event: u32 time (TIMER021, 1 us, the ruler's clock; the hardware CRCOK capture when present), u8 kind
  (good / CRC error / missed / special / ACK sent / hop), u8 channel slot | slot-of-8 << 4, u8 RSSI, u8 flags (servo stretch applied, endpoint busy,
  resend-like: the same payload as the last good frame). 8 kHz is 8000 records/s: 16 KB holds 0.25 s, 48 KB 0.75 s. It runs continuously and
  **freezes** on a trigger, keeping the pre-trigger context.
* **Event log**, one 8-byte record per rare event only (hop, CRC error, missed slot, gap over a threshold, link down/up, servo correction over a
  threshold): at the measured rates (0.4..45 delays/s, 17..20 hops/s at worst) 4 KB holds ~25..60 s, so a whole 20 s e2e run fits.
* Triggers (settable): a gap over N us (default 2000), a run of N missed slots, N CRC errors in a window, a host command, or off (fill and wrap).

### 3.2 Mouse (radio ISR / slot end; read over the radio, so read rarely)

Hook points (V): the slot-end handler `0x0E087CB4` (the ACK decision at `0x0E087E90`: valid-ACK flag `0x2300B208`, state 8 acked, 6 resend; the
statistics build's sites for tx / acked / no_ack / hops / link, README_stats), the channel index `0x2300A95C`, the hop table `0x2300B3A0`, the
connected flag `0x2300B20F`, RSTATE `0x2300B20E` (+0x186 the slot state), FREQUENCY `0x5302C708`.

Counters (C-M), per channel slot: sends, ACKed, not ACKed, ACK RSSI (sum, min, max; RSSI of the ACK reception, **U** as on the dongle), hops by cause
(4 silent slots; other), the longest no-ACK run, link drops; per slot-of-8: sends and not ACKed. Kept in STATS (they replace the legacy stats build's
radio counters, which never ran on the modular builds).

Tracer (T-M): one 4-byte record per slot end (outcome, channel slot, slot-of-8, ACK RSSI) in a ring of what the RAM survey allows; frozen by the same
trigger kinds (a no-ACK run, a hop) or a command; read after freezing.

### 3.3 Joining the two ends (R2)

No sequence number is known on air (**U**, plan/02 frame layout to be re-read). Three anchors, best first:
1. **Hops.** Both ends change channel in the same slot (the hop rule runs on both, V on the mouse; **U** on the dongle). A hop is a marker in
   both tracers; between two hops the slots line up one to one.
2. **Missed slots.** A mouse "no ACK" at slot k is the dongle's "missed" or "CRC error" at its slot k (frame lost) or a dongle "good + ACK sent"
   (ACK lost). The pattern of losses around an anchor aligns the rings.
3. **Time.** The dongle's slot boundary is re-anchored to the frame's ADDRESS every frame (sof_servo.md), so its TIMER021 times are in slot units
   too; the host's `e2e raw` timestamps join the dongle's arrival -> USB records through the SOF.
Result per lost exchange: frame not received / received corrupt / ACK lost, with channel, RSSI before it, slot-of-8.

## 4. Costs and rules

| Path | Layer C (counters) | Layer T (tracer on) | Gate |
|---|---|---|---|
| dongle radio interrupt, per frame (level 1: it delays the USB interrupt and the threads, never the radio) | ~20..30 instructions (channel slot, outcome, RSSI sums, slot-of-8) | + ~15 (one 8-byte record, ring index, trigger test) | stated per row in the dongle ledger (`hotpath_ledger.dongle_rows`; from 2026-11-15 with rows entered through the vector shims, so a wrapper on a shim literal is counted) |
| dongle missed-slot path | ~10 | + ~15 | same |
| mouse slot end, per slot | ~15..25 | + ~10 | the mouse ledger: slot-end rows grow by at most the stated amount; every other row +0 |
| host reads | dongle: USB only, free for the link; mouse: GET 0x96 over the radio, at most ~2 reads/s while measuring, none while the trace runs | | |

Rules: counters are production candidates (a daily build may keep them if the ledger allows); the tracer is diagnostic (a separate feature, off the
final build), as are the RSSI min/max and anything only a question needs. Every RAM block starts with a magic word and a layout version, so the host
refuses a block it does not know and a foreign writer shows. Counters wrap and are read as deltas; nothing is ever reset by the firmware.

## 5. Transport and host tools

* **Dongle:** group 6 commands on the chain the probe, ruler, coalesce and display relay already use (protocol thread; ~6 instructions in front of every
  group-6 command). New: 0x75 counters (64-byte reply pages, page in [6]), 0x76 tracer control (arm with trigger, freeze, status: write index,
  frozen flag, trigger cause), 0x77 tracer read (page n of the frame ring / event log). 16 KB at ~56 bytes per reply is ~300 replies: about 1..3 s per
  dump at the measured protocol rate (**U**: measure in T2).
* **Mouse:** GET 0x96 codes (as rlock / motion-edge use): counters in 16-byte chunks; tracer control and read after freezing.
* **`ko1 link live`** (the advanced live reader): a refreshing per-channel table (MHz, share of frames, good / CRC error / missed %, RSSI mean and
  min, hops/s), the slot-of-8 loss histogram for the last window and since start, link-ups, the longest gap, the dongle's USB busy share, and the mouse
  side when `--mouse` is given. Window and rate settable; `--log X.jsonl` writes every sample for later plots. Read-only and safe during play.
* **`ko1 link trace`**: arm the tracers with a trigger (`--on gap=2000`, `--on missed=4`, `--on crc=3/10ms`, `--on manual`), wait until it fires or
  `--seconds`, dump both ends to one JSON (with the hop sets, firmware ids and the counters at freeze).
* **`ko1 link report X.json [--e2e RUN.json]`**: per channel; per slot-of-8; each lost exchange classified (not received / corrupt / ACK lost) with
  its channel, RSSI and neighbours; the hop timeline with re-acquire times; the event-log rhythm (2 ms, 2.048 s and 60 Hz tests, as `e2e_blocks.py`
  does for host timestamps); joined with an e2e capture: which host-side late reports had a radio cause.
* **Run recipe for the user's question "bad run or bad radio?":** per replug, `ko1 link live --seconds 30 --log` while moving normally, then a
  20 s `ko1 link trace` with `e2e raw` alongside. Five replugs give five hop sets; `ko1 link report` ranks them and says what separates the good ones
  from the bad ones (a channel, RSSI, the slot-of-8 pattern, or nothing radio-side).

## 6. Milestones (each its own flash; edits, builds and tests as separate steps)

| Step | What | Gate (agent) | Hardware gate (user) |
|---|---|---|---|
| **T0a** dongle code space in use (**done 2026-11-15**: one limit `rx_relink_patch.PAGE_END = 0x0E0DE000`, coalesce and xtal follow it; six selections rebuilt with checks, the four with earlier hashes identical; 86 dongle tests + `tests/test_dongle_space.py`) | Raise the dongle passes' limit from PAGE_END 0x0E0C9000 to the proven 0x0E0DE000 in one place (`rx_relink_patch.PAGE_END` and every pass that recognises a chained group-6 target "in the last page"), so a pass placed past the old page still chains. No behaviour change | every dongle pass and its tests on stock, RXSERVO, RXFINE (+ruler, +coalesce, +display, +xtal) unchanged byte for byte below the old limit; the fullest selection still builds | none (no new code runs) |
| **T0b** RAM proof | Dongle: a pattern test of 0x2302C000..0x23030000 and 0x23020000..0x23028000 (fill once at link-up, a command reports changed words; the old `rxlog probe` idea). Mouse: a dump of RAM above the static objects plus the same pattern test in a probe build | the probes on the real code | run each for ~10 minutes of normal use: changed words must be 0 |
| **T1** static reads (**done 2026-11-15**: out/analysis/link_telemetry.md: SHORTS (bit 4 survives), the hop rules (each end its own miss count: hops can desync), no sequence number, the missed-slot site) | Every SHORTS write on both ends (does RSSISTART survive?); the dongle's hop rule (same slot as the mouse?); the on-air frame layout (a sequence number?); the missed-slot path; RSSISAMPLE timing | written up with V labels in `out/analysis/link_telemetry.md`; a dongle ledger (`hotpath_ledger` for the dongle's radio interrupt and missed-slot path) | none |
| **T2** dongle counters (C-D) (**built 2026-11-15, not flashed**: feature `linkstat`, out/rx_linkstat_patch.py, `ko1 link live / once` in ko1_linkview.py; wrappers on the vector 44 / 40 shims' literals, no stock code edited; 4049 real-code cases against a byte-exact model, 15 mutations, an end-to-end test through the real command stub; ledger: +27 before the stock radio interrupt, +83 per frame, +30 per slot end) | `rxlink` feature: section 3.1's counters, cmd 0x75; `ko1 link live` (dongle only) | real-code checks against a model on random frame / miss / CRC / hop sequences, mutations, the dongle ledger gate | `ko1 link live` over five replugs; does it change between good and bad runs? |
| **T3** dongle tracer (T-D) | `rxtrace` feature: both rings, triggers, cmds 0x76 / 0x77; `ko1 link trace`, `ko1 link report` (dongle side) | as T2 + ring wrap, freeze at every trigger kind, a dump against the model | traces of a bad run with `e2e raw` alongside |
| **T4** mouse side (C-M, T-M) | the mouse counters and ring; `--mouse` in live / trace / report; the cross-end join (section 3.3) | as T2 on the mouse's slot end; the mouse ledger | joined traces: each loss classified |
| **T5** energy detect (optional, R8) | a dongle scan of all channels at link-up (before the first exchange) and an occasional ED sample on the current channel | no ED while an exchange is due (the slot timer decides) | per-channel energy next to the per-channel error rates |

T2 alone already answers R1 and R5 and the slot-of-8 half of R3. Stop after any step whose result says the radio is not the cause.

## 7. Open questions (to settle on the way, not assume)

* **U** RSSI on both ends: whether `ADDRESS_RSSISTART` can be added to the SHORTS stock writes without changing them, or must be a separate write after
  each; RSSISAMPLE's valid window on the H20 (D says after ADDRESS; there is no RSSIEND on nRF54, P).
* **U** whether the dongle hops in the same slot as the mouse (the join's anchor 1), and where the dongle draws the 5 link channels from
  (radio_link_capabilities step 1: decides whether a dongle-chosen channel set is one site).
* **U** whether the ACK carries anything the mouse uses beyond the grid correction 0xAA and settings (a lost ACK's cost).
* **U** the protocol's command rate over USB (how long a 16 KB dump takes).
* **U** the mouse's free RAM (T0b).
* **H** the 2 ms cycle is a periodic task on one end: the tracer's per-slot records show which end is busy (a late handler: the dongle's entry
  delay at ADDRESS, the mouse's slot-end entry) in the slot that loses.

## 8. What the answers lead to

| If the instrument shows | Then |
|---|---|
| bad runs = one or two channels with high CRC error / missed rates at good RSSI (interference) | dongle-chosen channel set away from the busy Wi-Fi channel (radio_link_capabilities item 3), with ED (T5) to pick them |
| losses at low RSSI on all channels | placement first (extension cable, away from USB 3); then +10 dBm (item 5) |
| losses at one slot of 8 regardless of channel | a periodic task: find it on the end the tracer points to (not a radio change) |
| ACK legs failing, frames arriving | the ACK path (dongle TX power / timing), not the uplink |
| hops with long re-acquire times behind the dropouts | hop policy (item 7): faster re-acquire, hop on CRC bursts |
| none of these: the radio is clean in bad runs | the cause is elsewhere (read placement, host side); radio work is not worth it |

Build-ledger rows (plan/17 section 1b) when built: `rxlink` counters (dongle, production candidate), `rxtrace` (dongle, diagnostic), mouse link
counters (production candidate), mouse ring (diagnostic), the RAM probes (diagnostic), `ko1 link` (host tool).

## 9. T3 design as it will be built (2026-11-15)

* **Not a second wrapper**: feature `rxtrace` needs `linkstat` and adds its record writes to linkstat's W44 / W40 (one wrapper per vector; a
  production build keeps linkstat alone and pays nothing for the tracer). The trace variant is assembled at build time (keystone, as every mouse
  module is); linkstat alone keeps its stored code.
* **Clock**: the DWT cycle counter (M: present on the dongle, `rxchainprobe`; V: no stock reference to DWT or DEMCR). Enabled once when the block is
  set up (DEMCR.TRCENA, DWT_CTRL.CYCCNTENA). Raw cycles in the records; the host calibrates cycles per us from slot ends against the counter (works at
  any `--clock`, no assumption about 64 / 128 / 256 MHz).
* **Frame ring**, 8 bytes per record: u32 cycles, u8 kind (1 good, 2 CRC error, 3 address error, 4 empty slot end), u8 channel (FREQUENCY & 0x7F),
  u8 RSSI, u8 slot phase | hop index << 4. One record per received frame and per empty slot end: ~8000 records/s at 8 kHz.
* **Event log**, the same record format, only kinds 2, 3 and "empty run reached N" and "hop": slow enough to cover a whole e2e run.
* **RAM** (inside the proven 0x23028000..0x2302C000): control 0x23028300 (0x23028200..0x23028288 is chanset's scan, plan/20) (64 B), event log 0x23028400..0x23029400 (512 records), frame ring
  0x23029400..0x2302C000 (1408 records, ~0.18 s at 8 kHz). T0b's RAM proof of 0x2302C000..0x23030000 would add 2048 records.
* **Trigger and freeze**: control = state (0 off, 1 running, 2 triggered: counting down, 3 frozen), trigger kind (manual, empty run >= N, bad frames
  >= N in a row), threshold, post-trigger count (records still written after the trigger, default half the ring), write indexes, trigger index
  and cause, cycles at the trigger. Frozen = nothing more is written until re-armed.
* **Commands**: 0x76 control ([6] op: 0 status, 1 arm(kind, N, post), 2 freeze now, 3 off); 0x77 read ([6] ring 0 frame / 1 event, [7..8] record
  index) -> 4 records (32 bytes) per reply. Host: `ko1 link trace --on empty=8 --seconds 30 -o X.json`, `ko1 link report X.json`.

## 10. First hardware reading (M, 2026-11-16, `ko1 link live`, 15.7 s, user's daily dongle + linkstat)

| | value |
|---|---|
| slot ends | 4019/s (250 us: the phase table spans 4 ms here; label now taken from the measured rate) |
| frames received | 2968/s (74 % of slot ends) |
| hop set | 2404, 2424, 2444, 2459, 2474 MHz, each 17..24 % of frames |
| errors | 3 bad frames of ~46,600 (CRC 2 on 2459, 1 on 2444; no address errors): 0.006 % |
| RSSI of good frames | mean -38..-41 dBm on every channel, best -24, worst -54 |
| empty slot ends | 25..27 % in **every** phase: no phase-locked loss in this run |
| hops | **278.6/s** (one every ~3.6 ms), longest empty run 32 slots |

Reading: the signal is strong (~50 dB above the estimated sensitivity), interference made no errors on any channel in this run, and no 2 ms
(or 4 ms) pattern shows. The striking number is the hop rate with almost no errors: hops are triggered by silent slots (no frame: the mouse had
nothing to send), not by losses (stock hops on a silent-slot count, link_telemetry.md 3). Open: whether those hops cost anything (an exchange lost
after a hop, the ends out of step) -> the tracer (T3) and the mouse side (T4). Next measurements: several replugs (good vs bad feel), 8 kHz,
continuous motion vs normal use.

## 11. Run 2 and the hop design (2026-11-16)

Run 2 (39.8 s) was after a dongle replug and had the **same hop set** (2404/2424/2444/2459/2474): the set is fixed per pairing, not chosen per
link-up. Errors only at weak RSSI; exactly 2 CRC errors per channel (watch in later runs). The hop protocol that replaces stock's
hop-on-silence is designed in **plan/20** (per-slot hopping on a shared slot number over an adaptive map, an anchor channel for idle and wake).
Its first milestone H0 is this plan's T3/T4.

## 12. The dongle's report chain, live (`chainstat`, built 2026-11-17)

The user asked for the same kind of live counters as `linkstat` at every stage of the chain. First the dongle, with no change to the mouse
(out/rx_chainstat_patch.py, `ko1 chain`):
* **Clock:** TIMER021, the radio core's local timer, started by the start command (nothing new runs at boot). Each context has its own capture
  register; the host measures the timer's rate from the SOF interval. The first build used the DWT cycle counter. On the dongle it reads but does
  not count (hardware, 2026-11-17: every count right, every time 0), very likely because of debug authentication. chainstat excludes `ruler`.
* **Hooks:** the five sites the timing log ran on hardware (rxlog_build.md): RX, SUBMIT, ARM, COLLECT and SOF. Each one is chained in front of
  whatever fine or abs already put there.
* **Statistics:** rx_gap, rx_to_sub, sub_to_arm, arm_to_col, col_phase, col_gap, rx_to_col and sof_gap. Each has a count, mean, min, max and
  8 buckets.
* **RAM:** 0x23028300..0x23028438. The tracer's event log (§9) moves behind it.

Next: the mouse side (read start -> data in, frame built -> sent -> ACKed or retried), which also measures the real margin for `rlock.lead`.
