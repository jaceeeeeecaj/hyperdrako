# Debounce task: gate report

Task: `plan/archive/tasks/AGENT_TASK_click_debounce.md`. Builds: ABLODDB, ABLODLOCKDB, ABLODSTATSDB (v01.09.02.05).

## G1: map complete

**PASS.** See `out/analysis/button_path.md`.

* **Button path:** edge-driven (GPIOTE plus port SENSE), one state machine per button: edge handler
  `0x23000E10`, timer handler `0x23000F3C`.
* **Timings:** four values (`AA96[1..4]`), read only through four getters.
* **Panel debounce:** sets only the press defer (cmd `0x08` → profile `+7`), so the current algorithm delays
  every press (V).
* **Free space:** RAM and cave space proven unused.

**Correction to the task's premise:** no new state machine is needed. The firmware's own engine already
supports eager press and deferred release; the patch only overrides its timings. That is a smaller change than
the task planned, and it touches no GPIO or interrupt code.

## G2: model and traces

**PASS.**

* **Model:** `out/debounce_patch.py: model()`.
* **Traces:**
  * clean click
  * press bounce
  * chatter while holding
  * release bounce
  * release bounce followed by a glitch press
  * double clicks 40/60/80 ms apart
  * spam clicking at 18 Hz
  * 8 ms tap
  * 2 s drag with chatter
* **Defaults (pre 0, post 5):** every trace gives the expected click count, with press latency 0.
* **Design:**
  * **Hook:** the four getter bodies.
  * **RAM:** block offsets 125/126/127/177.
  * **Command:** GET `0x96`, length 3: `0xC0..0xC3` set, `0xC8` query.

## G3: emulation

**PASS** for all three builds (`ko1 patch …` prints PASS for `verify_patch`, the LOD check and `stats_patch`):

* **Model match on stock:** the model equals the **stock** firmware's own output on every trace, at three stock
  timing sets.
* **Stock mode:** with the patch in stock mode, the output is identical to stock.
* **New settings:** at 8 setting combinations, the real handlers match the model, timestamps included.
* **Getters:** 252 getter cases; registers other than `r0`/`r3` are preserved and the stack stays balanced.
* **Command:** length-3 set/query/unknown-action tests pass, and length-3 requests on non-DB images get the stock
  reply.
* **Safety:** the stray-write guard is clean, the reference scan is clean and the dispatch table is unchanged.
* **Lock and stats builds:** all earlier checks still pass, and ABLODLOCK/ABLODSTATS regenerate byte-identical
  (the shared code was refactored).
* **Assembler:** absolute call targets are verified after assembly. This found a real Keystone mis-encoding in an
  early ABLODSTATSDB build, now prevented with wide branches.
* **Timing cost:** about 25 instructions per getter call, which is a few per button edge or timer expiry and
  never in the radio or sensor path.

## G4: reproducibility

**PASS.**

* **Regenerate:** `python out/stats_patch.py spec <stock> --features db|lock,db|stats,lock,db`, then
  `ko1 patch <PROFILE>`.
* **Checksums and tests:** the hexes and specs are in `out/SHA256SUMS`, and `tests/test_ko1.py` reproduces all
  three and runs the debounce check.

## G5: open questions

These are listed in `button_path.md`:

* **stock values of profile `+8..+0xA`:** `ko1 cfg debounce-status` on the mouse.
* **GPIOTE re-arm path after a lockout:** stock behaviour, unchanged by the patch; test on the mouse.
* **reschedule vs schedule:** affects only a bounce at the exact expiry instant.

**Not tested: on a mouse.**

## Addendum: persistent settings and hyper-fps

* **Storage:** debounce, hyper-fps and (ABLODDB / ABLODLOCKDB) the phase lock's on/off and lead now live in the 6
  free bytes after the CRC of the saved settings image (`out/analysis/settings_store.md`).
* **Saving:** sets call the firmware's own save scheduler.
* **Round trip, checked in emulation of the stock code:** the save routine writes the bytes to flash and the boot
  loader restores them. A bad CRC falls back to the factory image, so the tail is 0 (build defaults).
* **Hyper-fps:** scripts B and `copy2` write script C's `06:53/6D/6E` when it is on and exactly their stock sequence
  when it is off.
