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
> **Receiver recovery (verified 2026-12-06, plan/48):**
> * **SWD:** the same Teensy sketch at the receiver's test pads (same chip, same wiring): `rxbl yes` starts its bootloader
>   (`373E:B06B`) whatever the app does, nothing written to MRAM; then `./ko1 fw --device receiver --yes flash ...`.
> * **By itself (source builds since plan/48):** two faults within 5 s of boot -> crash log -> its bootloader. A hang, or a crash
>   in stock's own start-up, still needs SWD. There is no button combo (its boot selector has no button check).
> **Both devices can be recovered over SWD, on demand** (the Teensy is wired up when needed). Still: any build that adds or changes code on the start-up path (before
> USB and the link are up) must be proven on an emulated boot from reset before it is flashed, and must say so before the flash
> command: SWD is on demand, not always wired.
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

**Install** (both devices are built from source: the stock code relinked with our C, plan/26 .. plan/41):

```
./ko1 install mouse --grid125 --pll --slot16 --phase-lock 40 --queue-depth 1 --status-yield --clock 128 --irq-level 4
./ko1 install dongle --grid125 --usb-direct --pll --channels 2478 --clock 128
```

For each device `ko1 install` fetches the official firmware if it is missing (SHA-256 checked), builds it and runs its checks,
reads the device (read only), asks for `YES`, backs up what is on it into `backups/`, then flashes and verifies.
Useful flags: `--dry-run` (build and check everything, touch no device), `--yes`, `--no-backup` (not recommended),
`--skip-tests` (build without the emulator checks; faster, the flash still verifies what it wrote).
The mouse and the dongle must agree on `--grid125` and `--pll`: flash both.

**Other ways in:**

```
./ko1 install mouse --build stock # back to CRDRAKO's official firmware (also: dongle, all)
./ko1 restore mouse               # flash the newest backup back
```

Don't press **Update** in the CRDRAKO web panel: it puts the stock firmware back.

## What it changes

**Mouse** (one fixed selection, `src/selections.py`; the patch pipeline and the features it alone had were removed in plan/41):

| Part | What it does |
|---|---|
| `fix-a`, `fix-b` | No DPI downshift: the sensor no longer drops its DPI during slow movement after a pause (all six sensor scripts). |
| `lod` | Any lift-off distance, saved per profile ([README_lod.md](README_lod.md)). |
| `sds`, `ce-static` | The shorter set-down window; Competition's sensor tuning without Competition mode. |
| `debounce-fixed`, `fps-fixed` | The click timings and the sensor frame rate, fixed at build time (`--fps PRESET`, default `13.3k-b`). |
| `click-core`, `anti-slam` | Two-contact (SPDT) click handling; a landing window, so a switch closed by putting the mouse down hard is not a click. |
| `path`, `xtal`, `motion-queue` | Motion handed to the radio from the read interrupt; the read timer from the crystal; a one-entry motion queue (`--queue-depth`). |
| fw/motion | The motion and radio path in C, in RAM: the phase lock (`--phase-lock`), the slot grid (`--grid125`, `--slot16`), the PLL to the host's SOF (`--pll`), motion before status chunks (`--status-yield`). |

**Dongle**: the radio core from source (usbdirect, pll, chanset, linkstat, servo, sof, xtal; `--usb-direct`, `--pll`, `--channels`);
the application core (dock screen layout, display relay) is still a patched stock image. `ko1 features` shows that selection.

Built in with flags: `--clock 128|256|320` (the global clock, stock 64 MHz), `--irq-level 3..6` (mouse: the sensor-read
interrupt level, stock 7), `--screen-timeout off|90|10m|2h` (dongle: when the dock screen sleeps), `--scene FILE.json` (dongle).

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

These are the panel's own settings; what the source build adds is fixed when it is built (`ko1 cfg fps-status` shows the frame
rate it has). Every command and the protocol: [README_ko1_cfg.md](README_ko1_cfg.md). Measuring:
`./ko1 cfg link` (report timing at the host), `./ko1 e2e` ([README_e2e.md](README_e2e.md)), `./ko1 soak`.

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
| `ko1 features` | The receiver's patch selection: list, resolve, build; `ko1 features installed` reads the build manifests back. |
| `ko1 fw` | The flasher: `info`, `dump`, `flash`, `verify`, `enter-bl`, `exit-bl` (`--device receiver` for the dongle; [README_ko1_flash.md](README_ko1_flash.md)). |
| `ko1 cfg` | The configurator ([README_ko1_cfg.md](README_ko1_cfg.md)). |
| `ko1 screen` | The dock screen ([above](#the-dock-screen)). |
| `ko1 e2e`, `ko1 soak` | Host-side end-to-end checks and the unattended stability logger. |
| `ko1 fetch` | Download the official firmware (`--receiver` for the dongle), SHA-256 checked. |
| `ko1 patch` | Build and check a receiver profile from its spec (`RXLAYOUT`, ...). |
| `ko1 diag`, `ko1 version` | What the HID layer sees, and the version (attach both to bug reports). |

## If something goes wrong

| Symptom | What to do |
|---|---|
| Pointer dead after an aborted flash or dump | The device is still in its bootloader: `./ko1 fw exit-bl`, or unplug and replug. A dump never writes flash. |
| A flash stopped halfway | Do **not** unplug. Run the same command again; it finds the bootloader and carries on. |
| A new build misbehaves | `./ko1 restore mouse` (or `dongle`) puts the backup back; `./ko1 install mouse --build stock` the official firmware. |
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
| [CHANGELOG.md](CHANGELOG.md) | What changed in each version. |
| [README_latency.md](README_latency.md) | Sensor-to-USB latency. |
| [README_lod.md](README_lod.md) | Lift-off distance and the sensor research tools. |
| [README_rxservo.md](README_rxservo.md), [README_rx_layout.md](README_rx_layout.md) | The dongle: the SOF servo, the screen layout and sleep. |
| [AGENT_TASK_dongle_display.md](AGENT_TASK_dongle_display.md) | The dock display engine, the host API, scenes and their hardware gates. |
| [README_ko1_cfg.md](README_ko1_cfg.md), [README_ko1_flash.md](README_ko1_flash.md) | `ko1 cfg` and `ko1 fw` in full. |
| [README_e2e.md](README_e2e.md), [README_e2e_polling.md](README_e2e_polling.md) | End-to-end measurement, polling and CE, the soak logger. |
| [README_performance_ce_hyper_modes_analysis.md](README_performance_ce_hyper_modes_analysis.md) | Which sensor script runs in which mode. |
| [README_fwir.md](README_fwir.md) | Firmware IR tooling. |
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
