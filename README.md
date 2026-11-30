# hyperdrako

Custom firmware and tools for the **CRDRAKO KO-ONE** mouse and its 8K receiver (PixArt PAW3950 sensor, Nordic nRF54H20,
official firmware v01.09.02.05). Every build is CRDRAKO's official firmware with small, in-place patches that you choose,
built on your machine and checked in an emulator against the stock code before anything is flashed. `ko1` builds, flashes,
backs up and configures from the command line (Linux, Windows, macOS); the
[hyperdrako panel](https://hyperdrako.jaceee.dev/) does the same in a browser.

Unofficial and unaffiliated with CRDRAKO, WLmouse, PixArt or Nordic. Flashing firmware can brick a device and may void your
warranty. You do this at your own risk.

> **⚠ BRICK RISK: code that runs before USB is up.** On both the mouse and the receiver, an image that crashes before USB
> enumerates cannot be reached by `ko1` or the 0xB0 bootloader command any more.
> **This happened on 2026-11-29:** a trace build with the boot recorder (plan/32) left a mouse boot-looping, dead on USB.
> **Mouse recovery (verified 2026-11-30, both ways):**
> * **Button combo:** hold the **wheel click + both side buttons** while plugging the cable in (keep holding ~2 s). The
>   factory boot selector (0x0E048000, not part of any update file) then starts the bootloader (`373E:B06A`); flash the
>   official image with `ko1_flash.py flash official-firmware/54H_mouse_Cpurad_App_v01.09.02.05.hex`.
> * **SWD:** `tools/teensy/ko1_swdboot` (`dfu2`) on a Teensy 4.1 at the test pads (plan/33).
> **Receiver:** no recovery path is known yet. Any build that adds or changes code on the start-up path (before USB and the
> link are up) must be proven on an emulated boot from reset before it is flashed, and must say so before the flash command.
> If you are not told a build is safe in this respect, ask.

**Version:** `./ko1 version`. The number is in `VERSION` (SemVer), what changed is in [CHANGELOG.md](CHANGELOG.md). Put the
full version (it includes the git commit, e.g. `0.1.0+g5c798c0`) in bug reports.

## Contents

- [Quick start](#quick-start)
- [What it changes](#what-it-changes)
- [Choosing features](#choosing-features)
- [Configuring the running mouse](#configuring-the-running-mouse)
- [The dock screen](#the-dock-screen)
- [The `ko1` tool](#the-ko1-tool)
- [If something goes wrong](#if-something-goes-wrong)
- [Requirements and platforms](#requirements-and-platforms)
- [How builds are made and checked](#how-builds-are-made-and-checked)
- [Documentation](#documentation)
- [Credits](#credits)

## Quick start

**Before you start:** the mouse on its **USB cable**, straight into the PC (the receiver plugged in as usual for the dongle);
the CRDRAKO web panel and other mouse software **closed**; a keyboard within reach, because the pointer is dead while the
mouse is in its bootloader.

**Set up once.** Linux / macOS: `./ko1 setup` (a private venv in `.ko1-venv` with the build checkers), and on Linux either
`sudo ./ko1 ...` or the udev rule from `./ko1 fw udev-rule`. Windows: run `.\ko1` in PowerShell; the first run sets up a
private Python in `.ko1-env\`. Nothing is installed system-wide.

**Install the recommended setup** (the same set as the panel's *hyperdrako tune*):

```
./ko1 install mouse --fix-a --fix-b --lod --sds --debounce-fixed --click-core --anti-slam --path --xtal --eager-wake --ce-static \
  --fps-fixed 13.3k-b --debounce-fixed.post 2 --debounce-fixed.plock 0 --debounce-fixed.relock 10 --anti-slam.window 40 \
  --irq-level 4 --clock 128

./ko1 install dongle --dongle-features=+xtal,+display --clock 128 --screen-timeout off --scene scenes/stock-layout.json
```

One flag per feature: `--NAME` enables a module, `--no-NAME` drops one from the main build, `--NAME.KEY VALUE` (or
`--NAME.KEY=VALUE`) sets an option and enables its module, `--dongle.NAME` does the same for the dongle. The comma lists
(`--mouse-features=a,b --mouse-options k=v,...`, `--dongle-features=...`) still work; `ko1 install --help` lists both.

For each device `ko1 install` fetches the official firmware if it is missing (SHA-256 checked), builds your selection and runs
its checks, reads the device (read only), asks for `YES`, backs up what is on it into `backups/`, then flashes and verifies.
Useful flags: `--dry-run` (build and check everything, touch no device), `--yes`, `--no-backup` (not recommended),
`--skip-tests` (build without the emulator checks; faster, the flash still verifies what it wrote).

**Other ways in:**

```
./ko1 install all                 # the long-standing main builds (mouse ABLODLOCKDBTRACKCLICKRX, dongle layout + abs + sof + servo)
./ko1 install all --dry-run       # the same, nothing flashed
./ko1 install mouse --build stock # back to CRDRAKO's official firmware (also: dongle, all)
./ko1 restore mouse               # flash the newest backup back
```

Or use the panel: its **Install** tab has the same choices (with hyperdrako tune on by default), builds the firmware on its
server and flashes it from the browser over WebHID; its **Screen** tab designs what the dock shows.

Don't press **Update** in the CRDRAKO web panel: it puts the stock firmware back.

## What it changes

Each change is a *feature* you switch on or off. Status: **current** (use it), **experimental** (built and checked in
emulation, not yet confirmed on a mouse), **diagnostic** (measurement builds). Costs, options and live settings of every
feature: [FEATURES.md](FEATURES.md) (generated: `./ko1 features catalog`; machine-readable `FEATURES.json`).

**Mouse** (`--mouse-features`)

| Feature | Status | What it does |
|---|---|---|
| `fix-a`, `fix-b` | current | No DPI downshift: the sensor no longer drops its DPI during slow movement after a pause (all six sensor scripts). |
| `lod` | current | Any lift-off distance, saved per profile, plus sensor register poke / peek tools ([README_lod.md](README_lod.md)). |
| `sds` | current | The shorter set-down window in every high-rate script. |
| `debounce-fixed` | current | The four click timings (press / release defer, press / release lockout) chosen when building ([README_debounce.md](README_debounce.md)). |
| `fps-fixed` | current | A fixed sensor frame rate (or range) chosen when building, e.g. `13.3k-b`, `14k`, `20k` (`./ko1 cfg fps-list`). |
| `click-core` | experimental | Two-contact (SPDT) click modes per button, `fast` / `safe` / `stock` ([README_click.md](README_click.md)). |
| `anti-slam` | experimental | A landing window: a switch closed by putting the mouse down hard is not a click. |
| `path` | experimental | The read interrupt hands motion to the radio directly instead of through a thread. |
| `eager-wake` | experimental | The first count after a pause starts a read at once on the sensor's MOTION edge. Needs `path`. |
| `xtal` | experimental | The sensor read timer runs from the crystal instead of the free-running oscillator. |
| `ce-static` | experimental | Competition's sensor tuning without Competition mode. |
| `plock`, `rlock` | experimental | Phase locks: each sensor read lands a lead before the radio frame that sends it ([README_rlock.md](README_rlock.md), [README_latency.md](README_latency.md)). |
| `abs`, `live-delta`, `pin-poll` | experimental | Absolute positions, motion taken when the frame is built, sensor-paced reads from an interrupt (`pin-poll` needs `path` and `live-delta`). |
| `probe`, `motion-edge`, `spaceprobe` | experimental | Measurement tools for open questions (register probe, frame phase, flash space). |
| `lock`, `db`, `track`, `click`, `rx` | legacy | The bundle in the long-standing main build; replaced by the modules above, kept for comparison. |

**Dongle** (`--dongle-features`)

| Feature | Status | What it does |
|---|---|---|
| `layout` | current | The dock screen layout. |
| `abs` | current | The receiving half of absolute positions ([README_rx_abs.md](README_rx_abs.md)). |
| `sof` | current | The USB interrupt captures the SOF timer itself (SOF phase fix). |
| `servo` | current | The host SOF servo at 4 kHz, on from power-up ([README_rxservo.md](README_rxservo.md)). |
| `xtal` | experimental | The radio core's 16 MHz clock from the crystal. |
| `display` | experimental | The dock screen as a display: scenes the dongle draws itself, and a host API ([the dock screen](#the-dock-screen)). |
| `relink`, `coalesce` | experimental | No cursor jump after a mouse reset; report coalescing when the host misses polls. |
| `fine`, `ruler` | diagnostic / experimental | The fine SOF servo and its hardware ruler ([README_rxfine.md](README_rxfine.md)). |
| `rxprobe`, `timelog` | experimental / diagnostic | Register probe and timing log. |

Built into either firmware with flags: `--clock 128|256|320` (the global clock, stock 64 MHz; experimental), `--irq-level 3..6`
(mouse: the sensor-read interrupt level, stock 7), `--screen-timeout off|90|10m|2h` (dongle: when the dock screen sleeps,
stock 5 minutes), `--fine-setpoint D` (dongle with `fine`), `--scene FILE.json` (dongle with `display`).

## Choosing features

```
./ko1 features                                         # every feature, what it needs, what the main build has
./ko1 features --mouse-features=fix-a,fix-b,lod,sds    # resolve a selection and show the build it gives (no device)
./ko1 features build mouse --mouse-features=...        # build and check only; never flashes
./ko1 install mouse --mouse-features=...               # build, check and flash
```

* **A selection** is an exact list (`fix-a,fix-b,lod`), or changes to the main build (`+xtal,-servo`), or `main` / `stock`.
  Use the `=` form so a leading minus is not read as an option.
* **Dependencies** are checked: a selection that misses a need or holds a conflict is refused with what to add or drop
  (`--resolve` repairs it for you and says what it changed).
* **Options** of the flash-time features: `--mouse-options debounce-fixed.post=2,fps-fixed=13.3k-b,anti-slam.window=40`
  (the list is in FEATURES.md). Changing one means building and flashing again; it costs nothing at run time.
* **One file** can hold a whole setup (`--features-file`, see `ko1-patches.example.json`).
* Bisecting a problem, the build ladder and the cross-device warnings: [README_features.md](README_features.md).

## Configuring the running mouse

`./ko1 cfg` changes settings over the receiver or the cable, without the web panel; every write is read back and reported
`OK` or `MISMATCH`.

```
./ko1 cfg show                  # everything, including what this firmware's features add
./ko1 cfg set polling 4000
./ko1 cfg set ce off
./ko1 cfg set lod-mm 1.5
./ko1 cfg options               # every setting this firmware has, with its values
```

Which settings exist depends on the features in the firmware: the flash-time modules (`debounce-fixed`, `fps-fixed`, ...) have
no setting on the mouse, while the legacy bundle's debounce, frame rate and phase lock are live (`set debounce`, `set fps`,
`set lock-lead`) and saved on the mouse. Every command and the protocol: [README_ko1_cfg.md](README_ko1_cfg.md). Measuring:
`./ko1 cfg link` (report timing at the host), `./ko1 e2e` ([README_e2e.md](README_e2e.md)), `./ko1 soak` ([README_stats.md](README_stats.md)).

## The dock screen

With `display` on the dongle, the dock's 128x64 screen is yours. The dongle draws **scenes** itself (shapes, text in its own
font, pictures, animations, live values such as DPI, battery, polling rate and the clock, plus state screens and overlays for
boot, a disconnected mouse or a low battery) and keeps one saved across power cycles. Nothing of it runs on the radio's or the
USB's hot path.

```
./ko1 screen status                         # the engine, the dongle's live mouse status
./ko1 screen scene scenes/watch.json --save # run a scene and keep it
./ko1 screen text "hello"                   # host pixels (see --help for push, clock, vars, face)
./ko1 install dongle --dongle-features=+display --scene my-scene.json   # flash a scene with the firmware
```

Scenes are JSON (`ko1_scene.py` has the format); the panel's Screen tab is an editor for them, and
`samples/video_to_dock.py` plays a video on the dock. Design notes and the hardware gates: [AGENT_TASK_dongle_display.md](AGENT_TASK_dongle_display.md).

## The `ko1` tool

| Command | What it does |
|---|---|
| `ko1 install`, `ko1 restore` | Guided build + check + backup + flash; flash a backup back. |
| `ko1 features` | The feature registry: list, resolve, build ([README_features.md](README_features.md)). |
| `ko1 fw` | The flasher: `info`, `dump`, `flash`, `verify`, `enter-bl`, `exit-bl` (`--device receiver` for the dongle; [README_ko1_flash.md](README_ko1_flash.md)). |
| `ko1 cfg` | The configurator ([README_ko1_cfg.md](README_ko1_cfg.md)). |
| `ko1 screen` | The dock screen ([above](#the-dock-screen)). |
| `ko1 e2e`, `ko1 soak` | Host-side end-to-end checks and the unattended stability logger. |
| `ko1 fetch` | Download the official firmware (`--receiver` for the dongle), SHA-256 checked. |
| `ko1 patch`, `ko1 check` | Build and check a named profile (the older builds), or check a patched file against its spec. |
| `ko1 diag`, `ko1 version` | What the HID layer sees, and the version (attach both to bug reports). |

## If something goes wrong

| Symptom | What to do |
|---|---|
| Pointer dead after an aborted flash or dump | The device is still in its bootloader: `./ko1 fw exit-bl`, or unplug and replug. A dump never writes flash. |
| A flash stopped halfway | Do **not** unplug. Run the same command again; it finds the bootloader and carries on. |
| A new build misbehaves | `./ko1 restore mouse` (or `dongle`) puts the backup back; `./ko1 install mouse --build stock` the official firmware. Then bisect: [README_features.md](README_features.md). |
| Settings behave strangely after flashing | A factory reset: `./ko1 cfg reset-settings` (the same as the panel's). |
| `could not open` | Close the CRDRAKO panel and other mouse software; they hold the device. On Linux: `sudo`, or the udev rule. |
| `could not pick a unique config interface` | Add `--node "<path from ./ko1 fw list>"`. |
| The checks need unicorn / capstone / keystone | `./ko1 setup` (Windows: the first `.\ko1` run), then run it again. |

## Requirements and platforms

| Way to run | What you need | Prefix |
|---|---|---|
| Linux / macOS, scripted | Python 3; `./ko1 setup` once for the build checkers (and hidapi on macOS) | `./ko1` |
| Windows, scripted | nothing: `ko1.cmd` fetches a private Python on first run | `.\ko1` |
| Prebuilt `ko1` executable | nothing | `ko1` |
| Plain Python | Python 3 (`pip install hidapi` on Windows / macOS); building needs `unicorn`, `capstone`, `keystone-engine` | `python3 ko1.py` |

* **Linux:** `sudo ./ko1 ...`, or this udev rule (the same as `./ko1 fw udev-rule` prints), then replug. It matches vendor
  `373e`: the mouse, the receiver and both bootloaders.

  ```bash
  sudo tee /etc/udev/rules.d/70-crdrako.rules >/dev/null <<'EOF'
  # CRDRAKO KO-ONE (mouse + 8K receiver, app and bootloader modes)
  KERNEL=="hidraw*", SUBSYSTEM=="hidraw", ATTRS{idVendor}=="373e", MODE="0660", TAG+="uaccess"
  # optional: read access to the evdev nodes (used by ko1_link.py stats)
  SUBSYSTEM=="input", KERNEL=="event*", ATTRS{id/vendor}=="373e", MODE="0660", TAG+="uaccess"
  EOF
  sudo udevadm control --reload && sudo udevadm trigger
  ```

  The file must sort before `73-seat-late.rules` (hence 70, not 99) for `uaccess` to apply.
* **macOS:** allow your terminal under *Privacy & Security > Input Monitoring*.
* **Offline machine:** `python ko1_setup.py --pack` on a machine with internet, then unzip `dist/ko1-offline.zip` on the target.
* **Single executable:** `python build.py`, or the Wine route in [README_ko1_flash.md](README_ko1_flash.md).
* **Remove everything:** `./ko1 clean`, then delete the folder.

## How builds are made and checked

* **The images:** raw Zephyr / nRF Connect SDK images for the nRF54H20: the mouse's radio core at `0x0E067000`, the
  dongle's application core (screen) and radio core (radio, USB). No signature or checksum, and the bootloader's update
  protocol carries no key. The official files are in `official-firmware/` (`./ko1 fetch` downloads them again from CRDRAKO);
  every build checks them by SHA-256 first. A selection is always built on your machine; `out/` keeps the reference builds
  of the named profiles, with their hashes in `out/SHA256SUMS`.
* **The patches:** in-place edits and new code in space the firmware never uses (dead sensor-script bodies, the image's
  free tail, proven-unused RAM). Every selection is generated and assembled on your machine.
* **The checks** run the **real stock and patched code** side by side in [Unicorn](https://www.unicorn-engine.org/): the
  sensor read path and the radio interrupt over every combination of inputs, closed-loop simulations of the phase locks,
  the button state machine on bounce and chatter traces against a written model, the sensor scripts' register writes, the
  settings round trip, the config commands, and on the dongle the servo, the USB paths and the display engine end to end.
* **Guards** fail a build if patch code writes outside its own memory, if anything outside the patch branches into it, if
  the assembler mis-encodes a call, or if a hot path costs more than the feature declares (`work/hotpath_ledger.py`).
* **Tests:** `pytest tests/` ([README_testing.md](README_testing.md)); reports in `out/*_report.md`.

## Documentation

| Document | What it covers |
|---|---|
| [FEATURES.md](FEATURES.md), [README_features.md](README_features.md) | Every feature with status, cost and options; choosing, bisecting, going back. |
| [CHANGELOG.md](CHANGELOG.md) | What changed in each version. |
| [README_debounce.md](README_debounce.md), [README_click.md](README_click.md) | Click debounce and frame rate; the two-contact click modes. |
| [README_latency.md](README_latency.md), [README_rlock.md](README_rlock.md) | Sensor-to-USB latency and the phase locks. |
| [README_lod.md](README_lod.md) | Lift-off distance and the sensor research tools. |
| [README_rx_abs.md](README_rx_abs.md), [README_rxservo.md](README_rxservo.md), [README_rxfine.md](README_rxfine.md), [README_rx_layout.md](README_rx_layout.md), [README_rxlog.md](README_rxlog.md) | The dongle: absolute positions, the SOF servos, the screen layout and sleep, the timing log. |
| [AGENT_TASK_dongle_display.md](AGENT_TASK_dongle_display.md) | The dock display engine, the host API, scenes and their hardware gates. |
| [README_ko1_cfg.md](README_ko1_cfg.md), [README_ko1_flash.md](README_ko1_flash.md) | `ko1 cfg` and `ko1 fw` in full. |
| [README_e2e.md](README_e2e.md), [README_e2e_polling.md](README_e2e_polling.md), [README_stats.md](README_stats.md) | End-to-end measurement, polling and CE, telemetry and the soak logger. |
| [README_performance_ce_hyper_modes_analysis.md](README_performance_ce_hyper_modes_analysis.md) | Which sensor script runs in which mode. |
| [README_fwir.md](README_fwir.md), [README_pinlog.md](README_pinlog.md), [README_pinscan.md](README_pinscan.md), [README_radiolog.md](README_radiolog.md) | Firmware IR tooling and the diagnostic builds. |
| [plan/](plan), [out/analysis/](out/analysis), `AGENT_TASK_*.md` | The plans, firmware findings and task briefs behind each feature. |
| [CRDRAKO_54H_mouse_firmware_arch_analysis_en.md](CRDRAKO_54H_mouse_firmware_arch_analysis_en.md) | Third-party architecture analysis (v01.06 / v01.07), kept for reference. |

## Credits

* **ADMIXUES** for being a giant repository of knowledge.
* **Downshift research and register findings, including the frame-rate register `0x0653`:**
  [XBAB Tech](https://xbabtech.com/blog/downshift/).
* **Firmware architecture analysis:**
  [8e9nQxe](https://github.com/8e9nQxe/Wireless-mouse-firmware-reverse-engineering), an IDA analysis of v01.06 /
  v01.07 used as a map. Every address and claim here was re-derived from v01.09.02.05.
* **Debounce algorithm model:** QMK's `asym_eager_defer_pk` and ZMK's per-key press/release debounce.
