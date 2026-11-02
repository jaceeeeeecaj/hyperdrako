# Agent task: anti-slam for clicks (module `anti-slam`)

Read first: `plan/AGENT_BRIEF.md`, `plan/15-hot-path-rules.md`, `FEATURES.md` (the catalogue: what is current, what is legacy), `out/modbuild.py` (how a module is built and checked), `out/analysis/button_path.md`, `out/spdt_report.md`. Labels as everywhere: **V** verified in code or on hardware, **D** datasheet, **H** inferred, **U** unknown. You never flash; the user does.

## What the user wants

A slam is the mouse being put down hard, or lifted and dropped, during a flick. The inertia of the button plungers can close a switch with no finger on it, which gives a phantom click. Anti-slam suppresses those clicks and must never drop or delay a real click.

## What already exists (start here, do not re-invent)

* **The vendor's lifted press delay (V).** While the mouse is lifted, the lift-off thread writes profile byte `+0x19` into the debounce engine's press-defer slot (`0x2300AA96[1]`, via the setter `0x0E06A8A8` called at `0x0E068A30`). On landing the profile loader `0x0E06A86C` restores it. So the stock firmware already delays presses while lifted, by a panel value. Find out what that value is by default, whether the panel exposes it, and whether it covers the moment of landing (the slam itself is at landing, when the flag may already be clear: U).
* **The lifted flag (V):** `0x230083C0`, read with `ldr` (atomic word), 1 while lifted. Written by the lift-off thread. How quickly it follows the sensor is U: measure it from the code path (thread wake, poll period).
* **`click-core` (module, out/modbuild.py).** Safe mode is a two-contact latch: pressed only when the NC contact opens and the NO contact closes. A plunger bounce that opens NC without closing NO is already ignored. Whether a slam closes NO fully is U. That is the first question to answer, because it decides whether safe mode already is anti-slam.
* **The sensor's lift / landing state** (LOD, `README_lod.md`) and the motion callback (`0x0E0705F8`). A landing is visible as motion resuming after a lift. Decide which of the three signals (lifted flag, motion/LOD status, contact pattern) is earliest and most reliable. Do not use more than one without a measured reason.

## Design constraints (plan/15)

* **A module in out/modbuild.py**, independent of every other module. It must work with and without `click-core`. Without it, hook the report path the way `click-core`'s `WDSP` does; with it, decide in the core.
* **Hot path.** Nothing new on the read tick, slot end or radio paths. The cost is allowed only on the button path (edge, timer, report), and must be stated in `MODULES[...].cost` and held by a ledger gate in `ledger_gate` (see `CLICK_GATE`).
* **Fixed first.** The window length (ms after landing during which a press is suppressed or deferred) is a flash-time option (`anti-slam.window=N`). A live form needs the planned `store` module; do not build one now.
* **Never lose a real click.** A suppressed press that is still held when the window ends must be reported then, as a deferred press, not dropped. Releases are never suppressed.
* **RAM.** STATS + 104..111 is free; plock uses 0..83 and 176..190, click-core 96..102. Code goes where `pp.place_functions` puts it: start-up code never in the tail; button-only code may go in the tail (REGION 2).
* **Use branches, not IT blocks.** Unicorn loses IT-block state across repeated runs and skips the next instruction (found 2026-11-02).

## Stages and gates

1. **Read-only analysis**, a note in `out/analysis/anti_slam.md`:
   * the lift-off thread's timing (how late the flag is after the sensor reports a lift or landing);
   * the vendor's `+0x19` default value and when it applies;
   * which signal marks a landing first;
   * whether safe mode already rejects a slam: reason from the contact sequence and say what a hardware trace must show. The pin logger build `ABLODLOCKDBPINLOG` (`README_pinlog.md`) can record contacts during slams. Write the exact test for the user.

   Gate: the user agrees on the signal and the default window.
2. **Module.** Edits, cave functions, a reference model of the decision (inputs: edge times, contact levels, lifted/landing events, window; output: reported events with times), and a checker on the real code against it:
   * random event traces;
   * the deferred press;
   * releases untouched;
   * presses outside the window exactly as without the module (compare against the same selection without `anti-slam`).

   At least 3 mutations, each caught by a check rather than a crash: no deferral (a press lost), wrong window, release suppressed. Add a ledger gate. Add it to `MODULES`, `ko1_features.MOUSE` (`needs=()`), `feature_catalog.py` (status experimental, cost, option, notes), and `tests/test_modbuild.py` (alone, with click-core, and with the full selection). Then `python feature_catalog.py --write`.
3. **Hardware (user).** One change per flash: the current module selection plus `anti-slam`. Have the user slam and flick on purpose (count phantom clicks over N slams) and click normally (feel, `ko1 e2e`). Compare with the same build without it. Report counts, not impressions.

## Out of scope

* Anything on the dongle.
* A live setting (it needs the planned `store` module).
* Changing the stock debounce engine itself: `debounce-fixed` and `click-core` own those paths.
