# 42 -- fast clicks without misclicks (2026-12-04)

The user: fast clicks, no press delay ("pre"), no misclicks, no taps.

## The data (clicks.json, clicks2.json, clicks3.json: the patch era's contact logs, microsecond stamps, phases with a known truth)

* A real press, top contact (NC) open -> bottom contact (NO) closed: median 1.1..1.35 ms, p5 0.58..0.81 ms, min ~0.4 ms.
* The top contact opening without a press (fingers resting / rolling, taps on the shell and buttons, lifts): up to 650 us.
* The firmware's fast filter was ~375 us (3 read ticks): shorter than those openings, hence fast mode's misclicks.
* Slams press the switch fully (NO closed) as often as they only open NC: misclicks for safe mode as much as for fast; only the motion-based
  landing window (anti-slam) can tell them from clicks. Presses held 70..270 ms that never reach NO are real clicks the latch (safe) loses.

## The build

* `ko1 install mouse --click-left fast --click-right fast [--click-fast-us 625]`: the press needs NC open >= 625 us (the C: ((ticks/ms x us)
  >> 10) + 2 read ticks), or NO closed (CK_FAST_NO, new: a press faster than the filter is never later than the latch). Release: NC closed
  3 ticks. Anti-slam's landing window and pair veto apply to fast presses as to safe ones.
* work/clicks/replay_c.py: the recordings through the REAL click core of a build, in the emulator at every read tick; equal to the model
  (fastsim's rules as the C has them), press for press, release for release. work/clicks/fastsim.py, contacts.py: the analysis.

## Result (the real C, the recordings, pair veto on)

| phase | fast 625 | safe |
|---|---|---|
| clicks | 310 presses, **0.5 ms earlier (median), p90 0.875, never later** | 312 |
| touch / taps | 19 (no extra) | 19 |
| hold | 13 (no extra) | 13 |
| lift / slam | 31 (8 extra: slams that open NC long without NO) | 23 |

The lift extras fall in anti-slam's landing window on the device (the replay has no sensor). Flashed 2026-12-04 (19d122c0).

## The contact log (2026-12-04)

`ko1 install mouse ... --click-log` (click-core.log=on, a measurement build): the click core, at every read tick, logs each change of the
buttons' contacts and of its own decision (GRTC us stamps) in a 64-entry ring; GET 0x96 'C' reads it (fw/mouse/settings_cmd.c, compiled only
with MOD_CLOG); work/clicks/record.py records guided phases (click, taps, rest, lift, hold) in the clicks*.json format, plus the decisions.

Found on the way (open): **an initialised variable in our C goes to .cdata, which the relinker places on top of stock's RAM** (the first
logger build had one: stock code faulted on it 0.15 s after boot, three boots, then fault.c's boot-loop guard sent the mouse to the
bootloader; recovered by flashing the previous build). The start-up check (relink_boot.image_check) did not see it. Until the relinker is
fixed: zero-initialised state only.
Settled 2026-12-08: the relinker itself is right (every stock reference to .bss / noinit is symbolic and moves with .cdata: an audit of the
stock image found no unrelocated RAM word; the 77 "unmoved" words of a first diff were instruction pairs that only look like addresses). What
breaks is everything that reads stock's RAM with ONE shift (ramdelta): out/chain2.py's MovedRam, the checks' rigs, the debug peeks. With
.cdata, .bss and noinit move further than that (a planted 8-byte variable: the chain simulator lost the link at 11.9 ms). Hence a build guard
(work/relink.py no_cdata, in src/mouse_build.py and src/dongle.py): a product build with initialised variables in our C stops with a message.
Every current build has .cdata = 0 (images unchanged by the guard: a clean-tree build differs only in its manifest). The logger's hardware
crash is not explained by the layout; not reproduced.

## Next

* A contact logger in the source build (the patch era's clicklog went with it) and a fresh recording with deliberate taps, to confirm on
  the user's hands and tune 625; then whether a shorter filter outside a motion shock window is worth it.
* Click latency switch -> host, measured.
