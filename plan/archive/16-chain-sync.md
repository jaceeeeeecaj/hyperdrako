# 16. Chain sync: one clock from the sensor frame to the USB poll (roadmap, rev 2, 2026-11-12)

Goal: **the lowest latency at the lowest jitter, the same in every session.** Every periodic stage of the chain runs locked to one master clock (the
host's USB SOF), and each stage sits at a fixed, measured offset to the next, placed backwards from the poll. Events that break the chain (link
dropouts, missed polls, stolen slots) are removed or made rare, because at the display they dominate everything the phase work can win.

Labels: V code, M measured on the user's hardware, D vendor data, P public source, H inferred, U unknown. Terms from `plan/14-dynamic-phase.md`:
phase alignment (the goal), phase tracking (loops that follow drift to hold a fixed offset), set point (a static, measured offset), adaptive set point
(optional, needs evidence the optimum moves).

**Rev 2 changes the architecture, not only the task list.** Rev 1 (2026-11-11) chained three tracking loops and hardened each one in place. Section 0
lists what in rev 1 does not hold up; sections 2..6 replace it with a design that has **two loops instead of three, on two timers that share the
crystal with the radio grid**, and a dongle that treats motion as state instead of as a queue. Nothing here was built or flashed. New evidence in
this revision is in section 12.

**Continuing this work: read `plan/17-chain-sync-handoff.md` first** (state, certain and uncertain facts, and the remaining work as procedures; newer than this file where they differ).

**Status, 2026-11-12 (M0 under way; details in `out/analysis/chain_sync_static.md`).**

| Item | State |
|---|---|
| Static ground truth | done for the mouse: the grid's phase is set only at link start and link teardown, a hop does not clear the timer (U2.2, U2.3: V); vector and table entry 41 are free (U2.4: V); stock's scratch capture CC7 and the unpublished COMPARE[6] give two ways to reference the grid without taking a TIMER020 register |
| Correction to this plan | the local-to-global bridge is **IPCT**, not PPIB (nrfx, D); global channel links are fixed by the devicetree masks / UICR, not written by the application. Tier A in 3.1 and section 11 read accordingly |
| Dropout (5.1) | re-read: both ends **tear the link down on a miss counter** and re-acquire through the sleeping `RF_RX_RECV` thread (V structure). That fits the hard floor better than the 5 x 2 ms search; the first lever is the threshold and the re-acquire path |
| Probe build (section 8) | **run on the user's mouse, 2026-11-12 (M, twice, same result):** TIMER021 holds its registers and counts at 1 MHz; its offset to TIMER020 is steady within 1 us over 60 back-to-back captures, all landing at once; IRQ 41 is delivered; TIMER020 COMPARE[6] is captured on TIMER021 through DPPIC020 with 0 us of spread; DPPIC133 ignores this core (finding 2 confirmed); both IPCTs hold no links (tier A needs them created: U) |
| `rlock` (M3) | **built 2026-11-13** (`out/rlock_patch.py`, module `rlock`): simpler than section 2 planned. The hardware capture of every frame build replaces both "align once" and "mirror the stretch": the read interrupt looks at the capture and lengthens one period by the measured move. Nothing is hooked in the radio code. 1633 cases and the closed loop pass at 1 / 2 / 4 / 8 kHz, 12 mutations caught, slot-end rows equal stock, the user's full selection builds. **Waiting for the user's flash** |
| Defect fixed on the way | `eager-wake` and `xtal` shared `STATS + 112 / 113`; eager-wake moved to 136 / 137. Images with both must be rebuilt |
| Not started | dongle probe, `rxacc` (M1), events (M2), the L1 ruler (M4), `motion-edge` and L3 (M5, R1) |

What `rlock` as built differs in from section 2: a stretched slot costs **two** reads its length (the capture is seen at the read after it and
applied at the end of that period), not one; the lead is limited to slot - 32 us (93 us at 4 and 8 kHz) and kept in 2 us steps; the hand-over
is polled every 16th stock tick. Gate M3 is read with `ko1 cfg rlockstat`: corrections per second about the dongle's stretch rate, holdovers
and faults 0 in steady motion, one hand-over per link.

---

## 0. What in rev 1 does not hold up

| # | Rev 1 | Finding | Label | Consequence |
|---|---|---|---|---|
| 1 | "GPIOTE130 and TIMER130 sit on the same DPPIC130" (resource table, M4, state_review A10) | TIMER130, TIMER131 and SPI130 sit on the `0x5F9A0000` bus, whose DPPI controller is **DPPIC133** (`0x5F9A1000`). GPIOTE130 is on DPPIC130 (`0x5F922000`). They are joined only through PPIB130 -> PPIB134 | D (`nrf54h20.dtsi`) | The "no bridge" MOTION capture does not exist |
| 2 | Hardware cross-capture onto TIMER130 is the "preferred" L2 measurement and the L3 detector | The stock mouse image carries nrfx's DPPI table (`0x0E086384..0x0E0863E0`) with exactly four controllers: DPPIC130, DPPIC132, DPPIC134, DPPIC020. **DPPIC133 is not in it.** On the H20 a core gets global DPPI channels only through the UICR, which is generated from the same devicetree and is not part of the images we flash | V (table), H (UICR follows it) | Any DPPI task on TIMER130 / SPI130 is very likely refused by the system controller's configuration. L2 and L3 must not depend on it |
| 3 | L2 = a PLL between TIMER130 (FLL16M, slow global domain) and TIMER020 (HFXO, radio domain) | Every plock problem on record comes from that domain crossing: the 2000 ppm open-loop clock, captures that land late, the clear that re-rolls the phase, interrupt-entry time read as phase error, 6 capture registers, +9 instructions on ~27,000 radio-timer interrupts a second | M, V (`lean_lock.md` s5..s10) | Hardening a loop that should not exist. Two timers on **the same clock** need no loop |
| 4 | Rule 1: "each stage locks to the stage on its poll side" | A cascade of three loops: each one sees the next one's corrections as a disturbance (a grid stretch lands on plock, a plock clear would land on L3) and their residuals add | H | Reference every mouse-side stage to **one timebase** (the grid's crystal); keep loops only where two truly independent oscillators meet |
| 5 | L1 measures `d` as the difference of two interrupt timestamps on TIMER131 (FLL16M, 6 CC, all used) | Needs `xtal`, cannot coexist with `rxlog` (CC clash), upper capture bits are not the count (v9 bug), no room for L1b's stage stamps | M, V | Move the dongle's ruler to a free radio-domain timer (8 CC, HFXO, no slow-domain sync) |
| 6 | L1 set point = P99.9 + guard, then L1b shortens P, then events | With a FIFO for motion **one late frame costs a poll for ever** (the standing backlog), so the set point has to buy insurance against a permanent penalty | V semantics | Fix the semantics first: when a miss costs one poll once, the set point can sit closer, and the 8 kHz tail stops being a cliff |
| 7 | L1b = shave the two thread hops | The tail (p99.9 119 us at 8 kHz) is the hop structure itself: allocator, `k_queue`, two cooperative threads behind a level-4 interrupt | M, V | Change what is handed over (a running sum, not messages) before shortening how |
| 8 | Rule 10: an integer fps preset (`16k`, `20k`) gives N frames per read | The sensor's RC oscillator is off by **single-digit percent**, moving with temperature (P, XBAB SensorLock article). At 1 % a `20k` preset slips a frame every ~5 ms at 4 kHz: the same alias as before at another beat frequency. One `07:42` step is 2..5 % of a frame | P, H | Without L3 no preset is an integer ratio. With L3 the preset only picks the nominal point the loop works around |
| 9 | L3 is "worth ~25 us" and last | 25 us is the 20k case. At one frame per read (the SensorLock / Frame Sync operating point, 8k fps at 8 kHz) the unlocked age is 0..125 us. L3 is also what makes low frame rates usable (power, P). Its actuator is the longest unknown in the plan and nothing else blocks researching it | P, H | Start the L3 actuator research now, in parallel; build it last |
| 10 | `eager-wake` and L3 each plan their own use of P0.09 | One pin, one GPIOTE channel, one edge | V | One `motion-edge` owner that both consume |
| 11 | The 10.7 ms dropout: "classify, then decide" | The dongle's search state runs a **2000 us** slot period (V, `sync_map.md` Result 1, state 1) and the link has **5 channels** (M). 5 x 2 ms = 10 ms, plus re-anchoring: the measured floor of 10.5..10.7 ms with nothing between 7.5 and 10.5 | H (arithmetic on V + M) | A concrete first hypothesis with a static test and a structural fix (section 5.1) |

What stands from rev 1: the master (host SOF), placing offsets backwards from the poll, static set points first, states and fallback per stage, the
hot-path rule, one change per flash, and the ranking of what is worth most at the display (events first).

---

## 1. The chain, re-drawn around its clocks

There are only **three independent oscillators** in the whole chain, so there are only two boundaries where a loop is needed:

```
 [sensor RC, +-% ]            [mouse HFXO crystal]                                  [dongle HFXO]      [host, master]
  sensor frame ──L3 loop──>  TIMER021 (read)  ══ hard-wired ══  TIMER020 (grid) ──(air; dongle re-anchors per frame)──> arrival ──L1 loop──> SOF / poll
                              same clock, same domain: no loop                         TIMER021' (ruler) + TIMER020'
```

| Stage | What it is in rev 2 | Loop? | Owner | Replaces |
|---|---|---|---|---|
| **L1 grid** | mouse grid -> host SOF. The only place the mouse crystal meets the host (18 ppm, M) | yes (exists: fine v8) | dongle | same loop, better ruler (5.3), signed trim (5.4) |
| **D dongle delivery** | arrival -> on the bus. Motion as an accumulator, armed at a known point | no (structure) | dongle | L1b fast path, backlog drain, `coalesce` |
| **L2 read** | read placed `lead` before the frame build, by a timer on the grid's own clock | **no** (align once, mirror grid writes) | mouse | plock's PLL, `xtal` as a prerequisite for the read |
| **L3 frame** | sensor frame -> the same timer. The only place the sensor RC meets the crystal | yes (new) | mouse | "frame -> the read" on TIMER130 |
| **E events** | dropouts, stolen slots | - | both | unchanged in aim, concrete in mechanism (section 5) |

---

## 2. L2 without a loop: the read on a radio-domain timer

**Facts.** TIMER020, TIMER021 and TIMER022 are the radio core's local timers: 8 CC each, clocked by `hfxo`, on the local DPPIC020 (D). The stock
mouse and dongle images contain **no reference to TIMER021 or TIMER022** (V: no literal, no FWIR access; section 12). TIMER020 has no free CC (V).
Captures and clears on a local timer take effect at once: the "wait for the capture" rule of plan/15 is a slow-domain rule (H, D for the domains).

**Design (`rlock`, a new module; plock stays as it is until this passes).**
1. **Timebase.** TIMER021, same prescaler as TIMER020 (1 us ticks), free-running with `CC1 = R` (the report period: 1000 / 500 / 250 / 125 us) and
   SHORTS COMPARE1_CLEAR. `CC0 = R - lead` raises IRQ 41, connected at the read chain's level (3 with `--irq-level 3`; it must equal IRQ 421 and
   308, plan/13). Its handler is the stock tick (`0x0E0709B4`), the call IRQ 418 makes today.
2. **Align once.** At ACQUIRE (link up, rate set): capture TIMER020 and TIMER021 back to back, compute the offset to the next frame-build boundary,
   apply it as a one-shot `CC1`. From then on the two timers count the same crystal: the phase cannot drift.
3. **Mirror every grid write.** The grid moves only where code writes TIMER020 (CC3, TASKS_CLEAR, STOP / START). The one in steady state is the ACK
   handler's stretch (`CC3 = period + byte`, `0x0E087FEA..0x0E08803E`, V): add the same byte to TIMER021's `CC1` for one period. This is rev 1's
   "feed known moves forward" made complete: nothing is left for a loop to measure.
4. **Supervise, do not steer.** A rate-limited check (cold path, for example once per 64 reports) captures both timers and compares the offset with
   the aligned one. Equal within 1 tick: nothing. Different: count it, go to ACQUIRE. A non-zero count means a grid write was not mirrored: a bug
   to find, never something to servo away.
5. **Fallback.** OFF and FAULT hand the read back to TIMER130 exactly as stock (re-enable its interrupt, stop TIMER021). Wired mode never leaves it.
6. **8 kHz** is covered by construction: `R = S = 125`, one read per slot, replacing stock's 115 us free-run. The lead bound becomes
   `read-to-queued p99.9 + guard <= lead <= R - (build-to-boundary + guard)`, derived per rate, not `R/2 - 8`.
7. **4 kHz parity.** Two slots per read; USB polls every 125 us at every rate (V, `bInterval = 1`), so both parities are equal at the host. The
   timer therefore runs at R and is never cleared from a slot event (a clear on the "other" slot would give one 125 or 375 us read interval).
   After a double loss the frame leaves one slot later and the next read is back on its parity by itself.

**What this removes.** The per-interrupt fast path (+9 on ~27,000 interrupts a second, M rate), the full path, the PI trim, the sigma-delta, the
deadband, the clear and its re-roll, the entry capture, `plocktrace` / `plockref`, and the read's dependence on FLL16M. Expected hot-path cost: +0 at
the slot end; a few instructions in the ACK handler on a stretch (~19 a second). Code size should fall below plock's (H; M1 reports bytes).

**Unknowns, each with the cheapest way to close it.**

| # | Unknown | Close it by |
|---|---|---|
| U2.1 | Can the radio core use TIMER021 at all (clock running, registers writable, IRQ 41 deliverable)? Local peripherals should need no UICR grant (H) | the probe build (section 8), one flash |
| U2.2 | Every site that writes TIMER020's phase or period: stretch, restore (`0x23002A32`), link-up, hop, re-sync, search, sleep / wake, rate change | static: `fwir.py touch TIMER020` on the stock image, one table in `out/analysis/` (no device) |
| U2.3 | Does the grid restart at a hop? v7 saw the grid jump 30 -> 75 and 30 -> 124 with no correction sent (M); H: the mouse restarts slot timing | U2.2's table, then the supervisor's counter on hardware |
| U2.4 | Is the vector for IRQ 41 the default handler in flash (patchable like IRQ 308)? | static read of the vector table |
| U2.5 | The lead's floor. Stage A (tick -> decode) is ~30 us median (M) for a burst that needs ~7 us on the wire at 8 MHz (H); the rest is two interrupt entries and the SPI driver from MRAM | LAT-style split of A into start / wire / end; then decide whether a pre-armed transfer is worth building. SPI130 is on DPPIC133, so a hardware-started SPI is not available (finding 2) |
| U2.6 | `eager-wake` and option F with the new timer | design only: an eager read is still the tick op; F is `R -> S` while idle on the same timer |

---

## 3. L3: the frame lock, designed around what is not known

The reference is **TIMER021** (section 2), not "the read": the read is a fixed count on that timer, so a frame phase measured on it is the frame's
phase against the read, the grid and (through L1) the poll at once.

### 3.1 Detector

With Motion Sync off (the user's setting) MOTION falls when the delta registers become non-zero and is released by the read (D). So after each read
the first falling edge marks the end of processing of the first frame that saw motion. A frame without motion delays the edge by whole frames, which
is harmless: the phase is taken **modulo the frame period**, one sample per read while moving.

| Tier | Path | Precision | Status |
|---|---|---|---|
| A | GPIOTE130 IN (P0.09) -> DPPIC130 -> IPCT130 -> radio IPCT -> DPPIC020 -> TIMER021 CAPTURE | 1 tick + the IPCT crossing's delay (H) | DPPIC130, DPPIC020 and both IPCTs are in the image's tables with channel masks (V); which IPCT channel pairs the UICR links: **U3.1** (probe step `bridges`) |
| B | Software capture of TIMER021 at the top of the GPIOTE interrupt (the `eager-wake` vector hook already runs there) | interrupt entry jitter, a few us, with outliers when the radio (level 1) or slot timer (level 0) is in front | always available. Good enough if gated and averaged the way L1 already lives on two interrupt timestamps (rule 5) |

Design for tier B first; tier A is an upgrade that changes only the sample noise. Either way one `motion-edge` owner holds the GPIOTE channel
(finding 10).

Unknowns: **U3.2** the edge-to-frame-end offset and its spread (P: ~28 us processing; the number that becomes the L3 set point); **U3.3** how often
an edge exists at low speed (sample rate of the loop; with no edges the stage is in HOLDOVER by definition); **U3.4** the RC's short-term noise and
its drift rate with temperature (decides the loop bandwidth; P says only "single-digit percent"). All three come out of one histogram run of the
detector with no actuator.

### 3.2 Actuator: the real research item

The article says only that tekkusai "found a method for controlling sensor frame timing **beyond setting a framerate**", and that early versions
stalled the sensor on some surfaces because the method "conflicts with the sensor's behavior when changing modes" (P). So the plain frame-rate
register is probably not the whole answer. Candidates, in the order to test, each against the detector:

| # | Candidate | Would act as | What must be learned | Risk |
|---|---|---|---|---|
| a | `07:42` unit, live | frequency, steps of 1.25 us x multiplier (2.5 us = 4 % at `16k`; 1.25 us = 1 % at an 8k frame built as 100 x 1) | when a write takes effect (next frame, or a restart); glitch; cost: 3 SPI writes (bank, value, bank) that must fit between bursts | holding a non-integer mean needs a write per read: a hot-path cost that rule 8 forbids unless (b) or (c) is worse |
| b | `06:53` / `06:62` frame-length limits, one frame long | **phase**: one frame stretched by one unit, like the radio's `0xAA` byte | whether a limit change applies to exactly one frame; whether equal limits can be changed live | this is the sensor's own variable-rate machinery: the likeliest home of the article's stall (H) |
| c | A write that restarts the frame timer (mode / `0x40`, the frame registers themselves, a rest-state exit) | a phase reset | whether any such write exists and how long the sensor is blind after it | tracking disturbance |
| d | The read itself (Motion Sync on) | nothing useful: PixArt's patent scales data, it does not move frames, and the PAW3950 lacks the read-detect hardware (P) | - | not pursued |

The loop the result should support: a **slow frequency term** (the RC error moves with temperature: seconds) through the coarsest register that
holds it, and a **phase term** by single-frame stretches, slew-limited, sigma-delta below one unit. If only (a) exists, the fall-back design is two
neighbouring `07:42` values toggled at a low rate with the ripple it implies (for an 8k frame: 1.25 us per frame of error per toggle period); its
ripple against its write rate is then the trade to decide, with numbers.

The actuator experiments need no new firmware beyond the detector: `ko1 cfg poke` already writes sensor registers from the host (only on the user's
instruction, as in `AGENT_TASK_framesync.md` rule 5), and the detector's histogram shows the step response.

### 3.3 Operating point

Decide with tracking measured, not assumed (rev 1 rule 10 stands for this):

| Rate | Candidate | Frames per read | Note |
|---|---|---|---|
| 8 kHz | 8k (125 us) | 1 | the SensorLock / Frame Sync point; lowest power; fewest frames for tracking |
| 8 kHz | 16k (62.5 us) | 2 | half the unlocked age if L3 drops out |
| 4 kHz | 8k / 16k | 2 / 4 | same sensor setting as 8 kHz: a rate change needs no frame-rate change |

L3 set point: frame end at `read start - processing (U3.2) - guard`. With L3 LOCKED the lead's sensor share is constant, and frame age stops being
a distribution. L3 `needs: rlock, motion-edge`; OFF / FAULT restores the stock frame registers; a stall watchdog (no MOTION edge while the read
returns motion, or motion register silent during known motion) trips FAULT and counts.

---

## 4. D: the dongle delivers state, not messages

**Today (V).** Each motion frame becomes a 0x18-byte heap block on a `k_queue`, then a 25-deep FIFO entry, then a USB transfer, through an EGU
interrupt and two cooperative threads. One late frame leaves the FIFO one deep until a slot is empty.

**Design (`rxacc`).** Motion is a running sum; button changes are events.
* The dispatcher (IRQ 37) adds `dx, dy` to an accumulator and, on a button change, closes the accumulator into its own report (edges keep their
  order and their own report: the `coalesce` rules, already checked).
* **Idle endpoint:** arm now with the accumulator's content.
* **Busy endpoint:** nothing is queued for motion. When the transfer completes, the next arm takes whatever the accumulator holds.
* Result: depth can never exceed "one on the bus + the accumulator". The standing backlog is **impossible by construction**, a host stall merges
  instead of queueing (what XBAB does on skipped polls, P), and `coalesce` and the backlog-drain design (fastpath D, state_review A4) are not
  needed. Counts are conserved exactly; with the accumulator empty and the endpoint idle the bytes on the bus equal stock's.

**Where the arm runs** is the open design choice, ranked by what it removes:

| Option | Removes | Needs proven |
|---|---|---|
| D1: arm from the consumer thread (fastpath A) with the accumulator in place of the queue and ring | allocator, queue walk, ring, hop 2 | cooperative-only access still holds (V today) |
| D2: re-arm in the XferCompl path of the USB interrupt (level 4), first arm from IRQ 37 | both thread hops; the processing tail becomes interrupt latency only | the dwc2 driver's endpoint bookkeeping stays consistent when its thread does not do the arm (**U4.1**, the hard one); a stated lock for the accumulator between level 6 and level 4 |

D1 first (it already ends the backlog); D2 only if the measured tail after D1 still costs polls at 8 kHz.

Unknowns: **U4.1** above; **U4.2** which stage owns the 80..120 us tail (fastpath Stage 1's split; stamps on the new ruler, section 5.3, or
`DWT->CYCCNT`); **U4.3** whether the dwc2 core runs in DMA or FIFO mode on this image (decides what "arm" has to write); **U4.4** other report types
sharing ring 2.

With D in place the L1 set point is re-derived: a miss costs one poll once and is merged, so the guard covers P99 rather than P99.9 (to be chosen
with the measured miss cost, not assumed).

---

## 5. E and L1: mechanisms instead of classifications

### 5.1 The dropout

**Re-read 2026-11-12 (`chain_sync_static.md` section 4):** each end counts slots without an exchange and, at a threshold, stops and clears its slot
timer and hands the link to the `RF_RX_RECV` thread, which polls with a sleep. A teardown and thread-level re-acquire is the likelier floor; the
existing `link_lost` / `link_up` counters separate it from the reading below. The fix order becomes: threshold, re-acquire path, then
hop-following.

Earlier hypothesis (finding 11): after the link's loss rule fires, the dongle searches channel by channel with a 2 ms dwell, 5 channels a round.
* **Static test (no device):** read the dongle's state-1 path (`0x0E0C5F6A..`, the `0x7D0` period) and the mouse's hop rule (4 slots without an
  exchange, V): dwell, channel order, what ends the search. If the worst case is one round, the 10.7 ms floor is explained.
* **Structural fix if it holds: the dongle hops with the mouse instead of searching for it.** The dongle's grid is anchored to the mouse's frames
  and it knows the hop table (it chose it). It can count the same 4 empty slots and move to the mouse's next channel at the same boundary, keeping
  the grid. Search remains only for a real loss. Expected: a hop costs the 4 lost slots (0.5 ms) instead of ~10.7 ms.
* Needs: the mouse's hop order and trigger exactly (V partly), whether the mouse restarts its grid on a hop (U2.3), a default-off flag.
* Independent of the cause: the dongle picks the 5 channels (V) and four of five sit inside Wi-Fi channels 1 / 6 / 11 (M, P). A channel set away
  from the busy one lowers how often the rule fires (`radio_link_capabilities.md` item 3; the generator's location is U).

### 5.2 Stolen slots

The ~2 s status report (V, period H): pace it into a slot that carries no motion, or into idle. Unchanged from rev 1.

### 5.3 L1's ruler

Move the dongle's SOF ruler from TIMER131 to **TIMER021** (free on the dongle too, V): 8 CC, HFXO, same clock as the dongle's slot timer, no
slow-domain sync, no upper-bit trap. Arrival can then be a **hardware capture** (RADIO event -> DPPIC020 -> TIMER021, local domain; which radio
events still have a free PUBLISH is **U5.1**), which removes the radio interrupt's latency from `d`. The SOF side stays an interrupt capture (no
SOF event exists, D), gated as in v8. Side effects: `fine` no longer needs the dongle's `xtal`, `rxlog` and the servo can coexist, and D's stage
stamps have registers.

### 5.4 A signed trim (matched pair, later)

A stretch can only delay. If the mouse is ever slow against a host, the only correction is a ~124 us wrap. A mouse-side change that reads the byte
as signed (behind a capability bit, default off) makes L1 a linear loop in both directions and the wrap a rare acquisition move. Worth building
only after 5.3; needed before the design can be called host-independent (**U5.2**: the sign on other hosts has never been measured).

---

## 6. The end state, placed backwards from the poll

```
            | <- guard_L3 -> | <------- lead (fixed count on TIMER021) -------> | <-- build->arrival --> | <-- P99 + guard (L1 set point) --> |
 frame end + processing ───> read start ────> sample queued ──> build ─────────> arrival at dongle ─────> armed ── margin ──────────────────> POLL
```

| Term | Today (mean, us) | Rev 2 end state (us) | How | Label |
|---|---|---|---|---|
| Frame age at the read | 25 (0..50 at 20k); 0..125 at one frame per read | guard, constant | L3 | H |
| Sensor processing | 28 | 28 | fixed | P |
| Read -> build (lead) | 80 | read-path p99.9 + guard (~66 today; lower if U2.5 pays) | rlock, `path`, `--irq-level 3` | H |
| Build -> arrival | ~50 | ~50 | protocol: 40 us ramp, ~34 us frame (V arithmetic); never measured | V, U |
| Arrival -> armed -> poll | ~95 (set point 30) | P99 + guard (~45..55 after D) | D, then the set point moved later | H |
| Standing backlog | +0 or +250 at 4 kHz (prevalence U) | 0 by construction | D | V semantics |
| **Frame end -> poll** | **~280 (model, no backlog)** | **~190..200, constant** | | H |

The total is rev 1's; what changes is how it is held: the continuous jitter is the residual of **two** loops (L1: about +-2 us today, M; L3: U)
plus nothing from L2, and the event terms are removed at their mechanism.

---

## 7. Design rules (rev 2)

1. **One master, one timebase per device.** Host SOF is the master. On each device everything is measured and scheduled on a radio-domain timer
   that shares the crystal with the slot grid.
2. **No loop where the clocks are the same.** Align once, mirror known writes, supervise with a counter. A loop is allowed only across independent
   oscillators (host / mouse crystal; crystal / sensor RC).
3. **Measure in hardware where the silicon and the UICR allow it; otherwise gate and average interrupt captures.** Never design a stage that only
   works with a DPPI route that has not been proven on the device.
4. **Feed known moves forward** (a stretch into the read timer; a frame-period change into L3's prediction).
5. **Frequency and phase separately**; slew-limited; sigma-delta below one quantum; no deadband with a quantized actuator.
6. **Gate every sample; act on estimates, never on one sample.**
7. **States and fallback:** OFF / ACQUIRE / LOCKED / HOLDOVER / FAULT per stage; a faulted stage drops to stock timing without taking the others
   down; each stage is its own module with an off switch.
8. **State, not queues, for anything that is a sum** (motion). Queues only for events that must keep their order (button edges).
9. **Static set points first**, from measured stage times plus a guard; adaptive only with evidence the optimum moves, default off.
10. **Hot path does not grow** (`plan/15`); a stage that removes hot-path code is preferred over one that tunes it.
11. **Rate changes are first-class:** derived bounds per rate; a change re-aligns, it does not re-learn.

---

## 8. The probe build: one flash each side that closes the register unknowns

Every design above rests on a handful of "may this core touch that register" questions that emulation cannot answer. One diagnostic build per
device answers them together. Each probe is a write and a read-back or a counted event, run once from a `ko1 cfg` command (cold path), reported as
one status record. No behaviour change; default selection never includes it.

| Probe | Mouse | Dongle | Closes |
|---|---|---|---|
| TIMER021 runs: start, capture twice 1 ms apart, CC read-back, IRQ 41 fires once | x | x | U2.1, 5.3 |
| TIMER021 against TIMER020 over 1 s: offset constant to 1 tick | x | x | rule 2's premise |
| DPPIC020: a free channel, TIMER020 compare -> TIMER021 capture | x | x | local routing |
| RADIO event (ADDRESS / END) -> free DPPIC020 channel -> TIMER021 capture, with the stock PUBLISH registers listed | | x | U5.1 |
| The IPCT, DPPIC130 and GPIOTE130 words, read-only (the route GPIOTE130 -> DPPIC130 -> IPCT -> DPPIC020 is scripted after this dump) | x | | U3.1 (tier A) |
| DPPIC133 `CHENSET` read-back, TIMER130 SUBSCRIBE read-back | x | | confirms or refutes finding 2 |
| MOTION edge phase histogram on TIMER021 by software capture (tier B), modulo the frame period, at `16k` and `8k` (not in the generic probe: needs the GPIOTE hook, built with `motion-edge`) | x | | U3.2, U3.3, U3.4 |
| `DWT->CYCCNT` implemented and unused | | x | U4.2's time source |

Static work that needs no device and comes first: U2.2 / U2.3 (TIMER020 write sites), U2.4 (vector 41), 5.1 (search dwell and hop order), U4.3,
U4.4, the nrfx table's field layout and the PPIB pairing from nrfx's nRF54H20 interconnect headers, the channel-set generator.

---

## 9. Order of work (milestones and gates)

One change per flash, three runs a side, order swapped. Later milestones assume the earlier ones passed. Research tracks (R) run beside the build
track and never block it.

**M0 Ground truth (static + the probe build + host tools).**
* Static list of section 8; probe builds for mouse and dongle.
* `ko1 e2e --raw` and `work/e2e_gaps.py` on every run (state_review A1), because every later gate reads them.
* Gate: every U2.x, U3.1, U5.1 answered V or M; the dropout hypothesis confirmed or replaced; finding 2 confirmed or refuted on the device.

**M1 Dongle delivery (`rxacc`, D1).** Accumulator, arm from the consumer, button edges as events.
Gate: emulation on the real code (conservation, edge order, byte-equal when idle), mutations; on hardware RXTIMELOG-style wait shows no standing
backlog after forced late frames; `e2e` missed and late no worse at 4 and 8 kHz.

**M2 Events.** Channel set away from Wi-Fi; hop-following if 5.1 holds; status report pacing.
Gate: `e2e_gaps` share per window down by the predicted factor; no new event type.

**M3 L2 as `rlock`.** Align, mirror, supervise; all rates including 8 kHz; plock kept as the fallback module until the gate.
Gate: supervisor re-aligns only at link-up, rate change and wake (zero in steady state, fine on); read-to-build constant to 1 us (LAT-style
histogram); the 4 kHz 0.125 / 0.375 ms squares gone; ledger: slot end +0 against the no-lock build; bytes freed reported.

**M4 L1 on the new ruler.** TIMER021 ruler, hardware arrival capture if U5.1 allows, static set point re-derived after M1.
Gate: `fine` holds without the dongle's `xtal`; estimate spread no worse than v8; 8 kHz missed share down; then the set point moved later.

**M5 L3.** Detector in the build (tier B, tier A if proven), then the actuator chosen by R1, then the loop.
Gate: frame-to-read phase constant within the measured detector noise; per-report frame count constant in the raw count stream; stall watchdog
never trips on the user's glass and cloth in a long session; no tracking regression (max speed, lift) against the same frame rate unlocked.

**M6 One system.** `ko1 cfg chain`: each stage's state, error, set point, events per second; live switches at +0 hot-path cost; a tested preset
per rate; `ko1 abx` (state_review A5) for every stage with a switch.

**R1 L3 actuator (starts with M0, host-driven once the detector histogram exists).** Candidates 3.2 a..c against the detector; deliverable: the
actuator's transfer function (step, delay, glitch), the stall conditions, and the loop design or a written "not safely controllable".

**R2 Read-path floor (U2.5)** and **R3 signed trim (5.4), D2 (4)**: each only if the stage before it leaves a measured remainder.

---

## 10. What each milestone is worth

| Milestone | Latency | Jitter at the display | Confidence |
|---|---|---|---|
| M0 | 0 | 0; removes the chance of building on a route the device refuses | V |
| M1 | -250 us (4 kHz) / -125 us (8 kHz) wherever a backlog stands; lets the set point move later | host stalls merge instead of queueing | V semantics, prevalence U |
| M2 | 0 | removes the multi-ms dropouts and the periodic tick: the largest visible effects | M (sizes), H (fixes) |
| M3 | equal to hardened plock at 4 kHz (-173 us mean vs no lock, model C1); new at 8 kHz | removes the slot-race squares; removes a loop's residual | model, H |
| M4 | -20..-40 us (set point later) | fewer late reports; cleaner estimate | H |
| M5 | frame age: -25 us mean at 20k, up to -62 us at one frame per read | per-report counts constant | P, H |
| M6 | 0 | 0 (usability, blind tests) | - |

Ordering: semantics before set points (M1 before M4), mechanisms before tuning (M2), the loop-free stage before the stage that references it (M3
before M5), and the longest unknown started first (R1).

---

## 11. Shared resources (one allocation table, kept here)

| Resource | L1 / D | L2 (`rlock`) | L3 / motion-edge | Free / U |
|---|---|---|---|---|
| Mouse TIMER021 (8 CC, HFXO) | - | CC0 read, CC1 period, CC2 supervisor capture | CC3 MOTION capture | CC4..7 free; whole timer unreferenced by stock (V), usable U2.1 |
| Mouse TIMER020 (8 CC) | CC3 stretch (stock) | read-only: back-to-back capture into CC7 (stock's own scratch capture, V), or COMPARE[6] published to a free DPPIC020 channel (PUBLISH_COMPARE[4..6] unused, V) | - | all CC used by stock (V) |
| Mouse TIMER130 (6 CC, FLL16M) | - | stock read timer; fallback only | - | no longer a shared resource |
| Mouse DPPIC020 (32 ch) | - | - | one channel for tier A | stock uses 0..4 (V); nrfx mask `0x3F` (V) |
| Dongle DPPIC020 (32 ch) | one channel for the arrival capture | - | - | nrfx masks `0x0F` / `0xF0` (V); stock's own use U5.1 |
| Mouse DPPIC130 (8 ch) + IPCT130 / radio IPCT | - | - | one channel each for tier A | masks in the image's tables (V; layout D, nrfx); links U3.1 |
| Mouse DPPIC133 | - | - | - | **not in the image's table: treat as unavailable** |
| Mouse GPIOTE130 | - | - | one channel on P0.09, shared with `eager-wake` | allocator, 8 channels, 5 used by buttons (V) |
| Mouse IRQ 41 vector | - | read tick | - | U2.4 |
| Dongle TIMER021 (8 CC, HFXO) | SOF pair, arrival, D stage stamps | - | - | unreferenced by stock (V) |
| Dongle TIMER131 (6 CC) | freed after M4 | - | - | `rxlog` can return |
| Dongle RAM `0x23028000` | fine `..+0x3F`; `rxacc` `+0x40..` | - | - | magic word per block |
| Mouse caves / tail | - | replaces plock's code | L3 code | full with eager-wake (V): M3 reports bytes freed |

---

## 12. Evidence added in this revision

* **DPPI topology (D, `nrf54h20.dtsi`, fetched 2026-11-12).** DPPIC130 `0x5F922000` (GPIOTE130's bus), PPIB130 `0x5F925000` (32 ch), PPIB131
  `0x5F926000` (16 ch); DPPIC132 `0x5F991000` with PPIB133 (offset 8); DPPIC133 `0x5F9A1000` (TIMER130, TIMER131, SPI130) with PPIB134 (offset 16);
  DPPIC134 `0x5F9B1000` (TIMER132 / 133) with PPIB135 (offset 24). Radio core: DPPIC020 `0x53022000` (32 ch), PPIB020 `0x53023000` (16 ch),
  TIMER020 / 021 / 022 at `0x53028000 / 29000 / 2A000`, 8 CC each, `clocks = <&hfxo>`. The offsets read as PPIB130's 32 channels split 8 per
  slice (H); which bridge pairs with PPIB020 is U (nrfx's nRF54H20 interconnect layout names it).
* **The image's nrfx DPPI table (V, mouse stock image, words at `0x0E086384..0x0E0863E0`):** `{0x5F922000, 0x230042FC, 0x3F, 0x5, 0, ..}`,
  `{0x5F991000, 0x230042F8, 0x5, 0x8, 0, ..}`, `{0x5F9B1000, 0x230042F4, 0x5, 0x8, 0, ..}`, `{0x53022000, 0x230042F0, 0x3F, 0x3F, 0x53023000, ..}`.
  Read as {controller, allocator word, publish mask, subscribe mask, bridge} (H for the field names). The dongle image's table (`0x0E0C3F24..`) has three:
  `{0x5F922000, .., 0x20, 0x1F}`, `{0x5F991000, .., 0x5, 0x8}`, `{0x53022000, .., 0xF, 0xF0, 0x53023000}` (no DPPIC134; different masks, so the
  masks are per-board configuration, not constants). No word `0x5F9A1000`, `0x5F925000`, `0x5F926000` or `0x5F9AD000` in either image.
* **Free radio-domain timers (V):** no literal `0x53029000` / `0x5302A000` in either stock image and no FWIR access to them; the mouse IR's
  resolved peripherals are RADIO, TIMER020, DPPIC020, the read timer, EGU020 and two blocks at `0x53012000` / `0x53013000`. Limit: accesses
  through driver objects are not resolved by the IR, which is why the literal scan was added.
* **SensorLock article, re-read for mechanism (P):** the mechanism is withheld; "a method for controlling sensor frame timing beyond setting a
  framerate"; early stalls from a conflict "with the sensor's behavior when changing modes"; RC oscillator off by single-digit percent with
  temperature; SPI burst ~5 us; sensor processing ~28 us; Frame Sync on the Viper V4 Pro uses sensor hardware the PAW3950 lacks.
* **Dropout arithmetic (H):** 2000 us search period (V, `sync_map.md`) x 5 link channels (M, `radio_link_capabilities.md`) against the 10.5..10.7 ms
  floor (M, `state_review_20261111.md` 4.1).

## 13. Risks

* **TIMER021 is refused or unclocked on the device (U2.1).** Then `rlock` falls back to rev 1's plock hardening with its entry-capture
  measurement, and L1 keeps TIMER131. M0 decides before anything is built on it.
* **An unmirrored grid write** makes `rlock` re-align repeatedly. The supervisor counts it; U2.2's table is the prevention.
* **L3 can stall or degrade tracking** (P). Separate module, stall watchdog, stock registers on FAULT, the user's surfaces in the gate. R1 may end
  with "not safely controllable": then the operating point stays a high frame rate and L3 is dropped without touching M1..M4.
* **D changes report grouping under load** (merged motion after a host stall). Counts are exact; feel is the user's gate, with a live switch.
* **Hop-following changes behaviour on the air.** Default off, matched to the mouse's stock rule, search kept as the fallback.
* **Feel judgements without blinding:** `ko1 abx` wherever a stage has a live switch.

## 14. Task files this plan changes

| File | Change |
|---|---|
| `AGENT_TASK_plock_hardening.md` | Stage 1's cross-capture (PPIB -> DPPIC130 -> TIMER130) is withdrawn (findings 1, 2). Superseded by `rlock` if M0 passes; kept as the fallback |
| `AGENT_TASK_dongle_fastpath.md` | Options B and D fold into the accumulator; A becomes D1, C becomes D2; Stage 1's time source may be the new ruler |
| `AGENT_TASK_framesync.md` | Stage 2 (slip measurement by constant-speed rig) is replaced by the detector histogram; the "no error signal exists" stop condition no longer applies (MOTION = P0.09, M) |
| `state_review_20261111.md` A10 | the DPPI path it describes does not exist as written (finding 1) |
| New: `AGENT_TASK_chain_probe.md`, `AGENT_TASK_rlock.md`, `AGENT_TASK_rxacc.md`, `AGENT_TASK_frame_actuator.md` | one per M0, M3, M1, R1; to be written from sections 8, 2, 4, 3.2 |
