# hyperdrako

Custom firmware and tools for the **CRDRAKO KO-ONE** mouse and its 8K receiver (PixArt PAW3950 sensor, Nordic nRF54H20,
official firmware v01.09.02.05). Both devices' radio cores are built from CRDRAKO's own code, relinked as source with C
that replaces the latency-critical parts. Builds are made on your machine and checked in an emulator against stock before
anything is flashed. `ko1` builds, flashes, backs up and configures from the command line (Linux, Windows, macOS); the
[hyperdrako panel](https://hyperdrako.jaceee.dev/) does the same in a browser.

Unofficial and unaffiliated with CRDRAKO, WLmouse, PixArt or Nordic. Flashing firmware can brick a device and may void your
warranty. You do this at your own risk.

**Version:** `./ko1 version` (the number is in `VERSION`, changes in [CHANGELOG.md](CHANGELOG.md)). Put the full version,
with its git commit, in bug reports.

## What it does

Sensor read to PC is about **120 us** median at 4 kHz, against about 200 us on stock. The main parts:

| | What it does |
|---|---|
| **Mouse hot path in C** | The sensor-to-radio path rewritten in C, built from stock as source with no patches. |
| **Sensor read lock** | Sensor reads timed to the radio slot, with a shorter SPI read. |
| **Radio PLL** (`--pll`) | The mouse's radio slot phase-locked to the PC's USB clock, set from the PC's measured polling. |
| **Receiver USB path** (`--usb-direct`) | The receiver sends reports to USB itself instead of through Zephyr. |
| **USB report interrupt** (HRT over EGU) | The report endpoint has its own high-priority interrupt; the EGU path is used only when Zephyr holds its lock. |
| **USB frame timing** (SOF split, `--sof-split`) | Experimental, off by default: the USB frame time recorded in a separate high-priority first pass. On hardware it upsets the receiver's timing target (plan/50). |
| **Buttons** | Optional fast left / right clicks with an anti-slam filter; stuck wheel or side buttons release themselves. |
| **Sensor** | No DPI downshift, any lift-off distance ([README_lod.md](README_lod.md)), Corded mode, a fixed frame rate (`--fps`). |
| **Crash and reset logs** | Both devices record crashes and watchdog hangs; the mouse also logs boots and why it reset. Shown in the panel's "Mouse: resets and crashes" card, ready to copy. |

Optional: `--abs` (motion as running totals, so a lost frame loses no counts; both devices), `--onset-read` (a faster first
count after a pause), `--clock 128|256|320` (stock 64 MHz), `--screen-timeout` (the dock screen).

## Quick start

**Before you start:** the mouse on its **USB cable**, straight into the PC, with the receiver plugged in; the CRDRAKO web
panel and other mouse software **closed**; a keyboard within reach (the pointer is dead while the mouse is in its bootloader).

**Set up once.** Linux / macOS: `./ko1 setup` (a private venv in `.ko1-venv`), and on Linux either `sudo ./ko1 ...` or the
udev rule [below](#requirements). Windows: run `.\ko1` in PowerShell; the first run sets up a private Python. Nothing is
installed system-wide.

**Install:**

```
./ko1 install mouse  --grid125 --pll --slot16 --phase-lock 32 --fps 16k --status-yield --clock 256 --irq-level 4 \
                     --click-left fast --click-right fast --click-fast-us 400
./ko1 install dongle --grid125 --pll --usb-direct --channels 2478 --clock 256
```

The mouse and the receiver must agree on `--grid125`, `--pll` and `--abs`: flash both. For each device `ko1 install` fetches
the official firmware if needed (SHA-256 checked), builds and checks it, reads the device, asks for `YES`, backs up what is
on it into `backups/`, then flashes and verifies. Useful flags: `--dry-run` (touch no device), `--yes`, `--skip-tests`
(skip the emulator checks; the flash is still verified). Leaving out what came after 0.5.2-alpha.5: `--no-hrt`
(receiver), `--no-reset-log` (mouse).

**Going back:** `./ko1 restore mouse` (the newest backup) or `./ko1 install mouse --build stock` (official firmware; also
`dongle`, `all`). Don't press **Update** in the CRDRAKO web panel: it puts stock back.

## Recovery

> **Code that runs before USB is up can brick a device:** an image that crashes there can't be reached by `ko1` any more.
> Builds that change the start-up path are proven on an emulated boot before they ship. If you are not told a build is safe in
> this respect, ask.

| Device | Recovery |
|---|---|
| **Mouse** | Hold **wheel click + both side buttons** while plugging the cable in (~2 s): it starts in its bootloader (`373E:B06A`); then `./ko1 install mouse --build stock` or `./ko1 fw flash ...`. Or SWD: `tools/teensy/ko1_swdboot` (`dfu2`) on a Teensy 4.1 at the test pads (plan/33). |
| **Receiver** | By itself: two crashes within 5 s of boot send it to its bootloader. Otherwise SWD with the same Teensy sketch (`rxbl yes`, plan/48). No button combo. |

| Symptom | What to do |
|---|---|
| Pointer dead after an aborted flash or dump | Still in the bootloader: `./ko1 fw exit-bl`, or replug. A dump never writes. |
| A flash stopped halfway | Don't unplug. Run the same command again; it carries on. |
| A new build misbehaves | `./ko1 restore mouse` (or `dongle`); send the panel's resets card or `./ko1 diag` with the report. |
| Settings behave strangely | `./ko1 cfg reset-settings` (the panel's factory reset). |
| `could not open` | Close the CRDRAKO panel and other mouse software. Linux: `sudo` or the udev rule. |
| `could not pick a unique config interface` | Add `--node "<path from ./ko1 fw list>"`. |

## Everyday use

```
./ko1 cfg show                  # every setting, over the receiver or the cable
./ko1 cfg set polling 4000      # every write is read back: OK or MISMATCH
./ko1 cfg set lod-mm 1.5
./ko1 features installed        # what is on each device (build manifests)
./ko1 e2e smoke                 # a 10 s end-to-end check
```

| Command | What it does |
|---|---|
| `ko1 install`, `ko1 restore` | Build, check, back up, flash; flash a backup back. |
| `ko1 cfg` | Settings ([README_ko1_cfg.md](README_ko1_cfg.md)). |
| `ko1 fw` | The flasher: `info`, `dump`, `flash`, `verify`, `enter-bl`, `exit-bl` (`--device receiver`; [README_ko1_flash.md](README_ko1_flash.md)). |
| `ko1 features` | The receiver's selection, and `installed`: what each device runs. |
| `ko1 link` | The radio link as the receiver sees it. |
| `ko1 e2e`, `ko1 soak`, `ko1 clickwatch` | End-to-end checks ([README_e2e.md](README_e2e.md)), the stability logger, the click logger. |
| `ko1 screen` | The dock screen: scenes (JSON, `ko1_scene.py`; the panel's Screen tab edits them), text, clock ([AGENT_TASK_dongle_display.md](AGENT_TASK_dongle_display.md)). |
| `ko1 fetch`, `ko1 diag`, `ko1 version` | Official firmware; what the HID layer sees; the version. |

## Requirements

| Way to run | What you need | Prefix |
|---|---|---|
| Linux / macOS | Python 3; `./ko1 setup` once (and hidapi on macOS) | `./ko1` |
| Windows | nothing: `ko1.cmd` fetches a private Python on first run | `.\ko1` |
| Prebuilt executable | nothing | `ko1` |

* **Linux udev rule** (or `sudo`; `./ko1 fw udev-rule` prints it), then replug. It must sort before `73-seat-late.rules`:

  ```bash
  sudo tee /etc/udev/rules.d/70-crdrako.rules >/dev/null <<'EOF'
  # CRDRAKO KO-ONE (mouse + 8K receiver, app and bootloader modes)
  KERNEL=="hidraw*", SUBSYSTEM=="hidraw", ATTRS{idVendor}=="373e", MODE="0660", TAG+="uaccess"
  SUBSYSTEM=="input", KERNEL=="event*", ATTRS{id/vendor}=="373e", MODE="0660", TAG+="uaccess"
  EOF
  sudo udevadm control --reload && sudo udevadm trigger
  ```

* **macOS:** allow your terminal under *Privacy & Security > Input Monitoring*.
* **Offline:** `python ko1_setup.py --pack` on a connected machine, unzip `dist/ko1-offline.zip` on the target.
* **Remove everything:** `./ko1 clean`, then delete the folder.

## How builds are made and checked

* **Images:** raw Zephyr / nRF Connect SDK images for the nRF54H20, unsigned. The official files are in `official-firmware/`
  and checked by SHA-256 before every build.
* **Source builds:** the mouse image and the receiver's radio core are relinked from stock as relocatable units, with C from
  `fw/` replacing the hot path (`src/mouse_build.py`, `src/dongle.py`). The receiver's application core (dock screen) is still
  a patched stock image.
* **Checks:** the real stock code and ours run side by side in [Unicorn](https://www.unicorn-engine.org/): replaced functions
  against stock, the sensor read and radio paths, closed-loop simulations of the locks, the button logic on recorded bounce,
  the settings round trip, and the receiver's USB paths. Guards stop a build on stray writes, broken calls or initialised
  variables that would move stock's memory. Tests: `pytest tests/` ([README_testing.md](README_testing.md)).

## Documentation

| Document | What it covers |
|---|---|
| [CHANGELOG.md](CHANGELOG.md) | What changed in each version. |
| [plan/PLAN.md](plan/PLAN.md) | The plans and findings behind each feature. |
| [README_latency.md](README_latency.md) | Sensor-to-USB latency. |
| [README_lod.md](README_lod.md) | Lift-off distance. |
| [README_ko1_cfg.md](README_ko1_cfg.md), [README_ko1_flash.md](README_ko1_flash.md) | `ko1 cfg` and `ko1 fw` in full. |
| [README_e2e.md](README_e2e.md), [README_e2e_polling.md](README_e2e_polling.md) | End-to-end measurement and polling. |
| [README_rxservo.md](README_rxservo.md), [README_rx_layout.md](README_rx_layout.md) | The receiver's SOF servo, screen layout and sleep. |
| [README_fwir.md](README_fwir.md), [README_performance_ce_hyper_modes_analysis.md](README_performance_ce_hyper_modes_analysis.md) | Firmware IR tooling; which sensor script runs in which mode. |

## Credits

* **ADMIXUES** for being a giant repository of knowledge.
* **[XBAB Tech](https://xbabtech.com/blog/downshift/):** downshift research and register findings, including the frame-rate
  register `0x0653`.
* **[8e9nQxe](https://github.com/8e9nQxe/Wireless-mouse-firmware-reverse-engineering):** an IDA analysis of v01.06 / v01.07,
  used as a map. Every address here was re-derived from v01.09.02.05.
* **Debounce model:** QMK's `asym_eager_defer_pk` and ZMK's per-key debounce.
