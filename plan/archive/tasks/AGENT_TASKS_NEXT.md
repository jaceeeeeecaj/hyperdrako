# Next iteration: request triage and task index

This file maps the user requests collected so far onto what the firmware actually does, and splits the work
into agent tasks. Each task has its own `AGENT_TASK_*.md` with hard rules, stages and gates.

Labels as everywhere in this repo: `V` verified in the binary (address or script), `P` public source,
`H` hypothesis with a falsifying test, `U` unknown.

## Decisions (user, 2026-10-20)

* **The receiver (dongle) is in scope.** The old "receiver firmware is never modified" rule is dropped; coming
  changes will very likely need both ends. Receiver work stays behind a safety gate (below).
* **Stock firmware counts as partially stable.** Stock is not a clean baseline: it may show the same
  glitches, less often or not. Every A/B comparison is about **event rates** (per hour, per battery band),
  not "it happened / it didn't". A fix may target a stock bug as well as one of ours.

## Tasks, in order

| # | Task file | Goal | Depends on |
|---|---|---|---|
| 1 | [AGENT_TASK_stability.md](AGENT_TASK_stability.md) | Find what goes wrong near full battery: crash, hang, reset or link drop; mouse or receiver; stock or ours | — (the soak logger can start at once) |
| 2 | [plan/archive/tasks/AGENT_TASK_test_framework.md](plan/archive/tasks/AGENT_TASK_test_framework.md) | One emulation harness for mouse and receiver images, scenario simulation (battery 100 → 99 %, interrupt injection, two-ended link), differential fuzzing, `ko1 selftest` | — (task 1 uses its first pieces) |
| 3 | [plan/archive/tasks/AGENT_TASK_dongle_telemetry.md](plan/archive/tasks/AGENT_TASK_dongle_telemetry.md) (existing) | Receiver map, **flashing and recovery path**, receiver counters. Flash tooling done; on hardware: dump identical to stock, `RXCANARY` flashed and booted (2026-10-20). Safety gate met except recovery from a crashing Cpurad image (U) — `out/dongle_stats_report.md` | — (inputs are in `official-firmware/`) |
| 4 | [plan/archive/tasks/AGENT_TASK_spdt_click.md](plan/archive/tasks/AGENT_TASK_spdt_click.md) | Two-contact click modes (fast, safe) if the switches' second contact is wired; µs debounce timers in hardware | 2 |
| 5 | [plan/archive/tasks/AGENT_TASK_lock_v2.md](plan/archive/tasks/AGENT_TASK_lock_v2.md) | Lock that keeps tracking while idle, dynamic lead; measure hop and retry effects | 2 |
| 6 | [plan/archive/tasks/AGENT_TASK_link_rates.md](plan/archive/tasks/AGENT_TASK_link_rates.md) | Receiver radio rate independent of the mouse (8 kHz slots for clicks with 4 kHz motion), sensor/receiver SPI clock, packet/CRC/ACK sizing per rate, receiver latency | 3 (gate G2) |
| 7 | [plan/archive/tasks/AGENT_TASK_wireless_link.md](plan/archive/tasks/AGENT_TASK_wireless_link.md) | Channel scan at boot and in idle, blacklist with staggered re-scans, strategies `static` / `good-random` / `predictive`, hops that never cost a slot | 3 (gate G2), 5 (measurements) |
| 8 | [plan/archive/tasks/AGENT_TASK_framesync.md](plan/archive/tasks/AGENT_TASK_framesync.md) | What Motion Sync does to the sensor's frames; measure frame slips; full framesync if possible | 5 |
| 9 | [plan/archive/tasks/AGENT_TASK_dongle_screen.md](plan/archive/tasks/AGENT_TASK_dongle_screen.md) | Receiver app-core (`Cpuapp`) map: the dock's screen and button; idle auto-sleep plus remapping the dock button to a screen on/off toggle | 3 (gate G2) |
| 10 | [plan/archive/tasks/AGENT_TASK_rx_display_layout.md](plan/archive/tasks/AGENT_TASK_rx_display_layout.md) | Dock screen layout: drop the CRDRAKO line, MOTION SYNC → PHASE LOCK, CE MODE → channel/quality (mouse + screen-core builds, no Cpurad change); receiver build verifier like the mouse's | 9 |
| 11 | [plan/archive/tasks/AGENT_TASK_rx_abs_correctness.md](plan/archive/tasks/AGENT_TASK_rx_abs_correctness.md) | Absolute positions correct end to end: the request (ARC 0, decimated ACKs, coalescing, 50 ms resync) checked against the code; `relink` (dongle baseline forgotten at link-up) and `coalesce` (new motion report merged into the newest queued HID report) built | 3 (gate G2) |
| 12 | [AGENT_TASK_dongle_display.md](AGENT_TASK_dongle_display.md) | Dock display engine: baked scenes (animation, watch face, widgets bound to live metrics) on the Cpuapp; later a capped host API. **No hot-path or main-interrupt change or load** | 3 (gate G2), 9, 10 |

* **Tasks 1–3 first.** Until the instability is explained, every new feature is tested on a link that may
  glitch for unrelated reasons.
* **Task 3 comes before any receiver change.** It proves how the receiver is flashed and recovered.
* Tasks 4–8 follow the user's own order from "easier to implement" to "might fry your shit" (section F). The
  stages that need no receiver change can start as soon as tasks 1–2 allow; receiver stages wait for task 3.
* **Task 9** only touches the receiver's app core (`Cpuapp`: screen, button), not the radio core task 3 maps.
  Its Stage 1 (static mapping) can run now; its Stage 3 (patch) waits on task 3's G2 same as everything else
  receiver-side — a broken app-core image still needs a proven recovery path before it's worth the risk.

## Project rules every task inherits

* The agent never opens a device. The human flashes and tests everything.
* Stock files are never modified. Patches are same-size edit specs, applied by `out/apply_patch.py`, checked in
  Unicorn emulation before release.
* Hex files are not distributed. Users build them with `ko1 patch`. Each build's SHA-256 goes into
  `out/SHA256SUMS` and the README's pick-a-build table.
* **Receiver safety gate.** No functional receiver patch is flashed before all of these hold:
  * the receiver's flash, verify and **recovery from a bad image** are shown (task 3, gate G2)
  * the stock receiver has been backed up with `dump`
  * a canary (1-byte change in dead data) has been flashed and verified on the user's receiver

  A broken receiver takes the whole wireless link down, and the user may not have a second one.
* **Mouse and receiver builds are versioned as a pair** once both change. A build that needs a matching
  receiver must refuse to change behaviour, or fall back to stock behaviour, when talking to a stock receiver,
  and the reverse.
* Tools are persistent: analysis scripts go to `work/`, shipped checkers and specs to `out/`, results and
  reports to `out/` (or `work/logs/` for hardware logs), tests to `tests/`. No one-off code that is thrown
  away after a run. Every new tool gets a line in this index or its task's report.

## Request triage

### A. Instability around 90–100 % battery ("brown-outs")

* **What the user sees:** glitches and short outages while the battery is between about 100 % and 90 %.
  "Brown-out" is the user's word; it may be a crash, a hang, a reset or a link drop. Stock is partially
  stable too.
* **What it could be:**

  | Event | How it shows |
  |---|---|
  | mouse crash → reboot (fault or Zephyr fatal error) | mouse uptime and stats counters restart from zero; live-only settings back to defaults |
  | mouse watchdog reset | as above, different reset reason |
  | mouse hang without reset | cursor freezes; counters stop moving |
  | link drop | dongle loses its battery %; mouse counters keep going; `hops`/`no_ack` jump |
  | receiver crash or reset | the receiver re-enumerates on USB (host sees disconnect/reconnect); mouse counters keep going |
  | real undervoltage | mouse reset with a power reason; unlikely at the cell's highest voltage |

* **Leads (H):** near full is the cell's *highest* voltage, so timing is a better lead than voltage:
  * the cable → wireless switch just after unplugging
  * the battery thread's first level changes (100 → 99 → 100 flapping at a step boundary), if a level change
    triggers anything heavy (settings save, radio packet, script replay)
  * the receiver's handling of battery reports or of the link right after the switch
  * our patches (LOCK in the radio interrupt, frame-rate stubs, debounce code): no link to battery level is
    known, and stock is not clean either, so only event rates can tell
* **Task:** 1.

### B. Wireless: hopping, ACKs, "always out of sync"

| User claim | Finding |
|---|---|
| Hops interrupt the link; that is the 2× rate spikes on graphs | **Plausible (mechanism V).** The mouse hops after 4 slots in a row without an exchange, idle slots included (`README_stats.md`: `hops`). Lost slots around a hop let packets queue, then arrive bunched; a polling graph shows that as a spike. To confirm: `hops` counter against the `bunched` intervals from `ko1 cfg link` (`README_e2e_polling.md`). → tasks 5, 7 |
| No proper ACKs, retries not in time | **Mostly not on the mouse side (V).** The mouse counts ACKed frames (`acked`) and resends in the next slot with no give-up (`no_ack`). Measured misses 0.1–1.3 % of sends. The receiver's side (when it ACKs, what it does with duplicates and late frames) is **U** → tasks 3, 6, 7 |
| "Always out of sync", bad 4 kHz graphs without lock lead | **True, but it is read-to-slot drift, not ACKs (V).** That is what LOCK fixes (`README_latency.md`, stage 4). |
| Re-sync constantly, between transmissions and in idle | **Valid gap (V).** LOCK retimes only after a motion frame was built. While still, reads drift again; the first report after a pause has a random phase until the next retime. → task 5 |
| 8 kHz can retry with rejection but cannot ACK back | **U** for this firmware. 8 kHz uses its own 115/125 µs scheme (`0x0E06C240`) and LOCK leaves it alone. → task 6 |
| Razer: sensor timed internally to the MCU; only MCU → dongle → PC needs syncing | The receiver is already locked to USB frames, and the mouse radio follows it. The open link is sensor → MCU. Our equivalent is Motion Sync plus LOCK, **if** Motion Sync ties frames to reads (U). → tasks 5, 8 |
| KO-ONE should do flat 4 kHz once timers are synced | Reachable target. Mouse side: LOCK covers 4 kHz. The remaining spikes are hops and retries, which need both ends. → tasks 5, 6, 7 |
| Selectable channel-hopping strategy | Needs matching mouse **and** receiver changes (both ends must agree on the next channel). Now in scope, behind the receiver safety gate. → task 7 |

### C. Clicks

| User request | Finding |
|---|---|
| Sub-tick, interrupt-based clicks | **Edges already are (V)**; debounce timers are not → task 4, stage 5. Details (`out/analysis/button_path.md`): buttons are GPIO edge interrupts, no scan. With press debounce 0 the press is reported at the edge and queued for the next radio slot. The 32 µs ticks only time the debounce timers. The real wait is the slot (≤ 250 µs at 4 kHz). |
| Speed Click fast: report the press when the leaf leaves the top (resting) contact | Needs the switch's normally-closed contact on a GPIO. **H:** the pin-read function `0x0E068664` indexes a 10-entry pin table (`0x0E085B8C`); five buttons plus two wheel signals is 7, so left/right NC contacts could explain the rest. Speed Click also moves buttons to alternate timer handlers (`0x0E06869A …`). → task 4 |
| Speed Click safe: leaf must leave the top contact *and* reach the bottom one | Same hardware condition. A two-contact latch in the edge interrupt is bounce-proof with 0 debounce and needs no timers, which also avoids the sub-ms timer hitches seen on hardware. → task 4 |

### D. Framesync (sensor frames locked to an integer multiple of the report rate)

* Nominal integer ratios already exist with fixed presets (for example `20k` = 5 frames per 4 kHz report,
  `16k` = 4).
* Without a real lock, the sensor's own clock slips one frame every `frame / (report × clock error)` reports.
* No register for frame phase, sync input or frame counter is known. Motion Sync (page `0x0D` reg `0x48`) is the
  only candidate (U).
* The 6999 DPI script switch is harmless with a fixed preset (frame hooks on all four scripts, V), but every
  script replay may restart the sensor's frame timing (H).
* → task 8

### E. Testing framework

* **What exists:** per-patch Unicorn checkers (`out/stats_patch.py check`, `out/verify_patch.py`,
  `out/lod_patch.py`), `tests/test_ko1.py` with `tests/fake_hid.py`, about 30 analysis scripts in `work/`.
* **Gaps:**
  * emulator setup is duplicated per checker
  * mouse image only; nothing loads the receiver images
  * nothing models kernel timers or threads (the sub-ms timer hitch was invisible)
  * handlers are only run in isolation, never interleaved
  * there is no hardware soak tooling
* → task 2

### F. The user's list, from "easier to implement" to "might fry your shit"

The user's own order. Each item, what it means in firmware, and where it lives.

| # | Request | In firmware | Where | Risk |
|---|---|---|---|---|
| 1 | SPDT safe (leaf must leave the top contact and reach the bottom) vs speed/fast (leaf only has to leave the top contact) | A two-contact latch in the button edge interrupt; only possible if the normally-closed contact is on a GPIO (H: the 10-entry pin table hints at it) | task 4, stages 1–4 | low (mouse only; settings keep `stock`) |
| 2 | Sub-tick interrupt clicks; "the MCU has a 1 µs timer, double check" | **Checked:** edges are already interrupts (V); the debounce timers are 32 µs kernel ticks with a 1 ms floor after the sub-ms hitches; a 1 µs timer exists (V: report timer `0x5F9A2000`). What is left: debounce deadlines on a free hardware timer | task 4, stage 5 | low–medium (needs a proven-free timer) |
| 3 | Receiver at 4 or 8 kHz independent of the mouse, for fast clicks without running the mouse at 8 kHz | Radio slots at 8 kHz on both ends, motion and sensor reads at 4 kHz; clicks wait ≤ 125 µs instead of ≤ 250 µs. Not receiver-only: slot length is tied to polling on both ends (V), so it is a matched pair | task 6 | medium (both ends; battery cost) |
| 4 | Receiver SPI at 16 MHz if wired, else 8 | The SPI that matters for latency is the mouse's sensor SPI (V: 8 MHz); 16 MHz only within the PAW3950's datasheet maximum (U). The receiver has an `SPI_Prepare_Thread` in its v1.07 thread list: dead shared code or a real device, to be found out | task 6 | low (a few µs gain); out-of-spec SPI is not allowed |
| 5 | Dynamic lock lead, re-sync in transmission and retransmission down times; sync sensor → MCU → receiver → USB | Idle-tracking lock plus a lead that follows the measured read → queue time. Each link of the chain has an owner (table in task 5): Motion Sync for sensor → MCU, the lock for MCU → slot, the radio for slot → receiver, the receiver for receiver → USB | tasks 5, 8 (+ checks in 6, 7) | medium |
| 6 | Channel scan at boot and in idle; scanning and hopping never delay data | Listen-only channel measurement in idle slots on both ends; retune in the inter-slot gap. The link simulation asserts no data frame is ever delayed | task 7 | high (both ends; the link) |
| 7 | Blacklist the worst channels at boot, prefer healthy ones, staggered re-scan of bad ones | A shared quality table and blacklist with randomised re-scan timers; both ends agree on the list version | task 7 | high |
| 8 | Selectable strategy: static channel chosen in PowerShell from a quality table | `ko1 cfg channels` (table from both ends) and `set link-hop static` + `set link-channel N`; the fallback when that channel goes bad is a design choice for the user | task 7 | high |
| 9 | Dynamic hopping: pseudo-random over known-good channels (for example best 16); predictive jump to a known-good channel on a missed ACK | `good-random` and `predictive`; both ends compute the same next channel; the cost of jumping on a miss that was noise is measured in simulation | task 7 | high |
| 10 | Packet size per polling rate: CRC, payload, ACK size | Per-rate frame and ACK profiles; CRC never shorter than a stated phantom-click bound | task 6 | high (both ends; a wrong CRC choice means phantom clicks) |

"Might fry your shit" in practice: the hardware itself is not at risk from any of these as scoped (no
out-of-spec SPI, no extra TX power, no new channels). What *can* break is the link: a bad receiver build takes
the wireless down until the receiver is reflashed. That is why the receiver safety gate comes first and every
both-ends feature keeps a stock fallback.

## Still open for the user

* When a glitch happens, what does it look like: cursor freeze, the receiver losing the battery %, a USB
  disconnect sound, a full reconnect? Does it come soon after unplugging the charger? (Task 1 will log it
  either way.)
