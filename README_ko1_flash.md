# ko1_flash.py

Unofficial cross-platform (Linux, Windows, macOS) firmware tool for the CRDRAKO KO-ONE mouse. It does what the CRDRAKO web panel's update page
does (enter the bootloader, erase, program, verify, restart), plus two things the panel can't: read the firmware
back off the mouse (`dump`) and compare the mouse against a file (`verify`).

Python 3. Talks to `/dev/hidraw*` directly on Linux (no packages); on Windows/macOS it uses the `hidapi` package
(`pip install hidapi`). The transport lives in `ko1_hid.py`; the prebuilt `ko1` executable needs no Python at all
(`ko1 fw <command>` is this tool).

> Flashing firmware can brick a device. Read **Safety** first. Mouse only: the 8K receiver (dongle) is not
> supported.

## Requirements

* Linux (hidraw), Windows or macOS (`pip install hidapi`), and Python 3 or the prebuilt `ko1` executable.
* The mouse connected with its **USB cable** (wired: `373e:006a`), not through the receiver.
* Linux: root or a udev rule (see below); the examples use `sudo`. Windows/macOS: no root; on Windows close the
  CRDRAKO web panel first.

```bash
python3 ko1_flash.py udev-rule      # prints a rule; install it instead of using sudo
# put the printed line in /etc/udev/rules.d/99-crdrako.rules, then:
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

Sanity checks (skipped only by `--force`): the image must start at `0x0E067000`, its initial stack pointer must
point into RAM, its reset vector must be a Thumb address inside the image, and it must be under 1 MiB.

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

## Options (before the command)

| Option | Meaning |
|---|---|
| `--pid` / `--bl-pid` | Normal-mode and bootloader USB product IDs (defaults `0x006A` / `0xB06A`). |
| `--target N` | Target byte in packets (default `0`, the wired mouse). |
| `--node PATH` | Force a device path (`/dev/hidrawN`, or the path `list` prints on Windows/macOS) instead of auto-detecting. |
| `--backend auto\|hidraw\|hidapi` | HID backend; default hidraw on Linux, hidapi elsewhere. |
| `--delay S` | Delay after each packet in seconds (default `0.001`). |
| `--yes` | Skip the confirmation prompts. |

Example: `sudo python3 ko1_flash.py --yes verify out/patched_AB.hex`.

## Safety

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
| `No device found` | Check the cable and `lsusb | grep 373e`. `373e:006a` = normal, `373e:b06a` = bootloader (the tool handles both). |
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

Used on a real KO-ONE (firmware 1.9.2.5): a byte-exact `dump`, and a stock re-flash that verified and booted.
The packet builder was also checked byte-for-byte against the panel's own code on the stock image. Patched
images: see the main README for their status.
