# 51. Probing the sensor: its frame clock and the stages firmware cannot see (2026-12-08 .. 12-09)

Why: the chain is measured end to end on one clock (plan/37, plan/39) except its first stage, the PAW3950's own frame capture. When a
frame is taken against our burst read decides how old the counts are when we read them, and nothing in our traces sees it. This plan
collects what is known, the probes ranked, the wiring, and the tools. Markers as elsewhere: V verified, H hypothesis, U unknown.

## What is known

* **Sensor state, read live 2026-12-09 (V):**

  | register | value | meaning |
  |---|---|---|
  | 0x40 (operating mode) | 0x83 | Corded Gaming mode (bits 1:0 = 11) |
  | bank 0x0D reg 0x48 (Motion Sync) | 0xFC | Motion Sync off; `ko1 cfg get motion-sync` agrees |
  | bank 0x06 reg 0x53 | 0x02 | the 20k fps setting XBAB names; our fps preset (16k-b) is in 07:42 (plan/38) |

  The datasheet rates Motion Sync up to 8 kHz in Corded mode only (High Performance: 1 kHz). Corded with Motion Sync off is inside spec.
* **No frame counter** in pages 0..0x1F (work/sensor_regs.py, plan/38). V.
* **MOTION edges follow our reads**, not a free grid: fixed delays after each burst read (43-44, 68-69, 112-113, 138 us), the same at 2 kHz
  and 4 kHz read rates (plan/38). V for the edges. What it means is open:
  * H1: the sensor starts or aligns its frame on the burst read (then the age at read is fixed and there is nothing to lock).
  * H2: frames run free on the sensor's own clock with Motion Sync off, and MOTION is paced by an internal ~25 us step, not by the frame
    (then the age at read wanders by up to one frame, ~50-62 us, on every report).
  * The two predict different things for the LED probe: H1 flashes at fixed delays after each read, H2 flashes on a grid that drifts
    against the reads. That is what decides whether a frame lock (XBAB's SensorLock) is worth building.
* **XBAB (qsxcv, XA25 on the same PAW3950)**, read 2026-12-08: scope on NCS + USB D- for read vs poll (< 0.2 us jitter, 2.3-2.5 us read
  end to data on the wire); about 28 us frame processing, about 5 us SPI burst, 37 us capture to report; a logic analyzer on other mice's
  SPI for their register writes; Motion Sync costs most of a poll interval. Their frame lock reads each frame right after it finishes.
  They did not probe the LED or the rails.

## The probes, ranked (by what firmware cannot already see)

| # | probe | gives | in firmware already? | effort |
|---|---|---|---|---|
| 1 | LED_P / 1.9 V rail | frame capture times: true age at read, real frame rate and drift, H1 vs H2 | no, the one blind stage | medium, analog, AC-coupled |
| 2 | button switch contacts | click latency from the contact itself, bounce, the wheel-click sticking | partly (edges after our handling) | easy, digital |
| 3 | sensor MOTION (pin 9) + NCS (pin 13), with #1 | frame -> data ready -> our read in one capture | yes (both traced); an independent check | medium, likely 1.8 V logic |
| 4 | battery / supply, slow logging | a brown-out at a reset near full charge | no (boot log says only "cold start") | easy |
| 5 | RF pickup (wire + diode detector) | whether a radio loss meets an outside 2.4 GHz burst | no | medium, envelope only |
| 6 | USB D+/D- | the PC's polling | inferred well enough (plan/50) | not with a Teensy (480 Mbit/s) |

## #1: the LED's current on the 1.9 V rail

* **Where the LED is fed (datasheet reference schematic p. 17, V):** LED_P (pin 15, the anode of the internal 850 nm LED) sits on the
  1.9 V rail with VDD (pin 4) and C8 (33 uF). VDDCP (pin 2) is a separate charge-pump output with only C1 (2.2 uF). The meter agrees:
  pin 2 to pin 15 measured 181 kOhm (not one net, no series resistor). **Probe the 1.9 V rail; leave VDDCP alone.**
* **Attach point,** confirmed with a beep to pin 15 first: mouse TP4 (measured 1.77 V earlier, likely this rail), else C8's non-ground
  pad, else pin 4. Ground: TP6 or sensor pin 3. Do not touch pin 5 (VDDREG) or the SPI pins 10-13.
* **Wiring (AC-coupled):**

  ```
  TP4 / C8 (1.9 V rail) ──||── 100 nF ──┬── Teensy pin 14 (A0)
                                        ├── 10 kOhm ── Teensy 3.3 V
                                        └── 10 kOhm ── Teensy GND
  mouse GND (TP6) ───────────────────────── Teensy GND
  ```

  The pin rests at 1.65 V and only the dips ride on it; the 100 nF and 5 kOhm pass above ~300 Hz. Expected size: roughly 50 mA for
  5 us into 33 uF, a few mV per frame, about ten ADC counts: enough for edges, certainly for a spectrum line at the frame rate.
* **Status:** not wired yet. Before it is, nothing to run.
* **Then:** keep the mouse awake and reading at full rate (synthetic motion over the receiver; it sleeps after 5 min without input),
  capture with `led` / `ledraw`, look for the frame line in the spectrum and for edges, timestamp them against the reads. Cross-check:
  change the fps preset (16k-b -> 13.3k-b) and see the line move.

### Dead ends on #1 (do not repeat)

* A regular LED as the light sensor, wired 3.3 V -> LED -> pin 14 -> 10 kOhm -> GND: forward-biased, it glows and pins the input at
  ~1.2-1.35 V. Nothing in 300 ms of edges, only room-light flicker (130-450 Hz) in the spectrum. A regular LED is too slow and nearly
  blind to 850 nm even when wired as a sensor. An optical route needs a photodiode (BPW34, SFH 213) or an IR phototransistor (SFH 309,
  TEPT4400), not an IR remote receiver module (it filters the pulses out).
* An empty capture with the mouse asleep: after 5 minutes without input it stops reading the sensor.

## The firmware route (no wiring; not independent of the reads)

A diagnostic mouse build reads a per-frame value (SQUAL, shutter, pixel sum, max / min pixel) every 5-10 us for ~20 ms and stamps each
change on the read timer: each change is a frame boundary. It gives the frame period and its phase against the reads, but through the
same SPI it is checking, and fast single-register reads may disturb the sensor (it would show in the deltas). It is mouse firmware in the
sensor thread, not the start-up path. Not started.

## The beat test (servo; optional)

Steady motion under the sensor makes the per-read count show a slow pattern whose frequency is the read / frame offset. Rig: a cardboard
disc with mousepad on the SG90's horn, the mouse resting over it 2-3 cm off centre, on its cable; `sweep` gives a few seconds of constant
speed per run, 5-10 runs. Least precise of the three; useful if #1 stalls on the wiring.

## Tools

* **Teensy** (tools/teensy/ko1_swdboot/ko1_swdboot.ino, `teensy_loader_cli -s -w`; CR-only lines):
  * `tog P S`: pin P high / low once a second (finding a pin); SWD pins refused.
  * `led MS`: edge capture on A0 (pin 14).
  * `ledraw N`: N raw A0 samples back to back (<= 8000) and their period, for a spectrum on the host.
  * `ledtest S`: the LED-as-lamp check above.
* **Teensy pin plan** (so later probes need no rewiring):

  | pin | use |
  |---|---|
  | 2, 3, 15 (A1), 17 (A3) | SWD to the receiver (leave alone) |
  | 14 (A0) | #1, 1.9 V rail |
  | 16 (A2) | #3 MOTION |
  | 18 (A4) | #3 NCS |
  | 19 (A5) | #4 battery / supply |
  | 4-9 | #2 switch contacts |
  | GND | common with the mouse |

* **Uno + SG90 servo** on pin 9 (tools/uno_servo, PlatformIO, /dev/ttyACM1): `a DEG`, `sweep FROM TO MS`, `tap DOWN UP HOLD_MS`
  (stamps each), `off`. Its 16U2 USB firmware was restored on 2026-12-08 (it had come up as DFU 03eb:2fef). For the beat test or, mounted
  on a button, for click latency (#2's end-to-end number, minus the servo's own mechanical delay).
* **Host:** work/sensor_clock.py (folds MOTION edges; its period results are retracted, plan/38), work/sensor_regs.py, work/read_phase.py.

## Next

1. Wire #1 (TP4 or C8 -> 100 nF -> pin 14, the two 10 kOhm, common ground), capture, settle H1 vs H2.
2. If H2: the frame lock (read each frame right after it finishes) becomes a plan of its own, gauged with e2e_age plus #1.
3. #2 or #4 when convenient: #2 for click latency and the wheel click, #4 if resets near full charge come back.
