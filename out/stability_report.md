# Stability report (AGENT_TASK_stability.md)

Tracks the gates in `AGENT_TASK_stability.md` section 5. Updated as each stage lands.

| Gate | Status |
|---|---|
| G1 | **Passed.** `ko1_soak.py` (wired into `ko1.py` as `ko1 soak`) and its tests in `tests/test_ko1.py` (`test_soak_*`) pass against the simulated device. The A/B protocol is written into `README_stats.md` ("Soak logging and the A/B protocol"). |
| G2 | **Partly passed (2026-10-21).** Battery path mapped and replayed (`work/scenarios/battery_replay.py`, `out/analysis/battery_path.md`): H1, H2 refuted; H7 (report builder not re-entrant, 8-byte out-of-bounds write in a 3-instruction window) confirmed in emulation; H3 (transport switch) not replayed yet. No cause for the glitches found. |
| G3 | Not started: crash-capture build. |
| G4 | Not started: battery override debug command. |
| G5 | Not started: depends on G2-G4 and real soak logs from the human. |

## G1: soak logger

* **Tool:** `ko1_soak.py` -- `ko1 soak run|summary|compare`. Polls battery %, charge flag, active profile,
  and (if the build has them) the `stats` counters and phase-lock status, every `--interval` seconds, over
  the mouse's existing link (wired or 8K receiver). Read-only: the same queries `ko1 cfg stats` / `lock-status`
  already send; never the bootloader.
* **Detects**, each logged as an event with a start/end timestamp in `<stem>.json`:
  * `reboot` -- an ABLODSTATS monotonic counter dropped to well under half its last reading, or a live-only
    switch (stats on/off, phase-lock on/off + lead) came back to its power-up default unasked. Labelled H in
    the README: a counter wrap could in theory look the same, but not across several independent counters at
    once inside one run.
  * `link_drop` -- a poll got no reply while the receiver's HID node was still enumerated.
  * `receiver_reset` -- the receiver's HID node disappeared from the bus and came back (wired: a cable pull).
* **Output:** `<stem>.csv` (one row per tick: every `STATS_FIELDS` counter plus battery/profile/lock) and
  `<stem>.json` (the event list), under `work/logs/<date>_<build>_<label>`.
* **Analysis:** `ko1 soak summary STEM...` (events/hour by kind, 5%-battery-band breakdown, gap-duration
  histogram) and `ko1 soak compare --a STEM... --b STEM...` (pooled rate per kind with a 95% Poisson CI,
  Byar's approximation, plus an exact two-sided p-value from a conditional-binomial rate-ratio test --
  dependency-free, no scipy). Stock is not a clean baseline, so every comparison is rate-against-rate with a
  stated confidence, never "it happened / it didn't".
* **Tests** (`tests/test_ko1.py`): `test_soak_detect_reboot` (counter-drop, switch-reset and lock-reset cases,
  plus the "must not fire" cases: climbing counters, already-on lock), `test_soak_node_and_link_trackers`
  (receiver_reset / link_drop event boundaries including a still-open event at the end of a run),
  `test_soak_run_logs_reboot_and_link_drop` (a full `run_soak()` loop against a scripted fake mouse: a
  replayed 2-tick link drop and a replayed reboot, checked end to end through to `summary`/`compare`), and
  `test_soak_statistics_helpers` (the Poisson CI and rate-comparison p-value math, battery banding, the gap
  histogram).
* **Not yet run on a mouse.** Next: the human runs the test plan in `README_stats.md` ("Soak logging and the
  A/B protocol") and sends back `work/logs/` files for G2-G5.

### Pending from the human (not blocking G2)

* Charge to 100%, unplug, `ko1 soak run 0 --label discharge1 --build <flashed profile>`, use normally down to
  ~85%, Ctrl+C, `ko1 soak summary` the result. Repeat on stock/`AB` for a baseline, then `ko1 soak compare`.
  If a glitch is felt live, note the wall-clock time and what it looked like (freeze / dongle % gone /
  reconnect sound) so it can be cross-checked against what the logger caught.
* This is tracked here (and in `plan/archive/tasks/AGENT_TASKS_NEXT.md`, "Still open for the user") as an open item, not a
  blocker: G2 (battery/transport path mapping) is pure static analysis and emulation and does not need
  hardware or these logs. G5 (naming the actual cause) does need them.
