# crdrako-ko-one-firmware-patching

Tools and a patch to remove the **DPI downshift** from the CRDRAKO KO-ONE's stock firmware (v01.09.02.05),
plus a flasher and configurator (Linux, Windows, macOS) so you don't need the web panel.

Unofficial and unaffiliated with CRDRAKO, WLmouse, PixArt or Nordic. Flashing firmware can brick a device and
may void your warranty. You do this at your own risk.

## Contents

- [Why](#why)
- [What the patch does](#what-the-patch-does)
- [AB + LOD firmware (ABLOD)](#ab--lod-firmware-ablod) (any lift-off distance, saved per profile, plus sensor research tools)
- [Windows](#windows) (end-to-end: setup, patch, dump, flash, configure)
- [Requirements](#requirements)
- Steps
  1. [Get the official image](#1-get-the-official-image)
  2. [Apply the patch](#2-apply-the-patch)
  3. [Dump (back up) the firmware on the mouse](#3-dump-back-up-the-firmware-on-the-mouse)
  4. [Flash](#4-flash)
  5. [Check it](#5-check-it) ([going back to stock](#going-back-to-stock), [if something goes wrong](#if-something-goes-wrong))
- [Documentation](#documentation) (the other READMEs in this repo)
- [Also in this repo](#also-in-this-repo)
- [Status](#status)
- [How it works, briefly](#how-it-works-briefly)
- [Credits](#credits)

## Why

The KO-ONE uses a PixArt **PAW3950** sensor. At slow hand speeds the sensor temporarily caps its own DPI to a
"downshift DPI" held in a few registers. At high DPI settings this makes slow movement feel stuck and then jump
as you speed up. The community write-up
[Investigating and fixing PAW3950 DPI downshifts](https://xbabtech.com/blog/downshift/) (XBAB Tech) shows it
is just register settings that a manufacturer can change. CRDRAKO's firmware sets the cap to **4000 DPI** or
**7500 DPI** depending on the sensor mode, and exposes no switch for it. This repo changes those register
writes in the firmware image.

## What the patch does

The mouse firmware (the radio-core image) loads the sensor's settings from six straight-line register scripts,
one per sensor mode. Which script runs depends on Hyper mode, Competition mode, polling rate and DPI, so **all
six are patched**. Every edit is a few bytes changed in place: same file size, no code added, nothing else
touched. The receiver (dongle) firmware is not modified.

| Profile | What changes | Edits | Bytes |
|---|---|---|---|
| **B** | register `0x0544` gets `0x45` instead of `0x05` (an alternative switch the article reports disables downshift) | 6 | 6 |
| **A** | the downshift DPI cap is raised to 30000 (the sensor maximum) in every script | 28 | 38 |
| **AB** | both | 34 | 44 |
| **LOD** | LOD research build: raw LOD codes, sensor register poke/peek (see [README_lod.md](README_lod.md)) | 52 | 123 |
| **ABLOD** | AB + LOD | 86 | 167 |
| **ABLODLOCK** | ABLOD + sensor-read phase lock, **on by default** (see [README_latency.md](README_latency.md)); emulation-checked | 236 | 572 |
| **ABLODSTATS** | ABLODLOCK + on-mouse telemetry, sensor and radio, switchable (research; see [README_stats.md](README_stats.md)) | 557 | 1385 |
| **ABLODDB** / **ABLODLOCKDB** / **ABLODSTATSDB** | ABLOD / ABLODLOCK / ABLODSTATS + click debounce (instant press, debounce after the click) and the hyper-fps switch (Hyper at 20k), both live-settable (see [README_debounce.md](README_debounce.md)); emulation-checked | 215 / 391 / 721 | 500 / 982 / 1820 |

* **B** is the smallest change but its effect rests on the article's observation, and side effects are unknown.
* **A** is the article's documented fix. Expected side effect: possible 1-count cursor jitter at rest above
  roughly 7000 DPI.
* The commands in this guide use **AB** (both changes together; it is also the default of `ko1 patch`). If you see
  cursor jitter at rest at high DPI (A's expected side effect), go back to **B**, the smallest change, or to stock.
* **ABLOD** is AB plus the LOD changes. It is described in the next section.
* **ABLODLOCK** is ABLOD plus the sensor-read phase lock (on by default; `ko1 cfg lock-off` turns it off until the
  next power-up). **ABLODSTATS** is ABLODLOCK plus counters read with `ko1 cfg stats`. It reuses the two unreachable sensor scripts
  (perf modes 1 and 3), so their AB edits are dropped; see [README_stats.md](README_stats.md).

## AB + LOD firmware (ABLOD)

**ABLOD** is the AB downshift fix plus a reworked LOD (lift-off distance) path. It's for owners who find the
KO-ONE stops tracking too close to the pad, even at "2 mm". The full background, measurements and experiment
plan are in [README_lod.md](README_lod.md).

### Why

On stock firmware, LOD is one sensor register (page `0x18`, reg `0x7A`), and the firmware can only ever write
three fixed values to it: `0x00` for "0.7 mm", `0x85` for "1 mm" and `0x8F` for "2 mm". The protocol also
rejects any other value with reply `0xA2`. Nothing lets you go past the vendor's "2 mm".

### What ABLOD changes

On top of AB, about 123 more bytes change, all in place, keeping the same file size:

| Change | Effect |
|---|---|
| **Saved raw LOD, any value 0–255** | The LOD byte saved in each profile is written to sensor register `0x18:0x7A` as-is. It's re-applied at boot, on wake and on profile switch. The panel presets keep working: `1` gives 1 mm (`0x85`), `2` gives 2 mm (`0x8F`), and `0x87` gives 0.7 mm (`0x00`). |
| **Presets you can rebuild** | `--lod1` / `--lod2` change what the panel's 1 mm and 2 mm (and the LOD button) write. |
| **`poke` / `lod-poke`** | Write any sensor register live, without reflashing. Nothing is saved: a replug undoes it. |
| **`peek` / `watch`** | Read page-0 sensor registers live, such as surface quality (SQUAL), shutter, motion and lift flags. |

Code that was replaced is either rewritten to behave the same (the LOD handler, the sensor-read message), or
is a branch that never runs on this mouse (the protocol path for sensor backend 2; the PAW3950 is backend 3).

### Build and flash

```powershell
.\ko1 patch ABLOD official-firmware\54H_mouse_Cpurad_App_v01.09.02.05.hex -o patched_ABLOD.hex
Get-FileHash -Algorithm SHA256 patched_ABLOD.hex      # 4bfe6664a71c75496ab3cd5d0a8c8aba62fc65b10ddc099502b2c6d4958d7598
.\ko1 fw flash patched_ABLOD.hex --dry-run
.\ko1 fw flash patched_ABLOD.hex
.\ko1 fw verify patched_ABLOD.hex
```

`ko1 patch` has to end with `RESULT: PASS` twice. The first PASS is the standard verifier: bytes, layout,
instruction decoding and the sensor-script write logs. The second is `out/lod_patch.py check`, which runs all
256 LOD values, around 200 pokes and 128 peeks through the real code in an emulator. The spec is
`out/patch_spec_ABLOD.json`, version 3; `out/SHA256SUMS` lists every checksum. Dump a backup first, as described
in [Windows](#windows).

### Use it

```powershell
.\ko1 cfg lod-poke 101            # try a value instantly (decimal or 0x65), not saved
.\ko1 cfg set lod-raw 101         # save it in the active profile
.\ko1 cfg get lod-raw             # read it back (shown in hex: 0x65)
.\ko1 cfg set lod-mm 1.5          # or save by estimated mm (0x8A); see README_lod.md, "Estimating millimetres"
.\ko1 cfg get lod-mm              # estimate for the saved value
.\ko1 cfg set lod 2               # back to the panel's 2 mm preset
```

To put your value behind the panel's buttons, so the panel and the LOD button use it:

```powershell
.\ko1 lod spec --base AB --lod1 0xC0 --lod2 0xFF -o patch_spec_mine.json
.\ko1 patch patch_spec_mine.json official-firmware\54H_mouse_Cpurad_App_v01.09.02.05.hex -o patched_mine.hex
```

Research tools (see [README_lod.md](README_lod.md)):

```powershell
.\ko1 cfg watch 0x07 0x02          # live SQUAL plus motion/lift flags (SQUAL alone also works on stock)
.\ko1 cfg peek 0x15                # read one page-0 register
.\ko1 cfg poke 0x0C 0x4E 0x08      # write any register (page, reg, value), not saved
.\ko1 cfg setdown --seconds 10     # time from landing to first cursor movement (Windows)
.\ko1 cfg gaps --seconds 10        # cursor-stall statistics for ANY mouse, to compare mice (Windows)
```

### Notes and limits

* **Presets:** `set lod-raw` can't store exactly `1`, `2` or `0x87` as raw values, because those are the panel
  presets. If you need one of them, put it behind a preset with `--lod1` / `--lod2`. `--lod1` can't be `0x02` or
  `0x87`, and `--lod2` can't be `0x87`, because the presets are checked one after another and would turn into
  each other.
* **The panel:** it shows a raw value as a strange number (for example `0x10` as "16 mm"). That's only a label.
  Choosing an LOD in the panel replaces your saved raw value.
* **Unknown register meaning:** there's no public datasheet for `0x18:0x7A`. The vendor's own values suggest bit 7
  turns the feature on and the low bits set a threshold, with higher meaning longer, but that's inferred. Measure
  with your own mouse and pad.
* **What it doesn't fix yet:** the occasional late pick-up after a quick lift and land. The firmware's input path
  doesn't hold motion back. The cause is either the sensor's own settings or the dongle, which hasn't been tested
  apart from the cable yet. See [Landing behaviour](README_lod.md#landing-behaviour) for the code findings and
  measurements.
* **Over the dongle:** `poke` and `peek` work through the 8K dongle as well, but keep A/B measurements on one
  connection.
* **Going back:** flash the official image or `patched_AB.hex`.

## Windows

End to end on 64-bit Windows 10/11 with **no Python installed**. Everything runs from the repo folder in one
PowerShell window. The first command sets up a private Python inside `.ko1-env\` (no installer, no admin rights, no
PATH or registry change; `.\ko1 clean` or deleting the folder removes it). Like the rest of this repo, the Windows
path is **untested on a real mouse by its author**: do the read-only steps and the dump first, and flash only after
they look right.

**Before you start**

* The mouse on its **USB cable** (wired, not the receiver), plugged straight into the PC, on AC power.
* The CRDRAKO web panel (and its browser tab) and any other mouse software **closed**: they hold the device open.
* A **keyboard** within reach: the pointer is dead while the mouse is in bootloader mode.
* Internet for the first run only (about 70 MB). For a machine without internet see *Offline machine or a single exe* at the end of this section.

**1. Get the repo**

Download the ZIP and extract it to `C:\ko1`, or `git clone <this-repo-url> C:\ko1`. Then open PowerShell in that folder:

```powershell
cd C:\ko1
```

Keep the path short: the bundled Python has deep folders and Windows limits paths to 260 characters.
Optional: `$env:Path += ";$PWD"` lets you type `ko1` instead of `.\ko1` for the rest of the session.

**2. First run (sets itself up)**

```powershell
.\ko1 diag
```

The first run downloads a standalone Python and the pinned `hidapi`/`unicorn`/`capstone` wheels (all SHA-256 checked),
then prints what Windows sees. You want `using backend: hidapi` and one line per HID interface of the mouse
(`373E:006A`). `no CRDRAKO device ... found` means: check the cable, port and that the mouse is not on the dongle.

**3. Check the connection (read-only, sends one version query)**

```powershell
.\ko1 fw list         # one interface should be marked "config interface"
.\ko1 fw info         # firmware: 1.9.2.5 means the Windows transport works
```

Stop here if `info` fails. If `list` cannot decide which interface to use, copy the path it shows for the vendor
interface and add `--node "<path>"` to every `fw` and `cfg` command below.

**4. Get the official image**

```powershell
.\ko1 fetch           # re-downloads official-firmware\54H_mouse_Cpurad_App_v01.09.02.05.hex and checks its SHA-256
```

The repo already ships a copy, so this is optional. The expected SHA-256 is
`fd5bc42050cfc26d5e415fe208dd44560ed09ffe512a030f870a546459ae95d6`.

**5. Back up what is on the mouse**

```powershell
.\ko1 fw dump --like official-firmware\54H_mouse_Cpurad_App_v01.09.02.05.hex -o backup.hex
Get-FileHash -Algorithm SHA256 backup.hex, official-firmware\54H_mouse_Cpurad_App_v01.09.02.05.hex
```

Answer `y` to `Enter bootloader now?`. The pointer freezes for about a minute, then the mouse restarts by itself. On a
stock 1.9.2.5 mouse the two hashes are identical, which is the best proof that discovery, bootloader entry, reads and
the Windows transport all work. If they differ, **do not flash**. The first time, Windows may spend a few seconds
installing the bootloader device; if the wait times out, run the same command again.

**6. Patch the official firmware (offline, no mouse involved)**

```powershell
.\ko1 patch official-firmware\54H_mouse_Cpurad_App_v01.09.02.05.hex -o patched_AB.hex
```

This applies the patch and then runs the independent verification, and must end with `RESULT: PASS`. The default
profile is `AB` (both changes); you can name another one first, e.g. `.\ko1 patch B <hex> -o patched_B.hex`, as
described in [What the patch does](#what-the-patch-does). Optional check that you got the published file
(`patched_AB.hex` should be `412601a83ca9a0a6b85857880744f1546eb2e1552cf03b7a4a03a8ac80f476cd`; the other hashes are in
`out\SHA256SUMS`):

```powershell
Get-FileHash -Algorithm SHA256 patched_AB.hex
```

**7. Flash**

```powershell
.\ko1 fw flash patched_AB.hex --dry-run    # checks the image, sends nothing to the mouse
.\ko1 fw flash patched_AB.hex              # the real thing
```

It asks `Enter bootloader now?` (`y`), then `ERASE and reflash? ... Type YES`. It erases, programs 4711 packets, reads
everything back and compares, and restarts the mouse only if the read-back matches. **Do not unplug it while it runs.**
Afterwards, confirm what is on the mouse:

```powershell
.\ko1 fw verify patched_AB.hex             # read-only, byte-for-byte comparison
```

**8. Test and configure**

```powershell
.\ko1 cfg info                 # firmware versions, battery, profile
.\ko1 cfg show                 # all settings of the active profile
.\ko1 cfg get dpi-now
.\ko1 cfg set polling 8000
.\ko1 cfg dpi-set 30000        # change the active DPI stage
```

Then try the slow-movement test from [5. Check it](#5-check-it). If you see cursor jitter at rest at high DPI, repeat
steps 6 and 7 with the smaller profile `B`. `cfg` works over the cable or the 8K receiver (`--via wired` or `--via receiver` if both are
connected), reads back every write, and never sends bootloader commands.

**Going back to stock**

```powershell
.\ko1 fw flash official-firmware\54H_mouse_Cpurad_App_v01.09.02.05.hex
```

**If something goes wrong**

| Symptom | What to do |
|---|---|
| Pointer dead after a failed or aborted run | The mouse is probably still in bootloader mode: `.\ko1 fw exit-bl`, or unplug and replug it. A dump never writes flash. |
| A flash stopped halfway | Do **not** unplug. Run the same `flash` command again; it detects bootloader mode and carries on. |
| `could not open` | Something else holds the device. Close the CRDRAKO panel and other mouse software. |
| `could not pick a unique config interface` | Use `--node "<path from .\ko1 fw list>"`. |
| First-run setup fails | It needs PowerShell 5+ and `tar.exe` (both built into Windows 10 1803+), internet, and no security tool blocking the downloads. Fix that and run `.\ko1 setup` to retry. |
| SmartScreen or antivirus complains | The scripts are unsigned. Read `ko1.cmd` and `setup.ps1` (both short), then choose *More info > Run anyway*. |
| Anything else | Run `.\ko1 diag` and `.\ko1 fw list` and include their output in a bug report. |

**Offline machine or a single exe**

* **Offline machine:** on any machine with internet and Python 3 run `python ko1_setup.py --pack`. Unzip the resulting
  `dist\ko1-offline.zip` (it contains the tools, the private Python, the wheels and the official image) to a short path on
  the offline PC and run the same `.\ko1 ...` commands. Nothing is downloaded there.
* **Single `ko1.exe`:** see [Requirements](#requirements) (`python build.py`, or the Wine route from Linux).
* **Remove everything:** `.\ko1 clean`, then delete the folder. Nothing was installed system-wide.

## Requirements

The mouse connected with its **USB cable** (wired, not the receiver), plugged straight into the computer on AC
power, and a keyboard handy: the pointer stops working while the mouse is in bootloader mode.

Pick one way to run the tools:

| | What you need | Command prefix used below |
|---|---|---|
| **Windows, scripted private Python** (recommended) | nothing: `ko1.cmd` fetches a private Python on first run | `ko1` |
| **Prebuilt `ko1` executable** (Windows, macOS, Linux) | nothing, no Python | `ko1` |
| **Python 3 from source, Linux** | Python 3, no extra packages | `sudo python3 ko1.py` |
| **Python 3 from source, Windows/macOS** | Python 3 and `pip install hidapi` | `python ko1.py` |

* **Windows, scripted private Python:** open PowerShell in the repo folder and type `.\ko1 diag`. The first run
  executes `setup.ps1`, which downloads a standalone Python 3.12 (SHA-256 pinned) and then hands over to
  `ko1_setup.py`, which fetches the pinned hidapi/unicorn/capstone Windows wheels into `.ko1-env\` inside the repo
  (about 70 MB). No admin rights, no PATH change, no registry, no system Python needed or touched. `ko1 clean`
  deletes it, `ko1 setup` redoes it. Needs internet once, 64-bit Windows 10 1803+ (built-in `tar.exe`).
  Tip: `$env:Path += ";$PWD"` in that terminal lets you type `ko1 ...` from any folder.
* **The setup phase runs from Windows, Wine or Linux:** `ko1_setup.py` is plain standard-library Python (it needs no
  PowerShell, `tar` or `pip`), so any of these builds the identical `.ko1-env`:
  `python3 ko1_setup.py` (Linux/macOS host), `python ko1_setup.py` (Windows), or
  `wine .ko1-env/python/python.exe ko1_setup.py` (the Windows Python under Wine). Wine itself has no PowerShell, so
  `ko1.cmd`'s first-run auto-setup cannot work there; run `ko1_setup.py` once instead.
* **Offline Windows VM:** on any machine with internet run `python3 ko1_setup.py --pack` (or `python ko1_setup.py --pack`).
  It writes `dist/ko1-offline.zip` (~37 MB) containing the tools, the private Python, the wheels and the official
  firmware image. Unzip it on the VM and run `.\ko1 diag`: nothing is downloaded because `.ko1-env` is already there.
* **One-shot offline build with a Wine proof:** `./build_offline.sh` (Linux/macOS with internet) runs the setup, stages the
  package, proves it under Wine if installed, and writes `dist/ko1-offline-windows.zip` plus its SHA-256. On the VM unzip
  to a short path such as `C:\ko1` and run `.\ko1 diag`.
* **Build `ko1.exe` from Linux with Wine (no Windows machine needed):** the exe is built by PyInstaller running on the
  private Windows Python under Wine. On a machine with internet, from the repo folder:
  ```bash
  python3 ko1_setup.py --with-build          # fetches the private Python + wheels + PyInstaller into .ko1-env
  export WINEPREFIX=$HOME/.wine-ko1 WINEDEBUG=-all
  wine cmd /c "ko1.cmd build-exe"            # about a minute; writes dist/ko1.exe
  wine dist/ko1.exe diag                     # quick check
  ```
  Run it from an ordinary terminal (if Wine says `Invalid handle` at Python start-up you launched it with no console
  attached, e.g. from a detached background job). The same `ko1.cmd build-exe` works on real Windows once
  `ko1_setup.py --with-build` (or `ko1 setup` plus `python ko1_setup.py --with-build`) has run. Wine has no USB access, so
  it can build and smoke-test the exe but not talk to a mouse.
* **Executables:** download `ko1-<your-os>.zip` from the releases page (or the CI artifacts of the
  [build workflow](.github/workflows/build.yml)), or build your own with `pip install -r requirements-build.txt hidapi`
  then `python build.py` (PyInstaller cannot cross-compile: build on the OS you target).
* **Linux:** use `sudo`, or run `ko1 fw udev-rule`, install the line it prints into
  `/etc/udev/rules.d/99-crdrako.rules`, reload udev, replug the mouse, and drop the `sudo`.
* **Windows:** no driver or setup. Close the CRDRAKO web panel and any other mouse software first, and run from an
  ordinary terminal. If Windows SmartScreen or antivirus complains about the unsigned exe, build it yourself
  (`python build.py --onedir`) or run from source.
* **macOS:** if opening fails, allow your terminal under *System Settings > Privacy & Security > Input Monitoring*.
* If a step cannot find the right HID interface, run `ko1 diag` and `ko1 fw list` and pass the path it shows with
  `--node`. Include the `ko1 diag` output in bug reports.

`ko1` is a thin wrapper: `ko1 fw ...` is `ko1_flash.py`, `ko1 cfg ...` is `ko1_cfg.py`, `ko1 patch` / `ko1 check` /
`ko1 emulate` run the unmodified scripts from `out/`, and `ko1 fetch` downloads the official image with the SHA-256
check below. Everything in the steps below also works as `ko1 fw ...` etc. The Windows/macOS HID
transport is covered by simulated-device tests (`python tests/test_ko1.py`) but, like the rest, is **untested on a
real mouse by its author**: start with `list` / `info` / `dump`, and only then flash.

## 1. Get the official image

Download it into `official-firmware/` (skip the `curl` if the file is already there):
```bash
mkdir -p official-firmware
curl -o official-firmware/54H_mouse_Cpurad_App_v01.09.02.05.hex \
  https://panel.crdrako.com/Config/fwfiles/TD013/54H_mouse_Cpurad_App_v01.09.02.05.hex
sha256sum official-firmware/54H_mouse_Cpurad_App_v01.09.02.05.hex
```
Expected SHA-256: `fd5bc42050cfc26d5e415fe208dd44560ed09ffe512a030f870a546459ae95d6`. If it differs, stop: the
patch was made for a different file.

## 2. Apply the patch

```bash
python3 out/apply_patch.py  official-firmware/54H_mouse_Cpurad_App_v01.09.02.05.hex out/patch_spec_AB.json out/patched_AB.hex
python3 out/verify_patch.py official-firmware/54H_mouse_Cpurad_App_v01.09.02.05.hex out/patched_AB.hex out/patch_spec_AB.json
ko1 fw flash out/patched_AB.hex --dry-run
```

With the `ko1` wrapper (any OS, no Python needed), steps 1 and 2 are just:
```
ko1 fetch
ko1 patch official-firmware/54H_mouse_Cpurad_App_v01.09.02.05.hex -o out/patched_AB.hex
ko1 fw flash out/patched_AB.hex --dry-run
```
`ko1 patch` applies the profile and then runs the independent verification (`ko1 check`) automatically.
`verify_patch.py` must print `PASS`. The dry run sends nothing to the mouse.

## 3. Dump (back up) the firmware on the mouse

```bash
ko1 fw dump --like official-firmware/54H_mouse_Cpurad_App_v01.09.02.05.hex -o backup.hex
diff official-firmware/54H_mouse_Cpurad_App_v01.09.02.05.hex backup.hex && echo IDENTICAL
```
Answer `y` when asked. The mouse drops out for a few seconds and comes back on its own. `IDENTICAL` means the
mouse held the stock firmware and `backup.hex` is a good copy. Keep it.

## 4. Flash

```bash
ko1 fw flash official-firmware/54H_mouse_Cpurad_App_v01.09.02.05.hex       # harmless test image, check the mouse still works
ko1 fw flash out/patched_AB.hex    # the patch
```
Answer `y`, then type `YES`. It erases, programs and verifies, then restarts the mouse. Do not unplug or press
Ctrl-C once it says `erasing...`.

## 5. Check it

```bash
ko1 fw verify out/patched_AB.hex
```
This compares the mouse against the file. (The reported version number is the same for stock and patched, so
use this, not `info`.) To test the downshift itself: set independent X/Y DPI to **2000 / 30000** (in the
CRDRAKO panel, or `ko1_cfg.py`, below), then draw a slow 45-degree diagonal in Paint. With the fix the line keeps
the same steep angle at slow and fast speeds. If it bends when you go slow, flash `patched_A.hex` the same way
(`out/patch_spec_A.json`).

### Going back to stock

```bash
ko1 fw flash official-firmware/54H_mouse_Cpurad_App_v01.09.02.05.hex
```

### If something goes wrong

* A flash fails partway: **do not unplug**. The mouse is still in bootloader mode; run the same `flash`
  command again.
* The mouse does not come back after a flash or dump: unplug and replug it once.
* Don't press "Update" in the CRDRAKO web panel afterwards; it puts the stock firmware back.

## Documentation

| Document | What it covers |
|---|---|
| [README_ko1_flash.md](README_ko1_flash.md) | `ko1_flash.py`: dump, verify and flash the firmware over USB, with safety notes and troubleshooting. |
| [README_lod.md](README_lod.md) | Lift-off distance: why stock LOD is capped, what the `LOD`/`ABLOD` builds change, landing-behaviour findings, the research tools and the experiment plan. |
| [README_ko1_cfg.md](README_ko1_cfg.md) | `ko1_cfg.py`: configure the mouse (polling, DPI, LOD, modes...), including a protocol reference. |
| [README_performance_ce_hyper_modes_analysis.md](README_performance_ce_hyper_modes_analysis.md) | Analysis of the Competition and Hyper sensor modes and what they mean for performance. |
| [README_e2e_polling.md](README_e2e_polling.md) | Polling rate and CE traced end to end (sensor timer, radio, dongle, USB), sensor frame-rate registers, and the `link` monitor. |
| [README_stats.md](README_stats.md) | `ABLODSTATS` research firmware: on-mouse counters for the suspected failure points, read live with `ko1 cfg stats`. |
| [README_debounce.md](README_debounce.md) | Click debounce builds: how the stock debounce delays every click, the eager-press / deferred-release override and `ko1 cfg debounce-*`. |
| [README_latency.md](README_latency.md) | End-to-end latency budget (sensor → radio → receiver → USB), the biggest lever (sensor read vs radio slot phase) and how to measure it. |
| [CRDRAKO_54H_mouse_firmware_arch_analysis_en.md](CRDRAKO_54H_mouse_firmware_arch_analysis_en.md) | Third-party reverse-engineering analysis of the firmware architecture (builds v01.06 / v01.07) by 8e9nQxe, kept for reference. See [Credits](#credits). |
| [out/report.md](out/report.md) | Verification report for the patch builds: every check and its result. |
| [`AGENT_TASK_*.md`](.) | The instructions that were given to an AI agent for each analysis task (downshift patch, mode performance, LOD). |

## Also in this repo

* [`ko1_flash.py`](README_ko1_flash.md): reimplements the panel's firmware update over HID (`dump`, `verify`, `flash`, `enter-bl`,
  `exit-bl`).
* [`ko1_cfg.py`](README_ko1_cfg.md): configure the mouse (Linux/Windows/macOS), over the 8K receiver or the cable, without the web panel
  (`show`, `set polling 8000`, `dpi-set 30000`, `set lod 1`, ...), plus the LOD and sensor-research commands
  (`set lod-raw`, `lod-poke`, `poke`, `peek`, `watch`, `setdown`, `gaps`). The read commands and the LOD and
  research commands have been used on a real KO-ONE; the other write commands have only been tested against a
  simulated mouse.
* `out/lod_patch.py`: builds the `LOD`/`ABLOD` specs (`ko1 lod spec`) and checks them in the emulator
  (`ko1 lod check`).
* `out/stats_patch.py`: builds the `ABLODSTATS` spec (`stats_patch.py spec`, needs keystone) and checks the
  telemetry hooks against stock behaviour in the emulator (`stats_patch.py check`, run by `ko1 patch`).
* `out/debounce_patch.py`: the click-debounce model, traces and emulation checks (the DB builds are made by
  `stats_patch.py spec --features …,db`).
* `out/`: patch specs, patched images, the verification report and the analysis outputs (`out/report.md`).
* `AGENT_TASK_*.md`: instructions used to have an AI agent do the firmware analysis.

## Status

* Offline checks passed for every profile and the canary: byte diff, instruction diff, hex integrity, emulated
  sensor write logs, and an independent verifier (see `out/report.md`).
* The flashing tool has been used on a real KO-ONE (v1.9): byte-exact dump and a verified stock re-flash.
* The `ABLOD` research build has been used on a real KO-ONE. Raw LOD values from `0x80` up, `poke`, `peek`,
  `watch`, `setdown` and `gaps` all worked; `peek` also worked through the 8K dongle. Saved raw values below `0x80`
  (version 3 of the spec) are checked in the emulator but not yet confirmed on a mouse.
* On-device effect of the downshift patches: _add your results here._

## How it works, briefly

The firmware is a raw Zephyr / nRF Connect SDK image for the nRF54H20 radio core at `0x0E067000`. No signature
or checksum was found in it, and the bootloader's update protocol (HID feature reports, payload XOR `0x55`)
carries no key. The sensor is set up through register writes (`movs r1,#value; movs r0,#reg; bl write_reg`),
which is why a patch can be a handful of immediate bytes.

## Credits

* **Downshift research and the register findings:** [XBAB Tech](https://xbabtech.com/blog/downshift/).
* **Firmware architecture analysis:** [8e9nQxe](https://github.com/8e9nQxe/Wireless-mouse-firmware-reverse-engineering),
  [CRDRAKO 54H mouse firmware architecture and behavior analysis](https://github.com/8e9nQxe/Wireless-mouse-firmware-reverse-engineering/blob/main/CRDRAKO/CRDRAKO_54H_mouse_firmware_arch_analysis_en.md)
  (an IDA analysis of builds v01.06 / v01.07). It was used as a map of the firmware (the sensor script
  families, mode selection, protocol groups, threads) to orient this work. Every address and claim in this
  repo was re-derived from the v01.09.02.05 image.
