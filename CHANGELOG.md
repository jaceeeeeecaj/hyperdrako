# Changelog

hyperdrako's versions: `VERSION` (SemVer), `ko1 version` prints the full one (with the git commit). The rules are in `ko1_version.py`:
MAJOR when something that worked stops working (a command or flag, a patch, the dock engine's message or store format, the display relay
protocol, the settings layout on the mouse), MINOR for new features, patches, options or commands, PATCH for fixes. Below 1.0 everything is
experimental and a MINOR may still break things; the entry says so when it does.

A release: update `VERSION` and this file in one commit, tag it `v<VERSION>` (`git tag v0.2.0`). Between releases `ko1 version` shows the
commit after the release number (`0.1.0+g5c798c0`, `.dirty` with uncommitted changes).

## 0.1.0 (2026-11-15)

The first numbered version: everything up to now, on CRDRAKO's official firmware 1.09.02.05.

- Mouse: the patch registry and modular builds (`ko1 install mouse --mouse-features=...`, `--mouse-options`): the DPI downshift fixes, lift-off
  distance, short set-down, fixed debounce and frame rate, two-contact click modes, anti-slam, phase lock (plock, rlock), crystal read clock,
  direct motion path, eager motion wake, static competition tuning, absolute positions; the legacy bundle (lock, db, track, click, rx);
  `--clock`, `--irq-level`.
- Dongle: screen layout, absolute positions, SOF phase fix, host servo, fine servo and ruler, relink, coalescing, crystal 16 MHz, register probe;
  `--clock`, `--screen-timeout`, `--fine-setpoint`.
- Dock display (`display`, experimental): the screen engine on the dongle's application core and the relay on its radio core; the host API
  (`ko1 screen`): pictures, text, the clock, variables, scenes the dongle runs and saves (engine version 2); state screens and overlays;
  `ko1 install --scene FILE.json` flashes a scene with the dongle; the lcd_app logo is replaced by the scene from power-up.
- Tools: `ko1 cfg`, `ko1 fw` (flash, verify, dump), `ko1 restore`, `ko1 e2e`, `ko1 soak`, `ko1 features`, `ko1 version`.
