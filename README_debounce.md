# Click debounce: instant press, debounce after the click (ABLODDB builds)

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

## Use (live, not saved; build defaults at every power-up)

```
.\ko1 cfg debounce-status                       # values in effect, where each comes from, and the stock values
.\ko1 cfg debounce-set --post 6                 # change one or more: --pre --post --plock --relock
.\ko1 cfg debounce-set --pre 2 --relock stock   # ms (0..253), 'stock' or 'default'
.\ko1 cfg debounce-stock                        # exact stock behaviour (A/B test)
.\ko1 cfg debounce-default                      # back to the build defaults
```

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
2. `debounce-status`: note the stock values. The `stock` column shows the firmware's hidden release defer and
   lockouts.
3. Press latency: compare `debounce-default` with `debounce-stock` in a click-latency tester, or by feel.
4. Chatter: run a double-click tester (a web "mouse double click test") for 2 minutes of normal clicking and
   dragging at `--post 2`, `4` and `8`. Count false double clicks.
5. Drag clicking and spam clicking: confirm the click rate is not capped below what you need. If it is, lower
   `post`, `plock` or `relock`.

## How it is built (for review)

* **Hooks:** the four stock getters (`0x0E06A89C/B4/C0/CC`) become `movs r0, #k; b.w DBGET`. Nothing else in the
  button path changes.
* **DBGET:** returns the override for value k. It changes only `r0`/`r3`, like the stock getter; every other
  register is checked preserved.
* **Settings RAM:** offsets 125/126/127/177 of the stats/lock block, which are unused by every build. Each byte:
  * `0` = build default (zero at power-up)
  * `1..254` = ms + 1
  * `255` = stock
* **Command:** GET group 1 `0x96` with request length 3 (the panel only sends length 1):
  * `[7] = 0xC0..0xC3`: set pre/post/plock/relock to `[8]`
  * `[7] = 0xC8`: query

  The reply is 12 bytes: raw[4], effective ms[4], stock ms[4]. Any other length-3 action gets the stock reply.
* **Checks** (`stats_patch.py check`, run by `ko1 patch`; also `debounce_patch.py check`):
  * every getter against a reference: 7 setting classes × lifted / not lifted × 3 panel values
  * **stock mode** (`debounce-stock`) runs the stock state machine with identical results on every trace and
    three stock timing sets
  * the real edge and timer handlers match `model()` on every trace for 8 setting combinations, timestamps
    included
  * the length-3 command: set, query, unknown actions get the stock reply, nothing else in RAM changes
  * the stray-write guard: no write outside the block, the stack or the reply packet; `0x2300B867` is never
    touched
  * a reference scan of everything that branches into the caves
  * the assembler output: every absolute call target is checked after assembly. This caught a 2-byte-off call
    that Keystone produced in an early ABLODSTATSDB build.
* **Edge delivery in the emulation is idealised:** every raw edge reaches the handler. The real GPIOTE re-arming
  delivers fewer edges, and the handlers guard every case themselves. This is listed as a hypothesis in the
  analysis.
