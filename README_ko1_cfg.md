# ko1_cfg.py

Unofficial cross-platform (Linux, Windows, macOS) configurator for the CRDRAKO KO-ONE mouse: read and change its settings without the web panel,
over the **8K receiver** (`373e:006b`) or the **USB cable** (`373e:006a`).

Python 3. Talks to `/dev/hidraw*` directly on Linux (no packages); on Windows/macOS it uses `hidapi`
(`pip install hidapi`), via `ko1_hid.py`. The prebuilt `ko1` executable needs no Python (`ko1 cfg <command>` is this tool). It uses the same packets the
CRDRAKO panel sends (reverse-engineered from the panel's JavaScript).

It never sends firmware-update commands. Factory and profile resets are sent only by `reset-settings` /
`reset-profile`, after you type YES. For flashing firmware see
`README_ko1_flash.md`.

## Requirements

* Linux (hidraw), Windows or macOS (`pip install hidapi`), and Python 3 or the prebuilt `ko1` executable.
* Linux: root or a udev rule (`ko1 fw udev-rule` prints one); the examples use `sudo`. Windows/macOS: no root.
* Receiver mode: the mouse must be awake (move it). If both the receiver and the cable are connected, pick one
  with `--via`.

## Quick start

```bash
ko1 cfg list              # which HID interfaces, which is the config interface
ko1 cfg info              # firmware versions, battery, profile, sensor model
ko1 cfg show              # all settings of the active profile

ko1 cfg set polling 8000
ko1 cfg dpi-set 30000     # change the active DPI stage
ko1 cfg get dpi-now       # e.g. "800 DPI (stage 2)"
```

## Commands

| Command | What it does |
|---|---|
| `list` | Show the HID interfaces for the receiver and the wired mouse. |
| `info` | Connection, receiver firmware (receiver only), mouse firmware, battery, profile, sensor model, DPI max. |
| `show` | Print every supported setting for the profile. The left column of each row is the exact name `get` and `set` take (`speed-click`, `lock-lead`, `click-mode`, `set-down-smoothing`, ...). A query the firmware rejects prints `n/a`. |
| `get NAME` | Print one value (names below). |
| `options [NAME]` | List every setting name, whether it is readable (`r`), settable with `set` (`rw`) or set only (`w`), and the values it accepts (the `fps` presets included). Needs no mouse. `options NAME`, or `set NAME` with no value, shows one setting. Settings that have their own command (`dpi`, `dpi-active`, `profile`) show it in brackets. |
| `schema [--json]` | The settings registry: every setting's name, type, range or values, default, whether it is saved on the mouse, and what the firmware must have. `--json` is the form for front ends (`schema_version`, a content `hash`, `settings`). Needs no mouse. `options`, `show` and presets all come from this one table (`registry()` in `ko1_cfg.py`). |
| `dump [FILE]` | The selected profile's settings as one JSON document (the preset format), to a file or the screen. Settings the firmware does not have are left out. |
| `apply PRESET [--dry-run] [--only a,b] [--skip a,b]` | Write a preset (a saved name or a `.json` file) to the selected profile (`--profile N`). Every value is checked first and nothing is written if one is invalid; settings already equal are not written; settings this firmware lacks are skipped and listed. `--dry-run` shows the changes only. |
| `preset save NAME` / `load NAME` / `list` / `show NAME` / `delete NAME` | Named presets, kept as JSON in `$KO1_PRESETS`, else `~/.config/ko1/presets` (`%APPDATA%\\ko1\\presets` on Windows). `load` is `apply` by name. A preset holds one profile's settings: the panel ones (polling, DPI stages and active stage, LOD code, switches, angle tune, sleep, Speed Click) and the hyperdrako ones (debounce, fps, lock, click modes, absolute positions, set-down smoothing, path). Not in it: battery, profile choice, telemetry. |
| `set NAME VALUE` | Change one setting, then read it back and print `OK` or `MISMATCH`. |
| `dpi STAGES...` | Replace the whole DPI stage list, e.g. `dpi 800 1600 3200 6400x3200`. |
| `dpi-set VALUE [--stage N] [--activate]` | Change **one** stage (default: the active one) and leave the others alone. |
| `dpi-active N` | Switch to DPI stage N. |
| `profile [N]` | Show the active profile, or switch to profile N. |
| `reset-settings [--yes]` | Factory reset, the same as the web panel's: every profile and setting back to default, including the hyperdrako settings (build defaults). The mouse saves and restarts. Asks for YES. |
| `reset-profile N [--yes]` | One profile back to factory (DPI stages, polling, LOD, buttons …); other profiles and the global hyperdrako settings stay. Asks for YES. |
| `lod-sweep [START] [STOP] [--step N]` | Interactively step through raw LOD values (`LOD`/`ABLOD` firmware). |
| `lod-poke VALUE` | Write 0..255 straight to the LOD register, not saved (`LOD`/`ABLOD` firmware). |
| `poke PAGE REG VALUE` | Write any sensor register, not saved; a replug undoes it (`LOD`/`ABLOD` firmware). |
| `poke-script SCRIPT [--pages 0C,18] [--dry-run]` | Poke the mode-dependent registers of one perf script (`copy2`, `B`, `C`, `D`) into the running sensor, not saved (`LOD`/`ABLOD` firmware). See [README_lod.md](README_lod.md#why-1-khz--hyper-off-can-feel-better). |
| `link [--seconds S] [--rate HZ] [--all]` | Windows (raw input) and Linux (evdev; run with `sudo`, kernel timestamps): live missed / late / bunched report counts while moving, a host-side view of radio retries. See [README_e2e_polling.md](README_e2e_polling.md#measuring-radio-faults-live). |
| `stats [--interval S] [--seconds S] [--log F.csv] [--once]` | Live on-mouse telemetry: sensor read skips, re-inits, radio ACKs/retries/hops/link drops, radio queue full, scripts applied (`ABLODSTATS` firmware). See [README_stats.md](README_stats.md). |
| `stats-reset` | Zero the telemetry counters between test scenarios; keeps on/off (`ABLODSTATS` firmware). |
| `set NAME VALUE` / `get NAME` for the hyperdrako settings | `ce` is short for `competition` and `set-down` for `set-down-smoothing` in both. The firmware's own settings use the same `set`/`get` as the panel ones. `fps PRESET\|stock` (frame rate; `fps-list` shows the presets); `lock on\|off` and `lock-lead US` (phase lock, 0..252 µs in steps of 4); `debounce PRE POST PLOCK RELOCK` or `debounce stock\|default`, and one at a time `debounce-pre`/`-post`/`-plock`/`-relock MS` (ms 0..100, `stock` or `default`); `stats on\|off` (telemetry counting); `set-down-smoothing stock\|reduced` (click builds: scripts B and C write 0x02 instead of 0x90 to sensor 0x0C:0x4D, the shorter set-down window; saved); `path thread\|direct` (click builds: **direct** makes the read-timer interrupt run the motion callback itself instead of waking its thread, wireless only, saved, `thread` = stock by default; see `out/analysis/mouse_flow.md`). `get panel-debounce` reads the panel's own debounce. **Speed Click and the click modes are coupled:** fast and safe click do not work with Speed Click off, so `set speed-click off` also sets `click-mode stock`, and setting `click-mode` / `click-left` / `click-right` to fast or safe turns Speed Click on; each says so when it changes the other. A preset that asks for the broken combination is refused. Which build has what: [README.md](README.md#what-hyperdrako-changes). |
| older forms | `fps-set`, `fps-status`, `hyperfps-on/-off/-status`, `lock-on/-off/-status/-lead`, `debounce-set/-status/-stock/-default`, `stats-on/-off` still work. |
| `fps-list` | All frame-rate presets with their frame times (ABLODDB / ABLODLOCKDB; ABLODSTATSDB only `stock`/`20k`). See [README_debounce.md](README_debounce.md#frame-rate-abloddb--ablodlockdb). |
| `peek REG` | Read one page-0 sensor register (`LOD`/`ABLOD` firmware). |
| `watch [REG ...] [--interval S] [--count N]` | Live view of sensor registers; press 1–9 to tag steps. SQUAL alone also works on stock firmware. |
| `slamtest [--count N] [--groups slam,air,pad] [--save FILE] [--from FILE]` | Diagnostic build `ABLODLOCKDBPINLOG` only: a guided session, one event per capture. Slams with no finger, then clicks in the air, then clicks on the pad. It prints each capture, which contacts moved, for how long, and whether both buttons moved together. At the end it says whether safe mode, press length or both-buttons-at-once tells a slam from a real click. `--from` reprints the summary of a saved session without a mouse. `out/analysis/anti_slam.md` section 6. |
| `rxlog probe\|start\|stop\|status\|show [--slow N] [--with-sof] [--raw FILE]` | Receiver build `RXTIMELOG` only: the dongle timing log, frame arrival to host collect, against the USB SOF. See [README_rxlog.md](README_rxlog.md). Measurement build; run `probe` first. |
| `rxservo on\|off\|status [--shift US]` | Receiver builds `RXSERVO` (on from power-up, the main build) and `RXSERVOOFF`: switches the host-SOF servo at 4 kHz until the next power-up. See [README_rxservo.md](README_rxservo.md). |
| `syncstat [--seconds S] [--reset]` | Diagnostic build `ABLODLOCKDBTRACKCLICKSYNC[RX]` only (not in the main click build): how often the dongle corrects the mouse's radio slot grid (the stock `0xAA` ACK frames, see `out/analysis/sync_map.md`) in a time window: count, rate, by value (40 / 50 / 100..125 us), last value. Zero in steady state means the stock host-SOF loop is locked. |
| `channels [--seconds S] [--reset]` | Diagnostic build `ABLODLOCKDBTRACKCLICKCHAN[RX]` only: for each entry of the 5-channel hop table the dongle gave the mouse, the slots in a time window that were acked and missed (MHz = 2400 + value), with the % missed; only slots in which a frame was exchanged count. Needs the phase lock on (its default). Move the mouse the way you play while it counts. `--every S` prints one line per interval instead (slots, missed, and the missed slots per entry; a line above 5 % missed is marked as a burst), which shows whether misses come in bursts or evenly. `plan/04-channel-health.md`. |
| `sensor [--reset]` | Diagnostic build `ABLODLOCKDBTRACKCLICKSENS[RX]` only (`ko1 install mouse --build sens`): the sensor trace. `--reset` starts it; lift, slide and land on the surface you want to test; `sensor` then prints, since the reset: frames and the share with motion and lifted, **motion while lifted** (frames and the counts that leaked through), lift-offs and landings, spikes (largest delta in one frame >= 32 / 128 / 512 counts), sensor self-check failures, landing-to-first-motion delays and lift durations (in ms at your polling rate) and the last 8 events with how long ago. Reading takes about two seconds (52 requests). `plan/12-lift-off-and-surfaces.md`. |
| `lod-trace [--values 0x85,0x8f,0x99,0xa3,0xad] [--seconds 10] [--rounds 2]` | Needs the SENS build. For each raw LOD value it sets the value, resets the trace, gives you a 3 s countdown, then you slide on the surface for `--seconds` without lifting (a terminal bell marks the start and the stop, no key to press; `--enter` waits for Enter instead), and counts the lift flags the sensor raised anyway (false lift-offs: per second and per 1000 moving frames). The values come in reverse order on every other round so tiredness does not favour one of them; your original LOD is restored at the end, also after an error. The lift threshold also decides how far the mouse tracks while you lift, so look at both: `plan/12-lift-off-and-surfaces.md`. |
| `latstat [--seconds S] [--reset] [--path thread\|direct]` | Diagnostic build `ABLODLOCKDBTRACKCLICKLAT[RX]` only: where the mouse's software delay goes. Four histograms (10 us bins) of **A** the SPI read and decode in the read-timer interrupt, **B** the semaphore-to-callback thread hop, **C** the motion callback's own work, **T** read tick to callback done; count, mean and p50/p90/p99 each. Use 4 kHz or below. |
| `latpath [thread\|direct]` | The same build: show or set the motion callback path. `thread` is stock; `direct` makes the decode step in the read-timer interrupt call the callback itself (wireless only; falls back to `thread` in wired mode). RAM only: `thread` after every power-up. |
| `setdown [--seconds S]` | Windows: per landing, the time from the sensor's "landed" flag to the first cursor movement (`LOD`/`ABLOD` firmware). |
| `gaps [--seconds S]` | Windows: cursor-stall statistics during lift-and-land. Works with any mouse, so you can compare mice. |

### Settings

| Name | Values | Notes |
|---|---|---|
| `polling` | 125, 250, 500, 1000, 2000, 4000, 8000 | Hz |
| `hyper` | on / off | The panel greys this out at 2000 Hz and above; this tool does not enforce that. |
| `speed-click` | on / off, or two values (`on off`) | The panel's Speed Click: two per-profile flags (group 0 cmd `0x1A`, profile `+0x12`/`+0x13`), one per button slot, most likely left / right (unverified). Each moves that button onto the firmware's alternate button timers. hyperdrako's debounce settings apply either way. |
| `competition` | on / off | |
| `motion-sync`, `angle-snap`, `ripple` | on / off | |
| `dpi-xy` | on / off | Independent X and Y DPI. Needed for `AxB` stages to take effect. |
| `lod` | 0.7, 1, 2 (mm) | The v1.9 firmware only implements these three. Other codes are treated as 1 mm or ignored, so the tool refuses them. |
| `lod-raw` | 0..255 (decimal or hex) | Saved raw value for sensor reg `0x18:0x7A`. Needs the `LOD`/`ABLOD` firmware ([README_lod.md](README_lod.md)). `1`, `2` and `0x87` are the panel presets (1 mm, 2 mm, 0.7 mm). |
| `lod-mm` | 0.5 ... 13.2 (mm, estimate) | Saves the raw value for an *estimated* height: mm = 0.5 + 0.1·t, value `0x80 \| t`. This is a two-point fit from the vendor's 1 mm/2 mm values, not a measurement ([README_lod.md](README_lod.md#estimating-millimetres-data-mined)). `0.7` saves the 0.7 mm preset; 1.2 is refused because it would be the reserved code `0x87`. `get lod-mm` shows the estimate. Needs the `LOD`/`ABLOD` firmware. |
| `angle-tune` | -30 ... 30 | |
| `sleep` | 1 ... 30 (minutes) | |

Read-only extras for `get`: `battery`, `dpi`, `dpi-active`, `dpi-now`, `lod-raw`, `lod-mm`, `debounce`, `profile`.

### DPI rules

* 1 to 5 stages. Each value must be a multiple of 50, from 50 up to the sensor limit (read from the mouse:
  30000 on the PAW3950, 26000 on the sensor model the panel treats as model 1).
* `AxB` sets different X and Y (for example `30000x15000`). Turn on `set dpi-xy on` first.
* `dpi-set` reads the current stages, changes one, writes the full list back and verifies it.
* `dpi-set 30000 --stage 5 --activate` sets stage 5 and switches to it. The stage must already exist; use `dpi`
  to change how many stages there are.

## Options (before the command)

| Option | Meaning |
|---|---|
| `--via auto\|receiver\|wired` | Which connection to use. `auto` picks the receiver if only it is present and stops if both are. |
| `--profile N` | Profile number to read/write (default: the active profile). |
| `--node PATH` | Force a device path (`/dev/hidrawN`, or the path `list` prints on Windows/macOS). |
| `--backend auto\|hidraw\|hidapi` | HID backend; default hidraw on Linux, hidapi elsewhere. |
| `--target N` | Override the target byte (mouse: 2 via receiver, 0 wired). |
| `--delay S` | Seconds between send and read (default `0.02`). |
| `-v` | Print the raw packets and replies. |

Example: `ko1 cfg --via wired --profile 2 show`.

## Behaviour you should know

* Settings are stored by the mouse per profile (the firmware writes them to flash), so they survive power-off.
* Every `set`, `dpi`, `dpi-set`, `dpi-active` and `profile` call validates first (nothing is sent if the value
  is out of range), then writes, then re-reads. The re-read retries a few times because the firmware applies
  settings asynchronously and a read over the radio link can return a stale value. A final mismatch exits with
  code 2.
* Over the receiver, a mouse that is asleep or out of range gives `no valid reply ... move it and retry`.
* With the DPI "downshift" firmware behaviour, what you feel at slow speeds can depend on which mode and DPI
  you set last. See the main README.

## Troubleshooting

| Message | Meaning / fix |
|---|---|
| `permission denied` / `could not open` | Linux: `sudo` or the udev rule. Windows: close the CRDRAKO panel. macOS: grant Input Monitoring. |
| `Both the receiver and the wired mouse are present` | Add `--via receiver` or `--via wired`. |
| `could not pick a unique config interface` | Use `--node` with a path from `list`, and report the output of `ko1 diag` (on Linux also `usbhid-dump -m 373e:006b`). |
| `no valid reply` | Mouse asleep/out of range (receiver), or the cable/receiver isn't the one you think. Try `-v`. |
| a row shows `n/a (...)` in `show`/`info` | The firmware rejected that query; the rest still works. |
| `MISMATCH` | The mouse didn't accept the value (or applied it late). Run `get NAME` again. |

## Protocol reference (for hacking)

Each request is a 64-byte feature report, report ID 0:
`[2]=target [3]=length [4]=group [5]=command [6]=profile [7..]=arguments`. A read uses `command | 0x80`.
A reply starts `0xA1` for OK and echoes group and command at `[4]` and `[5]`; data follows from `[6]`/`[7]`.
Targets: receiver mode mouse = 2 and receiver itself = 0; wired mouse = 0.

| Item | Group | Set cmd | Get cmd | Data |
|---|---|---|---|---|
| polling | 1 | `0x00` | `0x80` | code: 125=8, 250=4, 500=2, 1000=1, 2000=32, 4000=64, 8000=128 |
| DPI stages | 1 | `0x01` | `0x81` | count, then X hi/lo, Y hi/lo per stage (DPI units) |
| active DPI stage | 1 | `0x02` | `0x82` | 1-based stage |
| angle snap / motion sync / ripple | 1 | `0x04` / `0x09` / `0x0A` | `0x84` / `0x89` / `0x8A` | 0 / 1 |
| LOD | 1 | `0x08` | `0x88` | `1`, `2`, or `0x87` for 0.7 mm |
| hyper / competition / dpi-xy | 1 | `0x0B` / `0x13` / `0x0D` | `0x8B` / `0x93` / `0x8D` | 0 / 1 |
| angle tune | 1 | `0x14` | `0x94` | signed byte |
| sleep | 0 | `0x07` | `0x87` | seconds, 16-bit |
| profile id / count | 0 | `0x05` / - | `0x85` / `0x86` | |
| battery / firmware version | 0 | - | `0x83` / `0x81` | |

Not covered: lighting, button bindings, macros, debounce writes, and anything that resets settings.

## Status

Read commands (`get dpi-now`, `get dpi-active`, and the first rows of `show`, including polling) have been run on a
real KO-ONE through the receiver. Write commands have so far been tested against a simulated mouse only (wired and receiver layouts,
with injected busy/error/stale replies), not on hardware. Try a harmless, reversible setting first and check that
the read-back says `OK`.
