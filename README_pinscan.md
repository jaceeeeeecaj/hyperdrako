# Pin scan (`ABLODLOCKDBPINSCAN`, a diagnostic build)

**Status:** built and checked in emulation (`python tests/test_pinscan.py`). **Not yet run on a mouse.** Flash it only to take the
measurement, then flash your usual build back. Like the pin logger it has no click modes and none of the track or dynamic-lead code.

Why: to find the sensor's MOTION pin, if it is wired to the MCU at all (`out/analysis/eager_wake.md`, sections 8 and 9). The pin logger
watched only the 12 button pins and saw nothing while moving.

## What it does

On every report tick (the same place as the pin logger, before the sensor burst) it reads the input registers of P0, P1, P2 and P6, the
ports the stock image already reads, and counts per pin how often the level changed since the last tick (one byte per pin, stops at
255). Nothing is logged in time order: a run gives one count per pin.

A pin the firmware never configured has its input buffer disconnected and always reads 0. So by default (`--mode connect`) `start`
connects the input buffer of every pin whose PIN_CNF is still at its reset value (input, disconnected, no pull, GPIO control), and
`stop` / `show` put exactly those pins back. Direction, drive and pull are not changed, and no pin the firmware set up is touched.
`--mode pullup` also turns the pull-up on for those pins during the run (for an open-drain output); `--mode readonly` touches nothing.

## Use

```
sudo ./ko1 install mouse --build pinscan --clock 128 --irq-level 3 --skip-tests --no-backup
sudo ./ko1 cfg pinscan clear
sudo ./ko1 cfg pinscan start          # then: move the mouse for ~5 s, no clicks
sudo ./ko1 cfg pinscan show --label moving --rate 4000
sudo ./ko1 cfg pinscan start          # then: hands off for ~5 s
sudo ./ko1 cfg pinscan show --label idle --rate 4000
sudo ./ko1 cfg pinscan start          # then: move again, no clicks
sudo ./ko1 cfg pinscan show --label moving --rate 4000
sudo ./ko1 cfg pinscan diff
```

Run `start` and `show` from the keyboard (arrow up, enter): a click counts on the button pins. `show` saves each run in
`pinscan_runs.json`; `diff` prints one column per run and marks a pin that changed in every `moving` run and in no `idle` run as the
**MOTION candidate**. Pins that change in every run are LEDs, PWM or floating inputs. If no pin is a candidate, try once more with
`start --mode pullup`. If that also finds nothing, MOTION is very likely not wired to the MCU.

## Safety

* The only pin configuration it writes is the input-buffer bit (and in `pullup` mode the pull) of pins at their reset value, and it puts
  them back on `stop` / `show` and before every new `start`. A power cycle also resets them.
* RAM: bytes 0..103 of the stats block, as the pin logger. Cost while not counting: 4 instructions per tick; while counting about 40.
* Commands (GET `0x96`, length 2, `[7]`): `0xD7` start read only, `0xD3` start with connect, `0xD4` start with pull-up (reply: pins
  connected), `0xD1` stop and restore, `0xD5` / `0xD6` read the block. The commands live in the free tail behind the image (code first run
  by a user command); the tick code is in the stock cave.
* Checked (`out/stats_patch.py check`): 600 tick cases and 160 command cases against a reference model, every PIN_CNF write compared,
  start-then-stop restores every pin, the write guard; three planted faults (no restore, connecting a configured pin, no saturation) each
  fail on their check. The pin count per port (12, 12, 12, 14) is from the nRF54H20 datasheet (H): pins above it are never read or
  written.
