# LOD (lift-off distance) on the KO-ONE (firmware v01.09.02.05)

**Symptom:** tracking stops too close to the pad, even with LOD set to "2 mm", and a quick lift-and-land
sometimes doesn't pick up again straight away. Other PAW3950 mice (an Endgame Gear OP1 8k v2 in our tests) don't
do this.

**Status:**

* **Fixed: the LOD ceiling.** Stock firmware can only write three fixed values to the LOD register
  (`0x18:0x7A`). The `LOD`/`ABLOD` build saves **any value 0–255** per profile. With `0xFF` the tracking height
  felt clearly taller than the stock "2 mm".
* **Not fixed yet: the late pick-up after a quick lift and land.** Measured with `gaps`: the KO-ONE stalled 69%
  of the time (longest stall 535 ms) against the OP1's 53% (longest 192 ms), with the same gesture. One run each,
  so that needs repeating. The firmware's own input path doesn't hold motion back (see
  [Landing behaviour](#landing-behaviour)). The cause is either inside the sensor (its register settings) or on the
  dongle, which hasn't been tested apart from the cable yet.

The build also includes research tools that work without reflashing: `poke` and `lod-poke` write any sensor
register, `peek` and `watch` read one, and `setdown` and `gaps` measure landing behaviour.

## What is known (verified in the stock image and by emulation)

| What | Where | Finding |
|---|---|---|
| Firmware LOD register (stock) | worker message type 5, `0x0E07D09E` | Writes page `0x18` reg `0x7A`: code 2 → `0x8F`, 0x87 → `0x00`, every other code with bit 7 clear → `0x85`, every other code with bit 7 set → nothing. |
| Protocol gate (stock) | group 1 cmd `0x08`, `0x0E06F2DA` | Accepts only codes whose low 7 bits are 1, 2 or 7. Everything else gets reply `0xA2`. |
| Re-applied | boot `0x0E0708C2`, profile apply `0x0E06EB24`, sensor re-init `0x0E07CE42` | The cached code is sent again after the startup table runs. No mode script writes `0x18:0x7A`. |
| Startup lift-related writes | startup table | `0x18:0x7A = 0x00`, and **page `0x0C` reg `0x4E` = `0x0A`**, `0x0C:0x48 = 0x0A`. |
| PAW3395 lift register | open-source PAW3395 driver ([paw3395-module](https://github.com/Krillleeee/paw3395-module), `PAW3395_REG_LIFT_CONFIG` = `0x0C`/`0x4E`, "needs special setting procedure") | On the 3950's predecessor, the lift cut-off is `0x0C:0x4E`. The KO-ONE writes `0x0A` there at startup. Poking `0x08`, `0x09`, `0x0B` or `0x00` showed no clear change in our tests. |
| Hidden SQUAL query | group 1 GET cmd `0x96` → worker type 11, `0x0E07D208` | Stock firmware reads sensor reg `0x07` (SQUAL, surface quality) and returns it. `ko1 cfg watch` uses it. |
| Mode-dependent page-0x18 values | B/C/D vs copy1-3 scripts | Hyper and Competition write different `0x18:0x77`/`0x79`/`0x61`–`0x64` values. Whether these affect lift is unknown. |

## What the research build changes

All changes are in place and keep the file size; 123 bytes in total.

1. **Saved raw LOD, any value 0–255.** The LOD byte saved in each profile is written to the sensor register
   `0x18:0x7A` as-is. There are three exceptions, kept for the panel and the LOD button: `1` gives 1 mm (`0x85`),
   `2` gives 2 mm (`0x8F`), and `0x87` gives 0.7 mm (`0x00`). `--lod1` / `--lod2` change what 1 and 2 write.
   Set and save a value with `.\ko1 cfg set lod-raw 0xNN`. It's re-applied at boot, on wake and on profile
   switch. To get exactly `0x01`, `0x02` or `0x87` in the register, put it behind a preset with `--lod1` / `--lod2`,
   or use `lod-poke` (not saved).
2. **Poke.** A "set LOD" packet with length 4 (profile, page, reg, value) is passed to the sensor worker. The
   worker selects the page, writes the register, and goes back to page 0. **Nothing is saved.** Unplugging
   the mouse, or a sensor re-init, puts the firmware's own values back.
3. **Peek.** A "set LOD" packet with length 3 (profile, reg, 0) chooses which page-0 register GET `0x96`
   returns. The default stays `0x07` (SQUAL), so stock behaviour is unchanged.

The replaced code is either rewritten to behave identically (LOD handler, type-11 read) or is the protocol
branch for sensor backend 2, which never runs on this mouse (the PAW3950 is backend 3).

Checks (`ko1 patch` runs all of them):

* `verify_patch.py`: byte and layout gates, and instruction decoding at every edit. Result: PASS.
* `lod_patch.py check`, run in the Unicorn emulator on the real code:
  * all 256 LOD codes through the worker and through the protocol handler, compared with stock;
  * 206 poke packets, from the protocol handler through to the exact SPI write sequence;
  * 128 peek selectors;
  * default SQUAL read identical to stock;
  * backend 2 never pokes.

  Result: PASS.
* `tests/test_ko1.py`: covers `poke`, `peek`, `watch`, `lod-raw`, `lod-poke`, `lod-sweep`, `setdown` and `gaps`
  against the simulated mouse.

## Landing behaviour

What the firmware does with motion, read from the code:

| What | Where | Finding |
|---|---|---|
| Sensor read | `0x0E07CC84`, every polling tick from a hardware timer | Reads every tick. It only stops reading if the sensor's self-check byte isn't `0xB7`/`0xBF` or a status bit is clear, and then resets the sensor. `watch 0x15 0x02` showed `0xBF` throughout lifts and landings. Ruled out. |
| Motion handler | `0x0E0705F8` | Adds up every movement the sensor reports. The lift flag is decoded but never used to hold motion back. |
| Lift flag | `0x0E068B64` → `Button liftoff Thread` | Swaps one button setting while lifted (profile byte `+0x19`). Buttons only, not motion. |
| Wireless | RAM `0x230028BC` / `0x23002954` | Motion is kept and retried if a send fails. It's only thrown away while the dongle link is down: that takes 100 radio exchanges in a row without a reply. |
| Sensor rest mode | register `0x40` bit 7 set in every mode | On the PAW3395 that bit disables rest mode. Likely the same on the 3950, but not confirmed. |

Measuring tools (Windows; they watch the cursor):

```powershell
.\ko1 cfg setdown --seconds 10   # per landing: time from the sensor's "landed" flag to the first cursor move
.\ko1 cfg gaps --seconds 10      # any mouse: how often and how long the cursor stalls during lift-and-land
```

`setdown` on the KO-ONE: after the sensor reports "landed", the cursor nearly always moves within the tool's
resolution of about 21 ms. 104 of 106 landings had movement, and only one was clearly slow (90 ms). So any delay
happens before the sensor reports "landed", which `setdown` can't see. `gaps` is the comparison that matters: run
it on the KO-ONE and on another mouse with the same gesture, and on the KO-ONE over cable and over dongle.

## Why 1 kHz / Hyper off can feel better

The polling rate, Hyper and CE settings each pick a **sensor script**
([README_performance_ce_hyper_modes_analysis.md](README_performance_ce_hyper_modes_analysis.md)):

| Your setting | Perf mode | Script | Sensor run mode (reg `0x40`) |
|---|---|---|---|
| 1 kHz, Hyper off, CE off | 2 | `copy2` | read-modify-write, low bits `01` |
| 2 kHz and up, CE off | 4 | `B` (≤ 6999 DPI) or `C` | `0x83` |
| CE on (Hyper on) | 5 | `D` | `0x83`, after `0x83/0x03` toggles |

Found in the binary and by emulating each script:

* **No script writes the LOD register `0x18:0x7A`, and none resets the sensor.** Your raw LOD (for example
  `0x59`) stays in place in every mode, so the LOD value is the same in all three cases.
* `copy1`/`copy2`/`copy3` match the structure of the PAW3395 "high performance / low power / office" run-mode
  recipes (read `0x40`, set bits 1:0 to `00`/`01`/`10`, write rest registers `0x78`/`0x79`). `B`, `C` and `D`
  match the PAW3395 "corded gaming" recipe (`0x40 = 0x83`). Source: the open PAW3395 driver
  (`Krillleeee/paw3395-module`, `set_run_mode`). On the PAW3950 these names are a hypothesis.
* 64 registers outside page 0 differ between `copy2` and `B`. They cluster **right around the two known lift
  registers**: page `0x0C` regs `0x4A`–`0x62` (the coarse lift register is `0x0C:0x4E`; for example `0x4D` is
  `0x02` in `copy2` and `0x90` in `B`/`C`/`D`) and page `0x18` regs `0x48`–`0x79` (LOD is `0x18:0x7A`; for
  example `0x63` is `0xFF` vs `0x48`, `0x6D` is `0xF5` vs `0x85`).
* `C` and `D` additionally change `0x06:0x53` (`0x03` → `0x02`) and parts of pages `0x05`/`0x09`. `D` also
  sets the rest downshift registers to their maximum, briefly writes 3200 DPI and waits 20 ms before restoring
  your DPI. Those are one-off steps on mode entry, not ongoing.

Plain 2 kHz (`B`) already feels worse than 1 kHz, and its sensor setup differs from `copy2` in the run mode
(`0x40`) and 64 other registers. So for the general feel (not only lift), there are two candidates: the sensor
setup the firmware loads at 2 kHz and CE, or the higher polling rate itself (the report path and the radio).
The meanings of the 64 registers are unknown; the clustering around the lift registers is only a hint.

### Tests that separate the causes

1. **Same polling, different script (no firmware change).** At 1 kHz with CE off, switch Hyper on in the panel.
   That loads `B` at 1 kHz until the next polling change. If 1 kHz + Hyper on feels as bad as 2 kHz, the
   script is the cause, not the polling rate.
2. **2 kHz with the full 1 kHz setup.** Set 2 kHz (script `B` is running), then:
   ```
   .\ko1 cfg poke-script copy2            # all 64 non-page-0 registers from copy2
   .\ko1 cfg poke 0 0x54 0x53             # page-0 registers copy2 writes differently
   .\ko1 cfg poke 0 0x78 0x01
   .\ko1 cfg poke 0 0x79 0x9C
   .\ko1 cfg poke 0 0x40 0x81             # run-mode bits 01 as copy2 sets them (B leaves 0x83)
   ```
   If 2 kHz now feels like 1 kHz, the sensor setup is the cause, and a firmware patch can load `copy2` at
   every polling rate. If it still feels worse, the cause is the polling rate path. `--pages 0C` or
   `--pages 18` narrows it down further. `poke-script B` and `poke 0 0x40 0x83` go back; changing polling,
   CE, Hyper or DPI re-runs the firmware's script and undoes everything.
3. If 2 kHz still feels worse with the 1 kHz setup, compare 1 kHz and 2 kHz over cable. A difference over cable vs wireless points at the radio.

## Experiment plan

Flash `patched_ABLOD.hex` (it has the downshift fix as well), then confirm it:

```powershell
.\ko1 fw flash patched_ABLOD.hex
.\ko1 fw verify patched_ABLOD.hex
```

Stay on the **cable** for all of this. Use one surface and one mode, with Hyper and Competition as you
normally run them.

For the lift tests, rest the mouse on stacked cards or paper under its feet so the sensor sits at a known
height above the pad. Move it slowly and note the stack height where the cursor stops.

**1. Is it the sensor's optics or a cut-off?** This works on stock firmware too:

```powershell
.\ko1 cfg watch
```

Lift slowly and note the SQUAL number at the moment the cursor stops.

* SQUAL still clearly above 0 when the cursor stops: the sensor can still see the pad, so something is
  deliberately cutting tracking off. That's a register setting, and fixable.
* SQUAL already near 0: the image is gone. No register can extend LOD past that point. Only exposure or
  LED-related settings could help.

Also try `.\ko1 cfg watch 0x07 0x0B 0x0C`. On the PAW3395, registers `0x0B` and `0x0C` are shutter. Expect the
shutter to rise as you lift.

**2. Does `0x18:0x7A` do anything at all?** Compare the lift height at each of these:

```powershell
.\ko1 cfg poke 0x18 0x7A 0x00
.\ko1 cfg poke 0x18 0x7A 0x8F
.\ko1 cfg poke 0x18 0x7A 0xFF
```

**3. The main suspect, `0x0C:0x4E`.** The firmware sets it to `0x0A`. Try each value, then do the lift test:

```powershell
.\ko1 cfg poke 0x0C 0x4E 0x08
.\ko1 cfg poke 0x0C 0x4E 0x09
.\ko1 cfg poke 0x0C 0x4E 0x0B
.\ko1 cfg poke 0x0C 0x4E 0x00
```

Also try each one combined with `poke 0x18 0x7A 0x8F` (the stock 2 mm).

**4. Neighbours, if 3 shows nothing.** `0x0C:0x48` (firmware sets `0x0A`). Also page `0x18` regs `0x77`,
`0x78` and `0x79` (firmware sets `0x32`/`0x22`, `0x88`, `0xCC`/`0xCB`). Change one register at a time, and
unplug and replug between tries to get back to the firmware's values.

What to send back: for each try, the register and value, the stack height where the cursor stops, and the
SQUAL reading at that height. For landing behaviour, use the `gaps` summary instead. Once one register is shown to move the cut-off, the permanent fix is a
same-size patch of the startup table or LOD handler, made the same way as before.

Safety: pokes only change sensor settings in RAM. If the cursor goes wrong, unplug and replug the mouse.
Don't poke `0x7F` (page select) or page `0x00` registers below `0x10` unless you know why.

## Estimating millimetres (data-mined)

There's no public datasheet for these registers. Everything below comes from reading the sensor-register writes in
every firmware image we have: the KO-ONE's own (v1.06 via a public decompile, v1.07 and v1.09 from the binaries), and
the images in [8e9nQxe/Wireless-mouse-firmware-reverse-engineering](https://github.com/8e9nQxe/Wireless-mouse-firmware-reverse-engineering).
No physical measurements were used.

| Firmware | Sensor | How LOD is set |
|---|---|---|
| KO-ONE v1.06 / v1.07 / v1.09 | PAW3950 | Identical in all three. `0x0C:0x4E = 0x0A` once at startup. Each LOD option writes `0x18:0x7A`: 0.7 mm → `0x00`, 1 mm → `0x85`, 2 mm → `0x8F`. |
| CHAOS M1 PRO / M2 PRO / M3 (`dever.bin`, code at `0x12EB6`) | PAW3395 (per the archive's write-up) | Only `0x0C:0x4E`: 1 mm → `0x08`, 2 mm → `0x0A`. Never writes `0x18:0x7A`. |
| VAXEE NP-01S v2 | per the archive's write-up | Two-level LOD written to `0x7A` after a page select. The values aren't in the archive. |
| Ninjutso Sora V3 | other PixArt sensor | Different registers (page 3, `0x34`–`0x3C`). Doesn't carry over. |

What follows:

* **Two layers.** The coarse layer, `0x0C:0x4E`, is inherited from the PAW3395 (`0x08` = 1 mm, `0x0A` = 2 mm). The
  KO-ONE leaves it at `0x0A` permanently. The fine layer, `0x18:0x7A`, appears only in the PAW3950 firmware: bit 7
  turns it on and bits 0–6 are a threshold `t`. `0x00` (off) is what the KO-ONE calls 0.7 mm, so that is the
  sensor's own, unadjusted LOD.
* **Formula.** Fitting the only two enabled points (`t` = 5 → 1 mm, `t` = 15 → 2 mm) gives:

  **mm ≈ 0.5 + 0.1 × t, so t ≈ (mm − 0.5) × 10, and the register value is `0x80 | t`.**

| Target | t | Value to set |
|---|---|---|
| 0.7 mm (sensor default) | off | `0x00` (saved as the preset `0x87`) |
| 1.0 mm (vendor) | 5 | `0x85` |
| 1.4 mm | 9 | `0x89` |
| 1.5 mm | 10 | `0x8A` |
| 2.0 mm (vendor) | 15 | `0x8F` |
| 2.5 mm | 20 | `0x94` |
| 3.0 mm | 25 | `0x99` |
| `0xFF` | 127 | 13.2 mm on paper (see limits) |

Limits:

* **Two points only.** Nothing confirms the scale stays linear past 2 mm.
* **High values saturate.** The sensor loses the image long before 13 mm: surface quality had halved at a couple of
  cards in our tests. So high values hit the optical limit. That matches the experience that `0xFF` felt taller than
  2 mm, but not dramatically.
* **Bit 7 clear.** Values with bit 7 clear (for example decimal 89 = `0x59`) probably just turn the fine layer off,
  behaving like 0.7 mm. That's inferred, since no firmware ever writes such a value.
* **Not the panel's tenths.** The panel encodes 0.7 mm as `0x80 | 7` (tenths of a mm), but the firmware doesn't use
  that scale: 1 mm is `t` = 5, not 10.

In the tool (`LOD`/`ABLOD` firmware):

```powershell
.\ko1 cfg set lod-mm 1.5     # saves raw 0x8A (estimate)
.\ko1 cfg get lod-mm         # shows the estimate for the saved value
```

`set lod-mm 0.7` saves the 0.7 mm preset. 1.2 mm would be `0x87`, which is reserved for that preset, so the tool asks
for 1.1 or 1.3 instead. The range is 0.5–13.2, and the tool notes that anything above about 3 mm is not meaningful.

## Other commands

```powershell
.\ko1 cfg set lod-raw 101                  # save any value 0..255 (decimal or hex), per profile
.\ko1 cfg set lod-mm 1.5                   # save by estimated millimetres (see above)
.\ko1 cfg lod-poke 101                     # write it to the sensor right away, not saved
.\ko1 cfg lod-sweep 0x8F 0xFF --step 8     # interactive walk through raw values
.\ko1 lod spec --base AB --lod2 0x9F -o patch_spec_mine.json   # put a value behind the panel's "2 mm"
```

The panel shows a saved raw value as `(code-128)/10` mm for values 128 and up (`0x9F` shows as 3.1), and as
the number itself for values below 128 (`101` shows as 101 mm). That's only a label. Choosing an LOD in the panel
replaces the raw value. To go back to stock, flash the official image.
