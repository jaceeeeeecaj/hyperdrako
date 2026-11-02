# What `db` costs, and which settings are tested live (2026-11-02)

Measured with `work/hotpath_ledger.py` (4 kHz, link up) and a button-path run of the real edge and timer handlers (panel debounce 8 ms). Instruction counts against stock. V unless marked.

## `db` is four mechanisms

| part | what | where it runs | cost |
|---|---|---|---|
| debounce overrides (DBGET) | the four debounce getters jump to one cave function: pre / post / press lockout / release lockout, each default / stock / ms / 0.1 ms codes; the lifted press defer is kept | button path only: 2 getter calls per edge, 1 per release timer | press edge **+47**, release edge **+60**, release timer **+22** (≈ 130 per click, all MRAM). 0 per report or slot |
| µs debounce timers | 9 ms→tick conversions edited in place (×1000 / 32); the lift-off thread's timer start goes through WLIFT | timer starts | +0 at the 9 sites (same instructions, new constants); +5 per lift-off timer start |
| frame-rate presets (WFPS) | a stub per (register, stock value) in the mode scripts B, C, D, copy2 | sensor script run = mode or DPI change | none on the report path |
| saved settings block (IMG_DB, the 6 bytes after the settings image's CRC) | stores debounce, preset, lock on/off and lead; GET 0x96 length 3 commands | settings commands; **the lock reads its on/off and lead from it** | **+2..4 per slot end**, only through the lock (ABLODLOCK → ABLODLOCKDB: idle +88 → +92, frame +105 → +112) |

So `db` on its own adds almost nothing on the motion path. Its hot-path cost is the debounce getters on clicks, plus 2–4 instructions per slot end through the lock.

Behaviour, not cost: with `db` the default press defer is 0 and the panel's debounce value moves to the release. Stock defers the press by the panel value. That is a latency change bundled with the feature.

## Every live setting of the main build, and where it is tested

| setting | storage | tested where | how often | cost with the setting OFF |
|---|---|---|---|---|
| lock on/off | IMG_DB flags bit 1 (saved) | radio wrapper, before the stock slot handler | every slot end (8000/s at 4 kHz) | the wrapper still runs its entry (push, 2 address loads, test) |
| lock lead | HD_LEAD (RAM copy of the click block, saved) | lock retime, idle tracking | motion frame slot ends, idle slot ends | none (read only when used) |
| idle tracking | HD_FLAGS bit 0 | idle half of the lock | every idle slot end | +30 per idle slot end when on; the flag test remains when off |
| click mode L/R | HD_FLAGS bits 1–4 | click core WCKR (every read tick), WDSP (every click report), WEDG (every edge) | 4000/s + per click | **+30 per read tick and +100 per press edge, even in stock mode**: the code runs and decides inside |
| absolute positions | HD_FLAGS bit 6 | WSND (motion send), WHDR (frame build, a call out of the RAM slot handler), WRTX (resend, same) | per motion send, frame, resend | abs off saves only 4–10: WTOT keeps accumulating the totals unconditionally, and WHDR/WRTX are still called |
| direct path | HD_FLAGS bit 5 | WPTH at the decode op | every sensor read with motion | path off still costs +4 over stock (test, then the semaphore) |
| set-down smoothing | HD_FLAGS bit 7 | WSDS in scripts B, C | mode change only | nothing on the report path |
| debounce pre/post/plock/relock | IMG_DB 0..3 | DBGET | per getter call (clicks) | DBGET runs whatever the value: "stock" (255) still costs the full lookup |
| frame-rate preset | IMG_DB flags bits 2.. | WFPS | mode change only | nothing on the report path |

Ledger with the main build's switches off, against stock (read tick / sample→queue / motion / idle slot / frame / resend / button):

* default 0xE0: +30 / +53 / +32 / +124 / +128 / +121 / +100
* abs, path and set-down off (0x00): +30 / +34 / +28 / +124 / +125 / +111 / +100
* idle tracking off too (0x01): +30 / +34 / +28 / +94 / +125 / +108 / +100
* ABLODLOCKDB (no track, no click compiled in): +0 / +0 / +0 / +90 / +112 / +89 / +47

**Conclusion.** Switching a setting off at run time removes almost none of its cost. Each live toggle leaves its call and its test on the path. The click core and the abs calls run whatever the setting says. Only compiling the code out returns to stock.

## Implications for a per-feature build

* Split `db` into four independent features: `debounce` (DBGET), `us-timers` (the 9 constants + WLIFT), `fps` (WFPS), `store` (the saved block). `store` is needed only by features whose settings must survive power-off. The lock's on/off and lead, read from it at every slot end, are the only hot-path consumer.
* Split `click` into: `click-core` (fast/safe; code exists only if selected, mode chosen at build time or a live mode for those who want it), `abs`, `path`, `sds`. Each is independent of `track`; today they only depend on it through cave layout.
* Each feature gets two forms where it makes sense: **fixed** (compiled in, no setting, no test) and **live** (setting + its test, cost shown by the ledger).

## Done (2026-11-02): out/modbuild.py

The first modules: `fix-a`, `fix-b`, `lod`, `sds`, `debounce-fixed`, `fps-fixed`, `plock`, `path`. Any subset, each with its own checks and mutations, the ledger gate on every build, and `verify_patch` / `lod_patch` through `ko1 patch`.

* **Bit-identical.** The composer reproduces ABLODSDS, ABLODSDSPLOCK and ABLODSDSPLOCKPATH byte for byte.
* **Fixed debounce:** four `ldrb r1, [r3, #7..10]` in the profile loader become `movs r1, #ms`. For `post = panel` it becomes `ldrb r1, [r3, #7]`.
  * The getters and the engine stay stock.
  * The lift-off thread still writes the vendor's lifted press delay into AA96[1]; the loader restores the build's value on landing (V: 0x0E068A30, 0x0E068AD2).
  * No new code holds the AA96 address (checked).
  * Units are ms: sub-ms values need the µs timers, which need a getter that scales. That belongs to the live form.
* **Fixed fps:** the five frame registers' `movs r1, #v` in scripts B, C, D and copy2. The check compares every script's sensor write log against the same selection without fps.

Next modules, in order of what they cost the user today:
1. `click-core` with the mode fixed at flash time. Stock mode then has no code at all; today it costs +30 per read and +100 per click.
2. `abs` as a module (the click build's form or ABSLITE's).
3. The live forms: `store` (saved settings), `debounce-live` + `us-timers`, `fps-live`. One shared GET dispatcher.
4. The old `lock` and `track`, so they can be compared with `plock` inside one framework.
5. `rx`.

Renamed the same day: the fixed modules are `debounce-fixed` and `fps-fixed` (options `debounce-fixed.*`, `fps-fixed`), so they are not confused with the `ko1 cfg` settings `debounce` and `fps` of the legacy `db`. Every feature's status is in FEATURES.md / FEATURES.json (feature_catalog.py).
