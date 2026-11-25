"""feature_catalog.py -- THE catalogue of hyperdrako features: what each one is, whether to use it, what it costs, what it is set with. One source for UIs, docs and LLMs.

    python feature_catalog.py --json > FEATURES.json      # machine-readable (the web panel and any tool read this)
    python feature_catalog.py --md   > FEATURES.md        # the same, as a document
    ko1 features catalog [--json]                         # the same from the CLI

The rules (needs / conflicts) stay in ko1_features.REGISTRY and the module code in out/modbuild.py; this file adds the words and the status, and a test
(tests/test_feature_catalog.py) fails when the three disagree: every registry id has an entry here, every module has an entry, needs/conflicts are copied, not retyped.

Status, for whoever builds a UI or picks features:
  current       use it. A module: independent, checked alone, composable with any other current module.
  experimental  current, but not yet confirmed on the mouse (feel, timing). Offer it, say so.
  legacy        part of the old bundled generator (out/stats_patch.py). Exists only for the main build and for comparison. Do not offer it for new
                selections; use what `replaced_by` names. It cannot be combined with modules (conflicts enforce that).
  diagnostic    measurement builds; never for daily use.
  planned       not built yet: shown so nobody re-implements it as a one-off or reuses a legacy piece instead. Not selectable.
  rejected      built and tried, rejected (reason given). Kept for reference only.
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CATALOG_VERSION = 1
UPDATED = "2026-11-13"

RULES = [
    "Build selections from features with status current or experimental. They are modules: any subset works, none needs another, each is checked alone.",
    "Never offer legacy features for a new selection. They exist for the main build (ABLODLOCKDBTRACKCLICKRX) and for A/B comparison; `replaced_by` names what to use instead.",
    "Modules and legacy features cannot be mixed in one build (the registry's conflicts refuse it).",
    "`fixed` options are chosen at flash time: changing one means building and flashing again. There is no setting on the mouse for them, and they cost nothing at run time.",
    "`live` settings are changed on the running mouse (`ko1 cfg set NAME VALUE`, or the panel). Each one keeps a test on its code path; the cost column says how much.",
    "A setting is only shown when the connected firmware has the feature that provides it (`provided_by` in `settings`).",
    "Names: `debounce-fixed` / `fps-fixed` are flash-time modules. The `ko1 cfg` settings named `debounce` and `fps` are the live ones of the legacy `db` bundle. They are different things.",
    "Costs are executed instructions against stock, measured with work/hotpath_ledger.py at 4 kHz with the link up. A slot end happens 8000 times a second at 4 kHz.",
    "Planned features are not selectable. Do not substitute a legacy feature for a planned one without saying so.",
]

# id -> entry. Fields: title, group, status, family (module | legacy | dongle | diagnostic), kind (fixed | live | both | none), what (one paragraph),
# cost (by context), options (fixed, flash time), settings (live, `ko1 cfg` names), replaces / replaced_by, notes.
MOUSE = {
    "fix-a": dict(title="DPI downshift fix A", group="Sensor", status="current", family="module", kind="fixed",
                  what="Stops the sensor from dropping its DPI after a pause: the downshift DPI registers 0x4E/0x4F/0x51/0x52 are set high in every mode script.",
                  cost={"hot path": "+0", "where": "sensor scripts (mode or DPI change)"}),
    "fix-b": dict(title="DPI downshift fix B", group="Sensor", status="current", family="module", kind="fixed",
                  what="The second part of the same fix: sensor register 0x0544 = 0x45 in every mode script.",
                  cost={"hot path": "+0", "where": "sensor scripts"}),
    "lod": dict(title="Lift-off distance control", group="Sensor", status="current", family="module", kind="live",
                what="Any raw lift-off code and the panel presets, saved per profile by the stock settings store, plus the sensor poke / peek tools.",
                cost={"hot path": "+0", "where": "settings commands (the research handlers rewritten in place)"},
                settings=["lod", "lod-mm", "lod-raw"]),
    "sds": dict(title="Short set-down window", group="Sensor", status="current", family="module", kind="fixed",
                what="The shorter set-down window (page 0x0C reg 0x4D 0x90 -> 0x02, what the 1 kHz script already uses) as immediates in scripts B, C, D.",
                cost={"hot path": "+0", "where": "sensor scripts"}, replaces=["the click bundle's live set-down-smoothing switch"]),
    "debounce-fixed": dict(title="Debounce, fixed at flash time", group="Buttons", status="current", family="module", kind="fixed",
                           what="The four debounce times (press defer, release defer, press lockout, release lockout) chosen when building. The profile loader stores them "
                                "instead of the profile's values; the stock getters and the stock debounce engine run unchanged. The vendor's longer press delay while the "
                                "mouse is lifted is kept. Default: the press is reported at the first edge (pre 0) and the panel's debounce value moves to the release.",
                           cost={"hot path": "+0", "buttons": "+0 (same getters as stock)"},
                           options={"debounce-fixed.pre": "press defer: stock | 0..100 ms (default 0)", "debounce-fixed.post": "release defer: stock | panel | 0..100 ms (default panel)",
                                    "debounce-fixed.plock": "lockout after a press: stock | 0..100 ms (default stock)", "debounce-fixed.relock": "lockout after a release: stock | 0..100 ms (default stock)"},
                           notes=["Whole milliseconds only; sub-ms values need the planned debounce-live + us-timers.",
                                  "The panel's debounce setting still exists; with post = panel it sets the release delay."]),
    "fps-fixed": dict(title="Sensor frame rate, fixed at flash time", group="Sensor", status="current", family="module", kind="fixed",
                      what="A frame-rate preset chosen when building: the five frame registers' immediates in scripts B, C, D and copy2.",
                      cost={"hot path": "+0", "where": "sensor scripts"},
                      options={"fps-fixed": "a preset name (`ko1 cfg fps-list` explains them; default 20k)"}),
    "motion-queue": dict(title="Shorter motion queue", group="Timing", status="experimental", family="module", kind="fixed",
                         what="Stock reads the sensor every 115 us at 8 kHz but sends a report every 125, so while the mouse moves its 8-entry radio queue is always full: "
                              "about 1 ms of latency, and the surplus reads merge into double-size reports. This makes the queue shorter (default 2 entries). Motion that does "
                              "not fit waits in stock's accumulators; none is lost. At 4 kHz and below the queue is normally empty and nothing changes.",
                         cost={"hot path": "+0", "where": "one immediate in the queue set-up"},
                         options={"motion-queue": "entries, 1..8 (default 2; 1 loses reports when a read is late)", "motion-queue.read": "8 kHz read period in us: 115 (stock, default) or 125 (one read a slot; wants xtal)"},
                         notes=["Depth 2 ran on a mouse 2026-11-25: no more missed ticks than depth 8 from about 1.8 counts a tick up; below, ticks with no counts show (6.9 against 3.2 % at 1.0..1.2). The latency gain is simulated, not measured.", "`ko1 install mouse ... --motion-queue 2 [--motion-queue.read 125]`."]),
    "queuestat": dict(title="Motion queue fill (diagnostic)", group="Diagnostics", status="experimental", family="module", kind="fixed",
                      what="Counts, at every sensor read, how many reports wait in the radio's motion queue (0..8) and how many reads it refused. Read with `ko1 cfg queuestat`.",
                      cost={"SPI end": "about +30 per read", "elsewhere": "+0"}, commands=["ko1 cfg queuestat [--seconds N]"],
                      notes=["Needs path; not with eager-wake, eager-busy, pin-poll (the same hook), plock or clicklog (the same RAM)."]),
    "plock": dict(title="Phase lock (plock)", group="Timing", status="experimental", family="module", kind="live",
                  what="Times the sensor read a lead before the radio frame build. The read period moves to timer compare 1 and the phase is held by a timer clear, "
                       "at most once per 65 radio-timer interrupts, idle and moving alike (so idle tracking is included). Lead and on/off are live and not saved "
                       "(on, 80 us at power-up); the lead must stay under half the report period minus 8 us (116 us at 4 kHz).",
                  cost={"slot end": "+9 (all before the stock slot handler); the full path ~+60 once per 65", "elsewhere": "+0"},
                  settings=["lock", "lock-lead"], commands=["ko1 cfg plockstat", "ko1 cfg plockref", "ko1 cfg plocktrace", "ko1 cfg plockclk"], replaces=["lock", "track"],
                  options={"plock.lead": "the lead at power-up, us: 8..116 in steps of 4 (default 80); `ko1 cfg set lock-lead` still changes it live"},
                  notes=["On the mouse since 2026-11-02. The first build cleared at nearly every check (a constant ~-10 us capture-to-clear offset, plus ~5 % one-slot jumps while moving; out/analysis/lean_lock.md section 5).",
                         "Since then the lock learns that offset at each clear and acts only on deviations from it; a jump above 16 us needs a second, agreeing check. Simulated: corrections at the drift rate. `ko1 cfg plockstat` shows the learned offset and the skipped outliers.",
                         "2026-11-05: with a stock dongle radio core the rate stayed at 373/s (the dongle is ruled out), and the stock radio handler's running time varied 4..15 us, which the after-handler measurement took for phase error. The lock now measures at interrupt entry by default; `ko1 cfg plockref entry|after` switches it live (not saved) for an A/B. Simulated with 4..15 us handler jitter: entry 14..26 corrections/s, after 49..57/s (out/analysis/lean_lock.md section 6).",
                         "Second run the same day: entry 414/s, after 401/s, both with a steady ~-9 us gap between the learned offset and the checks: the clear lands later than the capture fired with it. The build now has three live modes (`ko1 cfg plockref entry|measure|learn`): measure never clears (is the grid steady?), learn takes the offset from the first check after a clear (the candidate fix; simulated with a 9 us gap: 14..20 corrections/s against 134/s for entry). `ko1 cfg plockstat` shows the post-clear histogram, `ko1 cfg plocktrace` the error over time (section 7)."]),
    "ce-static": dict(title="Competition tuning, static", group="Sensor", status="experimental", family="module", kind="fixed",
                      what="Script B (the sensor script at 2 kHz and up with Competition off, both DPI axes <= 6999) writes script C's values on page 5 (51 5F 6D 6E) "
                           "and page 9 (40 44 47 4F 51 55 56 59 5A 73): the registers that make Competition's sensor tuning, as found by comparing the emulated "
                           "write logs of B and C. Competition's frame timing (page 6: 53 6D 6E), its DPI downshift cap (page 0: 4F 52) and its extras (3200 CPI "
                           "preload, 20 ms wait, page-0 rest writes) are left as they are. 14 one-byte edits.",
                      cost={"hot path": "+0", "where": "script B"},
                      notes=["The registers are undocumented for the PAW3950; the effect on tracking and latency is not measured. Above 6999 DPI the stock firmware "
                             "already runs script C, so this changes nothing there. Test live first: `ko1 cfg poke-script C --pages 05,09`."]),
    "xtal": dict(title="Crystal read clock", group="Timing", status="experimental", family="module", kind="fixed",
                 what="The sensor read timer counts FLL16M, which the stock firmware never requests: it stays in open loop (rated 20000 ppm; on the mouse ~2000 ppm off "
                      "and wandering against the crystal-timed radio slots). This requests it at 30 ppm (bypass from the crystal) right after the radio's start-up "
                      "crystal request and gives it back right before the power-down release, so the crystal is on for the same span as stock.",
                 cost={"hot path": "+0", "start-up / power-down": "one driver request / release each"},
                 notes=["2026-11-05 on the mouse (plock build, `ko1 cfg plockclk xtal`): the lock's learned trim went from -10.8 ticks (-2700 ppm) to 0.0 and the phase "
                        "held within +-1 us with nothing correcting it. Without a lock it should take the periodic read/frame slips (~8 a second at 4 kHz) down to rare; "
                        "not measured yet. The dongle has the same driver left the same way (to do)."]),
    "path": dict(title="Direct motion path", group="Timing", status="experimental", family="module", kind="fixed",
                 what="The read interrupt runs the motion callback itself when wireless, instead of handing the sample to a thread (wired keeps the thread). "
                      "Measured with the LAT build in the click bundle: read-to-callback 65 us mean with a long tail -> 46 us.",
                 cost={"sample to queue": "+16 instructions, and no thread switch", "SPI end interrupt": "the callback (~89) moves into it"},
                 replaces=["the click bundle's live path switch"]),
    "eager-wake": dict(title="Eager motion wake", group="Timing", status="experimental", family="module", kind="fixed",
                       what="The first count after a pause no longer waits for the next sensor read tick. After a run of empty reads the falling edge of the sensor's "
                            "MOTION pin (P0.09, found with the pin scan) starts a read at once, through the read tick's own call: same SPI burst, same decode, same "
                            "direct path, so every count is reported exactly once. The frame then leaves in the next radio slot (at 4 kHz there are two slots per "
                            "read). One shot per pause; the read timer and the radio grid are never touched; wired mode is unchanged. Model at 4 kHz: first count "
                            "205 -> 111 us mean, p99 328 -> 177 (data ready to radio start; out/analysis/eager_wake.md).",
                       cost={"every read": "+10 instructions moving, +12 still (in the direct path)", "GPIOTE interrupt (button edges)": "+7..17 before the stock handler",
                             "an eager read": "one extra sensor read at the start of a movement", "elsewhere": "+0"},
                       options={"eager-wake.idle-ms": "ms without motion before the edge is armed, 1..60 (default 50; a time at any polling rate, at most 254 reads)",
                                "eager-wake.idle": "the same as a fixed count of empty reads, 1..200 (instead of idle-ms)",
                                "eager-wake.mode": "retime (default): the MOTION edge moves the read timer's next compare to now | request: it pends the read "
                                                   "timer's own interrupt, whose owner (S-READ, in C) does one extra read without moving the grid, only "
                                                   "while the read timer runs (with rlock: rlock's read interrupt; needs live-delta)",
                                "eager-wake.stats": "on: per-stage counters (edges, requests, eager reads run, bursts, eager decodes, regular decodes, merged), "
                                                    "read by `ko1 cfg eagerstat` (also click reports that waited for the button queue); +8 instructions per decode | off (default)"},
                       notes=["Needs path (the arming runs in the direct path, and the thread path could overwrite a sample).",
                              "Its code is in the tail behind the image, including the GPIOTE wrapper that runs at start-up (as xtal and the irq-level stub do).",
                              "Does not fit together with xtal + plock + click-core + anti-slam (tail space)."]),
    "abs": dict(title="Absolute positions (module)", group="Motion", status="experimental", family="module", kind="fixed",
                what="Running position totals instead of deltas, so a lost frame costs no counts and a retry needs no ACK for position. The stock sums are never cleared "
                     "on the radio path (they are the totals); the radio's motion queue holds one token at most (a sample queues one only when the queue is empty), "
                     "so no backlog can build; the frame builder reads the live totals (x and y in one load) into every frame it builds, button and wheel frames "
                     "included, with header 0x0A. Plugging the cable in zeroes the sums before the first wired report. Same-size edits only: no cave, no RAM, no setting.",
                cost={"motion send": "-5", "idle sample": "-1", "frame build": "+0 (wheel frame -3)", "slot end, read, SPI": "+0", "wired sample": "-6"},
                replaces=["abslite", "the click bundle's live abs switch"],
                notes=["Always on: flash it with a dongle that has `abs` (RXABS, RXABSSOF, RXSERVO). A stock or RXSOF-only dongle reads totals as movement.",
                       "The dongle keeps its baseline across a mouse reset (power switch, cable unplugged), so the first frame after it can jump (out/abs_patch.py `dongle`); build the dongle with `relink` to fix it.",
                       "A resend carries the totals it was built with (one slot old); the next frame catches up. Refreshing the resend would need code in the slot-end path.",
                       "Not yet run on the mouse."]),
    "live-delta": dict(title="Live motion in every frame (module)", group="Motion", status="experimental", family="module", kind="fixed",
                what="Every radio frame carries all the motion not yet sent, taken at the moment the frame is built, as an ordinary delta. The stock sums only grow on "
                     "the radio path; the radio's motion queue holds one token at most, so no backlog builds; the frame builder sends the difference between the sums "
                     "and what earlier frames carried (4 bytes of RAM) and records it. Button and wheel frames carry pending motion too. Link searching drops motion "
                     "as stock does; plugging the cable in zeroes the sums. Same-size edits, stock receiver.",
                cost={"motion send": "-5", "idle sample": "-1", "frame build": "-1", "slot end, read, SPI": "+0"},
                notes=["Groundwork for sensor-paced reads (several reads per report, out/analysis/sensor_paced.md); useful alone: a frame no longer carries motion queued earlier.",
                       "Excludes abs (the same sites). A resend carries the frame as built, as in stock.",
                       "Checked on the real code, including the frame build landing at every instruction of a motion callback. Not yet run on the mouse."]),
    "eager-busy": dict(title="Sensor-paced reads (module)", group="Motion", status="rejected", family="module", kind="fixed",
                what="While the mouse moves, the CPU's idle loop watches the sensor's MOTION pin and starts a read on every sensor frame with motion, instead of "
                     "relying only on the read timed before each frame. With live-delta each frame then takes whatever has been summed, so no read phase or lead "
                     "matters and the per-power-up difference of an unlocked read goes away. When the mouse is still, wired or idle for a few reads, the core "
                     "sleeps as stock. The timed read keeps running and catches the first motion after a rest.",
                cost={"direct path (per read)": "+10 moving / +12 still", "slot end, radio, buttons": "+0", "while moving": "the core spins instead of sleeping"},
                options={"eager-busy.window": "timed reads without motion before the spin stops, 1..255 (default 16)"},
                notes=["Needs path and live-delta. Option eager-busy.window = timed reads without motion before the spin stops (default 16).",
                       "Model: newest motion at the frame build 114 -> 85 us mean at 4 kHz (out/analysis/sensor_paced.md); battery cost not measured.",
                       "Checked on the real code (spin, masking, SPI flag, exits; mutations).",
                       "DO NOT USE: on the mouse (2026-11-15) it froze the report stream for 0.7..1.2 s, several times in 20 s, and left many 2..26 ms gaps while moving and clicking; live-delta alone is clean. Cause not found."]),
    "pin-poll": dict(title="Sensor-paced reads from an interrupt (module)", group="Motion", status="experimental", family="module", kind="fixed",
                what="While the mouse moves, a hardware timer checks the sensor's MOTION pin every few microseconds and starts a read on every sensor frame with "
                     "motion, from an interrupt at the read chain's own level (as every stock read is started), instead of relying only on the read timed before "
                     "each frame. With live-delta each frame takes whatever has been summed, so no read phase or lead matters. A read is never started over one "
                     "in flight, and a timed read that would collide with a poll's read is skipped once instead of being refused by the SPI driver (stock "
                     "aborts the transfer after two refusals). The poll stops 255 polls after the last read with motion, or when wired; the idle loop is untouched.",
                cost={"direct path (per read)": "+12 moving (+40 on the first read after a rest) / +7 still", "read tick": "+6",
                      "while moving": "one poll interrupt per period, ~5 % of the core at 16 us", "slot end, radio, buttons": "+0"},
                options={"pin-poll.period": "us between polls of the MOTION pin while moving, 8..64 (default 16)"},
                notes=["Needs path and live-delta. Uses TIMER021 and vector 41, so it excludes rlock, probe and motion-edge; excludes eager-wake and eager-busy (the same per-read hook).",
                       "The replacement for eager-busy (rejected: froze the report stream). The same reads, started from an interrupt rather than the idle thread, plus the collision guard; plan/18.",
                       "Checked on the real code (the poll interrupt poll after poll, the start, the guard; 13 mutations; the ledger gate).",
                       "Not yet run on the mouse. Test with `ko1 e2e trace --seconds 20` while flicking and clicking, against live-delta alone."]),
    "buttons": dict(title="Button service (SPDT safe / fast, anti-slam ready)", group="Buttons", status="experimental", family="module", kind="fixed",
                    what="Left and right are read the way an SPDT switch is meant to be read: the bottom contact closing is the press, the top contact "
                         "closing is the release, both open changes nothing and both closed (impossible on these switches) is ignored as a bad read. "
                         "That is the SR latch of every debounce reference: no added latency on either contact, no timers, immune to contact bounce "
                         "and to slams (a slam lifts the top contact but cannot close the bottom one). Its own interrupt channels on all four contacts "
                         "plus a sample at every read tick; reports through the stock report function, so the profile's mapping and wired mode work as "
                         "before. Middle and the side buttons have one contact each: their level counts once it has held 4 ms. The radio gets exactly stock's button messages, "
                         "nothing of the service's own. Replaces click-core and click-irq (plan/23); add anti-slam for the landing window (a slam drives resting fingers into the buttons: real presses no contact logic can tell from a click).",
                    cost={"read tick": "all five buttons sampled, one pin's config healed",
                          "contact edge": "~126", "elsewhere": "+0"},
                    options={"buttons.left": "safe (default) | fast: safe presses when the bottom contact closes; fast once the top contact has been open "
                                             "buttons.fast-us (earlier by up to the throw, ~0.8 ms; a resting finger or a hard slam that opens it that "
                                             "long clicks); the release is the same in both",
                             "buttons.right": "safe (default) | fast: as buttons.left",
                             "buttons.fast-us": "0..3000 us (default 400): how long the top contact must stay open for a fast press (0: at the break); both buttons",
                             "buttons.fast-release-ms": "1..20 ms (default 3): a fast press not yet at the bottom contact is released only when the top contact has stayed closed this long",
                             "buttons.fast-us.left": "the same for the left button only (default: buttons.fast-us)",
                             "buttons.fast-us.right": "the same for the right button only (default: buttons.fast-us)",
                             "buttons.stats": "on | off (default off): the hang readout (`ko1 cfg hangstat`): reads finishing and button interrupts since the last readout, the sensor driver's state, the anti-slam window"},
                    notes=["The press is reported when the bottom contact closes (about 0.84 ms after the top contact breaks on a typical switch): "
                           "clicking at the top-contact break gains at most that and turns slams and resting fingers into clicks (plan/23)."]),
    "click-core": dict(title="Two-contact click modes, fixed at flash time", group="Buttons", status="experimental", family="module", kind="fixed",
                       what="The SPDT click logic of the legacy click build as a module, with each button's mode chosen when building. fast: the press follows the top "
                            "(NC) contact once it has held 300 us. safe: a latch, pressed when NC opens and NO closes, released on the reverse, so contact bounce adds "
                            "nothing even with no debounce. Clicks are reported from the button interrupt and checked at every read tick; the stock debounce "
                            "engine keeps running, its own report for a fast / safe button is dropped. Needs Speed Click on: this build makes it the factory "
                            "default (after a factory reset); otherwise `ko1 cfg set speed-click on`.",
                       cost={"read tick": "+40 with one safe button, +67 with safe + fast (the core polls and filters the non-stock switches)", "press edge": "+26", "elsewhere": "+0"},
                       options={"click-core.left": "fast | safe | stock (default safe)", "click-core.right": "fast | safe | stock (default safe)", "click-core.relfb": "0..20 ms (default 0 = off; safe buttons only): release a reported press whose two contacts have both been open that long (the top contact did not register on the way back). 4..5 ms is above the slowest measured travel (3 ms)",
                                "click-core.relfbf": "0..7 ms (default 0 = off; fast buttons only): the same for a fast press, but only one that reached the bottom contact (a shallow hold between the contacts is a real hold in fast mode); after it, no fast press until a contact closes again",
                                "click-core.fastguard": "on | off (default off; fast buttons only): an interrupt releases a fast press only if the press reached the bottom contact; a slow or shallow press is released by the read-tick filter instead, so a brief touch of the top contact while holding no longer releases it at once",
                                "click-core.deliver": "on (default) | off: re-send a left / right press or release the radio did not take (wireless; C build)",
                                "click-core.refresh": "ms, default 100, 0 = off: re-send the unchanged button state this often, so a lost or phantom button state on the receiver lasts at most this long (wireless; with deliver)"},
                       replaces=["the click bundle's live click-mode switch"],
                       notes=["Same core, hooks and reference model as the legacy click build, checked on this build's fixed modes; not yet run on the mouse as a module.",
                              "`ko1 cfg set speed-click off` breaks fast / safe clicks on this build (the live coupling of the legacy click build does not apply here).",
                              "The core is generated for the chosen modes: no mode decoding, no code for a stock button, no division (the legacy core: +92 per read tick with modes on)."]),
    "rlock": dict(title="Read lock on the radio timer (rlock)", group="Timing", status="experimental", family="module", kind="live",
                  what="The sensor read moves from the stock read timer (TIMER130: FLL16M, slow global domain) to TIMER021, which sits beside the radio slot timer "
                       "and counts the same crystal. The two cannot drift, so no control loop holds them together: the read fires a fixed count before the frame "
                       "build. Every frame build is captured on TIMER021 in hardware (TIMER020 COMPARE[6] through a free local DPPI channel); when the dongle "
                       "stretches a slot the capture shows it exactly and one period is lengthened by that amount. All rates 1..8 kHz; at 8 kHz one read per "
                       "125 us slot, locked (stock: 115 us, unlocked). Without a live grid (link down, wired, sleep) the stock timer reads as before.",
                  cost={"slot end, radio, ACK handler": "+0 (nothing is hooked there; plock: +9 on every radio-timer interrupt)",
                        "stock read tick": "+14 instructions while not locked (every 16th tick the hand-over test)",
                        "locked read": "its own interrupt (vector 41), about 45 instructions before the stock tick (rlock.diag adds about 14); a correction about 15 more"},
                  settings=["lock", "lock-lead"],
                  options={"rlock.lead": "the lead used while no live one is set (power-up, `lock-lead 0`), us: 48..92 in steps of 2 (default 92); `ko1 cfg lock-lead` still changes it live",
                           "rlock.diag": "on | off (default off): the entry-delay counters in the read interrupt (`rlockstat`: reads started after their build, largest entry delay); a measurement build"},
                  notes=["Hardware basis (2026-11-12, `ko1 cfg chainprobe` on the user's mouse): TIMER021 usable, offset to the slot timer steady within 1 us, IRQ 41 "
                         "delivered, the frame-build compare captured with 0 us of spread.",
                         "A stretched slot costs two reads its length (1 us for the fine servo's stretches) and one correction; `ko1 cfg rlockstat` shows corrections, "
                         "holdovers, faults and hand-overs.",
                         "The lead is limited to slot - 32 us (93 us at 4 and 8 kHz) and is kept in 2 us steps.",
                         "Replaces plock (not selectable together); the read no longer depends on the crystal request of `xtal`.",
                         "Each read also records how late its handler started (TIMER021 CC4 captured at entry): `rlockstat` shows the reads that started after "
                         "their frame build (those miss it; at 8 kHz each also costs the next read a holdover) and the largest entry delay.",
                         "2026-11-13 on the user's mouse: LOCKED at 4 and 8 kHz, 0 faults in 10 s windows (README_rlock.md). Feel, e2e and sleep / wake not yet reported.",
                         "Design and checks in out/rlock_patch.py, plan/16-chain-sync.md section 2, plan/17-chain-sync-handoff.md."]),
    "motion-edge": dict(title="Frame-phase detector (MOTION edge)", group="Diagnostics", status="experimental", family="module", kind="fixed",
                        what="Where the sensor's frames fall against the read (plan/17 WP6, Q12). With its mode on (`ko1 cfg motionphase --fps <the build's fps-fixed>`), "
                             "every read re-arms eager-wake's MOTION edge and the edge interrupt stamps TIMER021 into 34-entry snapshots; the host reads and restarts them "
                             "and work/motion_phase.py fits the frame period against the radio grid (ppm), the beat of the frame phase against the read (how often a "
                             "fixed-size latency step comes round), the edge's delay after the read and its spread. The stamp is taken in software at interrupt entry.",
                        cost={"hot paths": "+3 per read and +3 per edge of ours while the mode is off; one GPIOTE interrupt per read while it runs"},
                        notes=["A measurement build: needs rlock, eager-wake and path. No eager read is started while the mode is on; it is off after power-up and after the command ends.",
                               "Move the mouse steadily during the run: the edge only exists for frames with motion."]),
    "spaceprobe": dict(title="Flash space probe", group="Diagnostics", status="experimental", family="module", kind="fixed",
                       what="Is the flash behind the stock image's last page usable for code? The survey (2026-11-14, `ko1 fw dump`) read 464 KiB of erased flash from "
                            "0x0E08C000 to 0x0E100000. This build puts a 32-byte marker function at 0x0E08C000, 0x0E08D000, 0x0E090000 and 0x0E09F000. The flasher's "
                            "verify (and a dump) shows whether the bootloader wrote them; `ko1 cfg spaceprobe` calls each through the probe (op 6), which shows whether "
                            "the CPU may run code there. Nothing else calls them.",
                       cost={"hot paths": "+0"},
                       notes=["A one-off measurement build (with probe; rlock conflicts with probe): flash it, run the script, flash the daily build back.",
                              "A marker that cannot execute faults on the command, not at boot: the mouse resets and runs as before."]),
    "probe": dict(title="Register probe (chain-sync ground truth)", group="Diagnostics", status="experimental", family="module", kind="fixed",
                  what="A register peek / poke command for the questions emulation cannot answer (plan/16 section 8): may the radio core use TIMER021, does it "
                       "share the slot grid's clock, is IRQ 41 delivered, does local DPPI capture the grid, what the cross-domain bridges hold, and whether "
                       "DPPIC133 (the read timer's controller) is granted. `ko1 cfg chainprobe` runs them in order and says what each answer means; "
                       "`ko1 cfg probe` is the raw command. Peripheral and system control addresses only.",
                  cost={"hot path": "+0", "GET 0x96": "a length test before the lock commands or the stock reply"},
                  notes=["Diagnostic: flash it for the probe run, not for use.",
                         "An access the system controller's configuration refuses can fault and reset the mouse: the script puts those steps last and reports a "
                         "lost reply as the answer. Nothing is written to flash.",
                         "Its code is in the tail; software ISR table entry 41 (TIMER021, never enabled by stock) points at its counting handler."]),
    "crashlog": dict(title="Crash catcher", group="Diagnostics", status="experimental", family="module", kind="fixed",
                     what="The stock firmware halts for ever on any fatal error (HardFault, bus / usage fault, kernel oops or panic): the mouse stops until its power is cut, "
                          "and nothing says why. This module replaces that halt: it writes a 48-byte record (reason, faulting PC, LR and xPSR from the exception frame, "
                          "CFSR, HFSR, MMFAR, BFAR, the current thread, a crash count, a checksum) to MRAM through the firmware's own storage write, then resets the "
                          "mouse. The record survives the reset and a power cycle; `ko1 cfg crash` reads it, `ko1 cfg crash --clear` erases it.",
                     cost={"until a crash": "+0", "GET 0x96": "+4 instructions for other requests",
                           "crashlog.hang (default off)": "read tick +12; while awake one TIMER022 sample every 2 ms at NVIC level 0 (~20 instructions); asleep +0"},
                     options={"crashlog.hang": "0 (off, the default) or 100..10000 ms: EXPERIMENTAL hang catcher (the first version gave false hangs, see notes): a CPU that is never idle for this long (a loop or an "
                                               "interrupt storm, which never reaches the fault handler) is recorded (reason 100: the interrupted PC, the active "
                                               "interrupts) and the mouse reset"},
                     replaces=[],
                     notes=["Hang catcher: every read tick restarts TIMER022 (IRQ 42, its own vector, NVIC level 0); each 2 ms sample asks whether it interrupted "
                            "the idle thread. Busy for crashlog.hang ms in a row: record + reset. Idle with no read tick since the last sample (asleep): the "
                            "timer stops 60 s later. A current thread of priority >= 14 counts as idle (the idle thread, and stock's keep-awake spinner 0x0E06ABBC, which "
                            "the first version took for a hang). A hang record counts where the CPU was (a thread or which interrupt). Manual dump: hold left + "
                            "right 5 s (a freeze with the CPU idle, which the busy test cannot see): the state of usbd, usbd_app, paw_poll_done, paw_main, "
                            "button_main and macro_main (what each waits on) is recorded and the mouse reset. Not covered: interrupts fully off (PRIMASK). "
                            "Excludes pin-poll (the driver's tick word).",
                            "Record at MRAM 0x1A7840 (48 bytes), in the unused part of the settings page (settings image 0x1A7000..0x1A7290; the old click build used 0x1A7800).",
                            "The exception frame is read only if it is a word-aligned RAM address, so a wild stack pointer cannot fault inside the handler.",
                            "Owns the GET 0x96 site (chains to clicklog's reader when both are selected): excludes plock, rlock, probe."]),
    "clicklog": dict(title="Fast-click tuner: contact log", group="Buttons", status="experimental", family="module", kind="fixed",
                     what="Records every change of both switches' contacts (top and bottom) with microsecond stamps, from the button interrupt and every read tick, "
                          "into a small ring the host drains over the cable. `ko1 cfg --via wired clicklog record` guides through three phases (real clicks, light "
                          "touches without clicking, lifts and slams without clicking); `ko1 cfg clicklog tune FILE` replays the recording through the click core's "
                          "own model for every fast-us from 100 to 1500 us and recommends the lowest value that adds no ghost click, no extra press and no missed click "
                          "over safe mode, plus a margin, with the latency it gains.",
                     cost={"read tick": "+~15 instructions (sample and compare)", "a contact change": "+~25", "button interrupt": "+~12",
                           "GET 0x96": "+4 for other requests", "elsewhere": "+0"},
                     options={},
                     replaces=[],
                     notes=["Needs click-core and click-irq; uses STATS + 0..80 and the GET 0x96 site, so it excludes plock, rlock, probe, motion-edge and pin-poll.",
                            "Wired only (the reader pops entries; a lost wireless reply would lose them). 19 entries: the recorder reports any it could not keep up with.",
                            "A measurement build: flash it, record, tune, then flash the daily build with the recommended fast-us (it can stay in, it costs little)."]),
    "btn-resync": dict(title="Button resync", group="Buttons", status="experimental", family="module", kind="fixed",
                       what="The stock firmware sends a button change to the radio only while the link is connected, and never retries: the press path (0x230016AC) and "
                            "the release path (button thread, 0x0E069FEC) ignore send's result, and every frame repeats the last button state that reached the queue. A "
                            "release made during a link dropout therefore left the button held at the host until the next click (whose press was then dropped as a "
                            "duplicate), and a button held while the mouse powers on is never seen. Once per read tick this module compares the button byte the stock "
                            "code would send with the last one queued, and when the link is up and they differ, sends it again through the stock send. It invents nothing "
                            "and converges within one read tick.",
                       cost={"read tick": "+~14 instructions (wireless flag, link flags, the masks, one compare)", "a resend": "one stock send when the byte differs", "elsewhere": "+0"},
                       options={},
                       replaces=[],
                       notes=["Found 2026-11-17 by reading the stock image; reproduced by the user: power on with the left button held, and the host never sees it.",
                              "The link-lost handler (0x23001D64) keeps the remembered buttons; only the full re-init (0x0E072360) clears them.",
                              "send's enqueue masks interrupts up to BASEPRI 0x60, so the resend from the read tick cannot corrupt the queue; a race with the button thread "
                              "can at worst queue a duplicate or a stale byte, which the next tick corrects.",
                              "With click-core it is called from click-core's read-tick hook; without it, it takes that site itself."]),
    "click-irq": dict(title="Clicks from the button interrupt", group="Buttons", status="experimental", family="module", kind="fixed",
                      what="click-core's two-contact modes reported from the button interrupt instead of the read tick. The stock firmware arms GPIOTE edge interrupts "
                           "only on the top (NC) contacts, so a safe press, which needs the bottom (NO) contact closed, always waited for the next read tick (up to 250 us "
                           "at 4 kHz). At the first button interrupt this module takes one GPIOTE channel per fast / safe button from the stock nrfx allocator for its NO "
                           "contact (both edges), and runs the click core from the interrupt when one fires: a safe press is reported at the NO edge. With a fast button, "
                           "TIMER021 times the top contact's hold from its edge (click-irq.fast-us), so a fast press comes exactly that long after the leaf leaves the top "
                           "contact instead of after whole read ticks (300 us instead of 500..750 us at 4 kHz). Releases already came from the NC edge. The read-tick poll "
                           "and its filter stay as the fallback; every decision reads the contact levels, so a lost edge costs only latency.",
                      cost={"GPIOTE interrupt (button edges)": "+~25 instructions before the stock handler (+~20 per fast button whose NC edge it sees)",
                            "NO edge": "one run of the click core (as the stock-edge hook does)", "timed fast press": "one TIMER021 interrupt",
                            "button edge row": "+2 with a fast button", "read, slot, radio": "+0"},
                      options={"click-irq.fast-us": "0..2000 us (default 300): fast mode, how long the top contact must stay open; 0 = no filter (the press at the first opening, from the interrupt)",
                               "click-irq.fast-us.left": "0..2000 us: the same for the left button only (default: click-irq.fast-us)",
                               "click-irq.fast-us.right": "0..2000 us: the same for the right button only (default: click-irq.fast-us)"},
                      replaces=[],
                      notes=["Hardware basis (2026-11-17, stock + probe build): GPIOTE130's interrupt on the radio core is IRQ 105, enabled, priority 0x80; INTENSET5 has the NC channels; "
                             "a click with IRQ 105 masked set its pending bit. IRQ 308 (the line eager-wake and motion-edge hooked) is not connected.",
                             "Needs click-core. With a fast button it times the press on TIMER021 (software ISR entry 41), or on TIMER022 (entry 42) when rlock, probe, pin-poll or motion-edge own TIMER021, so it combines with all of them.",
                             "Code in the extension behind the image (0x0E08C000.., proven executable by spaceprobe); it runs on every GPIOTE interrupt, start-up included.",
                             "Not yet run on a mouse: check clicks in safe and fast mode, sleep and wake, and that the channels it takes are this core's (a click must still work if not)."]),
    "anti-slam": dict(title="Anti-slam: the landing window of the buttons", group="Buttons", status="experimental", family="module", kind="fixed",
                      what="Putting the mouse down hard, or jerking it up, can close a switch with no finger on it. The stock firmware already locks every button out for 28 ms after "
                           "a landing (the lift-off thread; the stock debounce engine ignores edges for that long and looks at the pin again at the end; Speed Click's timer path makes "
                           "the same decisions), but click-core's reports do not go through that engine, so they bypass it. This module makes the window's length an option and, with "
                           "click-core: (1) holds a fast / safe press that starts inside the window: it is reported when the window is over if the contacts still say pressed, and never "
                           "if they are back by then; (2) vetoes a press made while the other button is in the middle of a throw (its NC open, not yet reported pressed): a slam throws "
                           "both plungers at once, a real click almost never does. The veto adds no wait to any other press; a vetoed press is looked at again after anti-slam.pair ms, "
                           "so a real one is delayed, not lost. (3) Optionally (anti-slam.lifted) holds a press while the mouse is lifted. Only a lift that lasted anti-slam.minlift "
                           "arms the window, so lift-flag flutter on the pad does not delay clicks by a whole window; a bounce inside a window re-arms it. Releases of reported presses "
                           "are never held. The landing event is the vendor's own (the lifted flag going from 1 to 0). "
                           "With buttons (plan/23 section 5): one slam window from the sensor's lift state, the same for safe and fast buttons: open from a real lift (one that "
                           "lasted anti-slam.minlift) through the landing to anti-slam.window ms after it; a press is not committed while it is open and is reported when it ends "
                           "if the button is still down by its own mode's rule; releases are never held. anti-slam.pair and anti-slam.lifted are click-core's and refused with buttons.",
                      cost={"window option": "+0 on every path (one immediate)", "with click-core: press change": "+13 instructions in the core (+16 with lifted, +5 without the veto)", "release": "+4 (+2 without the veto)", "unchanged tick": "+0",
                            "lift / landing": "once per lift and per landing in the lift-off thread (off every deadline path): it waits out minlift / the window on its own semaphore",
                            "elsewhere": "+0"},
                      options={"anti-slam.window": "1..255 ms (default 28, the vendor's own landing lockout)",
                               "anti-slam.minlift": "0..255 ms (default 5; with click-core or buttons): a shorter lift is flutter and arms no window; 0 = every lift does",
                               "anti-slam.pair": "0..31 ms (default 5; with click-core, both buttons fast / safe): veto a press made while the other button is in the middle of a throw, look at it again after this long; 0 = no veto (not with buttons)",
                               "anti-slam.lifted": "on | off (default off; with click-core): also hold a press while the mouse is lifted (clicks in the air wait for the landing); with buttons a real lift always holds"},
                      replaces=[],
                      notes=["Alone it only sets the window of the stock lockout (the default 28 ms changes nothing); the new behaviour needs click-core.",
                             "Needs the lifted flag: profile +0x19 (the vendor's lifted press delay, 20 ms by default, not exposed by the panel as far as is known) must not be 0, or the firmware never sees a lift or a landing.",
                             "The flag follows the sensor's Lift_Stat, a threshold on a quality that only halves when lifted (SQUAL about 145 on the pad, 60..72 lifted): landing may be reported "
                             "at or after touch-down; the pair veto does not depend on the flag at all, so it also covers a slam that never trips the lift sensor.",
                             "Pin logger, 2026-11-04: 34 of 40 slam throws moved the other button within 0.5 ms, against 1 of 22 real clicks; slam throws keep NO closed <= 2.5 ms, real clicks >= 43 ms.",
                             "A real press made while the other button is mid-throw (a fast chord) is reported anti-slam.pair ms late; every other press has no added wait.",
                             "With anti-slam.lifted=on a press made in the air waits for the landing plus the window; off by default, so clicks in the air are not delayed.",
                             "Analysis, emulation of the stock lockout and of Speed Click's path, and the hardware test (pin logger): out/analysis/anti_slam.md, work/anti_slam_probe.py.",
                             "Emulation only; not yet run on the mouse. The window (28 ms) and minlift (5 ms) defaults have no slam measurement behind them yet; the pair default (5 ms) rests on the pin-logger traces."]),
    # ---- legacy: the bundled generator (out/stats_patch.py), the main build
    "lock": dict(title="Phase lock (legacy)", group="Timing", status="legacy", family="legacy", kind="live",
                 what="The main build's phase lock: rewrites the read period at a slot end after a frame build, with restore and rescue rules.",
                 cost={"slot end": "+124 per idle slot end with track on (34 before the stock handler), +128 at a frame build"},
                 settings=["lock", "lock-lead"], replaced_by=["plock"]),
    "db": dict(title="Debounce engine and settings area (legacy bundle)", group="Buttons", status="legacy", family="legacy", kind="live",
               what="Four things in one: live debounce overrides (µs codes), µs button timers, live frame-rate presets, and the saved-settings area (also holds the "
                    "legacy lock's lead and on/off).",
               cost={"buttons": "+47 per press edge, +60 per release edge, +22 per release timer", "slot end": "+2..4 through the legacy lock"},
               settings=["debounce", "fps"], replaced_by=["debounce-fixed", "fps-fixed", "store (planned)", "debounce-live (planned)", "us-timers (planned)", "fps-live (planned)"]),
    "track": dict(title="Idle tracking (legacy)", group="Timing", status="legacy", family="legacy", kind="live",
                  what="A second copy of the legacy lock's correction that runs on idle slot ends.",
                  cost={"slot end": "+30 per idle slot end when on"}, settings=["lock-track"], replaced_by=["plock"]),
    "click": dict(title="Two-contact click logic (legacy bundle)", group="Buttons", status="legacy", family="legacy", kind="live",
                  what="Click modes stock / fast / safe and Speed Click handling, plus the live switches for absolute positions, the motion path and set-down smoothing. "
                       "Needs track only because of how the bundle was built, not functionally.",
                  cost={"read tick": "+30 (even in stock click mode)", "buttons": "+100 per press edge", "motion": "+32 (abs, path tests)", "slot end": "+16"},
                  settings=["click-mode", "abs", "path", "set-down-smoothing", "lock-track"],
                  replaced_by=["click-core", "abs", "path", "sds"]),
    "rx": dict(title="Dock screen status (legacy)", group="Dock", status="legacy", family="legacy", kind="fixed",
               what="Sends the mouse's status (lock lead, channel) to the dongle's dock screen. Its code sits in cave space laid out for the legacy builds.",
               cost={"hot path": "+0", "radio": "extra status messages every ~2 s"}, replaced_by=["rx (planned module)"]),
    "abslite": dict(title="Absolute positions, lite (standalone)", group="Motion", status="rejected", family="legacy", kind="fixed",
                    what="Four in-place edits: the stock sums become running totals. Smaller hot path than stock. Pairs only with the dongle's abslite.",
                    cost={"motion": "-5"}, replaced_by=["abs"],
                    notes=["Rejected on feel (towed on a string); cause unknown. Confounded: its dongle (RXABSLITE) also dropped the SOF fix and the servo.",
                           "From the code: per-sample totals queued behind a resend age every later frame by a slot until a slot without a sample; a refused last send waits for the next movement; button frames carry 0, 0; plugging the cable in jumps."]),
}

PLANNED = {
    "click-live": dict(title="Two-contact click modes, live", group="Buttons", what="click-core with the mode switchable on the mouse (`ko1 cfg click-mode`), at the cost of its test."),
    "store": dict(title="Saved settings area", group="Settings", what="The saved block for live settings that must survive power-off; only modules with saved settings need it."),
    "debounce-live": dict(title="Debounce, live", group="Buttons", what="The debounce times changeable on the mouse (`ko1 cfg set debounce`)."),
    "us-timers": dict(title="Microsecond button timers", group="Buttons", what="Sub-millisecond debounce resolution (1 ms floor on hardware)."),
    "fps-live": dict(title="Sensor frame rate, live", group="Sensor", what="Frame-rate presets changeable on the mouse (`ko1 cfg set fps`)."),
    "rx-module": dict(title="Dock screen status (module)", group="Dock", what="The status feed without the legacy layout."),
}

DONGLE = {
    "layout": dict(title="Dock screen layout", group="Screen", status="current", family="dongle", kind="fixed", what="The new layout on the dongle's application core.", cost={"hot path": "+0 (screen core)"}),
    "abs": dict(title="Absolute positions (dongle)", group="Radio", status="current", family="dongle", kind="fixed",
                what="The receiving half of absolute positions: a frame with header bit 3 carries running totals and is turned back into a delta (a lost frame "
                     "then costs no counts). Delta frames (every mouse build without abs: the modules, stock) pass as stock. Pairing: a mouse that sends totals "
                     "NEEDS this; this does not need anything on the mouse. Independent of sof and servo since 2026-11-02: leave it out with a delta-only mouse.",
                cost={"dispatcher (radio thread)": "+15 per delta frame, +37 per totals frame; +0 when left out"},
                notes=["With a module mouse without abs it is pure overhead: build the dongle with sof and servo but without abs (RXSOF / RXSOFSERVO). The mouse's `abs` module needs it.",
                       "The baseline survives a mouse reset (power switch, cable unplugged), so the first totals frame after it hands on new - old baseline unless a step of 16384 resyncs (out/abs_patch.py dongle). Fixed by the dongle feature `relink` (experimental)."]),
    "sof": dict(title="SOF phase fix", group="Radio", status="current", family="dongle", kind="fixed",
                what="The USB interrupt captures the SOF-sync timer itself instead of after the thread hop. Needs nothing else (before 2026-11-02 it was built on abs).",
                cost={"USB interrupt": "+8 per SOF"}),
    "servo": dict(title="Host SOF servo at 4 kHz", group="Radio", status="current", family="dongle", kind="live",
                  what="The stock host-SOF servo enabled at 4 kHz, a live setting (`ko1 cfg rxservo`), on from power-up. Needs sof (it shifts sof's capture); with or without abs.",
                  cost={"USB interrupt": "+18 per SOF (with sof)"}),
    "abslite": dict(title="Absolute positions, lite (dongle)", group="Radio", status="rejected", family="dongle", kind="fixed",
                    what="The receiver side of the mouse's standalone abslite; drops sof and servo.", notes=["Rejected with the mouse's abs lite."]),
    "fine": dict(title="Fine servo (v8 estimator)", group="Radio", status="diagnostic", family="dongle", kind="live",
                 what="On from power-up in its build (adaptive; `ko1 cfg rxservo fine off` until a replug). One gated phase estimator owns the SOF servo at 4 and 8 kHz: 1 us stretches from the estimate, one computed stretch onto the set point when it is "
                      "more than 15 us away, bad samples counted and never acted on; stock's +40 / 200 - d / +50 never run while it is set. State in 32 bytes of RAM at 0x23028000 behind a magic word. "
                      "v9 measures the processing time (evaluation -> endpoint armed, p99.9) and the poll position, and with --adaptive walks the set point toward 125 + poll - p99.9 - 8 us within the rate's ceiling. "
                      "v8 held at 4 and 8 kHz on hardware 2026-11-09; v9 is emulation only (out/analysis/sof_sync_research.md).",
                 cost={"radio interrupt": "103..129 tail instructions per evaluated frame while it is on (v7: 112..116)", "dwc2 thread": "about 50 per mouse report armed (v9)",
                       "USB interrupt": "about 25 per IN transfer complete (v9)", "RAM": "64 bytes at 0x23028000"}),
    "timelog": dict(title="Dongle timing log", group="Radio", status="diagnostic", family="dongle", kind="live", what="A measurement build (`ko1 cfg rxlog`); excludes servo."),
    "relink": dict(title="Forget the abs baseline at link-up", group="Radio", status="experimental", family="dongle", kind="fixed",
                   what="The dongle's abs baseline outlived a mouse reset: the mouse's totals restart at 0, so its first frame handed on new - old baseline (a cursor jump) "
                        "unless a step of 16384 resynced. This clears the baseline's valid byte in the radio interrupt's link-up block (once per link, through the "
                        "veneer RXSERVO and RXFINE already use, told apart by lr), so the first frame of every new link only sets the baseline. A checked variant "
                        "of whichever abs radio core is built, applied before xtal and the clock variant.",
                   cost={"per frame": "+0", "link-up": "~8 instructions once per link"},
                   notes=["Emulation: the real radio interrupt at every rate and servo setting on RXABS, RXABSSOF, RXSERVO, RXSERVOOFF, RXFINE and RXTIMELOG (baseline invalid, "
                          "everything else as the base build leaves it), and the reset scenario on the real dispatcher (16 of 16 trials jumped without it, 0 with it). "
                          "Not yet run on hardware. H: every mouse reset goes through a link loss and a new link on the dongle.",
                          "Deliberately not a timer: with the link up the totals are continuous, and a resync after a pause would drop the first frame's counts."]),
    "coalesce": dict(title="Report coalescing (dongle)", group="Radio", status="experimental", family="dongle", kind="fixed",
                     what="The HID report ring (25 entries) keeps the report on the bus as its oldest entry until the host collects it, and every newer entry waits one "
                          "poll per entry ahead of it; after missed polls the backlog stays as long as the mouse sends one report per poll. This merges a new motion "
                          "report into the newest queued entry (never the one in flight) when the button bits are equal, bytes 6..7 are 0 and the wheel / dx / dy sums "
                          "fit; otherwise the report is queued as stock does. A button edge always keeps its own report. With the host on time (ring depth 0..1) every "
                          "byte equals stock. A checked variant of whichever radio core is built (out/rx_coalesce_patch.py), the stock one too; after relink, before xtal.",
                     cost={"consumer thread": "18..26 instructions per motion report, ~65 on a merge", "interrupts": "+0", "RAM": "none"},
                     notes=["Emulation: the real consumer, ring and IN-complete code against a reference model on random stall / burst traces (counts, button edges, "
                            "the in-flight report kept; equal to stock byte for byte while the host is on time); six mutations caught. A 20-poll stall left stock "
                            "with a standing backlog of 20 reports, this with 1 (out/rx_coalesce_patch.py backlog). Not run on hardware.",
                            "H: how often the host misses polls on the user's machine, and so whether this is ever felt; the timing log (README_rxlog.md) shows the "
                            "queue depth after a missed poll."]),
    "ruler": dict(title="Fine servo ruler on TIMER021 (dongle)", group="Radio", status="experimental", family="dongle", kind="fixed",
                  what="The fine servo's measurement moves to the radio core's own TIMER021: every received frame's ADDRESS is captured in hardware (RADIO "
                       "PUBLISH_ADDRESS re-pointed from stock's dormant DPPI channel 2 to channel 10, TIMER021 CAPTURE[3]), and the USB interrupt keeps the last two "
                       "SOF times on TIMER021 as well. The sample becomes d = arrival + the tracked mean evaluation age - the SOF, at full width: the same meaning "
                       "as before (set points carry over), without the radio interrupt's latency spread. v8's estimator, gates and law are unchanged. A checked "
                       "variant of the RXFINE radio core (out/rx_ruler_patch.py), right after the fine default, before relink.",
                  cost={"SOF interrupt": "+5 instructions", "evaluation (v8 set)": "about 45 instructions instead of 9", "RAM": "20 bytes at 0x23028040"},
                  settings=["rxservo fine"],
                  notes=["Basis (M, 2026-11-13, rxprobe): TIMER021 usable on the dongle, channel 10 routes, ADDRESS captured on TIMER021 with the mouse moving.",
                         "H: the captured ADDRESS is the received frame's, not the ACK's (the ACK's TXEN is written before the evaluation, its ADDRESS comes after "
                         "the ramp-up). An age outside 4..250 us refuses the sample instead of using it; `ko1 cfg rxruler` shows the ages and the rejects.",
                         "Emulation: the real radio interrupt on the ruler image against v8's model fed the same d (3000 random cases, every branch: normal, the "
                         "earlier SOF, refused age, re-arm, lost RAM), the SOF stub, the status command and the chain; ten mutations caught. Not run on hardware.",
                         "Ledger: production (L1); the status command and the age statistics are diagnostic inside production."]),
    "rxprobe": dict(title="Register probe (dongle)", group="Diagnostics", status="experimental", family="dongle", kind="fixed",
                    what="A register peek / poke command on the dongle's radio core, the twin of the mouse's `probe`: read, write, write a byte, two task "
                         "triggers back to back, two captures back to back. `ko1 cfg rxchainprobe` asks the dongle's own questions (plan/17 WP2): is its TIMER021 "
                         "usable, which TIMER020 / RADIO publish words and DPPIC020 channels stock uses, does a free local DPPI channel route, is the DWT cycle "
                         "counter there. Peripheral (0x5xxxxxxx), system control (0xE000Exxx) and DWT (0xE0001xxx) addresses only. A checked variant of "
                         "whichever radio core is built (out/rx_probe_patch.py), the stock one too; after coalesce, before xtal.",
                    cost={"per frame / report": "+0", "group-6 commands": "~6 instructions in front", "RAM": "none"},
                    notes=["Emulation: the real stub against a reference model on random requests (every op, the address guard, alignment, PRIMASK restored), "
                           "every other group-6 command passed on untouched, and the real RXSERVO / RXFINE handlers giving the same replies behind it; "
                           "nine mutations caught. Not run on hardware.",
                           "U: whether the application core forwards all 16 request bytes. The tag is the last byte, so a shortened request shows as a tag "
                           "mismatch, never as a wrong answer. An access the system controller refuses may reset the dongle (the script puts such steps last)."]),
    "chainstat": dict(title="Report chain statistics (dongle)", group="Diagnostics", status="diagnostic", family="dongle", kind="live",
                      what="Where a report's time goes inside the dongle, live: the frame received, the report handed to USB, the endpoint armed, the host's "
                           "collection and every SOF are stamped on TIMER021 (the radio core's local timer; the host measures its rate from the SOF interval), and per stage the dongle keeps a count, mean, min, max and an "
                           "8-bucket histogram: frame spacing, frame -> USB, USB -> armed, armed -> collected (the wait for the host's poll), where in the "
                           "microframe the host collects, the host's interval, frame -> host, and the microframe itself (calibrates the clock). `ko1 chain start` "
                           "turns it on; `ko1 chain live` shows a table per window. The hooks sit at the sites the timing log ran on, chained in front of fine's "
                           "and abs's own stubs there.",
                      cost={"stopped (power-up)": "14..21 instructions per hook", "radio interrupt": "+30..59 per frame while running",
                            "USB interrupt": "+26..57 per SOF, up to +157 per collection while running", "threads": "+26..59 per report while running",
                            "RAM": "312 bytes at 0x23028300"},
                      notes=["Emulation: every hook entered through its real site on the stock, RXSERVO and RXFINE radio cores (3000 events each against a "
                             "byte-exact model; registers, flags and the stack as the code it stands in for leaves them; a chained stub entered with the "
                             "registers its bl gave it), the command; 14 mutations caught. Not run on hardware.",
                             "The clock: TIMER021, started by `ko1 chain start`, so nothing new runs at boot; excludes `ruler`, which owns it. The first "
                             "build used the DWT cycle counter: on the dongle it reads but does not count (hardware, 2026-11-17; very likely debug "
                             "authentication), so every time read 0 while every count was right."]),
    "linkstat": dict(title="Link counters (dongle)", group="Radio", status="experimental", family="dongle", kind="live",
                     what="Link telemetry on the dongle's radio core (plan/19 T2): every received frame per channel of the hop set (good, CRC error, address "
                          "mismatch, RSSI of good frames: mean / best / worst, RSSI of bad ones), per slot phase mod 16 (good, bad, empty slots), hops, slot "
                          "ends and the longest run of empty slots. Read with `ko1 link live` / `ko1 link once` (group 6 cmd 0x75). Wrappers on the radio and "
                          "slot-timer shims' literals, no stock code edited; the per-frame work runs after the stock interrupt has prepared the ACK.",
                     cost={"radio interrupt": "+27 instructions before the stock interrupt (a snapshot), +83 in all per frame", "slot timer": "+30 per slot end",
                           "RAM": "256 bytes at 0x23028080"},
                     notes=["Emulation: the real wrappers against a byte-exact model on random frame / miss / CRC / hop sequences, the stock interrupt replaced by "
                            "a stand-in that scrambles the radio registers; 15 mutations caught; an end-to-end test through the real command stub.",
                            "Hardware (2026-11-16, plan/19 §10/§11): 0.006 % frame errors, RSSI about -40 dBm, 127..278 hops/s from silent slots."]),
    "chanset": dict(title="Link channels by setting (dongle)", group="Radio", status="experimental", family="dongle", kind="live",
                    what="The 5 link channels the dongle sends the mouse at link-up, by setting instead of the pairing-address set (plan/20 H2, §6c). The stock "
                         "generator runs unchanged first; its set is then replaced by the set built in (`ko1 install dongle ... --channels F1,..,F5`) or the "
                         "run-time override (`ko1 link channels set F1,..,F5`, forgotten at every dongle restart (replug, reflash), so a built-in setting always wins after a flash; `clear` goes back), or ONE channel "
                         "(`set 2478`, `--channels 2478`: all five entries the same, so every hop lands on it and the link never switches), or `--channels auto`: "
                         "once at power-up (the link start, before the mouse can connect; ~25 ms) the dongle measures 2402..2480 MHz every 2 MHz (4 passes x 8 "
                         "RSSI samples, radio interrupts masked, the radio's registers restored) and holds the channel whose loudest sample was the quietest, "
                         "away from its search pair; `ko1 link channels scan` shows the band and the pick. In single mode (one channel) the dongle also skips "
                         "stock's silent-slot hop step (miss count, index step, the re-tune of its running receiver) once its radio is tuned to the channel. All only if the dongle finds "
                         "it valid (2402..2480 MHz, more than 2 MHz from the active search pair), else the stock set stays. The mouse takes whatever set the "
                         "connect reply carries, so this is dongle-only; stock hopping (on silence) is unchanged. A new set takes effect at the next link-up "
                         "(mouse off and on). `ko1 link channels` shows the set in use and what happened at the last link-up.",
                    cost={"per frame": "+0", "slot end": "single mode: 30 instructions instead of the hop step; else +13..36 in front of it", "link-up": "~30..210 instructions once per link-up", "power-up (auto)": "~25 ms scan once, before the link starts", "RAM": "16 bytes at 0x23028180, 136 at 0x23028200 (the scan)"},
                    notes=["Emulation: the real generator through the patched entry against the stock image as reference (table, the generator's own side "
                           "effects, r4..r11), random seeds, search pairs, modes and override RAM; the command (read / set / clear / bad op); 10 mutations "
                           "caught; an end-to-end set -> link-up -> clear -> refused test through the real stub. Not run on hardware.",
                           "U: that the application core forwards the request's channel bytes ([7..12)); `ko1 link channels set` reads the override back, so a "
                           "short request shows as a wrong read-back, never as a silent change."]),
    "rxspaceprobe": dict(title="Code space probe (dongle)", group="Diagnostics", status="diagnostic", family="dongle", kind="fixed",
                         what="Marker functions written at 0x0E0C9000 .. 0x0E0DE000 and called by group 6 cmd 0x74 (`ko1 cfg rxspaceprobe`), to prove how far the "
                              "radio core's flash is usable for code. The last radio-core post-pass (its markers end the image).",
                         cost={"per frame / report": "+0", "RAM": "none"},
                         notes=["Hardware (2026-11-15): all five markers written and executed: code usable to at least 0x0E0DE020 (86 KB past the old limit)."]),
    "display": dict(title="Dock display + host API", group="Screen", status="experimental", family="dongle", kind="fixed",
                    what="The dock screen as a host-driven display. The dongle keeps its own watch face; the host can push pictures, text or a host-rendered "
                         "face (`ko1 screen push | text | clock`, or ko1_screen.Display / Canvas from Python), or a SCENE: a small program (ko1_scene JSON -> bytecode: "
                         "animations, images, text, numbers and bars bound to live values, the clock, conditions, host variables) that the dongle itself draws "
                         "at 20 fps with no host, and can SAVE into its own MRAM (two slots, header written last, verified) so it runs from power-up "
                         "(`ko1 screen scene FILE --save`, `preview`, `vars`, `forget`, `mram-test`). The host also reads the dock's live mouse status (battery, "
                         "DPI, polling, link quality, lock lead, channel) plus the engine's state (`ko1 screen status [--loop]`). Each message is one 64-byte "
                         "feature report to the receiver (target 0, group 6, cmd 0x70 PUT / 0x71 STATUS); only changed bytes are sent (a full picture is ~20 "
                         "reports, a minute tick 1..3). In host mode a keepalive returns the screen to the face when the host stops. Radio core "
                         "(out/rx_display_patch.py): a 392-byte relay in front of the group-6 handler, run only in the protocol thread: it copies the message "
                         "into a 512-byte mailbox in the shared IPC memory (0x2F0BFE00, rad->app icbmsg blocks 20..31) and cleans the cache; no interrupt, no "
                         "IPC message, no lock, no wait. Application core (out/display_patch.py --variant display): the engine polls the mailbox every ~5 ms in "
                         "the screen thread. AGENT_TASK_dongle_display.md stage C.",
                    cost={"hot path": "+0 (nothing in any interrupt, the mouse unchanged)", "group-6 commands": "~10 instructions in front",
                          "USB": "one control transfer per message, capped by the host (default 10/s; gate D3 measures it)",
                          "RAM": "radio core none; application core 1 KiB host framebuffer + 32 B at 0x2F010000 (arena)"},
                    notes=["Emulation: the relay on the real radio image (stock and RXSERVO) against a model, 2000 requests (pass-through with registers intact, "
                           "full / no engine / missing tag, cache order, write guard); the engine end to end with the real relay (20 FB_WRITEs with "
                           "backpressure land byte for byte and reach the SPI bytes, keepalive, fill, bad messages, a radio-core restart); the host SDK "
                           "against both (tests/test_screen.py). Not run on hardware.",
                           "Before daily use: the probe (dprobe) must show A = 0 and M = 0 over a day (the engine RAM and the mailbox unused by stock), and "
                           "an e2e / rxlog A/B with `ko1 screen clock` running (gate D3)."]),
    "dprobe": dict(title="Dock display probe", group="Diagnostics", status="diagnostic", family="dongle", kind="fixed",
                   what="A one-off hardware probe for the display engine's open questions, on the dongle's application core only. The dock screen shows four "
                        "counters instead of the layout: A = words that changed in the RAM the engine would use (0x2F010000..0x2F06EFFF, filled with an address "
                        "pattern at start, re-checked 1024 words per frame, a full pass about every 5 s), M = changed words in the planned host mailbox "
                        "(0x2F0BFE00..0x2F0BFFFF, rad->app icbmsg blocks 20..31), P = completed passes, F = a heartbeat (about 1 per second). The image also "
                        "carries an inert 32 KiB tail at 0x0E046000, so the flash and its verify show whether the application image can grow past its page. "
                        "A and M must stay 0 through a normal day. Same hooks as `face` (so the two conflict). AGENT_TASK_dongle_display.md gates A1, A2, C1.",
                   cost={"hot path": "+0 (radio core, mouse and USB unchanged)", "screen core": "1024 RAM words checked per frame (~20 frames/s)"},
                   notes=["Emulation: fill, snapshot, a changed word in each region counted once, the scan wrapping and counting a pass, screen-off path, write "
                          "guard. Not run on hardware."]),
    "face": dict(title="Dock watch face", group="Screen", status="experimental", family="dongle", kind="fixed",
                 what="A display engine on the dongle's application core draws a baked watch face instead of the stock layout: a scrolling animation, the battery "
                      "in large digits with a bar, and the DPI, about 20 frames per second, from the status block the radio core already writes. It runs in the "
                      "screen thread at its stock 1 ms sleep (renders every 50th pass, then sleeps as stock), flushes with the stock blit, and draws nothing while "
                      "the screen sleeps. A checked variant of whichever application core is built (layout or stock; out/display_patch.py), after the screen "
                      "timeout. AGENT_TASK_dongle_display.md (stage A).",
                 cost={"hot path": "+0 (radio core, mouse and USB unchanged)", "screen core": "one frame per 50 passes: ~1 KB over SPI",
                       "RAM": "the stock framebuffer + 4 bytes at 0x2F040000 (unused malloc arena)"},
                 notes=["Emulation: the real lcd_app loop, engine, blit and flush (one k_sleep(32 ticks) per pass, 8 x (3 + 128) SPI bytes = the stock page "
                        "commands + the framebuffer, screen-off path, a 40-case value sweep under a write guard, 2 frames per 100 passes); a tampered image and an "
                        "engine writing outside its RAM are caught. The status is fed through the real stock unpack (block -> state struct -> screen).",
                        "Hardware (2026-11-14): the first build's animation and flush ran on the dongle; its face read the status block directly and showed the "
                        "no-status placeholder (the stock unpack consumes the block's tag). Fixed to read the stock state struct; the fix is not yet seen on the dongle.",
                        "H until gate A2: the counter word at 0x2F040000 is not used by anything else (the arena is initialised but malloc is not linked). "
                        "Gate A3: an rxlog/e2e A/B with the face running before daily use."]),
    "xtal": dict(title="Crystal 16 MHz (dongle)", group="Radio", status="experimental", family="dongle", kind="fixed",
                 what="The radio core's FLL16M (the clock of TIMER130 and of the SOF-sync timer TIMER131 the USB servo measures with) switched from open loop to "
                      "bypass from the crystal, right after the start-up crystal request; the dongle never releases the crystal. Three LRCCONF register writes, "
                      "as the clock driver's own mode switch, without its request record (no dongle RAM is proven free). A checked variant of whichever radio core "
                      "is built (out/xtal_patch.py), the stock one too.",
                 cost={"hot path": "+0", "start-up": "three register writes"},
                 notes=["The mouse's same clock ran ~2000 ppm off and wandered (2026-11-05). On the dongle the servo work (R3: the fine servo never held, levels "
                        "jumping ~9 times a second) measured with this clock: the first thing to re-test with it on."]),
}

BUILDS = {
    "main": dict(profile="ABLODLOCKDBTRACKCLICKRX", status="legacy", what="`ko1 install mouse`: the legacy bundle (fix-a, fix-b, lod, lock, db, track, click, rx). The everyday build until modules replace it."),
    "minimal": dict(profile="ABLODSDS", status="current", what="fix-a, fix-b, lod, sds: nothing on the report path."),
    "dongle-noabs": dict(profile="RXLAYOUT + RXSOFSERVO", status="current", what="The dongle for a mouse without abs (every module build): layout, sof, servo; the dispatcher stays stock."),
    "stock": dict(profile=None, status="current", what="The official firmware (`ko1 install --build stock`)."),
}


def catalog():
    import ko1_features as kf
    import option_specs
    sys.path.insert(0, os.path.join(HERE, "out"))
    try:
        import modbuild
        mod_opts = {n: m.options for n, m in modbuild.MODULES.items()}
        mod_cost = {n: m.cost for n, m in modbuild.MODULES.items()}
        impls = option_specs.impl_specs(modbuild.IMPL_C_DEFAULT, modbuild.IMPL_ASM_DEFAULT)
    except Exception:  # noqa: BLE001  (frozen exe without the generator's assembler: the catalogue still lists everything)
        mod_opts, mod_cost, impls = {}, {}, {}
    out = {"version": CATALOG_VERSION, "option_schema": {"version": option_specs.SCHEMA_VERSION, "min_reader": option_specs.MIN_READER}, "updated": UPDATED, "rules": RULES, "statuses": {
        "current": "use it", "experimental": "use it, not yet confirmed on the mouse", "legacy": "main build / comparison only; use replaced_by",
        "diagnostic": "measurement builds only", "planned": "not built yet; not selectable", "rejected": "tried and rejected; reference only"},
        "devices": {}}
    for dev, table in (("mouse", MOUSE), ("dongle", DONGLE)):
        reg = kf.REGISTRY[dev]
        feats = []
        for fid, e in table.items():
            r = reg[fid]
            f = {"id": fid, **{k: e[k] for k in ("title", "group", "status", "family", "kind", "what")},
                 "selectable": e["status"] in ("current", "experimental"),
                 "in_main_build": r["main"], "needs": list(r.get("needs", ())), "conflicts": list(r.get("conflicts", ())),
                 "cost": e.get("cost", {}), "options": e.get("options", {}), "settings": e.get("settings", []), "commands": e.get("commands", []),
                 "replaces": e.get("replaces", []), "replaced_by": e.get("replaced_by", []), "notes": e.get("notes", [])}
            if dev == "mouse" and fid in mod_opts:
                f["module_cost_declared"] = mod_cost[fid]
            sp = option_specs.specs(dev)
            for k, (m, spec, words) in impls.items():         # `<module>.impl`: an option of every module built from both C and assembly
                if m == fid and dev == "mouse":
                    f["options"] = {**f["options"], k: words}
                    sp[k] = spec
            f["option_specs"] = [dict(sp[k], feature=fid, help=t) for k, t in f["options"].items() if k in sp]
            feats.append(f)
        if dev == "mouse":
            feats += [{"id": pid, **p, "status": "planned", "family": "module", "selectable": False, "kind": "", "needs": [], "conflicts": [],
                       "cost": {}, "options": {}, "settings": [], "commands": [], "replaces": [], "replaced_by": [], "notes": [], "in_main_build": False}
                      for pid, p in PLANNED.items()]
        out["devices"][dev] = {"features": feats}
    # live settings -> the features that provide them
    prov = {}
    for f in out["devices"]["mouse"]["features"]:
        for s in f["settings"]:
            prov.setdefault(s, []).append(f["id"])
    out["settings"] = [{"name": k, "provided_by": v} for k, v in sorted(prov.items())]
    out["builds"] = BUILDS
    out["how_to_build"] = {
        "cli": "ko1 install mouse --mouse-features=fix-a,fix-b,lod,sds,debounce-fixed,plock --mouse-options debounce-fixed.post=6",
        "check_only": "ko1 features build mouse --mouse-features=... --mouse-options ...   (builds and runs every check, never flashes)",
        "features_file": {"mouse": {"features": "fix-a,fix-b,lod,sds,fps-fixed", "options": {"fps-fixed": "13.3k"}}},
        "generator": "out/modbuild.py (modules); out/stats_patch.py (legacy bundle)"}
    return out


def markdown(c):
    L = [f"# hyperdrako features (catalogue v{c['version']}, {c['updated']})", "",
         "Generated by `feature_catalog.py` (`ko1 features catalog`). Machine-readable: FEATURES.json. Do not edit by hand.", "", "## Rules", ""]
    L += [f"* {r}" for r in c["rules"]] + ["", "## Status", ""] + [f"* **{k}**: {v}" for k, v in c["statuses"].items()]
    for dev, d in c["devices"].items():
        L += ["", f"## {dev.capitalize()}", "", "| id | status | kind | title | cost | options / settings | replaced by |", "|---|---|---|---|---|---|---|"]
        for f in d["features"]:
            cost = "; ".join(f"{k}: {v}" for k, v in f["cost"].items())
            os_ = ", ".join(list(f["options"]) + [f"`{s}` (live)" for s in f["settings"]])
            L.append(f"| `{f['id']}` | {f['status']} | {f['kind']} | {f['title']} | {cost} | {os_} | {', '.join(f['replaced_by'])} |")
        L += [""]
        for f in d["features"]:
            L += [f"### `{f['id']}`: {f['title']} ({f['status']})", "", f["what"]]
            if f["needs"] or f["conflicts"]:
                L.append(f"\nNeeds: {', '.join(f['needs']) or 'nothing'}. Conflicts: {', '.join(f['conflicts']) or 'none'}.")
            for k, v in f["options"].items():
                L.append(f"\n* option `{k}`: {v}")
            for n in f["notes"]:
                L.append(f"\n* {n}")
            L.append("")
    L += ["## Live settings and what provides them", "", "| `ko1 cfg` setting | provided by |", "|---|---|"]
    L += [f"| `{s['name']}` | {', '.join(s['provided_by'])} |" for s in c["settings"]]
    L += ["", "## Builds", "", "| name | profile | status | what |", "|---|---|---|---|"]
    L += [f"| {k} | {v['profile'] or '(official)'} | {v['status']} | {v['what']} |" for k, v in c["builds"].items()]
    L += ["", "## How to build", "", "```", c["how_to_build"]["cli"], c["how_to_build"]["check_only"], "```", "",
          "Features file: `" + json.dumps(c["how_to_build"]["features_file"]) + "`", ""]
    return "\n".join(L)


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--md", action="store_true")
    ap.add_argument("--write", action="store_true", help="write FEATURES.json and FEATURES.md next to this file")
    a = ap.parse_args(argv)
    c = catalog()
    import option_specs
    bad = option_specs.check(c)
    if bad:
        sys.exit("option specs out of step with the options:\n  " + "\n  ".join(bad))
    if a.write:
        with open(os.path.join(HERE, "FEATURES.json"), "w") as f:
            json.dump(c, f, indent=1)
            f.write("\n")
        with open(os.path.join(HERE, "FEATURES.md"), "w") as f:
            f.write(markdown(c))
        print("wrote FEATURES.json, FEATURES.md")
    elif a.md:
        print(markdown(c))
    else:
        print(json.dumps(c, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
