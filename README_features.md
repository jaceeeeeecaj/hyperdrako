# Switching patches on and off

When something behaves strangely it is hard to tell which patch causes it. `ko1` can build and flash the mouse or the dongle with **any patch off**, so you can bisect: flash, compare, switch the next one.

```
ko1 features                                        # every patch, what it needs, what the main build has on
ko1 features --mouse-features=-click,-track         # resolve a selection and show the build it gives (no device, nothing written)
ko1 features build mouse --mouse-features=-lod,-rx  # build + the full independent checks; NEVER flashes (writes patched_<NAME>.hex here)
ko1 install mouse --mouse-features=-click,-track    # the same selection when flashing
ko1 install dongle --dongle-features=-servo
ko1 install all --features-file ko1-patches.example.json
```
Use the `=` form (`--mouse-features=-click`): a leading minus would otherwise be read as an option.

## The patches

**Mouse** (`--mouse-features`): `fix-a`, `fix-b` (the DPI downshift fixes), `lod` (lift-off distance control), `lock` (phase lock), `db` (debounce, frame-rate presets, the saved settings area), `track` (idle tracking, needs lock + db), `click` (two-contact click logic and its switches, needs track), `rx` (the status feed for the dock screen, needs lock, db, fix-a, fix-b, lod). The main build has all eight.
**Modules** (not in the main build; `out/modbuild.py`, out/analysis/db_cost_and_live_settings.md). Any subset of `fix-a`, `fix-b`, `lod`, `sds`, `ce-static`, `debounce-fixed`, `fps-fixed`, `plock`, `xtal`, `path`, `abs`, `click-core`, `anti-slam`; none needs another (`anti-slam` only does more than set the stock landing window when `click-core` is also selected: `out/analysis/anti_slam.md`). **The full list of features with their status (current / experimental / legacy / planned), cost, options and live settings is FEATURES.md (FEATURES.json for tools; `ko1 features catalog`).** Each has its own checks and mutations, and the ledger gate holds every one of them to its declared cost:

| module | what | cost on the hot path | options |
|---|---|---|---|
| `sds` | shorter set-down window, immediates in the scripts | +0 | |
| `ce-static` | Competition's sensor tuning without Competition: script B writes script C's values on pages 5 and 9 (14 registers); no frame-rate, downshift or preload change. Leave CE off | +0 | |
| `debounce-fixed` | fixed debounce times; the profile loader stores them, the stock engine runs them (the vendor's lifted delay is kept) | +0 | `debounce-fixed.pre`, `.post`, `.plock`, `.relock`: `stock`, 0..100 ms, post also `panel`. Default pre 0, post panel |
| `fps-fixed` | a fixed frame-rate preset, immediates in the scripts | +0 | `fps-fixed=NAME` (`ko1 cfg fps-list` explains them). Default 20k |
| `plock` | the lean phase lock with a frequency trim (16 MHz read timer); lead and on/off live (`ko1 cfg lock`, `lock-lead`, `plockstat`, `plockref`, `plocktrace`, `plockclk`) | +9 per slot end, the full path once per 65 | `plock.lead`: the lead at power-up, 8..116 us, steps of 4 (default 80) |
| `xtal` | the crystal read clock: FLL16M at 30 ppm from the start-up crystal request to power-down (stock: open loop, ~2000 ppm off on the mouse) | +0 (start-up / power-down only) | |
| `path` | the direct motion path, always on (wireless only) | sample to queue +16, no thread switch | |

Options: `--mouse-options debounce-fixed.post=8,fps-fixed=13.3k`, or `{"mouse": {"features": "lod,debounce-fixed,fps-fixed", "options": {"fps-fixed": "13.3k"}}}` in the features file. A changed option is a reflash: fixed means no setting on the mouse. Modules exclude the old family (lock, db, track, click, rx, abs) until those are split too.
**Dongle** (`--dongle-features`): `layout` (dock screen layout, application core), `abs` (absolute positions), `sof` (SOF phase fix, needs abs), `servo` (the host-SOF servo at 4 kHz, needs sof; `--servo off` builds it switched off from power-up), `fine` (the fine servo, needs servo, off until `ko1 cfg rxservo fine on`, not in the main build; emulation only, `README_rxfine.md`), `timelog` (the timing log, a measurement build; needs sof, excludes servo), `xtal` (the radio core's 16 MHz switched to bypass from the crystal at start-up; a checked variant of whichever radio core is built, the stock one too: `out/xtal_patch.py`). The main build has layout, abs, sof, servo.
Not part of this: the diagnostic mouse builds (`--build lat|chan|sens|sync`), and the settings that are switched at run time with `ko1 cfg` (abs, path, set-down smoothing, click modes, lock lead...). Those are runtime switches, no reflash needed.

## Writing a selection

| form | meaning | example |
|---|---|---|
| `-name`, `+name` | change the main build | `-click,-track` |
| `name,name` | an exact list: everything else is off | `lock,db` |
| `main` / `stock` | the main build / no patches | |

A dependency that is not met is an **error that says what to add or drop** (`'click' needs 'track'. Add it (+track) or switch 'click' off too (-click)`). Switching one patch off must not silently switch others off: that would hide what you are testing. `--resolve` repairs it for you instead and prints what it changed.

## Config file

JSON, same selections; arguments override it. See `ko1-patches.example.json`.
```
{"mouse": {"features": "-click,-track"}, "dongle": {"features": ["layout", "abs"], "servo": "off"}, "clock": 64, "irq_level": 3, "screen_timeout": "10m"}
```
`clock`, `irq_level`, `screen_timeout` and `servo` are the existing `--clock`, `--irq-level`, `--screen-timeout` and `--servo` options, so one file describes a whole firmware setup.

## What is built

* A selection that equals a shipped profile uses that profile's spec unchanged, so the main build is bit-identical to `ko1 install` without options.
* Any other mouse combination is generated by the same generator (`out/stats_patch.py spec`, and `out/rx_link_patch.py spec` for `rx`) and goes through the same verification as a shipped profile (hex and byte checks, emulation of the phase lock, debounce, click logic and the stray-write guard). A combination that cannot be built or fails a check is reported and **nothing is flashed**.
* Dongle: the radio core is a ladder, `abs` inside `sof` inside `servo` inside `fine` (or `timelog` in place of `servo`), and the screen layout is independent. `servo` or `timelog` without `layout` leave the application core stock.
* `--screen-timeout` needs `layout`; this is checked before building. `--clock` works with any dongle selection: with a stock radio core it is the only edit there (one checked byte).

## Cross-device consequences (printed when you select)

* **warning:** the mouse's `click` build has the absolute-position setting **on** by default; if the dongle has no `abs`, run `ko1 cfg set abs off` after flashing, or the totals frames will not be understood. A mismatch like this is a likely source of strange behaviour.
* note: `rx` on the mouse without `layout` on the dongle (or the reverse) is harmless: the screen just has nothing to show.

## Bisecting a regression: a suggested order
1. Try the **run-time switches** first; they need no reflash (`ko1 cfg options` lists them all):
   `ko1 cfg set lock off` (phase lock), `ko1 cfg set lock-track off` (idle tracking), `ko1 cfg set click-mode stock` (stock click handling), `ko1 cfg set abs off`,
   `ko1 cfg set path thread` (the motion callback back in the poll thread), `ko1 cfg set set-down-smoothing stock`.
2. If the symptom stays with all of them off, switch patches off at flash time: `ko1 install all --mouse-features=-click,-track --dongle-features=-servo`, compare with `ko1 e2e compare`; the smaller the difference to stock, the easier it is to see. A flash-time switch removes the code itself, hooks included.
3. Then add patches back one at a time (`+track`, `+click`, ...), or remove them one at a time from the main build, comparing after each. Keep the mouse and dongle selections consistent (the warnings above).

## Going back

```
ko1 install mouse --build stock     # the official firmware, no patches (also: dongle, all); backs up first like any install
ko1 restore mouse|dongle            # flash the newest backup from backups/ (dongle: app + radio as a pair)
ko1 restore dongle --list           # the backups, and whether each is the official firmware
ko1 restore mouse 20261031-091608   # a specific one (stamp, or a file path)
```
`--build stock` cannot be combined with patch options. `restore` takes no new backup (the backup is the source); both ask for YES, and `--dry-run` validates without touching the device.
