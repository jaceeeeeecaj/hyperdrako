# On-mouse telemetry (ABLODSTATS build)

`ABLODSTATS` is the AB + LOD firmware plus counters that the mouse keeps at the spots the end-to-end analysis
([README_e2e_polling.md](README_e2e_polling.md)) flagged: sensor reads, the sensor health check, re-inits, the
radio queue, the radio link (ACKs, retries, channel hops, link drops) and which sensor setup is active.
`ko1 cfg stats` reads them while you use the mouse, `ko1 cfg stats-reset` zeroes them between test scenarios,
and `ko1 cfg set stats on` / `set stats off` switch counting on and off.

**Counting is off after every power-up.** In that state each hook only checks the switch and runs the original
code, so a freshly flashed mouse behaves like ABLOD plus a few instructions per hook. That makes the first flash
its own canary: use it for a while with counting off, then turn it on.

Status: built and checked in emulation only. **Not yet run on a mouse.** Flash it the same way as ABLOD, and
keep the stock or ABLOD hex at hand to flash back.

## Build and flash

```
.\ko1 patch ABLODSTATS 54H_mouse_Cpurad_App_v01.09.02.05.hex
.\ko1 fw flash patched_ABLODSTATS.hex --dry-run
.\ko1 fw flash patched_ABLODSTATS.hex
```

`ko1 patch` runs three independent checks: `verify_patch` (bytes, instructions, sensor-script write logs),
`lod_patch check` (all 256 LOD codes) and `stats_patch check` (below). The published result is
`out/patched_ABLODSTATS.hex`, SHA-256 `b586de313c2dc56d1ec1f579237168cc16f996a68abd66d11e70ac29e3b1bd4c`
(spec `out/patch_spec_ABLODSTATS.json`).

## Use

```
.\ko1 cfg set stats on                      # start counting (off after every power-up)
.\ko1 cfg stats-reset                       # start a scenario from zero (keeps on/off)
.\ko1 cfg stats                             # one line of deltas per second, Ctrl+C for the total
.\ko1 cfg stats --log ce_on.csv             # same, plus a CSV row per second
.\ko1 cfg stats --once                      # raw counters since power-up / last reset, and on/off
.\ko1 cfg set stats off                     # stop counting; hooks only pass through
```

Example workflow: `set stats on`, `stats-reset`, play or move for a minute in setting A, then read the totals with
`stats --once`. `stats-reset`, setting B, and so on. Each read is 8 short requests over the radio, so for the
cleanest radio numbers read once at the end (`--once`) instead of live, or use `--interval 5`.

## Counters

| Counter | Counted where | What it means |
|---|---|---|
| `ticks` | every report-timer tick (`ops+0x40`) | sensor read opportunities; ticks/s should equal the polling rate |
| `not_ready` | tick, sensor marked not ready / SPI busy / recovering | ticks with no read for that reason |
| `health_skip` | tick, status check failed | reads skipped because the last status bytes were not the expected ones |
| `health_trip` | tick, the 4th failure | the firmware stops and posts the re-check (message 10) |
| `last_bad_status` | value, not a counter | last failed check: low byte = status byte 1 (Observation), high byte = 1 if byte 0 bit 5 was clear |
| `reads_started` / `read_start_fail` | burst start (`0x0E06BF3C`) | 6-byte motion reads started / refused |
| `spi_ok` / `spi_bad` | SPI end (`ops+0x44`) | completed transfers handed to decode |
| `reinit` | message-10 handler | full sensor re-inits (each one re-runs the mode script; with CE that is the 3200 DPI / 20 ms step) |
| `samples` / `samples_motion` | motion callback | decoded readings / readings with the motion flag |
| `tx_queued` / `tx_full` | motion send (`0x0E0706B6`) | motion packets put in the 8-deep radio queue / refused because it was full (the motion is merged into the next packet) |
| `script_B`, `script_C`, `script_D`, `script_copy2` | perf dispatch | how often each sensor setup was applied |
| `slot_ends` | radio timer ISR, slot-end event (`0x23002D10` runs) | radio slots while the radio is active (2 per report at 1 kHz and 2 kHz) |
| `tx_attempts` | slot end leaves state 4 | frames scheduled for sending, including retransmissions and keep-alives |
| `acked` | slot end in state 8 right after a send | frames the receiver acknowledged |
| `no_ack` | slot end still in state 6/4 while connected | sends without an ACK; each one is retransmitted in the next slot (there is no give-up) |
| `idle_slots` | slot end in state 8, nothing sent | slots with nothing to send |
| `hops` | channel index (`0x2300A95C`) changed in the slot | channel hops; the firmware hops after 4 slots in a row without an exchange (misses and idle slots both count) |
| `max_miss_run` | value | longest run of `no_ack` in a row since reset |
| `link_lost` / `link_up` | connected flag (`0x2300B20F`) changed | link drops and re-connects |
| `link_quality` | value, copied each radio ISR | the firmware's own link-quality figure (`0x2300B395`), meaning not decoded |

| `ph_count`, `ph_sum_us`, `ph_max_us`, `ph_bin0..7` | radio timer ISR, when a new frame is built | how far the report timer (sensor read) is into its tick at that moment: the age of the newest reading when it leaves. `stats` shows `read->frame avg/max`; bins are 128 µs wide. See [README_latency.md](README_latency.md). |
| `ph_period_us` | value | report timer period (1000 at 1 kHz, 500 at 2 kHz) |
| `lock` / `lock_adj` / `lock_skip` | radio timer ISR | phase lock on/off (on at power-up) and lead; read retimings done; skipped (timer capture did not land, or lead too large) |
| `lock_rescue` | radio timer ISR | times the read timer was found past its compare value and restarted (a missed compare would stop sensor reads). Should stay 0. |

Counters are 32-bit, start at 0 at power-up, and wrap. `stats` shows per-interval deltas, so wrap is handled.
The radio counters come from the radio timer ISR and see the slot state before and after the firmware's slot-end
handler. They describe the mouse's view: a lost ACK and a lost frame both show as `no_ack`.

## How it is built (for review)

* **Code space:** the bodies of sensor scripts `copy1` and `copy3`. They run only for perf modes 3 and 1, which
  no Hyper, CE, polling or action-table path requests ([README_performance_ce_hyper_modes_analysis.md](README_performance_ce_hyper_modes_analysis.md)).
  The patch also points modes 1 and 3 in the dispatch table, and the two old call sites, at the dispatcher's exit.
  A stray request for them now does nothing. 420 of 808 and 408 of 812 bytes are used.
* **RAM:** entries 8–23 of radio TX queue 2 (`0x2300B7A8..0x2300B866`, 191 bytes: 32 counter words, 12 phase words, lock settings and counts). `0x2300B867` is the first byte of radio TX queue 3 and must never be written; `stats_patch.py check` hooks every RAM write made by the patch code and fails on anything outside this block, the stack and the reply packet. That queue is created with capacity 8 and
  every access goes through head/tail indices below 8, so those bytes are never touched. They are in `.bss`,
  so they are zero at boot.
* **Hooks:** each wrapper checks the on/off switch, counts, then runs the original function with the original
  arguments:
  * two pointers in the sensor ops table
  * the two motion-callback pointers
  * the radio timer ISR pointer (`0x0E072590`, used by the flash ISR stub `0x0E072574`)
  * seven `bl` sites

  Every counter has a single writer context (timer ISR, SPI ISR, radio timer ISR, sensor thread or worker), so
  increments do not race each other. A reset from the config thread can lose an increment that happens at the
  same instant.
* **Radio timing cost:** the radio wrapper runs from flash in front of the RAM-resident ISR.
  * Counting off: 12 extra instructions.
  * Counting on: 27 instructions before the firmware's slot-end handler runs, and up to 77 after it.

  The slot-end handler is triggered 10 µs before the slot boundary, and the instructions in front of it take
  well under 1 µs, but this is the hook to watch on hardware: if the link misbehaves only with counting on, turn
  it off and report it.
* **Read/reset/switch:** the hidden GET group 1 cmd `0x96`. Length 1 (what `watch`/`peek` and the stock firmware
  use) behaves exactly as before. Length 2 takes `[7]`:
  * page 0..11: returns 16 counter bytes
  * `0xFC` / `0xFB`: phase lock on / off (on at power-up); `0xFA`: lock query (3-byte reply: on, lead);
    `0x80..0xBF`: lock lead = (value − 0x80) × 4 µs (see [README_latency.md](README_latency.md))
  * `0xFF`: zeroes the counters (the switch is kept)
  * `0xFE`: counting on
  * `0xFD`: counting off
* **`stats_patch.py check`** emulates, on stock and patched images:
  * every combination of the per-tick gating state, with counting on and off (768 cases). The calls made and all
    RAM outside the counter block must be identical, and each counter must move as expected (or not at all
    when off).
  * the decode op with good and bad transfers
  * the send, re-init, script and motion-callback wrappers
  * the radio wrapper: 1536 combinations of event pending, radio active, slot state before/after, connection
    changes and hops, with counting on and off. The original ISR must run exactly once with the same argument.
  * GET `0x96` in stock form and for every page, plus reset (which must zero the counters, keep the switch and
    touch nothing else) and on/off
  * the dispatch table
  * a scan proving nothing else points or branches into the reused space

## Not in this build

* **Counters in the dongle** (bad CRC, duplicates, USB queue): see `AGENT_TASK_dongle_telemetry.md`. It needs
  the v1.09 dongle files and a proven flash and recovery path first.
* **Meaning of `link_quality`:** the value is copied as is; how the firmware computes it is not decoded.

## Soak logging and the A/B protocol (`ko1 soak`)

`AGENT_TASK_stability.md` tracks glitches and short outages the user sees near full battery (about
100%-90%). Stock is **not** a clean baseline here -- it may show the same events, just less often -- so
every comparison between builds is about **event rate**, never "it happened / it didn't". `ko1 soak` is the
host-side tool for that: it runs for hours unattended and logs what it can see without opening the mouse.

```
.\ko1 soak run 0 --label discharge1 --build ABLODLOCKDB --interval 5    # 0 = until Ctrl+C
.\ko1 soak summary work\logs\2026-10-20_ABLODLOCKDB_discharge1
.\ko1 soak compare --a work\logs\..._stock_*        --b work\logs\..._ABLODLOCKDB_*
```

Every `--interval` seconds it reads battery % and charge flag, active profile, and -- if the flashed build
has them -- the `stats` counters and phase-lock status (`README_stats.md` above), all through the existing
read-only queries (never the bootloader). One row goes to `<stem>.csv`; detected events go to `<stem>.json`:

| Event | How it is told apart from everything else |
|---|---|
| `reboot` | An ABLODSTATS counter that only goes up (`ticks`, `slot_ends`, `samples`, `reads_started`, `tx_attempts`) came back much smaller than its last reading, or the `stats`/phase-lock on-off switch went back to its power-up default (counting off, lock on with the default lead) without `ko1 soak` asking for it. Labelled **H**: a 32-bit counter wrapping could in principle look the same, but that needs billions of events on every one of those counters at once, which a few-kHz link will not do inside one soak run. |
| `link_drop` | A poll got no reply at all, from a receiver that is still on the USB bus. The mouse being asleep or out of range is normal and expected sometimes; only the **rate** across builds says whether this is a bug (`AGENT_TASKS_NEXT.md`, request B). |
| `receiver_reset` | The receiver's HID node disappeared from the bus and came back -- the host-visible sign of a receiver crash or reset (wired runs: a cable unplug instead). |

`ko1 soak summary` reports, per log, events/hour by kind, events broken down by 5%-wide battery band, and a
gap-duration histogram for `link_drop` / `receiver_reset`. `ko1 soak compare --a ... --b ...` pools each
group's logs and adds, per kind: count, rate/hour with a 95% Poisson confidence interval (Byar's
approximation), and an exact two-sided p-value for "A and B have the same rate" (a conditional binomial /
E-test on the pooled counts -- no extra dependency). Run the same total hours on each build before trusting a
difference; one clean run proves nothing when stock itself is not clean.

**Test plan for the human** (also listed in `AGENT_TASK_stability.md`):
1. Charge to 100%, unplug, start `ko1 soak run 0 --label discharge1 --build <name>`.
2. Let it run down to about 85% under normal use (or a scripted mouse-move load).
3. Repeat with the same profile/settings on stock (or `AB`), `ABLODLOCKDB`, and later the crash-capture build,
   aiming for similar total hours per build.
4. After a glitch, note what it looked like (freeze, dongle % gone, reconnect sound) -- `ko1 soak` logs the
   event independently, so the two can be cross-checked.
5. Send the `work/logs/` files; `ko1 soak compare` turns them into a rate comparison.

Status: built and tested against the simulated device (`tests/test_ko1.py`, `fake_hid.py`). **Not yet run on
a mouse.** It never writes to the mouse beyond the read-only queries above, and never touches the bootloader.
