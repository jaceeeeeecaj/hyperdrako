# AGENT TASK: eager-press, deferred-release click debounce for the KO-ONE mouse

You are working on firmware for the **user's own mouse** (CRDRAKO KO-ONE, nRF54H20 radio core image
`54H_mouse_Cpurad_App_v01.09.02.05.hex`, wired `373E:006A`, bootloader `373E:B06A`).

## The request (verbatim)

> the mouse currently runs defer debounce which adds delay before the click, can you code a new debounce
> algorithm based on asym_eager_defer_pk or similar that would add debounce after the click to prevent or
> reduce chatter and double clicking while exposing a way to change the pre click debounce and post click
> debounce

In plain terms:
* **Today (H, to be confirmed in Stage 1):** a press is reported only after it has been stable for the debounce
  time, so every click arrives that much later.
* **Wanted:** report a press **at once** and do the filtering **after** it. A press is not undone by a short
  bounce, and a release is only reported once the switch has really been open for a while. This is QMK's
  `asym_eager_defer_pk`: eager on press, deferred on release, per key.
* **Two live settings:**
  * **pre-click debounce:** how long a press must be stable before it is reported (0 = eager)
  * **post-click debounce:** how long a release must be stable before it is reported

You **never touch hardware**: the human flashes and tests everything.

## 0. Hard rules

1. **Never run** any `ko1_flash.py` or `ko1_cfg.py` command that opens a device. You may read, import and extend
   them, and test them only against the simulator in `tests/fake_hid.py`.
2. **Label every claim**:
   * `V`: verified in the binary by script (cite the address or the script)
   * `P`: public source (cite the URL)
   * `H`: hypothesis (give the reasoning and a falsifying test)
   * `U`: unknown

   Never promote H to V without a test.
3. **Do not modify the stock files.** Patches are same-size, in-place edit specs in the existing
   `patch_spec_*.json` format, applied by `out/apply_patch.py` and checked by independent scripts. Build on the
   newest base profile (section 1) as a new profile, for example `ABLODDB` (no lock) and `ABLODLOCKDB`.
4. **RAM is the most dangerous part.** Two shipped builds bricked the user's link (the receiver kept
   resetting) because one halfword ran one byte past a free block into radio TX queue 3 (`0x2300B867`). So:
   * any new RAM must be **proven** unused, with every access to the structure that contains it enumerated
   * the block `0x2300B7A8..0x2300B866` is already taken by stats/lock, and `0x2300B867` is queue 3
   * the checker must hook **every** RAM write made by patch code and fail on anything outside the allowed
     ranges. Copy `STRAY` and `Emu.guard` from `out/stats_patch.py`.
5. **No added latency to motion or the radio.** The debounce runs where the firmware already handles buttons,
   never in the radio timer ISR or the sensor-read path. Nothing may run before the link is up that stock does
   not already run. An earlier lock build broke pairing by doing work during link setup.
6. **Stock behaviour must stay available:** a single command (or setting value) returns the exact stock
   debounce, so the user can compare and fall back without reflashing.

## 1. Inputs

* Stock image: `official-firmware/54H_mouse_Cpurad_App_v01.09.02.05.hex` (check its SHA-256 against
  `out/stats_patch.py: STOCK_SHA`).
* Base profiles:
  * `out/patch_spec_ABLOD.json`
  * `out/patch_spec_ABLODLOCK.json` and `out/patch_spec_ABLODSTATS.json` (phase lock; see `README_latency.md`)
* Patterns to copy:
  * `out/stats_patch.py`:
    * code caves in retired sensor scripts `copy1` (`0x0E084324..0x0E08464C`) and `copy3`
      (`0x0E084978..0x0E084CA4`)
    * hook wrappers
    * the hidden GET `0x96` command set (length 2, `[7]` selects the action)
    * the Unicorn checker with a stray-write guard
    * the closed-loop simulation (`lock_sim`)
  * `out/verify_patch.py`, `out/apply_patch.py`, `ko1.py patch`: the build and check pipeline
  * `ko1_cfg.py`: the config protocol; the panel's debounce getter is group 2, cmd `0x88` (`Mouse.debounce()`)
* Architecture notes: `CRDRAKO_54H_mouse_firmware_arch_analysis_en.md` §5.4 (input-edge aggregation, 20-slot
  scanner, `case 9/10` button set/clear) and the thread table (`Button event Main Thread`,
  `Button liftoff Thread`).
  * **Their addresses are from v1.07 (`0x0E05xxxx`) and do not carry over.** Re-derive everything on v1.09.
* Reference algorithm (`P`): QMK `quantum/debounce/asym_eager_defer_pk.c` and the debounce docs
  (https://docs.qmk.fm/feature_debounce_type). ZMK's per-key press/release debounce
  (`debounce-press-ms` / `debounce-release-ms`) is the same idea with two independent times.

## 2. Target behaviour (the spec to implement)

### Per button (left, right, middle, back, forward; all buttons the firmware scans)

State: `reported` (up/down), `raw_since` (time the raw level last changed), `pending` flag.

| Event | `pre_ms = 0` (eager) | `pre_ms > 0` |
|---|---|---|
| raw goes down while reported up | report **down now** | report down once raw has stayed down for `pre_ms` |
| raw bounces up while reported down | nothing; restart the release timer | same |
| raw stays up for `post_ms` while reported down | report **up** | same |
| raw goes down again before `post_ms` | release cancelled; stays down (no second click) | same |

* **pre** = press debounce (delay before the click). Default **0**.
* **post** = release debounce (stability needed after the click before the release counts). Default: the
  panel's current debounce value if it maps to ms, otherwise **5 ms**.
* **Optional third value, `relock_ms`:** after a reported release, ignore new presses for this long. It catches
  release-bounce re-presses that slip through when `post` is short. Default 0, and only added if Stage 1 shows
  the timer resolution allows it cleanly.
* **Ranges:** pre and post 0..30 ms in 1 ms steps, or the native tick of the existing scan (Stage 1 decides
  the tick).
* **Stock value:** one value restores the exact stock algorithm (for example pre = `0xFF`).

### Trade-off to document for the user

Release latency becomes `post_ms`. Fast repeated clicking is limited to about one click per
`post_ms + minimum press time`. Drag-click users want a small `post`.

### Settings: live, not saved, the same model as the phase lock

* **Power-up defaults** are baked into the build, chosen with spec-generator options such as `--pre 0`
  `--post 5`.
* **Live change** goes through the hidden GET `0x96` command family (length 2, `[7]` = action). Pick unused
  `[7]` values; the lock uses `0xFA..0xFC` and `0x80..0xBF`, and stats uses `0x00..0x0B` and `0xFD..0xFF`.
  * **If one byte of action is not enough** for the values, use a request length the stock firmware ignores,
    and prove from the dispatch code that the stock path is unchanged for lengths 1 and 2.
  * **Query** returns pre, post, relock and the algorithm (stock or new).
* **Do not** write the panel's stored debounce, the profile blob, or flash.
* **Optional:** if Stage 1 finds where the panel's debounce value lands at run time, the new algorithm may take
  its `post` default from it, so the panel slider keeps meaning something. Document the mapping.

### Counters (optional, if RAM allows; otherwise skip)

These go in a separate small block, never by growing the stats block:
* presses reported
* releases reported
* bounces suppressed during a press (raw up/down while reported down)
* releases cancelled by a re-press within `post`

They let the user see that chatter is being caught.

## 3. Work plan (in order; each stage ends with a gate)

### Stage 1: map (analysis only)

Answer each item `V` with addresses:
1. **Sampling:** how buttons are sampled on v1.09: GPIOTE/GPIO interrupt, a periodic timer scan, or a thread
   poll? What is the scan period, which pins, which active level?
2. **Current debounce:** where it is applied (an edge timer, a counter of equal samples, a `k_timer`/
   `k_work_delayable`?) and which RAM holds its per-button state. Confirm or refute that it is a **defer on
   press**, and by how much (`H` until shown).
3. **Panel setting:** where the panel's debounce value is stored and loaded (setter in group 2, likely
   `0x08`; `H`), and how it becomes ms.
4. **Event path:** from a debounced edge to the host. Cover `aggregate_input_edge_events` (button set/clear
   cases), `control_event_dispatch_thread`, and `queue_sensor_tx_packet(2, …)` / the button bits in
   `radio_build_motion_hid_frame`, for both the wired and the wireless transport.
5. **Other users of the debounced state:** sleep/wake, liftoff thread, combo keys, macros, DPI button, the
   LOD button. List them, because the new algorithm must feed them the same signals.
6. **Free code space:** what remains in `copy1`/`copy3` after the ABLODLOCK/ABLODSTATS caves (use
   `build_cave` sizes), or another region with a reachability proof.
7. **Free RAM** for per-button state and settings, proven unused, as in rule 4.

**G1:** every item has `V` addresses, or is an open question with the cheapest way to resolve it. Write
`analysis/button_path.md` with a call graph and a timing table: scan period, current press delay, release
delay.

### Stage 2: design

1. Choose the hook: replace the debounce decision at the per-button state update, keeping the firmware's own
   scan and event posting. Prefer one wrapper over rewriting the scanner.
2. Write the state machine in Python first (`out/debounce_model.py`) and test it against recorded-style bounce
   traces:
   * clean press/release
   * press bounce of 0.1–3 ms
   * mid-hold chatter of 0.1–10 ms
   * release bounce of 0.1–5 ms
   * fast double clicks (40, 60 and 80 ms apart)
   * spam clicking at 15–20 Hz
   * very short taps

   Assert, for each trace:
   * press latency = 0 when pre = 0
   * no extra click from chatter shorter than `post`
   * real double clicks with a gap > `post` both arrive
   * release latency = `post`
3. Account for the timer: if the scan is periodic, express pre/post in scan ticks and state the rounding. If
   the scan is interrupt-driven, specify how the deferred release is timed (an existing timer, or the scan
   thread's own wakeups). Do not add a new timer interrupt without approval.

**G2:** the model passes all traces. The design names the exact hook, RAM and cave addresses, and the hidden
command bytes.

### Stage 3: build and check (emulation)

1. Write `out/debounce_patch.py`, modelled on `out/stats_patch.py`, with `spec` and `check` subcommands.
   `--features` must combine with the lock and stats builds; generate `ABLODDB` and `ABLODLOCKDB` profiles and
   add them to `ko1.py` and `build.py`.
2. The checker (Unicorn) must:
   * run the **real patched code** on every Stage 2 trace and match the Python model event for event, with
     timestamps
   * prove pre = stock-value gives byte-identical behaviour to stock: the same events, the same RAM outside the
     new block
   * show that with default settings, events posted to the transport are identical in content to stock (only
     timing differs)
   * use the stray-write guard: any RAM write from patch code outside the proven block fails
   * run the reference scan: nothing outside the caves branches into them
   * cover the hidden command: unchanged stock replies for lengths 1/2 on all existing actions, plus the new
     set/query actions
3. `verify_patch.py` gates G1–G4 must pass. List the timing cost of the hook (instructions per scan).

**G3:** `ko1 patch ABLODDB …` and `ko1 patch ABLODLOCKDB …` print PASS for every checker. The SHA-256 values go
in `out/SHA256SUMS`.

### Stage 4: tooling and docs

1. `ko1_cfg.py` gets these commands, with simulator tests in `tests/`:
   * `debounce-status`
   * `debounce-set --pre MS --post MS [--relock MS]`
   * `debounce-stock`
   * `debounce-stats` (if the counters exist)
2. Write `README_debounce.md` covering:
   * what changed and the trade-off
   * the defaults
   * how to A/B against stock
   * a test plan for the human (below)
   * recovery: flash `patched_ABLOD.hex`

   Link it from `README.md`.

## 4. Test plan for the human (put in README_debounce.md)

1. Flash with the cable. Check the receiver connects and stays connected for 5 minutes of normal use; any
   reset means flash `patched_ABLOD.hex` at once.
2. Press latency: `debounce-set --pre 0` against `debounce-stock`, compared in a click-latency tester or by feel.
3. Chatter: a double-click tester (for example a web "mouse double click test"), 2 minutes of normal clicking
   at each `post` value (2, 5, 8 ms). Count the false double clicks, and the suppressed bounces if the
   counters exist.
4. Drag clicking and spam clicking: confirm the click rate is not capped below what the user needs.

## 5. Gates summary (record each in `out/debounce_report.md`)

* **G1** map complete, with the current algorithm and timing proven
* **G2** model plus traces pass; the design names hook, RAM, cave and command bytes
* **G3** emulation: equivalence to stock in stock mode, model match in new mode, stray-write guard clean,
  reference scan clean
* **G4** reproducibility: one command regenerates specs, hexes and reports from the stock file
* **G5** honesty: every `U` is in an open-questions list with the cheapest resolution

## 6. Stop conditions (report, do not proceed)

* Debouncing turns out to be done in hardware (switch IC or pin filter) or in the app core, not this image.
  Report where it is and stop.
* No free RAM can be **proven** unused for the per-button state.
* The deferred release needs a new timer or interrupt that the firmware does not already have.
* Any check shows a difference to stock in stock mode, or any stray write.
