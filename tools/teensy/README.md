# Teensy 4.1 SWD adapter and probe (tools/teensy/ko1_swdboot)

**Build** (PlatformIO from the repo's venv, build only, never `-t upload`):

    cd tools/teensy && ../.venv-pio/bin/pio run

**Flash** with teensy_loader_cli (next to the repos, `/app/teensy_loader_cli`; needs libusb-0.1-4):

    /app/teensy_loader_cli --mcu=TEENSY41 -s -w -v tools/teensy/.pio/build/teensy41/firmware.hex

`-s` soft-reboots the running sketch into the bootloader (HalfKay, lsusb 16c0:0478), `-w` waits for it. If the loader hangs after `-s`
(the container can miss the re-enumeration), stop it and run it again without `-s`. "Booting" at the end means done; the sketch is back on
`/dev/ttyACM0` a few seconds later.

**Talk to it:** `python3 work/teensy.py CMD ...` (one command per call; lines end in a carriage return only; one program on the port at a time).

**Pins:** SWD to the mouse (plan/33); pin 18 the sensor's NCS (through 1 k), pin 16 MOTION, pin 14 the light probe (A0); GND shared.

**Probe commands (no firmware on the mouse involved):**
* `rgap S MIN`: every sensor read (NCS falls grouped into reads) for S s; prints each read interval >= MIN us as it happens
  (`G ms gap_us falls_before`), reads and MOTION falls per second (`S`), then the interval histogram and falls per read.
* `wake K GAP` (work/wake.py), `frxe N` (work/fs_phase.py), `frx N`, `adc`, `led*`: see the comments in the sketch.
