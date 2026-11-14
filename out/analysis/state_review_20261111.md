# State review: why some features feel good and others do not, checked against the SoC, the data and the literature (2026-11-11)

Scope: the user's split (good: `xtal`, `eager-wake`, `--clock 128`, `--irq-level 3/4`; not good: dongle `relink`, `coalesce`, `abs`, `fine`, and `plock`),
every analysis note in the repo, and the XBAB SensorLock article (2026-11-06). Nothing was flashed or built for the device. New tools:
`work/feel_model.py` (display-level model), `work/e2e_gaps.py` (gap census of saved e2e runs), `tests/test_feel_model.py` (8 checks).

Labels: **V** read in the code or run in emulation, **M** measured on the user's hardware (repo data), **D** vendor documentation / devicetree,
**P** public source (linked at the end), **H** inferred (the reason is given), **U** unknown. "Model" means `work/feel_model.py`, which is **H**.

---

## 0. Verdict in one page

1. **Where a difference becomes visible decides what matters.** A game sums the reports that arrived since its last frame. Measured that way
   (per display refresh), the poll-vs-display beat sets the floor: at 4 kHz on a 240 Hz display the displayed displacement varies by about
   **120 us of motion (2.9 % of a frame)**, at 8 kHz 64 us (1.5 %), at 1 kHz 373 us (9 %) (model). The UIST 2021 study found jitter **above
   0.3 ms perceptible by sensitive subjects**, and pointing unaffected up to 1 ms (P). 1 kHz sits at that threshold; 4 kHz is under it.
2. **Every sub-millisecond mechanism the features change is small next to that floor** (model, section 3):
   frame ratio 13.3k vs 20k: +3 us; plock clears, even the pre-xtal ~400/s: +0 us; fine vs coarse servo: +0 us; coalesce in steady motion:
   **byte-identical to stock** (V). None of them can explain a feel difference by itself.
3. **Two things are big enough to see, and neither is in the feature list:**
   * **A 10.5..15 ms dropout in 53 % of the saved 4 kHz windows (92 of 173), about one per 10 s of fast motion, in every build including
     stock** (M, `work/e2e_gaps.py`). Its lengths have a hard floor near 10.7 ms and nothing between 7.5 and 10.5 ms: a mechanism, not a hand
     pause (H); at least 19 of the 88 cannot be a host-reader stall (M, section 4.1). At 240 Hz it freezes the cursor for 2..3 frames. Each session gets a random number of them (Poisson, ~6 a minute), which alone can
     swing a feel A/B.
   * **A standing one-poll backlog in the dongle's HID ring** after any late frame in continuous motion: +250 us at 4 kHz, +125 us at 8 kHz, until an
     empty slot drains it (V semantics, model size). This is larger than everything the lead, the set point and the clock tune. Whether it is
     common on today's build is **U** and cheap to measure (section 6, A3).
4. **The one "bad" feature with a mechanism the user could feel is `abs`:** at each of those dropouts stock loses the motion (the cursor stops
   short) and `abs` delivers it in one refresh (a jump of up to ~2.7 frames of motion at 240 Hz, model E2). That fits the user's own words for
   abs: "lands on the same spot" but "more delayed". For `plock`, `fine`, `coalesce` and `relink` no steady-state mechanism of perceptible size
   exists; the likeliest explanations are confounds (dropout count per session, reflash, settings changed together) and expectation. Most of them
   have **live switches**, so a blind test costs no flash (A5).
5. **The "good" ones are good for real, but mostly for robustness, not for feel-sized effects:** `xtal` fixes a documented clock mismatch at the
   source (D: the read timer runs on FLL16M, open loop 20,000 ppm; the radio grid on the crystal), `--clock 128` shortens MRAM/ISR latency (D), the
   IRQ level removes 7 of 9 preempting contexts (V). Each is +0 on the hot path. One caveat: `xtal` removed the read timer's ~0.2 % shortfall,
   which was draining the backlog of item 3 by accident (model C2).
6. **The article in this light:** SensorLock's value is real (no aliasing per report; ~25 us less mean frame age by XBAB's own floor numbers, P),
   but at 4 kHz and above it is nearly invisible per display frame (model B1..B5). It is not the next lever here. The dropouts, the backlog and the
   dongle's 2-thread processing path are.

**Do first (section 6):** A1 save raw reports in `ko1 e2e`; A2 identify the 10.7 ms dropout (counters + wired control); A3 measure the ring
backlog with RXTIMELOG; A5 blind A/B with the live switches. Hold `abs` off and build the dongle without the abs tier until A2 is answered.

---

## 1. Corrections to the first answer (2026-11-11, same day)

| Earlier claim | Now | Why |
|---|---|---|
| 13.3k fps at 4 kHz (3, 3, 4 frames per read) is the main remaining artefact | Real per report (+20 % / -10 %), **negligible per display frame**: 2.96 % vs 2.88 % | Model B1; a 75 us frame pattern inside a 4167 us frame averages out |
| plock "copies dongle servo steps into read intervals" and so feels worse | True (plan/14: one read of R + b), but a step is <= b / D = 50 / 4167 = 1.2 % of one frame, ~0.4/s. Net, plock **lowers** latency: 662 vs 835 us mean, p99 769 vs 1090 (model A1 vs C1) | Without a lock, the read drifts against the host-locked grid at 18 ppm and races the frame build |
| coalesce turns a backlog into a 2x report plus a missed poll | It acts only at ring depth >= 2 (V); in steady motion the depth is 0..1, so it **never acts**, and it **cannot drain** the depth-1 standing backlog either | `rx_coalesce_patch.py` docstring (V); model D3..D5 equal D1/A1 |
| plock's clears would upset Motion Sync | Withdrawn: the patent scales by the measured intervals, MS1 = (M1 + M2) x TD1 / (TD1 + TD2) (P) | US11385069B2 |
| SensorLock-style frame lock is "the missing piece" | Demoted: worth ~25 us mean and clean per-report counts; not a feel lever at >= 4 kHz | XBAB floor numbers (P), model B |
| Feel follows count regularity per report | Feel can only follow what reaches the display; per report it does not | section 3 |

---

## 2. The chain on this SoC, verified

### 2.1 Clocks and which peripheral counts on which (D unless marked)

From Zephyr's `dts/vendor/nordic/nrf54h20.dtsi` (main, fetched 2026-11-11) and Nordic's nRF54H20 clock-management guide:

| Peripheral | Address, IRQ | Clock | Role in the KO-ONE |
|---|---|---|---|
| `timer130` | `0x5F9A2000`, IRQ 418 | `fll16m` | **mouse sensor read timer** (V: README_latency, plock_patch `RT`) |
| `spi130` (shares the block with uart/i2c130) | `0x5F9A5000`, IRQ 421 | `fll16m` | sensor SPI, end interrupt 421 (V: FWIR) |
| `timer131` | `0x5F9A3000`, IRQ 419 | `fll16m` | **dongle SOF-sync timer** the servos measure with (V: sync_map) |
| `timer020` | `0x53028000`, IRQ 40 | `hfxo` | mouse radio slot grid (V: radio_window) |
| `gpiote130` | `0x5F934000` | - | buttons (IRQ 308, V) and the MOTION pin P0.09 (eager-wake, M) |
| `dppic130` | `0x5F922000`, 8 channels | - | global DPPI: GPIOTE130 and TIMER130 sit on the same one |
| `usbhs` | wrapper `0x5F086000`, core `0x2F700000`, IRQ 134 | - | `snps,dwc2`; dongle USB (V) |
| `fll16m` | - | `open-loop-accuracy-ppm = <20000>`; sources hfxo (bypass) / lfxo (closed loop) | never requested by either image (V) |
| `hsfll120` (global) | - | 64 / 128 / 256 / 320 MHz | the images request 64 MHz once (V) |

Consequences:
* **The read timer and the radio grid count different clocks** (FLL16M open loop vs crystal). That is the ~2000 ppm, wandering, measured in
  lean_lock.md s8/s9 (M), and the reason plock first corrected ~400 times a second. `xtal` (FLL16M bypass from HFXO, the driver's 30 ppm option) is
  the source fix (M: trim -10.8 ticks -> 0.0, phase within +-1 us with nothing correcting).
* **The dongle's servo ruler (TIMER131) counted the same open-loop clock.** The fine servo held for the first time with the dongle's `xtal` (M,
  2026-11-05). Every servo result before that date measured with a ruler ~0.2 % off.
* **Global HSFLL at 64 MHz:** Nordic: with a lower global clock "the MRAM access latency will be increased ... ISR handling latency will be
  increased" (D). The hot paths run from MRAM (V, hotpath_ledger). `--clock 128` is therefore a real, constant shortening of ISR time; its size on
  this board is **U** (never measured; the one "felt different" run also changed 2 -> 4 kHz).
* **Radio core:** Cortex-M33 at a fixed 256 MHz (D); no DVFS exists for it (V, plan/11).

### 2.2 Interrupt levels (V, plan/13; P for the kernel rule)

* Cortex-M33 here has 3 priority bits (8 levels). The read tick (418), SPI end (421) and buttons (308) are stock at level 7, the lowest.
* Zephyr's `irq_lock()` sets BASEPRI (P), here `0x60` (level 3, V: 113 of 118 sites). Levels 3..7 stay masked by it, so `--irq-level 3` or `4`
  keeps kernel-call safety. Static effect: preempting contexts 9 -> 2, worst-case interference 6953 -> 5290 instructions (V, FWIR).
* Level 4 (the `_Q4` builds) shares a level with the level-4 interrupts, which then cannot preempt the read chain; level 3 sits above them.

### 2.3 The host: a near-perfect clock (P, USB 2.0 spec text, extracted)

* "The USB defines a microframe interval (THSFRAM) to be 125.0 us +-62.5 ns long" (s7.1.12); the interval between two successive microframes
  "must be less than 4 high-speed bit times" (8.3 ns); the bit rate is +-500 ppm.
* Interrupt pipes get a "Guaranteed maximum service period" (s5.7). Where in the microframe the host polls is up to the host controller. Measured
  here: about 0 +- 2.5 us from the dongle's SOF capture (M, v9), 3..5 us after the SOF hook (M, rxlog).
* So all timing variation is in the device chain or the host's software, never in the poll grid itself. The mouse crystal is ~18 ppm fast against
  it (M), i.e. 18 us/s of grid stretches are the whole job of any servo.

### 2.4 The motion path and its budget (model A0, no late frames; terms from the repo)

| Stage | Mean, us | Label | Notes |
|---|---|---|---|
| Sensor processing after the frame | 28 | P | XBAB article |
| Frame age at the read (20k fps) | 25 (0..50) | H | frame lock removes it |
| Read -> frame build (`lead`) | 80 | V (setting) | covers read -> queued 30..62 us (M, LAT) |
| Build -> arrival at the dongle | 50 | U | air and turnaround, one constant |
| Dongle: arrival -> endpoint armed | ~35 (p99.9 ~71) | M (v9, 4 kHz) | radio ISR, dispatcher, two cooperative threads (V, dongle_flow) |
| Armed -> poll (slack) | ~60 | H | set point 30: 125 - 30 - 35 |
| **Data to poll** | **~278** | model | |
| + standing backlog when present | +250 (4 kHz) | V semantics, model size | section 4.3 |

For reference (P, oscilloscope, frame capture to USB): Razer Viper V4 Pro 285 us wireless / 205 wired, Tekkusai Kunai 80 us wireless, XA25 37 us
wired. The KO-ONE model sits near the Viper without a backlog and near 2x it with one. The terms above the Kunai's 80 are the lead (sized for the
read-path tail), the dongle's thread path and slack, and the backlog.

---

## 3. Where effects become visible: the display-level model

`work/feel_model.py` simulates sensor frames, reads (plock / crystal / stock FLL16M), the read path (30..62 us), the radio slots under the fine or
coarse servo, the dongle processing histogram (v9, M), the HID ring (stock FIFO or coalesce, V semantics), host polls and display refreshes at a
random phase. It scores the displayed displacement per refresh in microseconds of motion (velocity-free) and as a share of a frame. 20 s x 4 seeds
per row. Count rounding (+-1 count per report) is not modelled; at 800 DPI and 25 cm/s a 4 kHz report carries ~2 counts, so rounding dominates
per report but averages out per frame.

| Scenario (4 kHz, 20k fps, plock, fine 30, 240 Hz unless noted) | backlog % | err std | std % | p99 % | max % | >25 %/s | age | age p99 |
|---|---|---|---|---|---|---|---|---|
| A0 no late frames | 0 | 120 us | 2.88 | 4.9 | 4.9 | 0 | 412 | 520 |
| A1 reference (1.75 % first sends lost) | 98 | 120 us | 2.88 | 4.9 | 4.9 | 0 | 662 | 769 |
| A2 360 Hz display | 98 | 81 us | 2.91 | 8.3 | 8.3 | 0 | 652 | 784 |
| A3 540 Hz display | 98 | 124 us | 6.69 | 8.3 | 11.0 | 0 | 654 | 789 |
| A4 8 kHz, 16k fps | 100 | 64 us | 1.54 | 2.3 | 2.3 | 0 | 557 | 629 |
| A5 1 kHz | 98 | 373 us | 8.96 | 20.4 | 20.4 | 0 | 1791 | 2232 |
| B1 fps 13.3k | 98 | 123 us | 2.96 | 4.3 | 4.3 | 0 | 674 | 793 |
| B3 sensor clock 1 % off | 98 | 120 us | 2.87 | 4.3 | 4.3 | 0 | 662 | 770 |
| B4 8 kHz, 13.3k (1.67 per read) | 100 | 67 us | 1.61 | 2.9 | 2.9 | 0 | 563 | 640 |
| C1 no lock, xtal | 94 | 120 us | 2.88 | 4.9 | 4.9 | 0 | 835 | 1090 |
| C2 no lock, stock FLL16M clock | 38 | 127 us | 3.04 | 7.3 | 10.9 | 0 | 595 | 812 |
| C3 plock, pre-xtal re-roll +-11 us | 98 | 120 us | 2.88 | 4.9 | 4.9 | 0 | 655 | 766 |
| D1 coarse servo | 98 | 120 us | 2.88 | 4.9 | 4.9 | 0 | 622 | 741 |
| D4 fine + coalesce | 98 | 120 us | 2.88 | 4.9 | 4.9 | 0 | 662 | 769 |
| E1 11 ms dropout / 12 s, stock (motion lost) | 98 | 177 us | 4.24 | 4.9 | **100** | **0.31** | 662 | 764 |
| E2 same, abs (motion delivered after) | 98 | 253 us | 6.06 | 4.9 | **266** | **0.33** | 662 | 764 |

Without late frames (isolating latency): plock 412 / p99 520; lead 64 -> 643 (its read-path misses start a backlog); fine set point 50 -> 650;
coarse -> 624; no lock + xtal -> 630 / 885; no lock + stock clock -> 484 / 690; 8 kHz -> ~455 (86 % backlog: the processing tail meets 125 us).

Empty slots drain the backlog (each one is a poll with nothing new): with first sends lost as in A1, backlog share 98 % at 0 % empty, 88 % at
0.2 %, 62 % at 1 %, 34 % at 3 % (age 662 -> 481). RXTIMELOG measured ~3 % slots without a frame at 4 kHz on 2026-10-31 (M, pre-xtal), and a wait
of mean 101 / max 175 us, i.e. **no standing backlog then** (M). The share on today's build is U.

How to read it:
* Display jitter is set by the poll rate (A0..A5), then by events (E). Everything in B, C, D moves it by <= 0.2 points.
* Mean age is set by the backlog, then by the lock (C1). Everything else is tens of microseconds.
* Perception anchors (P): jitter > 0.3 ms perceptible to sensitive subjects; pointing unaffected to 1 ms (UIST 2021, triangle test and
  ISO 9241-9). How their "jitter" maps onto this model's metric is **H**; the poll interval is the natural common scale (1 kHz = 1 ms at the
  borderline, matching A5).

---

## 4. Measured evidence in the repo, re-read

### 4.1 The 10.7 ms dropouts (M, `python3 work/e2e_gaps.py`)

* 4 kHz: 92 of 173 saved windows hold a gap >= 2 ms; 88 of them are 10.5..15 ms (median 11.5); four lie at 2..7 ms; none at 7.5..10.5 ms.
  8 kHz: 4 of 4 windows, 12.3..18 ms. Stock (`stock-fast`, 2026-11-01) shows them too: 11.5 and 12.5 ms.
* At least some are not the host reader: `ko1 e2e` timestamps reports at the user-space read (V, `perf_counter`), so a reader stall of g ms
  leaves about g / 0.25 bunched intervals (< half a period apart) behind it. 19 of the 88 gap windows hold fewer bunched intervals in the whole
  window than that (e.g. 5 against 49): those gaps start upstream of the host (M). For the other 69 the test cannot decide, because bunching is
  background noise of the host timestamps (median 131 per window with a gap, 128 without). A1's raw trace decides each gap directly.
* They hide in the tool: stalls and holes start at 20 ms (V, `MOTION_GAP`, `STALL_MIN`), so a 12 ms gap is one long interval, visible only as
  `max_us` and ~0.2 % of `missed`.
* Candidates (H): a link event (4 missed slots -> hop, V; a re-sync; v7 saw the grid jump 30 -> 75 with no correction, M), a mouse-side stall, or
  the sensor. The hard floor points at a timer or a fixed sequence. Test: A2.

### 4.2 e2e run-to-run spread (M)

Same configuration, three runs: `fine-off` late 0.45..1.29 %, `fine-on` 0.57..1.29 %, `dongle-xtal` 0.44..1.25 %, `dongle-noxtal` 0.42..1.10 %.
The spread is larger than most differences that were judged. e2e measures report timing only (V): it cannot see counts, latency or backlog.

### 4.3 The standing backlog (V semantics, H prevalence)

`rx_coalesce_patch.py` (V): HID ring 2 holds 25 entries; the oldest stays on the bus until `hid_in_complete` pops it; every newer entry waits one
poll per entry ahead of it; a full ring drops reports. With one report per poll in continuous motion, one late frame leaves depth 1 for good, until
a poll finds nothing new (an empty slot, a pause). Coalesce merges only at depth >= 2 and never touches the armed entry, so it cannot drain it.
The e2e `missed` share fell from 0.5..2 % (2026-10-31) to 0.03..0.11 % (lock-lead sweep, 2026-11-10). That is what a standing backlog would also
produce (it absorbs late frames), so a lower `missed` is **not** proof of a better link (H). A3 separates the two.

---

## 5. Feature by feature

| Feature | Mechanism (V/D) | Size where seen (model / M) | Verdict | What would change it |
|---|---|---|---|---|
| `xtal` mouse | timer130 on FLL16M open loop (D); xtal = bypass from HFXO | removes ~0.2 % empty polls (C2 vs A1; stock `missed` 0.25 %, M); plock trim 0 (M) | **keep**: a source fix, +0 hot path | if A3 finds a standing backlog, note it removed an accidental drain |
| `xtal` dongle | timer131 on FLL16M (D) | the fine servo held only with it (M) | **keep** | - |
| `--clock 128` | global HSFLL clocks MRAM and fast peripherals; lower = longer MRAM and ISR latency (D) | U on this board; fewer late frames through a shorter processing tail (H) | **keep**; measure battery and the v9 processing histogram 64 vs 128 | v9 p99.9 unchanged at 128 |
| `--irq-level 3/4` | 9 -> 2 preempting contexts (V) | tail of read -> queued (H) | **keep** | LAT histogram unchanged |
| `eager-wake` | MOTION edge starts the read (V) | first count 205 -> 111 us mean, p99 328 -> 177 (model, eager_wake.md) | **keep**; below latency JNDs, but a pure gain at motion onset | - |
| `plock` (with xtal) | read = build - lead, clears rare | no display change; **-173 us mean, -321 us p99** vs no lock (C1) | **keep with xtal**; the feel verdict likely formed pre-xtal or under confounds | a blind A/B (A5) that the user passes against it |
| `fine` | 1 us stretches from an estimate (V) | no display change (D1 vs A1); fewer late frames at the set point's margin | **keep only static** (`--fine-setpoint`), adaptive off (plan/14's own rule) | - |
| `coalesce` | merge at depth >= 2 (V) | identical to stock in steady motion (V, D4) | **park**: no steady-state effect; cannot drain depth 1 | host stalls (depth >= 2) being common |
| `relink` | clears the baseline once per link (V) | none per frame | **keep only with abs**; it fixes a real jump at power-on | - |
| `abs` mouse + dongle | totals; dongle `delta = total - baseline` (V); baseline in a live 32 x 12 link table at `0x23007EE4` (V, dongle_ram.md) | each dropout: stock loses one frame's motion, abs adds a jump of up to 2.7 frames (E1/E2); on this link no count is lost in steady motion anyway (V: resend until ACK, 1-bit duplicate filter) | **off** until A2; build the dongle without the abs tier (`layout,sof,servo,xtal`) | dropouts that cannot be removed: then blind-test freeze vs jump |
| fps preset | 13.3k = 25 us x 3 = 75 us (V) | +3 us display std at 4 kHz (B1) | free cleanup: 20k (4 kHz) / 16k (8 kHz); not a feel lever | - |

---

## 6. Actions, in order

Each line: the question, how, what decides it. "User" = runs on the hardware; nothing here is flashed by an agent.

**A1. Save raw reports in `ko1 e2e` (host only, no risk).** `ko1_e2e.py` already holds `(t, dx, dy)` per report in memory (V, `chunks`); add
`--raw FILE` to write them. Needed by A2 (freeze vs late delivery vs jump around a gap) and by any count-stream plot (the article's figures).

**A2. Identify the 10.7 ms dropout (user, existing builds).** Main legacy build: `ko1 cfg set stats on`, `ko1 cfg stats-reset`, then
`ko1 cfg stats` (one line per second: `no_ack`, `hops`, `link_lost`, `link_up`) during `ko1 e2e smoke`; on a fine dongle, `ko1 cfg rxservo fine
watch --raw` for `link_ups_seen` and `channel_changes`. Then the same circles **wired**.
* hops or relinks in the gap's second -> link: plan/04 channel health becomes the top firmware item.
* nothing on the counters, and gone when wired -> the radio path below the counters (state machine, U).
* also present wired -> mouse or sensor side (the PAW3950's own behaviour or a firmware stall).
Note `work/e2e_gaps.py` before and after any change: the gap share per window is the number to beat.

**A3. Measure the backlog (user, RXTIMELOG pair, one session).** On today's mouse build: `ko1 cfg rxlog probe` (twice, sums equal), `ko1 cfg rxlog
start`, `show --raw`. "radio ISR -> host collected": mean ~95 us = no backlog; ~250+ us at 4 kHz = standing backlog. RXTIMELOG excludes the servo
(V), which does not change ring semantics. If a standing backlog is common, A4 is the largest latency gain available (250 / 125 us).

**A4. Backlog drain (dongle, design only until A3).** The armed entry cannot be changed on the bus, so the drain must act before arming: when
`hid_in_complete` pops an entry and the next one was already waiting (depth 1 at the pop), defer arming it to a deadline just before the next poll
(v9 already measures the poll position against the SOF capture, M) and merge any motion report that arrives meanwhile, with coalesce's rules
(equal buttons, sums fit, never merge a button edge). Bound: one poll of steady-motion latency. Risk: a missed deadline is an empty poll (no count
lost). Needs the full plan/09 kit (real-code checker, model, mutations, write guard) and a default-off flag.

**A5. Blind A/B with the live switches (host only).** `lock on|off`, `lock-lead`, `rxservo fine on|off --setpoint` change behaviour without a
flash. A `ko1 abx` command can apply A, B or X at random, hide which, record the answer and give the binomial p (UIST 2021 used the ISO 4120
triangle test, P). Flash-time features: a script that flashes A or B at random and logs which, so the user does not know. Until a feature passes or
fails blind, its feel verdict is a hypothesis.

**A6. Dongle without the abs tier (user).** `ko1 install dongle --dongle-features=layout,sof,servo,xtal --clock 128` with a mouse build without
`abs`. Removes the baseline's unproven RAM home and +15 / +37 dispatcher instructions (V). Keep `abs` off until A2.

**A7. `fine`: static set point at power-up.** `--fine-setpoint 30`, no `--fine-adaptive` (plan/14: an adaptive set point defaults off). Choose the
set point for zero late frames: one late frame costs up to a poll (section 3), so margin is worth more than the last 20 us of mean.

**A8. Measure the clock (user).** Dongle 64 vs 128 MHz: v9 `processing_p999_us` and `processing_hist` (same session, three runs each). Mouse: the
LAT build's A stage. Battery over a day. Keep 128 if the tail shrinks and the battery cost is acceptable.

**A9. fps cleanup (user, one option).** `fps-fixed=20k` at 4 kHz, `16k` at 8 kHz (integer frames per read). A1's raw plot will show clean
per-report counts; do not expect a feel change.

**A10. Frame lock, later (research build).** Only after A2..A4. Path with no CPU and no cross-domain bridge (D): GPIOTE130 IN event on P0.09 ->
a free DPPIC130 channel (8 exist; which ones stock uses is U) -> a TIMER130 capture channel (6 exist, D; plock uses CC0 read, CC1 period,
CC2 entry capture, V; stock's start function writes CC3 = 0, so CC3..CC5 look free but must be checked against every module first, U). Histogram the read-to-frame phase at each read (sensor_phase.md 2B). That gives the sensor's clock error; then test whether a
live `07:42` period write moves the frame rate without a glitch (1.25 us steps; `13.3k-b` showed `07:42 = 60` is accepted, M). Value: ~25 us mean
frame age and clean per-report counts. The article warns that its first versions stalled the sensor on some surfaces (P).

---

## 7. Open unknowns, in order of what they block

| Unknown | Blocks | Resolved by |
|---|---|---|
| Cause of the 10.7 ms dropouts | everything feel-related; abs | A2 |
| Backlog prevalence on today's build | A4; reading `missed` | A3 |
| Share of unacked frames that really failed to arrive | backlog creation rate | A3 (late collections) |
| Build -> arrival time (air, turnaround) | absolute budget | rxlog stage timing (needs the CC6/CC7 fix) |
| DPPIC130 channel use in stock | A10 | static read of the DPPI setup |
| How UIST 2021's jitter maps to this metric | the threshold comparison | the paper's full text |
| Effect of 128 MHz on this board | A8 | v9 histogram |

---

## Sources

Public:
* XBAB Tech, "SensorLock - minimizing timing jitter and latency simultaneously" (2026-11-06; the user's saved copy). Frame-to-USB numbers: Viper V4 Pro 285 / 205 us, Kunai 80 us, XA25 37 us; sensor processing ~28 us.
* XBAB Tech, "Firmware (part 1)": https://xbabtech.com/blog/firmware (synchronised floor E[L] 107.5 us vs 132.5 us unsynchronised at 8 kHz; SOF +-500 ppm; merging data on missed polls).
* PixArt, US11385069B2, "Optical navigation device and optical navigation method": https://patents.google.com/patent/US11385069B2/en (MS1 = (M1 + M2) x TD1 / (TD1 + TD2), reported at T2).
* Ham, Lim, Kim, "Do We Need a Faster Mouse? Empirical Evaluation of Asynchronicity-Induced Jitter", UIST 2021, https://doi.org/10.1145/3472749.3474783 (abstract via https://api.semanticscholar.org/graph/v1/paper/DOI:10.1145/3472749.3474783).
* Universal Serial Bus Specification Revision 2.0, s5.7, s7.1.12, s8.4.3: https://www.usb.org/document-library/usb-20-specification (text extracted from the copy at https://www.pjrc.com/teensy/beta/usb20.pdf).
* Zephyr nRF54H20 devicetree: https://raw.githubusercontent.com/zephyrproject-rtos/zephyr/main/dts/vendor/nordic/nrf54h20.dtsi
* Zephyr FLL16M binding: https://docs.zephyrproject.org/latest/build/dts/api/bindings/clock/nordic,nrf-fll16m.html
* Nordic, nRF54H20 clock management: https://nrfconnectdocs.nordicsemi.com/ncs/latest/nrf/app_dev/device_guides/nrf54h/ug_nrf54h20_architecture_clockman.html ; domains: https://nrfconnectdocs.nordicsemi.com/ncs/latest/nrf/app_dev/device_guides/nrf54h/ug_nrf54h20_architecture_cpu.html
* Zephyr interrupts (irq_lock and BASEPRI, zero-latency IRQs): https://docs.zephyrproject.org/latest/kernel/services/interrupts.html

Repo: lean_lock.md (s5..s11), sof_sync_research.md, README_rxfine.md, rxlog_results_20261031.md, phase_alignment_sim.md, eager_wake.md,
dongle_ram.md, AGENT_TASK_rx_abs_correctness.md, rx_coalesce_patch.py, plan/11, plan/13, plan/14, plan/15, FEATURES.md, `e2e_results/*.json`.
