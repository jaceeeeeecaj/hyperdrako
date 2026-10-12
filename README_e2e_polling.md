# Polling rate, end to end (mouse firmware v01.09.02.05)

What changes in the mouse firmware between 1 kHz and 2 kHz, traced from the polling command to the radio.
Addresses are in the stock image. "RAM" addresses are functions copied to RAM at boot
(RAM `0x23000C58..0x23003820` is loaded from flash `0x0E086AB4`).

Starting observation (user): 1 kHz feels good; 2 kHz with CE off or CE on feels bad. At 800 DPI, reading
sensor reg `0x40` gave `0x83` at both rates, so both run the same sensor script (`B`). The sensor setup is
therefore not the difference between 1 kHz and 2 kHz.

## Chain

1. **Polling re-apply** `0x0E06E920`: reads profile `+0x53`, then
   * report timer period `0x0E06C240(period_us)`: 1000 (≤1 kHz), 500 (2 kHz), 250 (4 kHz), 125 (8 kHz).
     The 8 kHz case writes compare value `0x73` (115) instead of 125.
   * divider `0x2300AE8A`: 1 at 1 kHz and above (125/250/500 Hz use 8/4/2 ticks per report).
   * scan timer `0x0E07D74C(n)` → `0x0E069500`: period 500 / 200 / 100 µs (≤1 kHz / 2 kHz / 4–8 kHz).
   * radio: `0x0E07254C(code)` stores the code for the radio core state machine (wireless only).
   * perf mode request (sensor script): see `README_performance_ce_hyper_modes_analysis.md`.
2. **Report timer** `0x5F9A2000` (1 µs ticks: prescaler 4, compare 0 clears the timer). ISR `0x0E06C0A8` →
   `0x0E0709B4` → sensor op `+0x40` = `0x0E07CC84` on every tick.
3. **Sensor read** `0x0E07CC84`: if the last sample's status bytes look valid, starts one asynchronous 6-byte
   motion burst (`0x0E06BF3C(0x16, 6)`) over SPI; otherwise counts misses and re-initialises after 4 ticks.
   One read per report tick at every rate.
4. **SPI end ISR** `0x0E06BA8C` → decode op `+0x44` = `0x0E07CA04` → semaphore → sensor IRQ thread
   `0x0E07C9D8` → motion callback `0x0E0705F8`.
5. **Motion callback** adds dx/dy to an accumulator and calls the RAM send thunk (`0x0E084EA0` →
   RAM `0x230028BC`, type 9). That pushes a 4-byte motion entry into **TX queue 2**. If the queue is full,
   motion stays in the accumulator and goes out with the next sample (nothing is lost).
6. **TX queue 2** (RAM `0x23003458` push, `0x230034CC` pop; init `0x0E0725C0`): FIFO with **8 entries**
   (queues 0 and 1 have 24).
7. **Radio slot** (RAM `0x23002950` state machine, frame build RAM `0x23002BC4`): pops **one** motion
   entry per frame. Radio timer `0x53028000` period from RAM `0x230023D0`:

| Polling | Radio slot (µs) | Slots per report | `0x23009E8C` | Window `A956` (slots) | Rate-change counter `A954` |
|---|---|---|---|---|---|
| 125 Hz | 1000 | 8 | 12 | 100 | 90 |
| 250 Hz | 1000 | 4 | 8 | 50 | 40 |
| 500 Hz | 1000 | 2 | 6 | 30 | 20 |
| 1 kHz | 500 | 2 | 4 | 30 (15 ms) | 10 (5 ms) |
| 2 kHz | 250 | 2 | 4 | 60 (15 ms) | 48 (12 ms) |
| 4 kHz | 125 | 2 | 4 | 96 | 72 |
| 8 kHz | 125 | ~1 | 4 | 96 | 72 |

   The in-slot radio events sit at fixed offsets before the end of each slot (period − 10, −17, −41, −47,
   −63 µs), so the fixed overhead is a larger share of a 250 µs slot than of a 500 µs slot.

## What this shows

* At 1 kHz and 2 kHz the mouse runs the same structure: one sensor read per report, two radio slots per
  report, an 8-deep FIFO between them. There is no 2 kHz-only filtering, smoothing or splitting.
* The report timer (`0x5F9A2000`) and the radio timer (`0x53028000`) are separate and not synchronised.
  Sensor-read-to-air latency depends on their phase. When a frame fails, queued entries wait behind it, so
  motion arrives late and in bunches instead of being dropped.
* The `A954` counter does not scale with the slot time (5 ms at 1 kHz, 12 ms at 2 kHz), but only after a rate change.

## Dongle (public v01.07.01.14 image; the current v01.09.02.05 dongle files were not reachable from here)

The current files are listed by the panel as `54H_dongle_Cpuapp_App_v01.09.02.05.hex` and
`54H_dongle_Cpurad_App_v01.09.02.05.hex` (folder `TD013`). The analysis below uses the older public
images from [8e9nQxe/Wireless-mouse-firmware-reverse-engineering](https://github.com/8e9nQxe/Wireless-mouse-firmware-reverse-engineering);
re-check it against v1.09 when available. Addresses: radio core image base `0x0E0B1000`, RAM code
`0x230007A0..0x230026C0` loaded from `0x0E0C44AC`.

* **USB is high-speed with `bInterval = 1`** for every HID interface (endpoint descriptors at `0x0E0C6BAF`..).
  The host polls every 125 µs at every polling setting. The "polling rate" is set by how often the mouse
  sends, not by USB.
* **Radio schedule:** the dongle has the same per-rate table as the mouse (RAM `0x230016E4`): slot 500 µs at
  1 kHz and 250 µs at 2 kHz, 2 slots per report.
* **The radio cycle is locked to USB frames.** On every SOF it timestamps the frame with timer `0x5F9A3000`.
  If the period measures about 125 (high-speed) it runs a 250-tick cycle, and about 1000 (full-speed) a
  1000-tick cycle (RAM `0x230018F0`). The mouse's radio follows the dongle, but the mouse's **sensor timer does
  not**: it runs on the mouse's own clock (see above). So the gap between a sensor read and its radio slot
  drifts slowly at every rate.
* **Motion → USB:** received motion packets go into a FIFO (queue 2, 25 entries of 25 bytes; init
  `0x0E0B2214`). The forwarding thread (RAM `0x2300098C`) sends the head entry as one 8-byte report when USB is
  idle. The report-done path (RAM `0x23000838`) pops it and sends the next one immediately. Every radio
  packet becomes one USB report; nothing is merged, smoothed or paced, and nothing depends on the polling rate.

So nothing in the dongle's motion path changes with the polling rate. With the host polling every 125 µs,
the queue drains faster than the mouse fills it, so delays come from the radio side (retries), not from USB.

## CE (Competition) end to end

* Mouse: the CE bit (profile `+0x5B`) is read only by the CE getter and by the mode selection. The motion
  path, the radio and the report timers never read it. CE's only effect on the data path is the sensor script
  (`D`, mode 5).
* Script `D` writes **exactly the same values as script `C`** on every register outside page 0. `C` is the
  script mode 4 uses **above 6999 DPI**. `D` adds only page-0 rest/downshift registers
  (`0x77/0x79/0x7A/0x7B/0x7D/0x7E`), which per the PAW3395 driver should not matter while rest is disabled (`0x40 = 0x83`, bit 7). It also adds
  one-time steps on entry (3200 DPI for 20 ms, then your DPI again).
* At 800 DPI, CE off uses `B` and CE on uses `C`'s values. The 17 registers that differ:

| Page | Registers (B → C/D) |
|---|---|
| `0x05` | `51` 40→10, `5F` 90→80, `6D` B8→A7, `6E` CF→CD |
| `0x06` | `53` 03→02, `6D` 8F→98, `6E` 70→80 |
| `0x09` | `40` 01→03, `44` 88→98, `47` 00→18, `4F` 0C→00, `51` 04→11, `55`/`56` 3F→54, `59`/`5A` 0F→20, `73` 0C→0E |

  Consequence: **CE off above 6999 DPI already gets CE's sensor settings.** CE's "faster but less accurate" feel
  comes from these 17 registers, nothing else.
* To try CE's settings piece by piece without CE (2 kHz, CE off, 800 DPI, so `B` runs):
  ```
  .\ko1 cfg poke-script C --pages 06     # page 6 only (frame timing block)
  .\ko1 cfg poke-script C --pages 05     # page 5 only
  .\ko1 cfg poke-script C --pages 09     # page 9 only
  .\ko1 cfg poke-script B                # back
  ```
  Whichever page carries the "faster" feel can then be made permanent for mode 4 by a firmware patch.

## Sensor frame rate

* No register meaning is documented for the PAW3950. What the scripts show: page `0x06` regs `0x53`, `0x6D`,
  `0x6E` change between `B` and `C`/`D`; `0x62` (`01`→`02`), `0x7A` (`02`→`03`), `0x6F` and page `0x07` reg
  `0x42` (`28`→`14`) change between `copy2` and the gaming scripts.
* The CHAOS 8K firmware (PAW3395) analysis attributes its "25,000 fps" overclock to page `0x06` `62=02`,
  `7A=03`, `6B=27` plus page `0x07` `41=10`, `42=32`. The KO-ONE gaming scripts already write `06:62=02` and
  `06:7A=03`, but keep `06:6B=20` and never write `07:41`.
* Frame time: `06:53` is the longest allowed frame time and `06:62` the shortest, both in units of
  `07:42` × 1.25 µs. Hyper (B) gives 75–50 µs (variable ~13.3k–20k fps), CE/C fixed 50 µs (20k), Hyper off
  (`copy2`, unit 50 µs) 150–50 µs (~6.7k–20k). Earlier docs called B "12k"; that was wrong. The DB builds add frame-rate presets ([README_debounce.md](README_debounce.md#frame-rate-abloddb--ablodlockdb)); ABLODSTATSDB keeps a switch that gives Hyper's scripts CE's
  `06:53/6D/6E` values ([README_debounce.md](README_debounce.md)).
* The frame-time formula comes from a firmware developer, not the datasheet, and was not measured here; the
  sensor's oscillator drifts with temperature, so rates are approximate. Other values can be poked (`poke 6 0x6B 0x27` and so on), but their effect is unverified and can stop
  tracking until a replug.

## Sensor health check (a mode-sensitive branch in the read path)

Before each motion read, `0x0E07CC84` checks the status bytes of the previous burst: byte 0 bit 5 must be set
and byte 1 (the Observation register, also read from reg `0x15` at init) masked with `0xF7` must equal `0xB7`.
* Pass: start the 6-byte burst.
* Fail: **skip the read for this tick** and add 1 to counter `0x2300A964`. That counter is never cleared
  except when it reaches 4, so failures add up even when they are far apart. On the 4th the firmware stops
  reading and posts message 10. If the status is still bad, the worker runs a full `sensor_reinit`
  (`0x0E07CE1C`), which re-applies DPI, LOD, the other settings and the perf mode. With CE on that includes
  script `D` again: 3200 DPI, 20 ms wait, your DPI.

How much data the mouse sends cannot depend on CE: one 6-byte read per tick, at most one radio packet per
tick, two radio slots per tick. But whether reads happen does depend on the sensor's status bytes, and those
come from the sensor, so the sensor setup could affect them. This is not verified. Ways to see it:
* `.\ko1 cfg watch 0x15` with CE off and CE on: a value whose `& 0xF7` is not `0xB7` means reads are being skipped.
* `.\ko1 cfg link` now reports **STALLS**: holes of 20–300 ms between two moving reports, the signature of a
  re-init while you move.

## Measuring radio faults live

`.\ko1 cfg link [--seconds 30] [--rate HZ]` (Windows) watches every raw report from the KO-ONE. While you keep
moving, it prints once per second:
* **missed**: report ticks with no report at all
* **late**: intervals of 1.5 periods or more
* **bunched**: intervals under half a period, i.e. a delayed packet catching up
* interval p50/p99/max

Reports should arrive one period apart while moving (see above), so these numbers are the visible effect of
radio retries. Timestamps carry some Windows scheduling jitter; compare 1 kHz and 2 kHz back to back, and wired
(no radio) as the baseline.

## Open

* Re-check the dongle against v1.09 files.
* Sensor/mode/queue counters are now in the `ABLODSTATS` build ([README_stats.md](README_stats.md)). Radio
  retry counters are not yet: the retry decision in the RAM radio code still has to be located.
* Over cable (no radio), compare 1 kHz and 2 kHz: if 2 kHz is fine wired, the cause is in the radio path.
