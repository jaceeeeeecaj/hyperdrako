# Changelog

hyperdrako's versions: `VERSION` (SemVer), `ko1 version` prints the full one (with the git commit). The rules are in `ko1_version.py`:
MAJOR when something that worked stops working (a command or flag, a patch, the dock engine's message or store format, the display relay
protocol, the settings layout on the mouse). MINOR for a milestone: the recommended daily build changes (a patch promoted to it or dropped from
it), or, below 1.0, a break. PATCH for every other release: fixes, and new experimental or diagnostic patches, options, commands and tools
(scheme since 0.3.1; 0.1.0..0.3.0 bumped MINOR for every new feature). Below 1.0 everything is experimental and a MINOR may still break
things; the entry says so when it does.

A release: update `VERSION` and this file in one commit, tag it `v<VERSION>` (`git tag v0.2.0`). Between releases `ko1 version` shows the
commit after the release number (`0.1.0+g5c798c0`, `.dirty` with uncommitted changes).

## Unreleased

Nothing yet.

## 0.3.1 (2026-11-17)

Link telemetry and channel choice on the dongle (a PATCH release: new experimental and diagnostic patches; the daily build is unchanged and
nothing that worked stops working).

- Dongle: `linkstat`, link counters on the radio core: per channel of the hop set the good frames, CRC and address errors, and RSSI (mean,
  best, worst, and of bad frames); per slot phase the good, bad and empty slots; hops, slot ends and empty runs. Read with `ko1 link live`
  (a refreshing table, `--log` to JSON lines) and `ko1 link once`. Run on hardware: 0.006 % frame errors at about -40 dBm, and 127..278 hops/s
  coming from silent slots, not from losses.
- Dongle: `chanset`, the link channels by setting (dongle only: the mouse takes whatever set the dongle sends at link-up):
  - `--channels F1,..,F5`: your own 5 channels;
  - `--channels F` (single mode): one channel and no switching. Once the radio is on the channel, the dongle also skips stock's silent-slot
    hop step;
  - `--channels auto`: at every dongle start (~25 ms, before the link) a scan of 2402..2480 MHz picks the quietest channel and holds it;
  - at run time, `ko1 link channels` (show / `set` / `clear`), `ko1 link channels scan` (the band as the dongle heard it, and the pick) and
    `ko1 link channels switch F` (move a running link now and measure the outage, with `linkstat`).

  The override set at run time is forgotten at every dongle restart, so a built-in setting wins after a flash. A set within 2 MHz of the
  dongle's search channels is refused, and stock is kept.

  Run on hardware: a single channel at 2478 MHz (0 errors in 20,600 frames, 0 hops/s), and the auto scan (real readings, a sensible pick).
- Dongle (fix, before any release): the first single-mode version left the dongle on its search channel after a connect, so the mouse never
  linked (hardware, 2026-11-16). The skip now needs the radio itself tuned to the channel. A connect-sequence check reproduces the failure on
  the old version and passes on the fix. The fixed version is not yet run on hardware.
- Dongle: radio-core flash for patches proven usable to 0x0E0DE020, 86 KB more than before (`rxspaceprobe`, diagnostic, run on hardware). Every
  dongle post-pass now uses that space.
- Feature catalog: `linkstat`, `rxspaceprobe` and `chanset` listed (FEATURES.md / .json); the catalog test passes again.
- Notes: `plan/19-link-telemetry.md` (the observability plan and the first readings), `plan/20-hop-protocol.md` (the channel and hop design:
  sticky single channel first), `out/analysis/link_telemetry.md` and `out/analysis/hop_static.md` (the stock hop rules read from the code:
  the pairing-address channel generator, the downlink, the idle slot, the re-tune).
- Known, not fixed here: two display-engine checks fail on the application core in the `display` build, and the test `test_e2e_slow_clean_stream`
  fails. Both were already present before these changes; `--skip-tests` hides the display ones.

## 0.3.0 (2026-11-16)

New features and one break, allowed below 1.0: the dock display's saved scene (MRAM store) has a new layout, so a dongle updated to this
version starts with the built-in face until its scene is saved again (or installed with `--scene`). A 64 KiB scene also needs hardware gate A1b
(`AGENT_TASK_dongle_display.md`) before daily use.

- Mouse: `pin-poll`, sensor-paced reads from an interrupt (experimental module, needs `path` and `live-delta`, excludes `eager-wake`, `rlock`,
  `probe`, `motion-edge`; the replacement for the rejected `eager-busy`): while the mouse moves, a hardware timer polls the sensor's MOTION
  pin every few microseconds and starts a read on every sensor frame with motion. Option `pin-poll.period` (8..64 us, default 16). Checked in
  emulation; not yet run on a mouse.
- Dock scenes: `"and": [{"var", "op", "value"}, ...]` on an `if` or a state screen, more conditions that must all hold. Compiled into a run of
  the existing IF ops (each false one skips the rest and the body), so the engine on the dongle is unchanged (no reflash needed for it).
- Dock display: scenes up to 64 KiB (65535 bytes, was 12000), e.g. 255 frames of 64x32 or ~68 full-screen frames. Engine version 3: new RAM
  buffers and a new MRAM store layout (both headers first), so a scene saved by the old engine is not loaded after the update (save it again);
  `ko1 screen` refuses a scene over 12000 bytes for an old engine and says to reinstall. The store now reaches past the address range the
  bootloader was shown to write (gate A1b in AGENT_TASK_dongle_display.md): needs a hardware check before daily use. Faster CRC-32 at commit and
  power-up.
- Linux udev rule (`ko1 fw udev-rule`, README): matches `SUBSYSTEM=="hidraw"` too, and adds an optional rule for the evdev nodes (read
  access for `ko1_link.py stats`); its output can be piped straight into `/etc/udev/rules.d/70-crdrako.rules` (README_ko1_flash.md said 99,
  where `uaccess` does not apply).
- Dock display (fix): no random values on the dock right after power-up. The engine took the radio core's status block as present when its
  DPI bytes were non-zero, but until the radio core's first write that block is leftover RAM. It now waits until the stock unpack has taken a
  real status since power-up (its state struct is zero at boot), as the stock layout does; until then the mouse values are 0 (the stock
  layout scene shows no digits for 0).

## 0.2.0 (2026-11-15)

New features and one rejected module (a MINOR release; nothing that worked stops working).

- Mouse: `live-delta` **run on the mouse** (user, 2026-11-15) and recommended for the daily build: every radio frame carries all the motion not
  yet sent, as of the moment it is built, as an ordinary delta (stock receiver). Frame build -1 instruction, motion send -5. Checked on the real
  code, including the frame build landing at every instruction of a motion callback.
- Mouse: `eager-busy` (sensor-paced reads from the idle loop) **rejected**: on the mouse it froze the report stream for 0.7..1.2 s, several times
  in 20 s, with many 2..26 ms gaps while moving and clicking; gone with `live-delta` alone. Status `rejected` in the catalog (not offered; still
  buildable for reference). A first fix in emulation (one read per MOTION low period, no tick op outside the driver's read state) did not cure it.
  The next attempt, `pin-poll` (reads started from a timer interrupt), is designed in `plan/18-sensor-paced-handoff.md`, not built.
- Tools: `ko1 e2e trace` (every report's dx / dy and every button press / release, kernel timestamps) with `work/motion_glitch.py`: wraps,
  spikes, reversals, stalls and gaps, and how close each is to a click. `ko1 e2e raw` analysis (`work/e2e_blocks.py`) gains a rhythm line: delays
  locked to the link's report grid (an internal 2 ms cycle) told apart from a 50 / 60 Hz source. `work/read_age_model.py`: age of the newest motion
  at the frame build per read scheme.
- Notes: `out/analysis/sensor_paced.md` (the static checks: queue, idle site, priorities), `plan/18-sensor-paced-handoff.md`; plan/17's chain table
  corrected (the late reports on fine dongles are mostly a grid-locked 2 ms loss cycle, not Wi-Fi).
- README rewritten around feature selections, the dongle and the dock screen (the per-profile quick starts and hash table are gone; the
  named profiles are still built by `ko1 patch`).

## 0.1.0 (2026-11-15)

The first numbered version: everything up to now, on CRDRAKO's official firmware 1.09.02.05.

- Mouse: the patch registry and modular builds (`ko1 install mouse --mouse-features=...`, `--mouse-options`): the DPI downshift fixes, lift-off
  distance, short set-down, fixed debounce and frame rate, two-contact click modes, anti-slam, phase lock (plock, rlock), crystal read clock,
  direct motion path, eager motion wake, static competition tuning, absolute positions, live motion in every frame (`live-delta`); the legacy
  bundle (lock, db, track, click, rx);
  `--clock`, `--irq-level`.
- Dongle: screen layout, absolute positions, SOF phase fix, host servo, fine servo and ruler, relink, coalescing, crystal 16 MHz, register probe;
  `--clock`, `--screen-timeout`, `--fine-setpoint`.
- Dock display (`display`, experimental): the screen engine on the dongle's application core and the relay on its radio core; the host API
  (`ko1 screen`): pictures, text, the clock, variables, scenes the dongle runs and saves (engine version 2); state screens and overlays;
  `ko1 install --scene FILE.json` flashes a scene with the dongle; the lcd_app logo is replaced by the scene from power-up.
- Tools: `ko1 cfg`, `ko1 fw` (flash, verify, dump), `ko1 restore`, `ko1 e2e`, `ko1 soak`, `ko1 features`, `ko1 version`.
