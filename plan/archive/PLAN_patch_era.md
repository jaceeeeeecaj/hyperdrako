# hyperdrako: plan for the next work

Last updated 2026-10-23. Goal: **consistent** end-to-end latency (mouse sensor to host), steadier at 2 and 4 kHz, before raw speed. One firmware for the mouse, one pair for the dongle, tested in
emulation before anything is flashed. Everything here is a plan; labels: **V** read in the code or measured on the user's hardware, **H** inferred, **U** unknown.

## Where things stand

| Area | State |
|---|---|
| Mouse firmware | `ABLODLOCKDBTRACKCLICKRX`: phase lock, idle tracking, debounce/fps settings, dock status feed, safe/fast clicks, absolute positions (default off), interrupt-driven press. Built and checked; the latest build is **not flashed yet** |
| Dongle | `RXLAYOUT_APP` (screen layout) + `RXABS_RAD` (radio-core hook), flashed and working with the stock-format mouse |
| Space | mouse: three stock-image caves nearly full, **800 bytes usable behind the image end** (146 used); dongle: 4092 bytes behind the image end (about 112 used) |
| Known issue | on safe mode, repeated double clicks can give a "ghost" delayed mouse down ([01-click-path.md](archive/01-click-path.md)); investigation deferred until after the main work |
| Known issue | abs mode feels slightly more delayed than relative on deceleration; per-sample totals were restored as a likely fix, untested ([02-absolute-positions.md](archive/02-absolute-positions.md)) |

## The pieces (each has its own file)

| # | File | What | Depends on | Risk |
|---|---|---|---|---|
| 1 | [01-click-path.md](archive/01-click-path.md) | ghost press, release latency, drop the defer engine for the main buttons, fast-mode edges (**after the main work**; code stays open to change) | - | low to medium |
| 2 | [02-absolute-positions.md](archive/02-absolute-positions.md) | make abs the main path, handshake, button edge counter, resend refresh checks | - | low |
| 3 | [03-dongle-timing-and-usb-phase.md](archive/03-dongle-timing-and-usb-phase.md) | timing log on the dongle, then USB submit aligned to the host poll | 2 | medium |
| 4 | [04-channel-health.md](archive/04-channel-health.md) | dongle-side scan, best-N channel set, rotation, power-on deep scan | 3 (for the log) | high |
| 5 | [05-dynamic-phase-overhaul.md](archive/05-dynamic-phase-overhaul.md) | what phase control has to mean now, min/max lead, feed-forward trim, host as master clock | 2, 3 | medium |
| 6 | [06-gated-listening-and-redundancy.md](archive/06-gated-listening-and-redundancy.md) | radio off in most slots, listen every N, repeat / backup channel | 2, 4, 5 | very high (protocol rewrite) |
| 7 | [07-mouse-software-path.md](archive/07-mouse-software-path.md) | shorten the sensor-to-queue path; replace the stock delta algorithm | 2 | high |
| 8 | [08-code-space-and-safety.md](archive/08-code-space-and-safety.md) | where new code goes, dead code, feature cuts, flashing rules, recovery | - | - |
| 9 | [09-tooling-and-tests.md](archive/09-tooling-and-tests.md) | emulation harnesses, checks every piece must pass, Windows setup | - | - |
| 11 | [11-power-and-clocks.md](11-power-and-clocks.md) | power and clock setup: what the images do (global clock held at 64 MHz, idle is a bare WFI), the G320 experiment | - | - |
| 16 | [16-chain-sync.md](archive/16-chain-sync.md) | **roadmap (2026-11-11):** one clock from sensor frame to USB poll: L1 grid (fine servo), L1b dongle fast path, L2 read (plock hardening), L3 frame lock, plus the event layer (dropouts, backlog, stolen slots); milestones M0..M5 with gates | 14, 15 | medium to high (L3) |
| 21 | [21-integration-architecture.md](archive/21-integration-architecture.md) | **architecture (2026-11-19):** one owner per resource (services S-READ, S-EDGE, S-TIME, S-RADIO, S-CMD, S-RAM; dongle R-USB...), generated extension-point dispatchers, declared resources instead of pairwise rules, a lifecycle harness; rlock retired into S-READ; new work: USB deadline arm + merge, MOTION capture + frame-period steering, gated listening | 16, 17, 20 | M0 none, then medium |
| 22 | [22-c-conversion.md](archive/22-c-conversion.md) | **C conversion (2026-11-19):** six modules converted as a test (identical to the assembly under a differential test; click core 16..22 instructions cheaper per tick), the cost rule for compiled code, the lessons, and the order for the rest (crashlog, clicklog, btn-resync, plock; dongle later) | 21 | low per module |

## Suggested order

1. **Absolute-position checks** (piece 2): small, independent, the user feels it daily. Gate: the user's test of the current build (feel on deceleration, double clicks).
2. **Dongle timing log** (piece 3, first half): measurement only, no behaviour change. It also feeds pieces 4 to 6.
3. **USB-phase alignment** (piece 3, second half): the one stage nothing synchronises today.
4. **Channel health** (piece 4): the largest measured loss (2.3 % of sends at 2 kHz, 3.5 % at 4 kHz are unacknowledged, each costs one slot). Dongle-side first.
5. **Phase alignment / tracking overhaul** (piece 5; formerly "dynamic phase", see `plan/archive/14-dynamic-phase.md`): after the clocks and the dongle phase are measured.
6. **Gated listening and redundancy** (piece 6): only if misses remain after 4.
7. **Software path / delta rewrite** (piece 7): separate experiments with their own gates; not before abs is proven.
8. **Click path follow-up, including the ghost press** (piece 1): **scheduled after the main work above** (user's decision, 2026-10-23). The click code is not frozen: it can be modified at any point when it is
   in the way of, or part of, another piece (the click core, hooks and tail space are shared with the abs work), and a ghost-press finding along the way is recorded in [01-click-path.md](archive/01-click-path.md). What waits is the dedicated investigation (A/B tests, click log).

## Rules that apply to every piece

* Nothing is flashed on the dongle without the backup (`receiver_backup_*.hex`) and always as the pair `patched_RXLAYOUT_APP.hex` + the patched Cpurad (never the stock Cpuapp with a patched Cpurad: it reverts the screen layout).
* Code that runs at start-up stays in the caves inside the stock image. Code behind the image end holds only code whose first run is user-triggered (a click, a motion frame), until each tail is proven by a flash that runs it.
* Every patch ships with a checker that runs the real stock code in Unicorn, a reference model, mutation checks (a deliberately wrong build must fail) and a write guard. See [09-tooling-and-tests.md](archive/09-tooling-and-tests.md).
* Settings that change behaviour on the air are saved in the settings block and default to the proven behaviour until the user turns them on.
* Building and checking must work on the Windows private Python (hidapi, unicorn, capstone only): assembled bytes live in the spec files, not produced at build time.
- [23 -- the button path rebuilt from the reference SPDT design](23-buttons.md): one button service, latch default, state-based report, end-to-end composition test
