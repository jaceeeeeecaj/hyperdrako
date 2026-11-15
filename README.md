# hyperdrako

Custom firmware builds and tools for the **CRDRAKO KO-ONE** (PixArt PAW3950 sensor, Nordic nRF54H20, mouse
firmware v01.09.02.05). Every build is the official firmware with small, in-place patches, checked in an emulator
against the stock code before release. A flasher and a configurator (Windows, Linux, macOS) let you do everything
without the web panel.

Unofficial and unaffiliated with CRDRAKO, WLmouse, PixArt or Nordic. Flashing firmware can brick a device and may
void your warranty. You do this at your own risk. The current builds do not modify the receiver (dongle) firmware.

**Version:** `./ko1 version` (the number is in `VERSION`, SemVer; what changed is in `CHANGELOG.md`; the rules are in `ko1_version.py`).
Between releases it adds the git commit (`0.1.0+g5c798c0`, `.dirty` with uncommitted changes); put it in bug reports.


## Guided update (`ko1 install`)

One command updates the mouse, the dongle or both with the main builds (mouse `ABLODLOCKDBTRACKCLICKRX`, dongle `RXSERVO`); there is nothing to pick:

```
ko1 install            # asks: mouse, dongle or both
ko1 install mouse
ko1 install dongle
ko1 install all        # mouse first, then the dongle; stops at the first problem
ko1 install all --dry-run   # fetch, build and check everything, touch no device
ko1 install mouse --mouse-features=-click,-track   # switch ANY patch off (also --dongle-features, --features-file): README_features.md
ko1 features catalog                               # every feature: current / experimental / legacy / planned, cost, options, settings (FEATURES.md, FEATURES.json)
```

For each device it fetches the official firmware if it is missing (SHA-256 checked), builds and checks the patch, reads the device's version (read only), then asks for `YES`, backs up what is on the device into `backups/<device>-<time>` (and says whether the backup is identical to the official firmware), flashes and verifies. The pointer is dead while the mouse is in the bootloader; keep a keyboard handy. `--yes` skips the question, `--no-backup` skips the backup, `--screen-timeout off|90|10m|2h` sets how long the dock screen stays on after the last dock button press (dongle only; default and stock 5 minutes; `off` = it never sleeps by itself, the CE button still sleeps it; built into the dongle's app image with a few checked edits, so install again to change it), `--build NAME` installs a diagnostic mouse build instead (`ko1 install --list-builds`: `chan`, `sync`, `lat`, `pinlog`, `radiolog`; each is a measuring tool, `ko1 install mouse` puts the main build back), `--clock 128|256|320` builds the chosen global clock (the chip's fabric, MRAM and fast peripherals; stock 64 MHz, experimental, see [plan/11](plan/11-power-and-clocks.md)) into the firmware being installed (one checked byte per image; to change it, install again), `--skip-tests` builds without the independent checks (no unicorn / capstone / keystone needed; the files are then not verified, though the flash still verifies what it wrote against the file) and prints a warning. The builds `install` uses are `MAIN_MOUSE` and `MAIN_DONGLE` at the top of the install section of `ko1.py`.

## Contents

- [What hyperdrako changes](#what-hyperdrako-changes)
- [Pick a build](#pick-a-build)
  - [Before you start](#before-you-start)
  - [Quick start per build](#quick-start-per-build):
    [ABLODLOCKDBTRACKCLICKRX](#what-hyperdrako-changes) (recommended) ·
    [ABLODDB](#abloddb-quick-start) ·
    [ABLODSTATSDB](#ablodstatsdb-quick-start) ·
    [ABLODSTATS](#ablodstats-quick-start) ·
    [ABLODLOCK](#ablodlock-quick-start) ·
    [ABLOD](#ablod-quick-start) ·
    [AB](#ab-quick-start)
- [Quick configure](#quick-configure)
  - [Recommended config](#recommended-config)
  - [See what is set](#see-what-is-set)
  - [Panel settings](#panel-settings)
  - [Click debounce](#click-debounce-db-builds-saved)
  - [Frame rate](#frame-rate-db-builds-saved)
  - [Phase lock](#phase-lock-lock-builds)
  - [Measuring](#measuring)
- [Saved settings](#saved-settings)
- [If something goes wrong](#if-something-goes-wrong)
- [What has been tested on a mouse](#what-has-been-tested-on-a-mouse)
- [Requirements and other platforms](#requirements-and-other-platforms)
- [Manual steps (any OS)](#manual-steps-any-os)
  - [The downshift patch](#the-downshift-patch)
- [How it works and how it is checked](#how-it-works-and-how-it-is-checked)
- [Documentation](#documentation)
- [Credits](#credits)

## What hyperdrako changes

| Feature | What it does | Details |
|---|---|---|
| **No DPI downshift** (A, B) | Stock firmware caps the sensor at 4000 or 7500 DPI during slow movement, so slow aim feels stuck, then jumps. The patch removes the cap in all six sensor setups. | [What the downshift patch does](#the-downshift-patch) |
| **Any lift-off distance** (LOD) | Any raw LOD code, saved per profile; the panel's 1 mm / 2 mm presets can be rebuilt; sensor register poke/peek for research. | [README_lod.md](README_lod.md) |
| **Phase lock** (LOCK) | Times each sensor read to land just before the radio frame that sends it, instead of drifting against the receiver's clock. On your mouse at 2 and 4 kHz, the reading a frame carries is about 86 µs old on average (lead 80 µs); with a 64 µs lead it was 117 µs at 2 kHz. | [README_latency.md](README_latency.md) |
| **Click debounce** (DB) | The stock "debounce" delays every click. hyperdrako reports the click at first contact and debounces **after** it, so chatter and accidental double clicks are filtered without input delay. Four timings, adjustable. | [README_debounce.md](README_debounce.md) |
| **Frame rate** (DB) | Stock Hyper lets the sensor's frame rate float between about 13.3k and 20k fps. Pick a fixed rate from 4k to 20k fps, or a variable range, for every mode. Saved. ABLODSTATSDB has only 20k on/off. | [README_debounce.md](README_debounce.md#frame-rate-abloddb--ablodlockdb) |
| **Saved settings** (DB) | Debounce, frame rate and the lock's on/off and lead are saved on the mouse like panel settings. | [Saved settings](#saved-settings) |
| **On-mouse telemetry** (STATS) | Counters for sensor reads, health checks, re-inits, radio ACKs/retries/hops, link drops and read-to-radio timing, read live. | [README_stats.md](README_stats.md) |

Tools: `ko1 fw` (dump, verify, flash), `ko1 cfg` (all settings, plus the commands above), `ko1 cfg link`
(host-side report timing) and `ko1 patch` (build and check any profile).

## Pick a build

The hex files are not distributed: you build the one you pick yourself, from the official image, with
`ko1 patch`. It applies the patches, runs every emulation check, and produces a file that must be byte-identical
to the maintainer's build (compare the hash). Pick a build, do the [one-time preparation](#before-you-start),
then open that build's quick start below: build, flash and configure, nothing else.

| Build | Contents | Quick start | Expected SHA-256 (start) |
|---|---|---|---|
| **ABLODLOCKDBTRACKCLICKRX** | **Recommended (mouse).** Everything saved on the mouse: downshift fix, LOD, phase lock with idle tracking, click modes, debounce, frame-rate presets (including `13.3k-b`), Speed Click on by default after a factory reset, set-down smoothing, direct motion path, absolute positions, dock status feed. `ABLODLOCKDBTRACKCLICK` is the same without the dock feed. See [README_click.md](README_click.md) and [README_ko1_cfg.md](README_ko1_cfg.md) | `ko1 patch ABLODLOCKDBTRACKCLICKRX …` | `4a3ea3ad…` (non-RX `5bf708fa…`) |
| *plock + path (experimental; on the mouse since 2026-11-02, corrections far above the drift rate; since 2026-11-05 a frequency lock (16 MHz read timer, learned period trim), `ko1 cfg plockref entry|measure`: out/analysis/lean_lock.md)* | `ABLODSDSPLOCKPATH`: ABLODSDS (downshift fix, LOD, shorter set-down window) plus the lean phase lock (idle tracking included, +9 instructions per radio slot end against +124 in the recommended build) and the direct motion path, all always on. No click modes, debounce presets, abs or dock feed; lock lead live only. `ABLODSDSPLOCK` is the same without the direct path. An A/B candidate against the recommended build: [out/analysis/lean_lock.md](out/analysis/lean_lock.md) | `ko1 install mouse --mouse-features=fix-a,fix-b,lod,sds,plock,path` | `1613b23a…` (no path `ccc066c7…`) |
| *Diagnostic builds* | `ABLODLOCKDBPINLOG` (button pins), `ABLODLOCKDBRADIOLOG` (radio slots), `ABLODLOCKDBTRACKCLICKSYNC[RX]` (sync counter), `ABLODLOCKDBTRACKCLICKLAT[RX]` (software-delay histograms), `ABLODLOCKDBTRACKCLICKCHAN[RX]` (sends and unacked sends per hop-list channel, `ko1 cfg channels`). Kept as files; the test suite no longer re-checks them | see their READMEs | `70f8cc56…`, `36ca6502…`, `6c4b5707…`, `848f2851…`, `1a7f36bc…` |
| *Archived* | `ABLODDB`, `ABLODLOCKDB`, `ABLODLOCKDBRX`, `ABLODLOCKDBTRACK`, `ABLODLOCKDBTRACKRX` (superseded by the click builds) were moved to `out/archive/` and are no longer built or tested; their quick-start sections below are historical | | |
| ABLODSTATSDB | ABLODLOCKDB + telemetry, for measuring. Lock settings are live only (no code room to save them) | [ABLODSTATSDB](#ablodstatsdb-quick-start) | `a97f349e…` |
| ABLODSTATS | ABLODLOCK + telemetry | [ABLODSTATS](#ablodstats-quick-start) | `b586de31…` |
| ABLODLOCK | ABLOD + phase lock (live settings) | [ABLODLOCK](#ablodlock-quick-start) | `d7df8776…` |
| ABLOD | AB + any LOD and sensor research tools. The safe fallback build | [ABLOD](#ablod-quick-start) | `4bfe6664…` |
| AB | Downshift fix only | [AB](#ab-quick-start) | `412601a8…` |

* **Hashes:** the full values are in `out\SHA256SUMS`. If your build's hash differs, do not flash it.
* **The downshift patch alone:** `B` is the smallest change, `A` the documented fix. `A`'s possible side effect
  is 1-count jitter at rest above about 7000 DPI.

### Before you start

Once, whatever build you pick (Windows; other systems: [Manual steps](#manual-steps-any-os)).

Mouse on its **USB cable**, plugged straight into the PC. The CRDRAKO web panel and other mouse software
**closed**. A keyboard within reach: the pointer is dead while the mouse is in its bootloader. Extract the
project to a short path such as `C:\hyperdrako`, open PowerShell there, then:

```powershell
.\ko1 diag             # first run sets up a private Python in .ko1-env\ with the build tools (no admin, no PATH change)
.\ko1 fw info          # firmware 1.9.2.5 = the connection works
.\ko1 fw dump --like official-firmware\54H_mouse_Cpurad_App_v01.09.02.05.hex -o backup.hex
```

On a stock mouse, `backup.hex` is byte-identical to the official image. That proves the tool talks to your mouse
correctly. If they differ, do not flash. Switching builds later needs only that build's quick start.

### Quick start per build

#### ABLODLOCKDB quick start

*Recommended.*

**1. Build** (from the official image shipped in `official-firmware\`):

```powershell
.\ko1 patch ABLODLOCKDB official-firmware\54H_mouse_Cpurad_App_v01.09.02.05.hex -o patched_ABLODLOCKDB.hex   # every check must print PASS
Get-FileHash patched_ABLODLOCKDB.hex   # must match the SHA-256 in the table above
```

**2. Flash** (cable):

```powershell
.\ko1 fw flash patched_ABLODLOCKDB.hex --dry-run
.\ko1 fw flash patched_ABLODLOCKDB.hex      # answer y, then type YES; do not unplug while it runs
.\ko1 fw verify patched_ABLODLOCKDB.hex
```

Unplug the cable and use the mouse over the receiver for a few minutes.

**3. Configure** (receiver or cable):

```powershell
.\ko1 cfg set polling 4000
.\ko1 cfg set ce off
.\ko1 cfg set lod-mm 1.5
.\ko1 cfg set fps 14k       # fixed 13.8k
.\ko1 cfg set lock on
.\ko1 cfg set lock-lead 96
.\ko1 cfg set debounce 0 1.5 0 10
.\ko1 cfg set speed-click on
.\ko1 cfg show
```

This is the [maintainer's recommended config](#recommended-config). Everything is saved on the mouse, so you set it once. Tuning: [click debounce](#click-debounce-db-builds-saved), [phase lock lead](#phase-lock-lock-builds).


#### ABLODDB quick start

*No phase lock.*

**1. Build** (from the official image shipped in `official-firmware\`):

```powershell
.\ko1 patch ABLODDB official-firmware\54H_mouse_Cpurad_App_v01.09.02.05.hex -o patched_ABLODDB.hex   # every check must print PASS
Get-FileHash patched_ABLODDB.hex   # must match the SHA-256 in the table above
```

**2. Flash** (cable):

```powershell
.\ko1 fw flash patched_ABLODDB.hex --dry-run
.\ko1 fw flash patched_ABLODDB.hex      # answer y, then type YES; do not unplug while it runs
.\ko1 fw verify patched_ABLODDB.hex
```

Unplug the cable and use the mouse over the receiver for a few minutes.

**3. Configure** (receiver or cable):

```powershell
.\ko1 cfg set polling 4000
.\ko1 cfg set ce off
.\ko1 cfg set lod-mm 1.5
.\ko1 cfg set fps 14k       # fixed 13.8k
.\ko1 cfg set debounce 0 1.5 0 10
.\ko1 cfg set speed-click on
.\ko1 cfg show
```

Debounce and the frame rate are saved on the mouse. Tuning: [click debounce](#click-debounce-db-builds-saved).


#### ABLODSTATSDB quick start

*Measuring.*

**1. Build** (from the official image shipped in `official-firmware\`):

```powershell
.\ko1 patch ABLODSTATSDB official-firmware\54H_mouse_Cpurad_App_v01.09.02.05.hex -o patched_ABLODSTATSDB.hex   # every check must print PASS
Get-FileHash patched_ABLODSTATSDB.hex   # must match the SHA-256 in the table above
```

**2. Flash** (cable):

```powershell
.\ko1 fw flash patched_ABLODSTATSDB.hex --dry-run
.\ko1 fw flash patched_ABLODSTATSDB.hex      # answer y, then type YES; do not unplug while it runs
.\ko1 fw verify patched_ABLODSTATSDB.hex
```

Unplug the cable and use the mouse over the receiver for a few minutes.

**3. Configure** (receiver or cable):

```powershell
.\ko1 cfg set ce off
.\ko1 cfg set lod-mm 1.5
.\ko1 cfg set fps 20k
.\ko1 cfg set debounce 0 2 0 10
.\ko1 cfg show
.\ko1 cfg set stats on; .\ko1 cfg stats-reset
.\ko1 cfg stats --once      # after some play
```

Debounce and the frame rate (this build: `stock` or `20k` only) are saved. The lock starts on with lead 80 µs at every power-up; `set lock-lead` / `set lock off` last until power-off. What the counters mean: [README_stats.md](README_stats.md).


#### ABLODSTATS quick start

**1. Build** (from the official image shipped in `official-firmware\`):

```powershell
.\ko1 patch ABLODSTATS official-firmware\54H_mouse_Cpurad_App_v01.09.02.05.hex -o patched_ABLODSTATS.hex   # every check must print PASS
Get-FileHash patched_ABLODSTATS.hex   # must match the SHA-256 in the table above
```

**2. Flash** (cable):

```powershell
.\ko1 fw flash patched_ABLODSTATS.hex --dry-run
.\ko1 fw flash patched_ABLODSTATS.hex      # answer y, then type YES; do not unplug while it runs
.\ko1 fw verify patched_ABLODSTATS.hex
```

Unplug the cable and use the mouse over the receiver for a few minutes.

**3. Configure** (receiver or cable):

```powershell
.\ko1 cfg set ce off
.\ko1 cfg set lod-mm 1.5
.\ko1 cfg get lock
.\ko1 cfg set stats on; .\ko1 cfg stats-reset
.\ko1 cfg stats --once      # after some play
```

Lock settings are live only (on, 80 µs at every power-up). No debounce or frame-rate control in this build.


#### ABLODLOCK quick start

**1. Build** (from the official image shipped in `official-firmware\`):

```powershell
.\ko1 patch ABLODLOCK official-firmware\54H_mouse_Cpurad_App_v01.09.02.05.hex -o patched_ABLODLOCK.hex   # every check must print PASS
Get-FileHash patched_ABLODLOCK.hex   # must match the SHA-256 in the table above
```

**2. Flash** (cable):

```powershell
.\ko1 fw flash patched_ABLODLOCK.hex --dry-run
.\ko1 fw flash patched_ABLODLOCK.hex      # answer y, then type YES; do not unplug while it runs
.\ko1 fw verify patched_ABLODLOCK.hex
```

Unplug the cable and use the mouse over the receiver for a few minutes.

**3. Configure** (receiver or cable):

```powershell
.\ko1 cfg set ce off
.\ko1 cfg set lod-mm 1.5
.\ko1 cfg get lock          # on, lead 80 us
.\ko1 cfg show
```

Lock settings are live only (on, 80 µs at every power-up). No debounce or frame-rate control in this build.


#### ABLOD quick start

*Fallback.*

**1. Build** (from the official image shipped in `official-firmware\`):

```powershell
.\ko1 patch ABLOD official-firmware\54H_mouse_Cpurad_App_v01.09.02.05.hex -o patched_ABLOD.hex   # every check must print PASS
Get-FileHash patched_ABLOD.hex   # must match the SHA-256 in the table above
```

**2. Flash** (cable):

```powershell
.\ko1 fw flash patched_ABLOD.hex --dry-run
.\ko1 fw flash patched_ABLOD.hex      # answer y, then type YES; do not unplug while it runs
.\ko1 fw verify patched_ABLOD.hex
```

Unplug the cable and use the mouse over the receiver for a few minutes.

**3. Configure** (receiver or cable):

```powershell
.\ko1 cfg set ce off
.\ko1 cfg set lod-mm 1.5
.\ko1 cfg show
```

Also the build to go back to if a newer one misbehaves. LOD details and sensor tools: [README_lod.md](README_lod.md).


#### AB quick start

*Downshift fix only.*

**1. Build** (from the official image shipped in `official-firmware\`):

```powershell
.\ko1 patch AB official-firmware\54H_mouse_Cpurad_App_v01.09.02.05.hex -o patched_AB.hex   # every check must print PASS
Get-FileHash patched_AB.hex   # must match the SHA-256 in the table above
```

**2. Flash** (cable):

```powershell
.\ko1 fw flash patched_AB.hex --dry-run
.\ko1 fw flash patched_AB.hex      # answer y, then type YES; do not unplug while it runs
.\ko1 fw verify patched_AB.hex
```

Unplug the cable and use the mouse over the receiver for a few minutes.

**3. Configure** (receiver or cable):

```powershell
.\ko1 cfg set ce off
.\ko1 cfg show
```

No custom commands. To check the fix: set X/Y DPI to 2000 / 30000 and draw a slow 45° line; it must keep its angle at slow and fast speeds ([details](#the-downshift-patch)).


## Quick configure

Reference for every setting; the [per-build quick starts](#quick-start-per-build) already cover the essentials.
`ko1 cfg` changes settings over the receiver or the cable, without the web panel. Every write is read back and
reported as `OK` or `MISMATCH`.

### Recommended config

> [!tip] Maintainer's recommendation
> **Build:** ABLODLOCKDB ([quick start](#ablodlockdb-quick-start))
>
> | Setting | Value | Command |
> |---|---|---|
> | Polling rate | **4000 Hz** | `.\ko1 cfg set polling 4000` |
> | CE (Competition) | **off** | `.\ko1 cfg set ce off` (`ce` = `competition`) |
> | Frame rate | **`14k`** (fixed, really 13.8k fps). Maintainer's pad: Artisan Type-83 | `.\ko1 cfg set fps 14k` |
> | Phase lock | **on, lead 96 µs** | `.\ko1 cfg set lock on` then `.\ko1 cfg set lock-lead 96` |
> | Lift-off distance | **~1.5 mm** (raw `0x8A`, an estimate) | `.\ko1 cfg set lod-mm 1.5` |
> | Click debounce | **pre 0, post 1.5, plock 0, relock 10** (still being tuned) | `.\ko1 cfg set debounce 0 1.5 0 10` |
> | Speed Click | **on** | `.\ko1 cfg set speed-click on` |
>
> Everything here is saved on the mouse, so you only set it once. (On 1000 Hz polling you can try
> `.\ko1 cfg set hyper on`; at 2000 Hz and above the mouse uses Hyper's sensor setup anyway.)

The same, in one paste:

```powershell
.\ko1 cfg set polling 4000
.\ko1 cfg set ce off
.\ko1 cfg set lod-mm 1.5
.\ko1 cfg set fps 14k       # fixed 13.8k
.\ko1 cfg set lock on
.\ko1 cfg set lock-lead 96
.\ko1 cfg set debounce 0 1.5 0 10
.\ko1 cfg set speed-click on
.\ko1 cfg show
```

### See what is set

```text
PS> .\ko1 cfg show
profile 1 of 3
  current dpi   : 800 DPI (stage 2)
  polling       : 2000 Hz
  dpi stages    : 400  [800]  1600  3200  6400   ([ ] = active)
  lod           : raw 0x8a (~1.5 mm, estimate; ...)
  hyper         : on
  competition   : off
  ...
  debounce      : 5 ms (panel setting)
hyperdrako
  click timing  : pre 0 ms (default), post 5 ms (default), plock 20 ms (default), relock 20 ms (default)
  frame rate    : 8-16k: 8.0k-16.0k fps, variable (frames 62.5-125 us)
  phase lock    : on, lead 80 us
```

* **`hyperdrako` section:** lists only the features your build has.
* **`(default)` / `(stock)`:** values you have not set yourself.
* **The panel's debounce value:** in DB builds it becomes the `post` default.

### Panel settings

```text
PS> .\ko1 cfg set polling 2000
polling: 1000 -> 2000  OK
PS> .\ko1 cfg dpi-set 1600
stage 2: 800 -> 1600  OK
PS> .\ko1 cfg set lod-mm 1.5
lod-mm 1.5: saved raw 0x8a (estimate ~1.5 mm from the two-point fit mm = 0.5 + 0.1*t; not measured)
lod-mm: 0x85 -> 0x8a  OK
```

More: `set motion-sync off`, `set angle-snap off`, `set speed-click off`, `set sleep 5`, `dpi 400 800 1600 3200`, `profile 2`, `get <name>`
([README_ko1_cfg.md](README_ko1_cfg.md)).

### Click debounce (DB builds, saved)

```text
PS> .\ko1 cfg set debounce-post 5
           now  source    stock  meaning
pre       0 ms  default    5 ms  press debounce (before the click)
post      5 ms  set        2 ms  release debounce (after the click)
plock    20 ms  default   20 ms  lockout after a press
relock   20 ms  default   20 ms  lockout after a release
(saved on the mouse: kept after power-off; factory reset in the panel clears it)
```

All four at once, in the order pre, post, plock, relock:

```text
PS> .\ko1 cfg set debounce 0 2 0 10
           now  source    stock  meaning
pre       0 ms  set        5 ms  press debounce (before the click)
post      2 ms  set        2 ms  release debounce (after the click)
plock     0 ms  set       20 ms  lockout after a press
relock   10 ms  set       20 ms  lockout after a release
(saved on the mouse: kept after power-off; factory reset in the panel clears it)
```

* **Values:** ms 0..100, `stock` or `default`. All four in order (`set debounce PRE POST PLOCK RELOCK`), or one with
  `set debounce-pre`, `-post`, `-plock` or `-relock`.
* **Decimal ms** (ABLODDB / ABLODLOCKDB): 0.1 ms steps from 1 to 17 ms, as decimal ms or µs: `set debounce 0 2.3 0 10`,
  `set debounce-post 1700us`. The button timer ticks every 32 µs, so 2.3 ms runs as 2.304 ms. ABLODSTATSDB takes
  whole ms only.
* **1 ms minimum:** any non-zero value below 1 ms is raised to 1 ms, by the configurator and by the firmware. On a
  mouse, sub-ms timers made it hitch or drop its link for a moment. `0` still means no debounce.
* **Other commands:** `get debounce`; `set debounce stock` (exact stock behaviour, for A/B tests);
  `set debounce default`.
* **What the four values mean:**
  * **`pre`:** wait before a press is reported. Keep it at 0.
  * **`post`:** a release only counts once the switch has stayed open this long. This filters chatter and
    accidental double clicks.
  * **`plock` / `relock`:** blind periods right after a reported press or release.

  Full explanation: [README_debounce.md](README_debounce.md).

### Frame rate (DB builds, saved)

```text
PS> .\ko1 cfg set fps 16k
fps: stock -> 16k  OK  (fixed 16.0k fps (frame 62.5 us); saved on the mouse)
applied now to the active mode (Hyper)
```

* **What it is:** the sensor takes one picture per frame and may vary the frame length between two limits. Stock
  Hyper allows 50–75 µs (about 13.3k–20k fps); CE and Hyper above 6999 DPI are fixed at 20k; Hyper off
  allows about 6.7k–20k.
* **Presets** (`fps-list`): fixed `20k` `19k` `18k` … `5k` `4k` (every 1k step) plus `13.3k` (stock Hyper's slowest frame, fixed) and `13.3k-b` (the same 75 µs frame built with multipliers of 1, untested), and variable ranges `13-20k`,
  `10-20k`, `8-20k`, `6.7-20k`, `5-20k`, `8-16k`, `8-13k`, `8-12k`, `4-8k`; and on the `14k` preset's unit (frames n × 36.25 µs): fixed `9.2k`,
  `6.9k`, `5.5k`, `4.6k` and ranges `9.2-13.8k`, `6.9-13.8k`, `5.5-13.8k`. A preset applies in every mode (Hyper, CE, Hyper off); `stock` gives each
  mode its own.
* **Trade-off:** faster frames give fresher data and more headroom at speed, with less light per picture (and a
  little more battery). Slower frames give more light per picture, but each frame adds to the delay.
* **Other commands:** `get fps`, `fps-list`. The older `fps-set` and `hyperfps-on` / `-off` still work.
* **ABLODSTATSDB:** only `stock` and `20k` (no code room for the rest).
* **Accuracy:** rates are computed from the registers; the sensor's oscillator drifts with temperature.
  Exact presets: 20k, 16k, 10k, 8k, 5k, 4k; the others are within 2 %.

### Phase lock (LOCK builds)

Saved on the mouse in ABLODLOCKDB; live only (back to on, 80 µs at power-up) in ABLODLOCK, ABLODSTATS, ABLODSTATSDB and the plock builds (`ABLODSDSPLOCK[PATH]`, where the lead must stay under half the report period minus 8 µs: 116 µs at 4 kHz; above it the lock is off at that rate, and `ko1 cfg plockstat` shows its corrections).

```text
PS> .\ko1 cfg get lock
on, lead 80 us
PS> .\ko1 cfg set lock-lead 96
lock-lead: 80 us -> 96 us  OK  (saved on the mouse)
```

The lead is how long before each radio frame the sensor is read, so it sets how old the data is. Too short and
some readings miss their frame and wait a whole radio slot. Measured on a KO-ONE:

| Lead | 2 kHz average read→frame | 2 kHz frames one slot late | 4 kHz average read→frame | 4 kHz frames one slot late |
|---|---|---|---|---|
| 64 µs | 117 µs | 19 % | – | – |
| **80 µs** (default) | **86 µs** | 0.9 % | **85 µs** | 2.2 % |
| 96 µs | 101 µs | 0.5 % | – | – |

`set lock off` turns the lock off and `set lock on` turns it back on.

### Measuring

```powershell
.\ko1 cfg set stats on; .\ko1 cfg stats-reset; .\ko1 cfg stats --once     # STATS builds: on-mouse counters
.\ko1 cfg link --seconds 10                                         # report timing at the host (keep its window focused)
.\ko1 cfg watch 0x0B 0x0C 0x07                                      # sensor shutter and SQUAL, live
```

## Saved settings

In the DB builds, debounce, the frame rate and (ABLODLOCKDB) the lock's on/off and lead are stored in 6 free
bytes of the mouse's own saved settings, and the firmware's own save routine writes them to flash. They survive
power-off and reflashing any DB build.

* **Scope:** global, not per profile.
* **Reset:** a **factory reset** puts them back to the defaults: `.\ko1 cfg reset-settings` or the panel's button.
  `.\ko1 cfg reset-profile N` resets one profile and keeps these.
* **Lead:** saved as a multiple of 4 µs, from 0 to 252.
* **Details:** [out/analysis/settings_store.md](out/analysis/settings_store.md).

Builds without DB keep their lock settings live only (back to on / 80 µs at every power-up).

## If something goes wrong

| Symptom | What to do |
|---|---|
| Pointer dead after an aborted flash or dump | The mouse is still in its bootloader: `.\ko1 fw exit-bl`, or unplug and replug. A dump never writes flash. |
| A flash stopped halfway | Do **not** unplug. Run the same `flash` command again; it detects the bootloader and carries on. |
| Receiver keeps resetting, tracking stops, or a button misbehaves on a new build | Build and flash ABLOD with the cable ([quick start](#ablod-quick-start)), or the official image, then report it. |
| Settings behave strangely after flashing | `.\ko1 cfg set debounce default`, `.\ko1 cfg set fps stock`, `.\ko1 cfg set lock on`, or a full factory reset: `.\ko1 cfg reset-settings` (the same as the panel's). |
| `could not open` | Close the CRDRAKO panel and other mouse software; they hold the device. |
| `could not pick a unique config interface` | Add `--node "<path from .\ko1 fw list>"`. |
| `.\ko1` not found | You are in the wrong folder: `dir -Recurse -Filter ko1.cmd`, then `cd` there. |
| Back to stock | `.\ko1 fw flash official-firmware\54H_mouse_Cpurad_App_v01.09.02.05.hex` |

Don't press **Update** in the CRDRAKO web panel: it puts the stock firmware back.

## What has been tested on a mouse

| Item | Status |
|---|---|
| Flasher: dump, verify, stock re-flash | used on a KO-ONE v1.9: byte-exact |
| ABLOD: raw LOD, poke/peek/watch, setdown/gaps | used on a KO-ONE, also through the 8K receiver |
| ABLODSTATS: telemetry, phase lock (current version), lead 64/80/96 at 2 and 4 kHz | used on a KO-ONE: numbers above |
| Downshift fix (A/B) | offline checks only; add your results |
| **DB builds**: click debounce, frame rate, saved settings | **emulation only so far.** The receiver-reset bug of an earlier lock build was found on a mouse and fixed; the checker now guards against that class of bug. |

## Requirements and other platforms

| Way to run | What you need | Prefix |
|---|---|---|
| Windows, scripted (recommended) | nothing: `ko1.cmd` fetches a private Python on first run | `.\ko1` |
| Prebuilt `ko1` executable | nothing | `ko1` |
| Linux / macOS, scripted | Python 3; `./ko1 setup` once for the patch checkers (and hidapi on macOS) | `./ko1` |
| Python 3, Linux | Python 3, no extra packages | `sudo python3 ko1.py` |
| Python 3, Windows / macOS | Python 3 and `pip install hidapi` | `python ko1.py` |

* **Building (`ko1 patch`):** applying and checking a build needs `unicorn`, `capstone` and `keystone-engine` (the checks re-assemble the patch code to compare it; `ko1 setup` / `setup.ps1` install all three; `ko1 patch` now says so up front instead of failing with a traceback) (the Windows setup
  installs them; on Linux/macOS `./ko1 setup` puts them in `.ko1-venv`). Regenerating a spec
  (`out/stats_patch.py spec …`, e.g. other default debounce values) uses it too.
* **Linux:** use `sudo ./ko1 ...`, or install the rule from `./ko1 fw udev-rule` into `/etc/udev/rules.d/` and
  replug. The rule matches vendor `373e`, so it covers the mouse, the receiver and both bootloaders.
* **macOS:** allow your terminal under *Privacy & Security > Input Monitoring*.
* **Offline machine:** run `python ko1_setup.py --pack` on a machine with internet and unzip
  `dist/ko1-offline.zip` on the target.
* **Single exe:** `python build.py`, or the Wine route in [README_ko1_flash.md](README_ko1_flash.md).
* **Remove everything:** `.\ko1 clean` (Linux/macOS: `./ko1 clean`), then delete the folder. Nothing is
  installed system-wide.

## Manual steps (any OS)

```bash
ko1 fetch                                                         # official image + SHA-256 check (also shipped)
ko1 patch ABLODLOCKDB official-firmware/54H_mouse_Cpurad_App_v01.09.02.05.hex -o patched_ABLODLOCKDB.hex
ko1 fw dump --like official-firmware/54H_mouse_Cpurad_App_v01.09.02.05.hex -o backup.hex
ko1 fw flash patched_ABLODLOCKDB.hex --dry-run
ko1 fw flash patched_ABLODLOCKDB.hex
ko1 fw verify patched_ABLODLOCKDB.hex
```

* **Official image:** SHA-256 `fd5bc42050cfc26d5e415fe208dd44560ed09ffe512a030f870a546459ae95d6`. It comes from
  `https://panel.crdrako.com/Config/fwfiles/TD013/54H_mouse_Cpurad_App_v01.09.02.05.hex`.
* **What `ko1 patch` runs:** it applies the profile, then the independent verifier (`verify_patch`), the LOD
  check, and the telemetry/lock/debounce emulation checks. All must print `PASS`.

### The downshift patch

The firmware loads the sensor's settings from six register scripts, one per sensor mode. Which one runs depends on
Hyper, CE, polling rate and DPI, so all six are patched. Profile `B` writes `0x45` instead of `0x05` to register
`0x0544` (the switch [XBAB Tech](https://xbabtech.com/blog/downshift/) reports disables downshift). Profile `A`
raises the downshift DPI cap to 30000 in every script. `AB` does both. To test it, set X/Y DPI to 2000 / 30000 and
draw a slow 45° line: it must keep its angle at slow and fast speeds.

## How it works and how it is checked

* **The image:** a raw Zephyr / nRF Connect SDK image for the nRF54H20 radio core at `0x0E067000`. No signature or
  checksum was found, and the bootloader's update protocol carries no key.
* **The patches:** same-size, in-place edits. New code lives in the bodies of two sensor scripts the firmware
  can never run, and new RAM lives in proven-unused bytes of a radio queue and of the saved settings image.
* **The checks:** every build is rebuilt from the official image and checked with
  [Unicorn](https://www.unicorn-engine.org/), running the **real stock and patched code** side by side:
  * the per-tick sensor path and the radio interrupt, over every combination of their inputs
  * a closed-loop simulation of the phase lock over 48,000 radio slots
  * the button state machine on bounce and chatter traces, compared against a written model
  * the sensor scripts' register writes
  * the settings save/load round trip
  * the config commands
* **Guards** that fail a build if:
  * any patch code writes outside its own memory
  * anything outside the patch branches into it
  * the assembler mis-encodes a call target
* **Report:** see [out/report.md](out/report.md) and the `*_report.md` files in `out/`.

## Documentation

| Document | What it covers |
|---|---|
| [README_debounce.md](README_debounce.md) | Click debounce and frame rate: stock behaviour, the new algorithm, commands, test plan. |
| [README_latency.md](README_latency.md) | End-to-end latency from sensor to USB, the phase lock and how to measure it. |
| [README_stats.md](README_stats.md) | The telemetry builds and every counter, plus `ko1 soak`: the unattended battery/stability logger and its A/B protocol. |
| [README_lod.md](README_lod.md) | Lift-off distance: the LOD builds, landing behaviour, research tools. |
| [README_e2e_polling.md](README_e2e_polling.md) | Polling rate and CE end to end, sensor frame-rate registers, the `link` monitor. |
| [README_performance_ce_hyper_modes_analysis.md](README_performance_ce_hyper_modes_analysis.md) | Which sensor script runs in which mode, and what Hyper and CE change. |
| [README_ko1_cfg.md](README_ko1_cfg.md) | `ko1 cfg`: every command and the configuration protocol. |
| [README_ko1_flash.md](README_ko1_flash.md) | `ko1 fw`: dump, verify, flash, safety notes, exe builds; the 8K receiver (`--device receiver`, not yet run on hardware). |
| [out/analysis/](out/analysis) | Firmware findings: button path, settings store, sensor-script selection. |
| [CRDRAKO_54H_mouse_firmware_arch_analysis_en.md](CRDRAKO_54H_mouse_firmware_arch_analysis_en.md) | Third-party architecture analysis (v01.06 / v01.07), kept for reference. |
| [`AGENT_TASK_*.md`](.) | The task briefs used for each analysis (downshift, modes, LOD, dongle telemetry, click debounce). |

## Credits

* **ADMIXUES** for being a giant repository of knowledge.
* **Downshift research and register findings, including the frame-rate register `0x0653`:**
  [XBAB Tech](https://xbabtech.com/blog/downshift/).
* **Firmware architecture analysis:**
  [8e9nQxe](https://github.com/8e9nQxe/Wireless-mouse-firmware-reverse-engineering), an IDA analysis of v01.06 /
  v01.07 used as a map. Every address and claim here was re-derived from v01.09.02.05.
* **Debounce algorithm model:** QMK's `asym_eager_defer_pk` and ZMK's per-key press/release debounce.
