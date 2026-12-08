# ko1_flash.py

Unofficial cross-platform (Linux, Windows, macOS) firmware tool for the CRDRAKO KO-ONE mouse **and its 8K
receiver** (`--device receiver`, see [Receiver](#receiver-8k-dongle)). It does what the CRDRAKO web panel's update page
does (enter the bootloader, erase, program, verify, restart), plus two things the panel can't: read the firmware
back off the device (`dump`) and compare the device against a file (`verify`).

Python 3. Talks to `/dev/hidraw*` directly on Linux (no packages); on Windows/macOS it uses the `hidapi` package
(`pip install hidapi`). The transport lives in `ko1_hid.py`; the prebuilt `ko1` executable needs no Python at all
(`ko1 fw <command>` is this tool).

> Flashing firmware can brick a device. Read **Safety** first. Receiver: `dump` and `flash` are confirmed on
> one receiver (backup identical to stock, canary booted). Always `dump` a backup first.

## Requirements

* Linux (hidraw), Windows or macOS (`pip install hidapi`), and Python 3 or the prebuilt `ko1` executable.
* The mouse connected with its **USB cable** (wired: `373e:006a`), not through the receiver.
* Linux: root or a udev rule (see below); the examples use `sudo`. Windows/macOS: no root; on Windows close the
  CRDRAKO web panel first.

```bash
python3 ko1_flash.py udev-rule | sudo tee /etc/udev/rules.d/70-crdrako.rules >/dev/null   # instead of using sudo
sudo udevadm control --reload && sudo udevadm trigger     # and replug the mouse
```

## Quick start

The examples use Linux syntax (`sudo python3 ko1_flash.py ...`). On Windows/macOS, or with the prebuilt exe, use
`ko1 fw ...` (or `python ko1_flash.py ...`) without `sudo`.

```bash
sudo python3 ko1_flash.py list                                   # is the mouse visible?
sudo python3 ko1_flash.py info                                   # firmware version (read-only)

# back up what is on the mouse (same layout as the official hex, so you can diff it)
sudo python3 ko1_flash.py dump --like official-firmware/54H_mouse_Cpurad_App_v01.09.02.05.hex -o backup.hex

# check a file without sending anything, then flash it
python3 ko1_flash.py flash out/patched_AB.hex --dry-run
sudo python3 ko1_flash.py flash out/patched_AB.hex

# confirm what is on the mouse
sudo python3 ko1_flash.py verify out/patched_AB.hex
```

While the mouse is in bootloader mode (during `flash`, `verify`, `dump`) the pointer does not work. Keep a
keyboard handy; the mouse restarts by itself when the command finishes.

## Commands

| Command | What it does |
|---|---|
| `list` | Show the HID interfaces for the mouse (normal and bootloader) and which is the config interface. |
| `info` | Read the running firmware version. Read-only; needs the mouse in normal mode. |
| `flash FILE.hex` | Check the image, enter the bootloader if needed, erase, program, verify, restart. |
| `verify FILE.hex` | Read the mouse's flash and compare it byte-for-byte with the file. Writes nothing. |
| `dump -o OUT.hex` | Read the firmware back from the bootloader into a hex file. |
| `enter-bl` / `exit-bl` | Jump into / leave the bootloader by hand. |
| `udev-rule` | Print a udev rule so you don't need root (Linux only). |

`flash`, `verify` and `dump` enter the bootloader automatically and ask `Enter bootloader now? [y/N]` first.
`verify` and `dump` leave the bootloader when done (add `--stay` to remain in it). `flash` always restarts the
mouse at the end.

### flash

```
ko1_flash.py flash FILE.hex [--dry-run] [--force]
```

1. Loads the hex and runs sanity checks (below). `--dry-run` stops here; it never opens a device.
2. If the mouse is running normally, reads its version and asks to enter the bootloader.
3. Waits for the bootloader, then asks `ERASE and reflash? ... Type YES`.
4. Erases, programs (4711 packets for the stock image), then reads everything back and compares.
5. Only if the read-back matches, restarts the mouse and prints the new version.

Sanity checks (skipped only by `--force`): the image must start where the stock image does (mouse
`0x0E067000`), its initial stack pointer must point into RAM, its reset vector must be a Thumb address inside
the image, and it must be under 1 MiB and under twice the stock image's size.

### dump

```
ko1_flash.py dump -o OUT.hex [--like FILE.hex] [--start ADDR] [--length N] [--stay]
```

Reads flash from the bootloader. By default it reads the size of the v1.9 mouse image from `0x0E067000`.
`--like FILE.hex` takes the address range **and the record layout** from an existing hex, so the output is
textually identical to that file when the contents match (`diff` then says `IDENTICAL`). Without `--like`,
the output uses plain 16-byte records, which hold the same bytes but won't `diff` cleanly against a vendor
file.

### verify

```
ko1_flash.py verify FILE.hex [--stay]
```

Prints `device flash matches FILE.hex` or stops at the first differing address. The reported firmware version
is the same for stock and patched builds, so use `verify` (not `info`) to tell which image is on the mouse.

## Receiver (8K dongle)

Same commands with `--device receiver` (before the command). The receiver is `373E:006B` normally and
`373E:B06B` in its bootloader, and it holds **two** images, one per MCU of the nRF54H20:

| MCU | Target byte | Image | Starts at | Size | What it runs |
|---|---|---|---|---|---|
| Cpuapp | `0` | `54H_dongle_Cpuapp_App_v01.09.02.05.hex` | `0x0E03A800` | 46148 | screen (`lcd_app`), button (`app_btn`) |
| Cpurad | `1` | `54H_dongle_Cpurad_App_v01.09.02.05.hex` | `0x0E0B1000` | 94212 | radio, USB, the panel protocol, bootloader entry |

```bash
ko1 fetch --receiver                                     # both stock receiver images, SHA-256 checked
ko1 fw --device receiver info                            # both MCUs' versions (read-only)

# 1. back up both images first (same layout as the official files: diff says IDENTICAL on a stock receiver)
ko1 fw --device receiver dump -o receiver_backup \
    --like official-firmware/54H_dongle_Cpuapp_App_v01.09.02.05.hex \
    --like official-firmware/54H_dongle_Cpurad_App_v01.09.02.05.hex     # -> receiver_backup_app.hex, _rad.hex

# 2. the canary: one byte changed in unreachable padding of each image (out/patch_spec_RXCANARY_*.json)
ko1 patch RXCANARY official-firmware/54H_dongle_Cpuapp_App_v01.09.02.05.hex official-firmware/54H_dongle_Cpurad_App_v01.09.02.05.hex
ko1 fw --device receiver flash patched_RXCANARY_APP.hex patched_RXCANARY_RAD.hex --dry-run
ko1 fw --device receiver flash patched_RXCANARY_APP.hex patched_RXCANARY_RAD.hex
ko1 fw --device receiver verify patched_RXCANARY_APP.hex patched_RXCANARY_RAD.hex

# 3. back to stock at any time
ko1 fw --device receiver flash official-firmware/54H_dongle_Cpuapp_App_v01.09.02.05.hex official-firmware/54H_dongle_Cpurad_App_v01.09.02.05.hex
```

* **`flash` takes both images** and writes them in one bootloader session, in the panel's order: enter the
  bootloader once, Cpuapp (erase, program, verify), Cpurad (erase, program, verify), then leave with target `1`.
  Each file goes to the MCU whose stock image starts at the same address; anything else is refused. To write
  only one, add `--single` (a path the panel never takes; prefer passing the stock file for the other MCU).
* `verify` and `dump` take one or both; `dump --mcu app|rad|both` (default both; with both, `-o` is a stem).
* Delays are the panel's per MCU: Cpuapp 1 ms per packet; Cpurad 4 ms per packet, 5 ms per 4 KiB block and
  5 ms per read-back. `--delay` only raises them.
* While the receiver is in its bootloader the wireless mouse does not work. Use the mouse's cable, a second
  mouse or the keyboard to run the commands.

**What is known about the receiver's flashing** (labels as in `plan/archive/tasks/AGENT_TASKS_NEXT.md`):

* **P** (panel source, `index-d61b9cb8.js` / `index-fc0939af.js`, `Config/env-models.json` model KO-ONE):
  bootloader `373E:B06B`, `Receiver4K8KFWFile_00` = Cpuapp, `_01` = Cpurad, `ReceiverOneMcuMultiHex 1`; the
  packets are the mouse's (`0xB0` class) with the MCU index in the target byte; the delays above.
* **V** (by script): `ko1 fw --device receiver` builds byte-identical program packets to a line-by-line port
  of the panel's hex reader and packet builder, for both receiver images and both canaries
  (`tests/test_ko1.py: test_program_packets_match_the_panel`); backup, flash, verify and exit work end to end
  against the two-MCU simulator (`tests/fake_hid.py`).
* **V**: the receiver's radio core enters its bootloader exactly like the mouse does: the same code writes
  `0xA55AA55A` to `0x2FC0FFFC` (RAM that survives the reset), waits 100 ms and resets (receiver `0x0E0B2BB6`,
  mouse `0x0E06FDA0`). The app core has no such handler; the request reaches the receiver through its radio
  core. Neither receiver image contains CRC/hash constants or its own size/end (`work/image_integrity.py`),
  the same as the mouse image, which boots patched.
* **Recovery:**
  * *A flash that stops part way* (unplug, error): the application is erased or incomplete and the bootloader
    stays up as `B06B`; run the same `flash` command again. (P: the panel's flow; V: simulator.)
  * *A flashed image that crashes on the Cpurad* (mouse): **V, recoverable (2026-11-30).** The bootloader is not only
    entered by the running image: the factory **boot selector** at 0x0E048000 (in front of the app, never written by an
    update) runs at every radio-core reset and starts the bootloader (0x0E053000) when (a) 0xA55AA55A sits at 0x2FC0FFFC
    *and* the reset reason (0x5301E4A4 bit 2) says software reset, or (b) P1.07, P1.09 and P2.05 all read low after 50 ms:
    **the wheel click and both side buttons held at power-up**. Also over SWD (plan/33). Receiver (V, 2026-12-06, plan/48): no button check in its selector; SWD (`rxbl yes`) starts its
    bootloader, and source builds enter it by themselves after two faults within 5 s of boot.
  * *A flashed image that crashes on the Cpuapp* (screen/button): **H**, probably recoverable, since the
    bootloader entry lives on the Cpurad. Unless the Cpurad waits on the Cpuapp at boot; not checked yet.

## Options (before the command)

| Option | Meaning |
|---|---|
| `--device mouse\|receiver` | Which device (default `mouse`). Sets the PIDs, image bases and delays. |
| `--pid` / `--bl-pid` | Normal-mode and bootloader USB product IDs (defaults per device: `0x006A`/`0xB06A`, receiver `0x006B`/`0xB06B`). |
| `--target N` | Target byte in packets (default `0`, the wired mouse). The receiver's MCUs use `0` and `1` automatically. |
| `--node PATH` | Force a device path (`/dev/hidrawN`, or the path `list` prints on Windows/macOS) instead of auto-detecting. |
| `--backend auto\|hidraw\|hidapi` | HID backend; default hidraw on Linux, hidapi elsewhere. |
| `--delay S` | Minimum delay after each packet in seconds (default `0.001`; a larger per-MCU panel delay wins). |
| `--yes` | Skip the confirmation prompts. |

Example: `sudo python3 ko1_flash.py --yes verify out/patched_AB.hex`.

## Safety

> **⚠ BRICK RISK: code that runs before USB is up.** On both the mouse and the receiver, an image that crashes before USB
> enumerates cannot be reached by `ko1` or the 0xB0 bootloader command any more.
> **This happened on 2026-11-29:** a trace build with the boot recorder (plan/32) left a mouse boot-looping, dead on USB.
> **Mouse recovery (verified 2026-11-30, both ways):**
> * **Button combo:** hold the **wheel click + both side buttons** while plugging the cable in (keep holding ~2 s). The
>   factory boot selector (0x0E048000, not part of any update file) then starts the bootloader (`373E:B06A`); flash the
>   official image with `ko1_flash.py flash official-firmware/54H_mouse_Cpurad_App_v01.09.02.05.hex`.
> * **SWD:** `tools/teensy/ko1_swdboot` (`dfu2`) on a Teensy 4.1 at the test pads (plan/33).
> **Receiver:** SWD on demand (the same Teensy at its test pads, `rxbl yes`: its bootloader, plan/48); source builds also enter the
> bootloader by themselves after two faults within 5 s of boot. Any build that adds or changes code on the start-up path (before USB and the
> link are up) must be proven on an emulated boot from reset before it is flashed, and must say so before the flash command.
> If you are not told a build is safe in this respect, ask.


* Plug the mouse straight into the computer, on AC power, and don't let the machine sleep during a flash.
* **Once it prints `erasing...` don't unplug or press Ctrl-C.**
* The tool never leaves the bootloader after a failed write or a failed verify. If a flash fails, the mouse
  is still in bootloader mode: do not unplug, fix the cause and run the same `flash` command again.
* The bootloader's erase command takes no address range, so assume the whole application area is erased.
* Keep a backup (`dump`) and the official image so you can always go back with
  `flash official-firmware/54H_mouse_Cpurad_App_v01.09.02.05.hex`.
* A harmless `(device reset during command: Protocol error; expected)` line appears when the mouse
  restarts. It is not an error.

## Troubleshooting

| Message | Meaning / fix |
|---|---|
| `permission denied` / `could not open` | Linux: use `sudo` or install the udev rule. Windows: close the CRDRAKO panel and other mouse software. macOS: grant Input Monitoring. |
| `No device found` | Check the cable and `lsusb | grep 373e`. `373e:006a` = normal, `373e:b06a` = bootloader (the tool handles both). Receiver: `373e:006b` / `373e:b06b`, and add `--device receiver`. |
| `not where either receiver image starts` | A receiver `flash`/`verify` got a file that is not a Cpuapp or Cpurad image (a mouse hex, for example). |
| `Timed out waiting for bootloader` | The mouse didn't re-enumerate in 20 s; check `lsusb` for `373e:b06a`. |
| `Refusing to flash: ...` | The file isn't a KO-ONE mouse image for this layout. Don't use `--force` unless you are sure. |
| `verify mismatch at 0x...` | Mouse and file differ at that address. The mouse stays in the bootloader. |
| Mouse dead after a command | Unplug and replug it once. |

## How it works

* Transport: 64-byte HID **feature reports**, report ID 0, to the vendor interface (the one whose HID
  descriptor has a 64-byte feature report).
* Packets: `[2]=target [3]=length [4]=0xB0 (bootloader class) [5]=command [6..]=args`. Commands: enter, erase
  (`0x01`), program (`0x02`), read-back (`0x83`), exit (`0x04`), bootloader version (`0x80`).
* Program packets carry up to 32 data bytes plus a 4-byte address; payload bytes are XORed with `0x55` on the
  wire. That is obfuscation, not encryption. No signature or key appears anywhere in the protocol.
* Retry logic mirrors the panel's: status `0xA1` is OK, a lower status means "still busy, poll", a higher one
  means "error, resend".
* The format was reverse-engineered from the panel's JavaScript and `Config/env-models.json` (model `KO-ONE`,
  normal `373E:006A`, bootloader `373E:B06A`).

## Status

Mouse: used on a real KO-ONE (firmware 1.9.2.5): a byte-exact `dump`, and a stock re-flash that verified and
booted. The packet builder was also checked byte-for-byte against the panel's own code on the stock image.
Patched images: see the main README for their status.

Receiver: used on a real receiver (stock v1.9.2.5): `dump` read both images back byte-identical to the official
files, and `flash` wrote the `RXCANARY` pair (one byte changed per core), which booted: the bootloader accepts
modified images. Details: `out/dongle_stats_report.md`.
