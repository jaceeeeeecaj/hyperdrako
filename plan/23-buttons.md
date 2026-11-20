# plan/23 -- the button path, rebuilt from the reference design (2026-11-20)

Why: the click path grew one patch per symptom (queue guard, purge drop, delivery, own-bits, macro exclusion, refresh, anti-slam, the fast
filter, fastguard, release fallbacks), each a workaround inside stock's pipeline (its debounce engine, button_main and its queue, the pressed
and macro masks, an event-only send that skips "unchanged" masks, a receiver that keeps the last button message), and modules that hook into
one another (anti-slam inside click-core's change path, click-irq entering it through edge codes, eager-wake's mark in the poll). Composition
checks ran module by module, so "click-core + anti-slam + click-irq" was never tested as one path.

## 1. Reference: debouncing an SPDT (NC / NO) switch

* Break-before-make: the blade leaves one contact before it reaches the other. Bounce happens on the contact being made or broken (it
  alternates closed / open on THAT contact) and does not reach the opposite contact. Hence the textbook SR latch: NO closed sets, NC closed
  resets, both open holds. Zero added latency on the make of either contact, immune to bounce on both, no timer at all
  ([EE Journal, switch debounce part 5](https://eejournal.com/article/ultimate-guide-to-switch-debounce-part-5);
  [Tom's Hardware, misclick of doom](https://www.tomshardware.com/reviews/hack-mouse-click-do-it-yourself,4458-4.html)).
* Measured on a mouse microswitch: NO bounce ~800 us; NC breaks spread ~700 us; **minimum travel NC break -> NO make 840 us, however fast
  or hard the press** ([Tom's Hardware](https://www.tomshardware.com/reviews/hack-mouse-click-do-it-yourself,4458-3.html)). Bounce in
  general: 1.6 ms mean, 6.2 ms max (Ganssle's data, via EE Journal).
* Release latency of the latch: the release is seen when the blade is back on NC (a few ms after the finger lets go). Unavoidable with
  contacts; it is the same for every design that waits for a contact.
* "Click at the NC break" (fast) gains at most the NC->NO travel, ~0.84..1.5 ms, and turns any NC lift (shock, slam, a resting finger at the
  break point) into a press: vendors note more false / double clicks with it
  ([TechPowerUp, Hitscan Hyperlight X](https://www.techpowerup.com/354086/hitscan-hyperlight-x-launches-35-37-g-wireless-gaming-mouse-with-spdt-switches-and-updated-internals)).
  A break filter long enough to reject shock bounce (>= ~1-2 ms) gives that gain back. So: **the latch is the correct default**; NC-break
  is an explicit, documented trade-off, never the silent default.
* Both contacts closed at once is impossible on a BBM switch: such a sample is invalid (a port read gone wrong) and is ignored. (Seen
  2026-11-20: all four contacts read closed at one instant; the phantom bundles look like exactly that: every active-low input "pressed".)

## 2. The design: one button service, state-based report

```
contacts (NC, NO per SPDT button; single-contact buttons)
   |  GPIOTE edges on every contact pin + a sample at every read tick (safety net), time from a 1 us timer
   v
classify the sample: REST (NC closed) | PRESSED (NO closed) | FLIGHT (both open) | INVALID (both closed: ignored)
   v
per-button state machine (one file, one owner):
   latch       PRESSED -> down, REST -> up, FLIGHT / INVALID -> hold                                   (default)
   nc-break    FLIGHT held >= t_break -> down (t_break raised inside a shock window), PRESSED -> down, REST -> up   (option)
   worn-NC     down, FLIGHT held > t_fb after PRESSED was seen -> up (a worn NC that no longer makes)               (option)
   single      eager press, release after t_post open, lockout (QMK asym_eager_defer_pk)            (single-contact buttons)
   shock window: S-READ's lift / landing / jerk -> for t_shock, nc-break buttons act as latch           (no separate anti-slam module)
   v
ONE authoritative mask (all mouse buttons)
   v
report layer: send on change (straight to the radio send, not through stock's dedup / button_main), again until the radio takes it,
again every t_refresh unchanged (a state channel over a lossy link must refresh: the receiver keeps the last message)
```

Out of the path for mouse buttons: stock's debounce engine, button_main, its queue, the pressed / macro masks. Buttons the profile maps to
keys or macros keep going to stock through one hand-off (the report function with the entry), nothing else.

Interfaces, nothing else between modules: S-READ gives "regular tick" and "shock" (lift, landing, jerk); the button service gives the
mask. No module calls into another's internals; no edge codes, no marks, no wrappers.

## 3. Composition test: the linked path, end to end

One harness for every selection that contains the button service: scenario scripts of contact waveforms with timestamps (clean press,
press bounce, release bounce, slow press, partial press, slam on all buttons, worn NC, invalid all-closed reads, lift + landing, double
clicks 40..80 ms apart, spam clicks) are delivered to the REAL composed image in the emulator as pin levels + GPIOTE events + timer and
read-tick interrupts; the radio send is captured, a lossy link model (drops, duplicates) delivers it to a modelled receiver, and the host's
mask over time is checked against the spec:
* the host mask equals the true mask within t_refresh (and on change within one tick when nothing is lost);
* no press without contact evidence (latch: NO closed; nc-break: FLIGHT >= t_break, outside a shock window);
* every press has its release; no phantom bits; scenario counts match (clicks in = clicks out).
Run over the matrix: modes x options x eager-wake modes x crashlog / stats on / off. A module selection that breaks the path fails here,
whatever its own checks say.

## 4. Steps

1. This spec + the harness against today's modules (it will fail where the stack is broken: that is the baseline).
2. The button service in C (fw/core/s_btn.c) for left / right (SPDT); the report layer (send, until taken, refresh).
3. Middle / side / extra in the service (their pins and contact type from the input records), stock's engine off for them.
4. Retire click-core, anti-slam, click-irq, the queue guard, the purge fix, own-bits, the delivery patch; their options map onto the
   service's (mode, t_break, shock window, worn-NC fallback, refresh).

## 5. Fast / safe per button (done 2026-11-20)

`buttons.left` / `buttons.right` = safe (latch, default) | fast; `buttons.fast-us` (100..3000, default 400). Fast: a press once NC has
stayed open fast-us (a timer compare armed at the NC break: TIMER021/022 CC1/CC2 -> its own interrupt -> sample), or at the NO make,
whichever is first; an NC re-make before that cancels it (bounce, shock). Release is the same as safe. The anti-slam landing window and
pair veto apply to the fast decision too. A press starts up to ~(0.84 ms - fast-us) earlier than safe; below ~300 us shock bounce leaks in.
