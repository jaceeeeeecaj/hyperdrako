# Click debounce and frame rate (DB builds)

**Status:** built and checked in emulation. **Not yet run on a mouse.**

## What changes

The stock firmware already has a per-button debounce engine with four timings (see
[out/analysis/button_path.md](out/analysis/button_path.md)):

| Value | Stock source | Meaning |
|---|---|---|
| `pre` | the panel's **debounce** setting | delay before a press is reported (the pin must still be down after it) |
| `post` | hidden profile byte, not settable in the panel | delay before a release is reported (the pin must still be up after it) |
| `plock` | hidden profile byte | after a reported press, ignore the switch this long |
| `relock` | hidden profile byte | after a reported release, ignore the switch this long |

The panel only sets `pre`, so every click arrives `pre` ms late, and nothing after the click filters chatter.

The debounce builds override all four values live. With the defaults:
* **`pre` = 0:** the click goes out at the first contact (eager press).
* **`post` = your panel debounce value:** the debounce moves from before the click to after it. A release only
  counts once the switch has stayed open that long, so chatter while holding and bounce on release can no longer
  make a second click.
* **`plock`, `relock`:** stock.
* **While the mouse is lifted,** the vendor's lift setting for `pre` stays in force.

This is QMK's `asym_eager_defer_pk` behaviour, done by the firmware's own state machine. The emulation checker
runs that code and requires its output to match the model.

### Simulated click traces (panel debounce 4 ms, lockouts 10 ms)

| Trace | Stock | Debounce build |
|---|---|---|
| clean click | 1 click, +4 ms | 1 click, **+0 ms** |
| press bounce (0.1–3 ms) | 1 click, +7 ms | 1 click, **+0 ms** |
| chatter while holding | **2 clicks** | 1 click |
| 2 s drag hold with 4 chatter blips | **5 clicks** | 1 click |
| double click 40 / 60 / 80 ms apart | 2 clicks | 2 clicks |
| spam clicking at 18 Hz | 10 / 10 | 10 / 10 |

**Trade-off:** the release is reported `post` ms later. Two clicks closer together than about
`post + plock` merge into one. With the defaults that is about 4–10 ms, far below a human double click
(40 ms or more).

## Frame rate (ABLODDB / ABLODLOCKDB)

### How the sensor's frame rate works

The sensor takes one picture per frame. Three registers set how long a frame may take:

| Register | Meaning |
|---|---|
| `07:42` | time unit, value × 1.25 µs |
| `06:53` | longest frame, in units: the **lowest** frame rate |
| `06:62` | shortest frame, in units: the **highest** frame rate |

With both limits equal the rate is fixed; otherwise the sensor picks a frame length inside the range itself
(the datasheet's "self-adjusting variable frame rate"; what drives the choice is not documented). The formula
comes from a firmware developer and matches PixArt's mode recipes, which the firmware's scripts copy exactly:

| Mode | Script | PixArt recipe | Unit | Frames | Frame rate |
|---|---|---|---|---|---|
| Hyper | B | Corded, < 7000 cpi | 25 µs | 75–50 µs | ~13.3k–20k, variable |
| Hyper > 6999 DPI | C | Corded, ≥ 7000 cpi | 25 µs | 50 µs | 20k, fixed |
| CE | D | Corded, ≥ 7000 cpi + extras | 25 µs | 50 µs | 20k, fixed |
| Hyper off | `copy2` | Low Power | 50 µs | 150–50 µs | ~6.7k–20k, variable |

`06:6D`/`06:6E` change together with these in PixArt's recipes; their meaning is undocumented. The presets use
C's pair (`98`/`80`) only for a fixed 50 µs frame (as C and CE do) and Hyper's pair (`8F`/`70`) otherwise (as
stock Hyper does, whose frames already range from 50 to 75 µs).

### Presets

A preset sets all five registers in every mode script (B, C, D and `copy2`), so it means the same thing in
every mode. `stock` leaves each mode its own values.

| Preset | Setting | | Preset | Setting |
|---|---|---|---|---|
| `20k` | fixed 20.0k (unit 25 µs × 2) | | `10k` | fixed 10.0k (25 µs × 4) |
| `19k` | fixed 19.0k (26.25 µs × 2) | | `9k` | fixed 9.1k (27.5 µs × 4) |
| `18k` | fixed 18.2k (27.5 µs × 2) | | `8k` | fixed 8.0k (25 µs × 5) |
| `17k` | fixed 16.7k (30 µs × 2) | | `7k` | fixed 7.0k (47.5 µs × 3) |
| `16k` | fixed 16.0k (31.25 µs × 2) | | `6k` | fixed 6.1k (41.25 µs × 4) |
| `15k` | fixed 14.8k (33.75 µs × 2) | | `5k` | fixed 5.0k (25 µs × 8) |
| `14k` | fixed 13.8k (36.25 µs × 2) | | `4k` | fixed 4.0k (25 µs × 10) |
| `13k` | fixed 12.9k (38.75 µs × 2) | | `13-20k` | 13.3k–20k (= stock Hyper; `13.3-20k` also works) |
| `12k` | fixed 12.1k (41.25 µs × 2) | | `10-20k` | 10k–20k |
| `11k` | fixed 11.1k (45 µs × 2) | | `8-20k` | 8k–20k |
| | | | `6.7-20k` | 6.7k–20k |
| | | | `5-20k` | 5k–20k |
| | | | `8-16k` | 8k–16k (31.25 µs × 2–4) |
| | | | `8-13k` | 8k–13.3k (25 µs × 3–5) |
| | | | `8-12k` | 8.1k–12.1k (41.25 µs × 2–3) |
| | | | `4-8k` | 4k–8k (25 µs × 5–10) |
| | | | `13.3k` | fixed 13.3k (25 µs × 3) |
| | | | `13.3k-b` | fixed 13.3k, the same 75 µs frame built differently: `07:42` = 75 µs unit (60 × 1.25) with both frame multipliers at 1 (`06:53` = `06:62` = 1) instead of 25 µs × 3. For an A/B test against `13.3k`; **not tried on a mouse** |

**The `-b` presets** (`13.3k-b`; both multipliers 1, so `06:53` = `06:62` = 1, and `07:42` = 60 = a 75 µs frame (a `20k-b` did not fit the PINLOG diagnostic build's cave); `06:6D/6E` follow the same rule as every preset, the stock 20k pair only for a 50 µs frame). The vendor's own setups use `07:42` = 20 or 40 and `06:53` of 2 or 3; `06:53` = 1 and `07:42` = 60 have **not been tried on a mouse** beyond the user's note that `13.3k-b` feels different from `13.3k`. The table is the original 5 bytes a preset; the code that applies it runs only when a sensor script writes its registers (mode entry), never in the motion path.

On the `14k` preset's unit (36.25 µs; `14k` is really 13.8k, and `13.8k` is accepted as its name):

| Preset | Setting | | Preset | Setting |
|---|---|---|---|---|
| `9.2k` | fixed 9.2k (36.25 µs × 3) | | `9.2-13.8k` | 9.2k–13.8k (× 2–3) |
| `6.9k` | fixed 6.9k (× 4) | | `6.9-13.8k` | 6.9k–13.8k (× 2–4) |
| `5.5k` | fixed 5.5k (× 5) | | `5.5-13.8k` | 5.5k–13.8k (× 2–5) |
| `4.6k` | fixed 4.6k (× 6) | | | |

* **Limits:** no preset is faster than 20k (50 µs, the fastest any PixArt recipe uses), and the unit stays
  between 25 and 50 µs, the two values PixArt uses. Whether `07:42` also changes other internal timings is
  unknown; presets at a 25 µs unit (20k, 13.3k, 10k, 8k, 5k, 4k and every range except `8-16k` and `8-12k`) change only the frame limits.
* **Accuracy:** computed, not measured; the internal oscillator drifts with temperature.
* **Saved:** the preset is stored on the mouse (flags byte of the saved settings: bit 0 = override on, bits 2–7
  = preset index). `hyperfps-on` from earlier builds is preset `20k`, so a saved "on" carries over.
* **ABLODSTATSDB** has no code room for the presets and keeps the earlier hyper-fps: `stock` or `20k`, Hyper's
  scripts only (`06:53/6D/6E`).

```
.\ko1 cfg fps-list               # all presets with their frame times
.\ko1 cfg set fps 16k            # save and write the registers now
.\ko1 .\ko1 cfg set fps stock
.\ko1 cfg get fps
```

`set fps` also writes the registers at once for the mode it believes is active (at 1000 Hz and below that is a
guess between Hyper and Hyper off); the firmware writes them itself at every mode, DPI or polling change and at
power-up.

**Checked in emulation** (`debounce_patch.py check`, run by `ko1 patch`):
* each of B, C, D and `copy2` writes exactly its stock sequence when the override is off, the index is out of
  range, or only the lock bit is set
* with each of the 35 presets, the same sequence with only the five registers changed to the preset's values
* every hook site holds the stock instruction pair the stubs reproduce
* the command: set, query, the stored flags byte (the lock bit kept), the reply and the preset count
* a corrupted table byte is caught (tested by corrupting the built image)

## Build and flash

Pick the build that matches what you run now:

| You run | Flash |
|---|---|
| ABLOD | `patched_ABLODDB.hex` |
| ABLODLOCK | `patched_ABLODLOCKDB.hex` |
| ABLODSTATS | `patched_ABLODSTATSDB.hex` |

```
.\ko1 patch ABLODSTATSDB official-firmware\54H_mouse_Cpurad_App_v01.09.02.05.hex -o patched_ABLODSTATSDB.hex
.\ko1 fw flash patched_ABLODSTATSDB.hex
```

The published hexes in `out/` are listed in `out/SHA256SUMS`.

## Use (saved on the mouse, like a panel setting)

```
.\ko1 cfg get debounce                          # values in effect, where each comes from, and the stock values
.\ko1 cfg set debounce-post 6                   # one value: debounce-pre/-post/-plock/-relock
.\ko1 cfg set debounce 2 default default stock   # PRE POST PLOCK RELOCK: ms (0..100), 'stock' or 'default'
.\ko1 cfg set debounce 0 2.3 0 9.9              # 0.1 ms steps from 1 to 17 ms (ABLODDB / ABLODLOCKDB)
.\ko1 cfg set debounce-post 1700us              # the same in us
.\ko1 cfg set debounce stock                    # exact stock behaviour (A/B test)
.\ko1 cfg set debounce default                  # back to the build defaults
```

**Saved settings:** debounce, the frame rate and (in ABLODDB / ABLODLOCKDB) the phase lock's on/off and lead are
stored in 6 free bytes of the mouse's saved settings image, and the firmware's own save routine writes them to
flash. They survive power-off and reflashing any of these builds. They are global, not per profile.

* **Reset:** a factory reset (`ko1 cfg reset-settings` or the panel's) clears them back to the build defaults;
  `reset-profile N` leaves them alone.
* **ABLODSTATSDB:** the lock settings stay live only (no code room).
* **Details:** [out/analysis/settings_store.md](out/analysis/settings_store.md).

### Finer than 1 ms (ABLODDB / ABLODLOCKDB)

The button timers are kernel timers that tick every 32 µs; stock firmware hands them whole ms. In these builds
the debounce path works in µs end to end:

* **Timer conversion:** all nine button-timer conversions (five in the RAM-code timer start `0x23000C60`, four in
  the per-slot timer functions) change from `ceil(ms × 31250 / 1000)` to `ceil(µs / 32)` ticks. For whole ms this
  gives exactly the stock tick count.
* **Lift-off lockout:** the lift-off thread starts the same timers with a fixed 28 ms; its call goes through a
  small helper that passes 28000 µs.
* **Getters:** return µs. Stock and panel values are × 1000.
* **Saved values:** one byte each, so they sit on a grid: whole ms 0..100 as before, plus 0.1 ms steps below
  17 ms (0.1 … 16.9). Values you saved before keep their meaning. The delay that actually runs is rounded up to
  the next 32 µs tick: 2.3 ms runs as 2.304 ms.
* **1 ms minimum:** non-zero values below 1 ms are raised to 1 ms, by the configurator and again by the firmware
  (which also covers values saved earlier). On a mouse, every sub-ms timer tried (32 µs to 0.1 ms) made it hitch
  or drop its link for a moment, while 1.5 ms was fine. The likely cause: during contact bounce a sub-ms timer
  fires again and again, and the button work shares a kernel work thread with other jobs. The emulation runs the
  button logic, not the kernel's timers and threads, so it could not show this. `0` still means no debounce.
* **ABLODSTATSDB:** no code room; whole ms only, and the configurator refuses decimals there.

**Speed Click** (panel setting, `ko1 cfg set speed-click on|off`): it moves the left/right buttons onto the
firmware's alternate button timers. The debounce values are the same either way, and both timer paths are
converted, but the full click-by-click emulation covers the normal path only. If clicks behave oddly with Speed
Click on, try it off first.

Changing the panel's debounce slider still works: it now sets `post` instead of `pre` (as long as `post` is on
its default).

To build other power-up defaults:
```
python out\stats_patch.py spec <stock.hex> --features stats,lock,db --db-post 6 --db-relock 8
```
Each `--db-*` option takes ms, `stock` or `panel`.

## Test plan

1. Flash with the cable, then use the mouse over the receiver for 5 minutes. **If the receiver resets or a
   button stops working, flash `patched_ABLOD.hex` at once.**
2. `get debounce`: note the stock values. The `stock` column shows the firmware's hidden release defer and
   lockouts.
3. Press latency: compare `set debounce default` with `set debounce stock` in a click-latency tester, or by feel.
4. Chatter: run a double-click tester (a web "mouse double click test") for 2 minutes of normal clicking and
   dragging at `set debounce-post 2`, `4` and `8`. Count false double clicks.
5. Drag clicking and spam clicking: confirm the click rate is not capped below what you need. If it is, lower
   `post`, `plock` or `relock`.

## How it is built (for review)

* **Hooks:** the four stock getters (`0x0E06A89C/B4/C0/CC`) become `movs r0, #k; b.w DBGET`. Nothing else in the
  button path changes.
* **DBGET:** returns the override for value k. It changes only `r0`/`r3`, like the stock getter; every other
  register is checked preserved.
* **Settings storage:** saved settings image bytes `0x28A..0x28F` (RAM `0x2300677A`). Each debounce byte:
  * `0` = build default (also after a factory reset)
  * `1..101` = ms + 1 (0..100 ms)
  * `102..254` = 0.1 ms steps below 17 ms in the fine builds: `102 + 9 × whole ms + (tenths − 1)`; values below
    1 ms (`102..110`) are read as 1 ms. ABLODSTATSDB reads every `1..254` as ms + 1, clamped to 100 ms.
  * `255` = stock

  Sets call the firmware's own save scheduler `0x0E0711A4(8, 0)`.
* **Command:** GET group 1 `0x96` with request length 3 (the panel only sends length 1):
  * `[7] = 0xC0..0xC3`: set pre/post/plock/relock to `[8]`
  * `[7] = 0xC8`: query

  The reply is raw[4], effective ms[4], stock ms[4], frame rate [18..19], and in ABLODDB / ABLODLOCKDB the values
  in effect in 100 µs units ([20..27], 16-bit). Any other length-3 action gets the stock reply.
* **Checks** (`stats_patch.py check`, run by `ko1 patch`; also `debounce_patch.py check`):
  * every getter against a reference: 7 setting classes × lifted / not lifted × 3 panel values
  * **stock mode** (`set debounce stock`) runs the stock state machine with identical results on every trace and
    three stock timing sets
  * the real edge and timer handlers match `model()` on every trace for 8 setting combinations (12 in the fine
    builds, with values such as 2.3, 1.7 and 9.9 ms), timestamps included
  * fine builds: each of the nine timer conversions is run from the image; every whole ms gives the stock tick
    count and µs values give `ceil(µs / 32)`. The lift-off path is run and hands the timer 28000 µs
  * the length-3 command: set, query, unknown actions get the stock reply, nothing else in RAM changes
  * the stray-write guard: no write outside the block, the stack or the reply packet; `0x2300B867` is never
    touched
  * a reference scan of everything that branches into the caves
  * the assembler output: every absolute call target is checked after assembly. This caught a 2-byte-off call
    that Keystone produced in an early ABLODSTATSDB build.
* **Edge delivery in the emulation is idealised:** every raw edge reaches the handler. The real GPIOTE re-arming
  delivers fewer edges, and the handlers guard every case themselves. This is listed as a hypothesis in the
  analysis.
