# Agent brief (give this to every agent first)

Project root: `hyperdrako/`. Read `plan/PLAN.md`, your piece file in `plan/`, `plan/archive/08-code-space-and-safety.md` and `plan/archive/09-tooling-and-tests.md` before anything else.

* The work is about **consistency first, not raw speed**.
* Nothing is flashed by you. The user flashes. If you are unsure whether something is safe to flash, say so; do not assume.
* **Brick rule (2026-11-29: a mouse was bricked by this and only came back through the boot selector, plan/33):** never give a flash command for a build that adds or changes code that runs
  before USB enumerates and the link is up (wraps on init functions, early hooks, start-up code, anything at reset), unless it has
  run on an emulated boot from reset. Before every flash command, check this and state it in one line. If it cannot be shown, say
  plainly that the build can brick the device with no host-side recovery (SWD on demand, the Teensy wired up when needed, brings either device back: plan/33,
  plan/48), and do not offer it as a normal install.
* Dongle: never flash without the backup (`receiver_backup_*.hex`); always the pair `patched_RXLAYOUT_APP.hex` + the patched Cpurad.
* Start-up code stays in the stock-image caves; tail code (behind the image end) holds only code first run by a user action.
* Wired USB mode must stay stock. Settings that change behaviour on the air default to the proven behaviour (abs stays default-off).
* Every patch needs a checker in emulation, a reference model, a mutation check and a write guard (plan/09).
* Label claims: **V** verified (code or measurement), **H** inferred, **U** unknown. Write notes under `out/analysis/`; report what you did and did not verify.

## One line per piece

* **02 Absolute positions:** compare the feel of abs against relative in emulation (per-report size sequences under the same loss); then design the handshake and the button edge counter; abs stays default-off.
* **03 Dongle timing log:** measurement-only log on the dongle (SOF, frame received, dispatch, submit, report-done) using the existing hook and the free tail; no behaviour change.
* **03 USB-phase alignment (second half):** wait for the user's log results; then design a submit that learns the host poll phase from the report-done callback.
* **04 Channel health:** read-only first: map the radio driver on both ends (channel set, hop list build, RX window, energy detect); write notes; then design the dongle-side scan.
* **05 Phase alignment (formerly "dynamic phase"; terms in `plan/archive/14-dynamic-phase.md`):** start with settable min/max lead and the feed-forward trim; write the model first; do not build the host-master clock design yet.
* **06 Gated listening:** do not start until pieces 3 and 4 have numbers; until then only map the DPPI channels for the receive window as read-only notes.
* **07 Software path / delta rewrite:** map what the sensor thread does besides the motion callback before any change.
* **01 Click path:** not now; after the main work, start with the click log and the four tests in the piece file.
