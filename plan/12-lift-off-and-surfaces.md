# 12. Lift-off and difficult surfaces (started 2026-10-30)

User report: the mouse "acts up" at lift-offs and especially on difficult surfaces; not clear how much is the sensor and how much the firmware. Settings at the start (preset `ko1-profile1.json`): 4000 Hz, 800 DPI, `lod-raw 153` (0x99), motion sync on, fps 13.3k, set-down smoothing reduced, direct path, absolute positions on.

## What the firmware does (read, not measured)
* Per sensor read (decode op `0x0E07CA04`) the 6-byte burst gives: status byte (bit 7 MOT, bit 5 reset-flag, bit 3 **Lift_Stat**), the observation byte, 16-bit dx, 16-bit dy. The decode op stores MOT, Lift_Stat, dx, dy at `0x2300A966` and the observation / status-ok bytes at `0x2300BD22` / `0x2300BD23`.
* The sensor-state gate in the tick op (`0x0E07CC84`) re-initialises the sensor after 4 consecutive reads whose observation byte (masked `0xF7`) is not `0xB7` or whose status bit is wrong.
* **The motion callback adds every reported movement; the lift flag is decoded and never used to hold motion back** (README_lod.md). The flag only swaps one button setting (`Button liftoff Thread`, profile byte `+0x19`).
* `lod-raw` 0x99 is a lift-off threshold above the vendor's 2 mm preset (0x8F). README_lod.md recorded that the vendor 2 mm already stopped tracking too close to the pad for the user, which is why it was raised; the cost can be motion reported while lifted higher. **Hypothesis, unmeasured.**

## The trace (diagnostic build `ABLODLOCKDBTRACKCLICKSENS[RX]`, `ko1 install mouse --build sens`)
`WSNS` runs first in `WPTH` for every decoded frame and counts: frames, motion frames, lifted frames; motion while lifted (frames and the counts that leaked through); lift-offs and landings; spikes (largest delta in one frame >= 32 / 128 / 512 counts); self-check failures; landing-to-first-motion delay and lift duration as 7-bin histograms in frames; a ring of the last 8 events (lift-off, landed, spike, self-check failure, each with the frame number). Layout: `SN_*` in `out/stats_patch.py`, bytes 16..119 of the STATS block. Read with `ko1 cfg sensor` (`--reset` first), 52 requests of one u16.

## How to use it, and what each answer would mean
1. `ko1 cfg sensor --reset`, lift / slide / land on the bad surface for about 30 s, `ko1 cfg sensor`.
2. **Motion while lifted** large against the lifted frames: the sensor keeps reporting above the pad. Then try `lod-raw 0x8f` / `0x85`, and consider gating motion while Lift_Stat is set in the firmware.
3. **Spikes** (>= 128 counts in a frame at 800 DPI is impossible hand speed): junk frames from the sensor on the surface; candidates are the sensor registers (frame rate preset, motion sync, rest modes) and a spike filter in the firmware.
4. **Self-check failures**: the sensor resets itself; its power or an interrupted SPI read.
5. **Landing to first motion** long: the late pick-up after a quick lift and land (README_lod.md measured 69% stalls with `gaps`).
Everything here compares against the same surface with the same settings; change one setting at a time.

## First trace (2026-10-30, 4000 Hz, lod-raw 0x99, 16 s of deliberate lifts)
0 counts leaked while lifted (7421 lifted frames), no spikes >= 32 counts, no self-check failures, landing to first motion < 8 ms in 20 of 22 landings. So: the lift flag also silences the motion the sensor reports (the LOD-leak hypothesis is not supported), the data stream is clean, no late pick-up in this test. **Lift durations: 10 of the lifts were shorter than 8 ms (6 shorter than 2 ms, under 8 frames)**: flutter of Lift_Stat while the mouse is on the pad, to be checked with a control run that never lifts. The report itself was torn (21 landings, 30 histogram entries, event ages out of order) because the 52 reads took seconds while the mouse was still moving; `ko1 cfg sensor` now warns when the lift / landing counters changed during the read, and the mouse must be put down and kept still before reading.

## Next: control and comparison
* **Control, no lifting:** reset, slide on the difficult surface for 20 s without lifting once, put the mouse down, read. Every lift-off counted is a false one; compare the count per second between surfaces.
* If false lifts show up on the difficult surface: try `lod-raw 0x8f` / `0x85` (a lower threshold should make them more common, a higher one fewer, which tells whether the flag follows the threshold), then motion sync, fps preset, `set-down-smoothing`, one at a time.
* A false lift costs the frames in which the flag is set (the sensor reports no motion) and swaps the profile's lift-off button setting. A firmware option to ignore lift flags shorter than N frames is possible once the rate is known.

## Second round (2026-10-30)
* Control run, sliding on the surface without lifting (5.8 s, 4000 Hz, lod-raw 0x99): 4 false lift-offs, each flagged for 1..3 frames (12 lifted frames, 0.1 %), no leaked motion, no spikes, no self-check failures. The read was torn (the mouse moved), the totals are still usable.
* `ko1 cfg watch 0x07` (SQUAL) on a proper lift: about 145 on the pad, a **step** to about 72 within 0.1 s, held for about a second, back to about 148 on landing; never near 0. While sliding SQUAL swings 86..168 from sample to sample. The lowest sliding value is only about 15..25 above the lifted plateau, so a noisy per-frame quality measure can cross the lift threshold for a frame or two: hypothesis for the false lifts. The same threshold sets how long the mouse keeps tracking at reduced quality while you lift (drift or jumps before the flag), so the false lifts and the drift on lift-off may be one trade-off seen from two sides.
* The shutter columns of `watch` are two separate register reads and cannot be combined into one number; use SQUAL.
* `ko1 cfg lod-trace` measures the false lifts per lod-raw value on a surface, alternating the order of the values. The drift on lift-off needs its own measurement (counts reported in the frames before the flag rises); not built.

## Datasheet read (PAW3950DM-T5QU v1.1, 29 Feb 2024; 2026-10-30)
What the vendor documents about lift-off, and what it does not (limited information, so the plan stays inside it):
* **Lift_Config (bank 0x18, 0x7A) has three universal settings, A / B / C.** The datasheet gives no register values for them in the text and no millimetre figure except "universal lift cut-off, minimum 0.7 mm on QCK". The register table lists 0x85 as the default, the text says A is the power-on default (our notes: A = 0x00, B = 0x85, C = 0x8F). **Any other value (0x8a, 0x99 ...) is undocumented**: nothing says it is a threshold on a scale. That fits the non-monotonic false-lift counts in `lod-trace`: treat lod-raw as a selector between three tunings, not a dial. Default to the three documented values; stop sweeping others.
* **Manual lift cut-off calibration (7.6.1-7.6.3) is the vendor's own answer for a difficult surface**: with the mouse on the surface, write 0x40=0x80 (rest off), bank 0x18: 0x47=0x27, 0x7A=0x00, 0x41=0x01, 0x43=0x01, 0x59=0xA4; move at least 20 inches over the surface; read 0x7B, 0x7C, 0x7D (VarA/B/C); stop (0x59=0xA6, 0x47=0x21, restore 0x40). To use the result: 0x40=0x80, wait until reg 0x02 bits 0..1 are 0, bank 0x18: 0x7B/7C/7D <- VarA/B/C, 0x7A=0x00, 0x41=0x01, 0x43=0x01, 0x59=0xA4, 0x47=0x21, 0x40=0x00, wait 10 ms, 0x47=0x23, restore 0x40. It is per surface and not persistent in the chip (lost at power-up and at any sensor re-init, which the firmware does after 4 bad reads).
* **Lift_Stat (reg 0x02 bit 3)**: 0 on surface, 1 lifted. No hysteresis or debounce is documented, so a one-to-three-frame false flag on a busy surface is within what the chip does.
* **SQUAL** = number of valid features / 4, max 0xFF, "variations when looking at a surface are expected", **valid only in Run state (disable rest before reading)**. A plateau of about 72 (about 290 features) while lifted is therefore not "no surface": it is what the chip still sees.
* Motion sync: the host must read the deltas **twice** after MOTION goes low, at a fixed interval (+-2 %), 8 kHz max in corded mode. Not a lift item, but it is the one documented rule about read timing.
* Nothing in the datasheet documents lift-off drift, post-landing behaviour, or surface-specific smoothing.

## What follows from it (decision, not yet built)
1. Stay with documented lod values (0x85 / 0x8F, plus A = 0x00 in the research build) for any recommendation.
2. Manual calibration is the only documented per-surface tool. Building it needs: reads of bank 0x18 registers (host `peek` is page 0 only), the firmware's sensor tick not re-initialising during the procedure, and the three values being re-applied after every init (a firmware patch plus 3 stored bytes). Real work, and unproven on this mouse: first step is a host-only experiment with `poke` (exists) plus a bank-aware read, to see whether VarA/B/C come back non-zero and whether false lifts on the difficult surface drop.
3. Measure the drift-before-flag and post-landing counts only if the calibration experiment does not help.
