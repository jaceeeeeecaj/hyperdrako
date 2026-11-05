# Anti-slam: stage 1, read-only analysis (AGENT_TASK_anti_slam.md)

Labels: **V** verified in the stock code (address given) or by running that code in emulation (`work/anti_slam_probe.py`), **D** datasheet, **H** inferred, **U** unknown.
Nothing here was flashed or patched. Emulation proves logic, not timing: every number in microseconds or milliseconds that is not a code constant is H.

## Summary

1. **The stock firmware already has an anti-slam, and it is not what the task assumed (V).** At every landing the lift-off thread sets each button's engine
   lockout flag and starts a **28 ms** timer on it (`0x0E068A52..0x0E068A68`: `[0xA] := 1`, `0x23000C60(button, 0x1C)`). The stock debounce engine then ignores
   every edge for 28 ms and, at the end, looks at the pin again. In emulation of the real handlers a slam pulse or a bounce burst inside the window gives no
   report, a press still held when the window ends is reported then, and a click that starts after the window is untouched (table in section 4).
2. **`click-core` bypasses it (V by code, H in effect).** The core never reads the engine's state (`0x2300A977 + 12*btn`): it polls the two contacts at the read
   tick and reports through the firmware's own report function; the engine's report for those buttons is dropped (`WDSP`). So for a button in fast or safe mode
   the 28 ms landing lockout does nothing. That is where a slam can still click.
3. **Safe mode is not anti-slam by itself (V for the rule, U for the slam).** Safe needs NC open and NO closed. It rejects a plunger that opens NC and never
   reaches NO. A slam that drives the leaf all the way is, to safe mode, a real press, reported at once. Whether slams do that is U; the pin logger answers it
   (section 6).
4. **The vendor's lifted press delay is 20 ms (V, factory image) and stops at landing.** Its flag clears when the sensor's `Lift_Stat` clears, which is when the
   surface comes back inside the sensor's lift distance (D), i.e. before touch-down. So the 20 ms never covers the impact; only the 28 ms lockout does.
5. **Recommendation:** the landing event is the vendor's own (F_land, flag 1 to 0), the default window is the vendor's own 28 ms, and the module is "make that
   lockout also hold for `click-core`, and make its length an option". Section 5 has the design and the questions that need the user's answer.
6. **Revision (2026-11-03, section 8).** Speed Click, which every `click-core` build turns on, moves the lockout to its own timer path; that path makes the same
   decisions (V, emulation). The module as first built left `click-core` buttons open while the mouse is lifted, and the lift flag flutters on the pad, which armed
   whole windows during play. It now holds a press while lifted too, and only a lift that lasted `anti-slam.minlift` arms the window.

## 1. The chain from the sensor to the button engine (V unless marked)

| Step | Where | What |
|---|---|---|
| 1 | read timer IRQ, `0x0E07CC84`, `0x0E07CA04` | the 6-byte burst's first byte (sensor register 0x02) is decoded into the sample at `0x2300A966`: `[0]` = MOT (bit 7), **`[1]` = Lift_Stat (bit 3)**, then dx, dy. `k_sem_give(0x23005C34)` |
| 2 | thread "PAW3950 Poll done", priority 6 | calls the motion callback `0x0E0705F8(0x2300A966)` once per sample |
| 3 | the callback, every path ends at `0x0E070662` | `[sample+1] == 0` tail-calls **F_land** `0x0E068B9C`, else **F_lift** `0x0E068B64` |
| 4 | F_lift | if profile `+0x19` is 0, returns. Else if the flag `0x230083C0` is 0: flag := 1, `k_sem_give(0x23005BD4)` |
| 4' | F_land | if the flag is 1: flag := 0, `k_sem_give(0x23005BD4)` (an edge: one landing gives one wake) |
| 5 | thread "Button liftoff", **priority 5** (`k_thread_create` at `0x0E069B88`, `movs r3, #5`), entry `0x0E068A00` | `k_sem_take`; if the flag is 1: press-defer slot `0x2300AA96[1]` := profile `+0x19` (setter `0x0E06A8A8`). Else (a landing): for every button of the active set `[0xA] := 1`, timer start `(button, 0x1C ms)`, then the profile loader `0x0E06A86C` puts the profile's four times back |

Emulation (`work/anti_slam_probe.py`, part 1): the flag follows `sample[1]` on every callback and does not depend on the two state bytes the callback tests first (`0x2300AE83` and the
`0x0E084E98` result); whether the wired path reaches the same callback is not shown (U); with profile `+0x19 = 0` the flag **never sets**, so there is no lifted delay and no landing wake either (the landing
lockout of the stock firmware also needs `+0x19 != 0`; factory is 20 for all three profiles, V; no command that writes it was found in `ko1_cfg.py` or the vendor
panel analysis, so the panel does not expose it: U).

**How late is the flag after the sensor reports a landing (H, not measured):** up to one read tick (1000 / 250 / 125 us at 1 / 4 / 8 kHz) until the sample is
taken, plus the read-to-callback time (70 to 95 us, `mouse_flow.md`, measured by the lead sweep), plus the priority 5 thread preempting the priority 6 one at the
semaphore give (a few us). Order of magnitude: 0.2 to 1.2 ms from `Lift_Stat` clearing to the lockout being armed. `ko1 cfg sensor` already measures the other
interval, from the flag clearing to the first motion.

## 2. The vendor's lifted press delay (V)

* Value: profile `+0x19`, factory **20 ms** in all three profiles (`0x0E085890 + 0xD6*p + 0x19`). The profile's press defer (`+7`, the panel's "debounce") is 5 ms,
  release defer 2, press lockout 20, release lockout 20.
* Applies while the flag is 1, by writing the press-defer slot. It does not touch the other three times and does not lock anything out.
* Ends at landing: the loader restores `+7`. **At the slam itself the press defer is the 5 ms one, plus the 28 ms lockout.**

## 3. Which signal marks a landing first

| Signal | Where | Earliest in software | Reliable | Cost to use |
|---|---|---|---|---|
| `Lift_Stat` in the sample | `0x2300A967`, written in the read interrupt | yes | the sensor's own lift detection; a false lift on a hard surface is U | a time stamp needs code per sample (read tick or callback): not allowed |
| the lifted flag, its falling edge | F_land body `0x0E068BA8`, runs once per landing in the priority 6 thread | one tick plus the thread hop later | the vendor already relies on it | one hook on a path that runs once per landing: +0 on every hot path |
| contact pattern (NC / NO) | the core's poll | n/a | a phantom and a press look the same except by duration | would be a debounce, not anti-slam |

**Recommended: the flag's falling edge (F_land body).** It is the vendor's own landing event, it runs once, and it is off every deadline path. Its one weakness is
`+0x19 = 0` (no flag, no event), which the panel cannot set (U) and the factory image does not. Do not combine it with a second signal without a measured reason.

## 4. What the stock lockout does (V, the real handlers in emulation, `work/anti_slam_probe.py` part 2)

Raw edges `(ms, level)`, landing at t = 0, 28 ms lockout; factory times (press defer 5) and the eager pre 0 of `debounce-fixed`:

| Trace | factory times, with lockout | pre 0, with lockout | without lockout (pre 0) |
|---|---|---|---|
| slam pulse 3 ms | nothing | nothing | down at 1, up at 26 |
| bounce burst in the first 10 ms | nothing | nothing | down at 1, up at 26 |
| held 10 to 60 ms | down at 33, up at 62 | down at 28, up at 65 | down at 10 |
| real click 40 to 90 ms | down at 45, up at 92 | down at 40, up at 95 | same |
| pressed 5, released 27 (inside the window) | nothing | nothing | a full click |
| button held down through the landing, released at 10 | up at 30 | up at 33 | up at 15 |

Two things to keep: a press that is **still held** when the window ends is reported then (the deferral the task asks for already exists here), and a **release inside
the window is held until its end** (the last row: up at 30 instead of 12). That second one is stock behaviour; a module must not add to it, and the task's rule
"releases are never suppressed" is stricter than the stock engine.

The lockout is armed 0.2 to 1.2 ms after the sensor reports the landing (section 1, H). Touch-down is after that if the sensor's lift distance is a millimetre or two
and the mouse lands at about 1 m/s (H): the window then covers the impact. If LOD is set very low (the `lod` module takes any value) the flag clears later, closer to
touch-down; that case is U and the logger test below will show it.

## 5. Proposal for stage 2 (needs the user's agreement)

**Default window: 28 ms, the vendor's own (V).** It is the only value with a reason behind it. A better number needs the slam durations from the test in section 6.
Range of the option: 1 to 255 ms.

* **`anti-slam.window=N` on the engine path costs +0 everywhere.** The window is the immediate of `movs r1, #0x1C` at `0x0E068A5A` (2 bytes, same size). No new code,
  works with every other module and with `debounce-fixed`; `stock` leaves it at 28. This alone changes nothing for `click-core` buttons.
* **`click-core` path.** The core must hold a press that starts inside the window and report it at the window's end if the contacts still say pressed; a release
  always passes. Because the core keeps its logical state in `CK_S` and re-evaluates the contacts at every read tick, "do not change `CK_S` to pressed while the
  window is open" gives exactly that: a pulse that is over by the end never reports, a held press reports on the first tick after the window. Only the change path
  (`ckchg`, which runs on a state change) needs the test, so an idle tick costs +0. The open question is what says "window open":
  1. **Own byte (recommended):** F_land's landing hook sets `AS_HOLD` (STATS + 104); something clears it after N ms. Clearing options: (a) the liftoff thread sleeps N ms
     (`k_msleep`) before the loader and then clears it: no new tick cost, the thread is not on a deadline path, the lifted delay simply stays 20 ms for N ms; (b) a tick
     counter in the core: 3 instructions on every read tick, which is the cost this task says to avoid.
  2. The engine's own `[0xA]` flag: free, but it is also set by the engine's plock/relock after every report (20 ms), so a fast second press would be held. Rejected.
* **Cost to state in `MODULES[...].cost`:** window option +0; with `click-core`: landing hook once per landing, `ckchg` +3 on a press edge only.
* **RAM:** STATS + 104 only. **Code:** the landing hook (cave), the `ckchg` test (core) and, for 1(a), the thread's sleep call; none on the read tick, slot end or radio path.

Questions for the user (the gate): 1. the landing event: F_land's flag edge, as above? 2. the default window: 28 ms until the slam durations are measured? 3. clearing by
the thread's sleep (1a) or a tick counter (1b)? 4. should the engine path (no `click-core`) be only the window option, since the stock lockout already does the job?

## 6. Does safe mode already reject a slam, and the hardware test

**Reasoning (V for the rule, U for the slam).** Safe (`cksafe`, `stats_patch.py`): the state changes only when the two contacts disagree in the pressed or the released
pattern; any other combination keeps the state. A real press leaves NC first and reaches NO 0.25 to 2 ms later (measured, `README_click.md`). A plunger thrown by
inertia either (a) opens NC and falls back without closing NO: safe ignores it, or (b) travels the whole way: NC open and NO closed, a real press to safe mode,
reported at the next tick. Which one a slam does, and for how many ticks, is the whole question. Fast mode reports on NC alone after 300 us, so it is more exposed
than safe.

**The test (`ABLODLOCKDBPINLOG`, `README_pinlog.md`; read-only on the hardware, flash the production build back afterwards).** Set 8 kHz so a tick is 125 us.

```
.\ko1 patch ABLODLOCKDBPINLOG official-firmware\54H_mouse_Cpurad_App_v01.09.02.05.hex --skip-tests
.\ko1 fw flash patched_ABLODLOCKDBPINLOG.hex
.\ko1 cfg set polling 8000
.\ko1 cfg pinlog start
#  no finger on any button: lift the mouse about 10 cm, drop it flat from there onto the pad, 3 times (the ring holds 19 changes), then stop touching it
.\ko1 cfg pinlog show --rate 8000
#  repeat the whole block 4 times (12 drops), then once with the mouse thrown into a flick and stopped hard (3 more)
```

Record per drop: which of P0.08 / P0.05 (left NC / NO) and P2.10 / P2.09 (right) changed, in what order, how many ticks each stayed changed, and the `L rep` / `R rep`
columns (whether the stock engine, with its landing lockout, reported a click). Read it as:

| Result | Meaning |
|---|---|
| NC opens, NO never closes, any duration | safe mode already rejects slams; anti-slam is for fast mode only |
| NC and NO both change, together for 1 tick or more | safe mode would report these; the window must cover the longest such pulse plus the time from touch-down to the lockout being armed |
| `L rep` / `R rep` go to 1 with no finger | the stock lockout did not cover the impact: the lift distance (LOD) is too low or the landing is detected late; report the LOD setting |
| nothing changes in 12 drops | the mouse does not slam-click on this build; the problem is elsewhere (a lifted-then-dropped click in a flick needs the flick, not a flat drop) |

Then, for stage 3: the same build as now plus `anti-slam`, 30 deliberate slams and flicks, phantom clicks counted, against the same build without it; and normal
clicking checked with `ko1 e2e`. Counts, not impressions.

## 7. What was not verified

* Every time between the sensor and the lockout (section 1): emulation has no time. A direct measure would timestamp the landing hook and the first report.
* The effect of the `sds` module (the shorter set-down window, a sensor register) on when `Lift_Stat` clears: U.
* A hard surface where the sensor reports false lifts: each false landing arms a 28 ms lockout (V by code); how often it happens is U (`ko1 cfg sensor` on the
  `...SENS` build counts lift-offs and landings).
* Whether the panel exposes profile `+0x19`: no writer found, so U; setting it to 0 would remove both the lifted delay and the landing lockout (V in emulation).

## 8. Speed Click, and the revised module (2026-11-03)

**Speed Click (V, `work/anti_slam_probe.py` parts 4 and 5).** With profile `+0x12` / `+0x13` on (every `click-core` build sets them in the factory image), the timer
start `0x23000C60` hands left / right to the alternate starters `0x0E068684` / `0x0E0686BC` (`mov r0, r1; bx r3` at `0x0E086ADE`): the same ms-to-ticks conversion, but
the work items `0x23006960` / `0x23006990` with their own handlers `0x0E068BC4` / `0x0E068CA8` instead of `0x0E068D8C`. So the landing lockout (`0x23000C60(btn, 28)`)
runs on Speed Click's path, and the window option still applies. Both handlers were run on every timer-handler result (0..7), pin level and edge-handler result
(0..6): in all 112 cases they call the timer and edge handlers identically. Speed Click's handler adds GPIOTE control: it clears the channel's event, turns its edge
detection off (`CONFIG` polarity bits) and re-arms it, or switches the interrupt off, from the result (branch table at `0x0E068C16`). At the end of a landing
lockout with the button at rest (also after a slam pulse) the timer handler returns 4 and the channel is re-armed for the next press; with a press held at the end
it is the normal deferred-press / press flow. **So section 4 holds with Speed Click on**, and the lockout leaves no channel off that a click would not also.
The core reads both contacts at every read tick, so Speed Click's arming affects only how fast an edge reaches it, never what it decides.

**What the first module missed (H from code, U on hardware).**
* While the mouse is lifted, a `click-core` button had no protection at all (the vendor's 20 ms lifted delay is the engine's), and a new lift closed the window early
  (`WLND`'s early wake). A plunger thrown when the mouse is jerked up, in the air, or on a bounce at impact was reported at once.
* The lift threshold is close to the pad: SQUAL is about 145 on the pad and 60..72 lifted, about 86 at its lowest while sliding (plan/12). "Landed" can come at or after
  touch-down, which puts the impact itself in the unprotected lifted time.
* The flag flutters on a busy surface (plan/12: 4 false lifts in 5.8 s of sliding, 1..3 frames each). Every false landing armed a whole window, which delays a real
  press during play.
* A slam that never trips the lift sensor (a hard set-down from below the lift distance, a flick stopped hard) arms nothing. Not covered by any lift signal.

**The revised module (emulation only).**
* Core: a press change is not taken while `AS_LIFTED` (`0x230083C0`) or `AS_HOLD` is set: `ldrb` the window, `ldr` the flag, `orrs`, one branch. +10 on a press change
  (was +7), +2 on a release, +0 on an unchanged tick. It sits in the change path that the read tick, the edge hook and Speed Click's work handler all reach.
* `WLFT` (lift branch, in place of `bl` the press-defer setter at `0x0E068A30`): calls the setter, then waits `anti-slam.minlift` on the thread's semaphore. A timeout
  sets `AS_REAL` (STATS + 105); a landing first is flutter: the token goes back for the thread's loop and `AS_REAL` is left as it was.
* `WLND` (landing branch): opens the window only when `AS_REAL` is set; on its timeout it clears both. On an early wake (a new lift) `AS_REAL` stays, so a bounce after a
  real lift arms a whole new window on its landing, even when the bounce itself is shorter than `minlift`.
* `anti-slam.minlift` default 5 ms (0 = every lift is real): above the flutter measured on the pad (<= 3 frames), far below a reposition lift or any drop that can slam
  (a 1 mm free fall takes about 14 ms). H: no slam is measured yet.
* Cost of the trade: a press started in the air (rare) waits for the landing plus the window. Buttons not in fast / safe mode keep the stock behaviour (their 28 ms lockout
  also follows flutter landings, as in stock).
* Checks (`out/modbuild.py AntiSlam`): `WLND` in three cases (real lift and timeout, real lift and early wake, no real lift), `WLFT` in four (real lift or flutter, each
  with `AS_REAL` 0 and 1, setter first with `r0` kept), the core against the reference model with random window and lifted traces, the plain scenarios (a pulse in the
  air, a press held from the air through the landing window, a release in the air), the ledger gate (+10 on the edge and read-tick rows, +0 elsewhere). Mutations
  caught: drop, release, lifted, window, ticks, regive, clear, real, flutter, minticks.

**Hardware (unchanged method, section 6).** The same build with and without `anti-slam`, deliberate slams, flicks and lift-and-drops, phantom clicks counted; normal
clicking with `ko1 e2e`, and drag-and-lift (a button held through a lift must stay held: releases are never held, presses already reported are untouched). For
`minlift`: the lift-duration histogram of the sensor trace build (`ko1 cfg sensor`) separates flutter from real lifts on the user's surface.

Reproduce: `python work/anti_slam_probe.py` (ko1's venv: it runs the stock image in Unicorn).

## 9. The pair veto, and the lifted hold made optional (2026-11-05)

**Why (pin logger, 2026-11-04).** In the slam traces 34 of 40 throws moved the other button's contacts within 0.5 ms, against 1 of 22 real clicks. A slam throw keeps
NO closed for at most 2.5 ms; a real click for at least 43 ms. Both signals come from the contacts, so neither needs the lift flag. That also covers the slam that never
trips the lift sensor (section 8). Holding presses while lifted is what delayed clicks in the air, so it is now an option.

**The decision (core change path, only on a state change, `_anti_slam_lines`).**
* A press about to be reported looks at the other button. If that button's NC is open and it is not a reported press, the two are taken as one slam. The press is not
  reported and its state becomes 2 (vetoed). In every other case (the other button at rest, or held and reported) the press goes out at once, with no wait.
* A vetoed press is looked at again after `anti-slam.pair` ms (`AS_VC`, STATS + 106/107, one byte per button: `pair * tpms` read ticks, counted down by the read tick's
  visits; a fast button reaches that path once per filter length and counts `r8` at a time; edges do not count). If it is still pressed by then it is reported, so a
  real press is delayed by `pair` ms rather than lost. If its contacts went back to rest first it returns to 0 with no report.
* Releases of reported presses always pass.
* The veto needs both buttons in fast or safe mode, since the core does not read a stock button. With a stock button the veto turns off, and asking for `anti-slam.pair` in
  that case is an error.
* `anti-slam.lifted=on` brings back the hold while lifted (`ldr` of `0x230083C0`, +3 instructions). It is off by default: a click in the air goes out at once.
* anti-slam's bytes come right after click-core's in RAM and are addressed relative to `r7` (CKB), with no 32-bit address loads. This keeps the full 11-module
  selection within the caves; the button-only functions (`WEDG`, `WDSP`, `WLND`, `WLFT`) are placed in the tail.

**Cost (ledger gate, `as_core_gate`).** On a state change only: a press +13 instructions (+16 with `lifted`, +5 with `pair=0`), a release +4 (+2 with `pair=0`). Nothing
on an unchanged tick, and nothing anywhere else.

**Checks.** The core against the reference model, which now includes the veto, on random traces with both buttons moving and random window / lifted traces. One button
moving at a time is compared with the same selection without anti-slam: the reports are identical and the instruction cost stays within the gate. Plain scenarios: a
slam on both buttons (vetoed, nothing reported), a real press made during the other button's throw (reported `pair` ms late), a click with the other button held, a
click with the other at rest (no delay), and a chord. click-core's own legacy checker gets a one-button-at-a-time mode for builds with anti-slam, because the veto changes
what it would see; it is off otherwise, so builds without anti-slam keep exactly the checks they had. New mutations caught: veto, held, vticks, silent.

**Hardware (user).** Same method as section 6. Count phantom clicks over N deliberate slams and flicks, with and without `anti-slam`. For the veto specifically, a fast
two-button chord (both pressed within about 1 ms) should show the second press about `pair` ms late, and nothing else should be late (`ko1 e2e`).
