# Button-pin logger (`ABLODLOCKDBPINLOG`, a diagnostic build)

**Status:** built and checked in emulation. **Not yet run on a mouse.** Flash it only to take a measurement, then flash the
production build back (`ABLODLOCKDBTRACKCLICKRX`). It has no dock feed and none of the track or dynamic-lead code.

Why: to find out, without opening the mouse, which of the three candidate pins of the left and right switches are really wired,
and whether a switch has both a normally-open and a normally-closed contact on pins (`out/spdt_report.md`). A real SPDT contact
pair changes in opposite directions on every click; an unused pin never changes.

## What it logs

The 12 pins of the firmware's button records (`out/analysis/button_path.md`, section 5):
`P0.05 P0.01 P0.08` (left candidates), `P2.09 P2.11 P2.10` (right candidates), `P2.03 P2.05 P1.09 P1.07 P1.03 P1.02`.

On every report tick (the point where the tick starts the sensor burst, `0x0E07CCF2`; it runs on the USB cable as well as over the
dongle, and also while the mouse is still) the mouse reads the input registers of P0, P1 and P2, packs those 12 pins into one state
and, when it differs from the last one, stores (state, tick count) in a ring of 19 entries (RAM only; nothing is saved). One tick is
one report period: 1000 us at 1 kHz, 250 us at 4 kHz, 125 us at 8 kHz. Changes shorter than one tick are not seen, so bounce is
not measured, but the order and polarity of the contacts are. Set the polling rate to 8 kHz for the finest time resolution and pass
the same rate to `show`.

## Use

```
.\ko1 patch ABLODLOCKDBPINLOG official-firmware\54H_mouse_Cpurad_App_v01.09.02.05.hex --skip-tests
.\ko1 fw flash patched_ABLODLOCKDBPINLOG.hex
.\ko1 cfg pinlog cfg                  # PIN_CNF of the 12 pins, and which button set (A/B/C) the firmware reads (read only, stops the log)
.\ko1 cfg pinlog start                # clears the ring and starts
#   click the LEFT button once, slowly, then stop touching it
.\ko1 cfg pinlog show --rate 8000     # prints the changes; use the polling rate the mouse is set to
#   repeat for the right button, each side button, the wheel click
```

The last two columns, `L rep` and `R rep`, are the firmware's own record that it has **reported** the left or right button as pressed
(button indices 2 and 3 in the halfword `0x2300A91E`, set by the click report path when a press is reported and cleared when the
release is reported). Read them against the contact columns: the row where `L rep` goes `0->1` shows which contact edge the stock
firmware acted on (the one in the same row or just before it).

`pinlog show` prints how many ticks it counted (zero means the hook never ran) and one row per change with the level of each pin and what changed, for example
`P0.08 1->0` at the press and `P0.08 0->1` at the release. With 19 entries the ring holds a few clicks; run `start` again for the
next button.

## Reading the result

* **Only one pad of a switch ever changes:** that is the wired contact. The other candidate pads are unused (or unwired). No
  normally-closed contact is available for fast and safe modes on that switch.
* **Two pads of the same switch change in opposite directions** (one goes low as the other goes high, a little apart in time):
  the normally-open and normally-closed contacts are both wired. The gap between them is the travel time that the fast mode (on
  leaving the normally-closed contact) would gain over the safe mode (on reaching the normally-open one).
* **A pad that never changes during any click** while the `cfg` dump shows it as a connected input with a pull: wired to something
  else, or only used by another switch variant.
* **`cfg` shows an input buffer that is disconnected for a candidate pad:** the firmware does not read that pad; its level in the log
  is meaningless (reads as low).

## Safety

* Read-only on the hardware: the logger only reads the GPIO input registers and PIN_CNF. It changes no pin configuration, so
  sleep and wake behave as in the base build.
* RAM: the counters region of the stats block (`STATS+0..163`), which a DB build without telemetry does not use; the write guard in
  the checker enforces the block.
* Cost: 4 instructions per report tick while not logging; about 35 while logging.
* Commands (GET `0x96`, length 2, `[7]`): `0xD0` start, `0xD1` stop, `0xD2` stop and dump PIN_CNF, `0xD6` reset the read pointer,
  `0xD5` read three bytes and advance. Checked in `stats_patch check`: 600 sampling cases against a reference, every command, and
  the dump against the registers.

## First measurement (left button, 1 kHz, USB cable)

`P0.08` is low at rest and rises first when the button is pressed; 3 counts later `P0.05` (high at rest) falls. On release `P0.05`
rises first and `P0.08` falls 3 counts later. `P0.01` never changed. So the left switch is an SPDT with both contacts on pins:
**`P0.08` = the normally-closed contact (top), `P0.05` = the normally-open contact (bottom)**. The right switch was not captured
yet. The 3-count gap was the same in all four transitions, so check it at another polling rate before reading it as travel time: a
physical gap keeps its microseconds when the rate changes, a sampling artifact keeps its count.
