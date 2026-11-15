# Radio-slot logger (`ABLODLOCKDBRADIOLOG`, a diagnostic build)

**Status:** built and checked in emulation. **Not yet run on a mouse.** Flash it only to take a measurement, then flash the production
build back (`ABLODLOCKDBTRACKCLICKRX`). It is the debounce build plus the logger: **no phase lock** (a clean phase, and no room), no dock feed, no click modes, no idle tracking.

## The question it answers

For the absolute-position / gated-listening design (`out/analysis/abs_position.md`) the open point is how the mouse keeps its radio slots
locked to the dongle: does the slot grid run free against the mouse's own clock and only drift (a few ppm), or is it moved toward the
dongle when an ACK is received, and by how much and how often. That decides how rarely the mouse can listen.

## What it logs

At every slot end with the radio linked it uses a count of the mouse's own read timer (`phi`, microseconds since the last
sensor-read tick) **taken before the original radio interrupt runs**, so the interrupt's own run time (longer in slots that send or receive a
frame) does not enter it. (The first version took it afterwards and the histograms mostly showed that run time; see the first captures.) With `R` the read period, `d = (phi - previous phi) mod R` is how far the slot grid moved against the read timer
since the previous slot end; `e2 = d - previous d` is the **change of that step**:

* a grid that runs free keeps `d` constant: `e2` is 0 or +-1 us (clock drift);
* a correction toward the dongle appears as an `e2` step of some microseconds, and the histograms show whether it happens
  after an ACK, after a miss, or in idle slots.

Counts are kept per outcome of the slot, as the statistics build classes them: **ack** (a frame sent in the previous slot was
acknowledged), **miss** (state 6 or 4 at the slot end), **idle** (nothing sent). Three histograms of `e2` (clipped to +-8 us, 17 bins), the
number of slot ends, and a ring of the last 8 larger changes (`|e2| > 3 us`) with the slot number and the outcome. RAM only, nothing is
saved. Also per outcome: the sum of `e1 = d - R/2` (the grid should advance half a read period per slot), which `show` prints as the net
drift of the grid against the read timer in microseconds per slot and in ppm; `--rate` must match the polling rate.

## Use

```
sudo ./ko1 patch ABLODLOCKDBRADIOLOG official-firmware/54H_mouse_Cpurad_App_v01.09.02.05.hex --skip-tests
sudo ./ko1 fw flash patched_ABLODLOCKDBRADIOLOG.hex
sudo ./ko1 cfg radiolog start       # clears and starts
#   use the mouse normally (move it) for 1-2 minutes at the polling rate you care about
sudo ./ko1 cfg radiolog show --rate 2000   # stops and prints the histograms, the drift and the larger changes
```

Run it at 1000, 2000 and 4000 Hz (8000 Hz too if it links): note that the read period `R` follows the polling rate. Send the output of
each run.

## Reading the result

* Almost everything in the `-1 .. +1` columns, no larger changes: the grid is free-running. The mouse can skip listening for as long as
  the clock drift allows, and the sync question is about the drift, not about a correction.
* Larger values mostly in the **ack** row: the ACK carries a timing correction. The size and how often it happens give the minimum
  listening interval.
* Larger values in **miss** or **idle**: something else moves the grid (a hop, a re-acquire); the event ring shows when.
* A large share of **miss** rows relative to **ack** rows is also the first real measure of how often the ACK path matters.

## Checks

`stats_patch check` runs 1500 random slot ends against a reference model of the block (states, links, phases, read periods, a capture
that lands late or never, a full or empty histogram, armed or not) and every command (start, stop, read pointer, read), and the usual
guards: every write inside the stats block, the original radio ISR runs exactly once with r0 = 0, the lock does not touch the read timer
while armed. Commands: GET `0x96`, length 2, `[7]` = `0xD0` start, `0xD1` stop, `0xD6` read pointer = 0, `0xD5` read three bytes and
advance.
