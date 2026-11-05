"""feature_catalog.py -- THE catalogue of hyperdrako features: what each one is, whether to use it, what it costs, what it is set with. One source for UIs, docs and LLMs.

    python feature_catalog.py --json > FEATURES.json      # machine-readable (the web panel and any tool read this)
    python feature_catalog.py --md   > FEATURES.md        # the same, as a document
    ko1 features catalog [--json]                         # the same from the CLI

The rules (needs / conflicts) stay in ko1_features.REGISTRY and the module code in out/modbuild.py; this file adds the words and the status, and a test
(tests/test_feature_catalog.py) fails when the three disagree: every registry id has an entry here, every module has an entry, needs/conflicts are copied, not retyped.

Status, for whoever builds a UI or picks features:
  current       use it. A module: independent, checked alone, composable with any other current module.
  experimental  current, but not yet confirmed on the mouse (feel, timing). Offer it, say so.
  legacy        part of the old bundled generator (out/stats_patch.py). Exists only for the main build and for comparison. Do not offer it for new
                selections; use what `replaced_by` names. It cannot be combined with modules (conflicts enforce that).
  diagnostic    measurement builds; never for daily use.
  planned       not built yet: shown so nobody re-implements it as a one-off or reuses a legacy piece instead. Not selectable.
  rejected      built and tried, rejected (reason given). Kept for reference only.
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CATALOG_VERSION = 1
UPDATED = "2026-11-02"

RULES = [
    "Build selections from features with status current or experimental. They are modules: any subset works, none needs another, each is checked alone.",
    "Never offer legacy features for a new selection. They exist for the main build (ABLODLOCKDBTRACKCLICKRX) and for A/B comparison; `replaced_by` names what to use instead.",
    "Modules and legacy features cannot be mixed in one build (the registry's conflicts refuse it).",
    "`fixed` options are chosen at flash time: changing one means building and flashing again. There is no setting on the mouse for them, and they cost nothing at run time.",
    "`live` settings are changed on the running mouse (`ko1 cfg set NAME VALUE`, or the panel). Each one keeps a test on its code path; the cost column says how much.",
    "A setting is only shown when the connected firmware has the feature that provides it (`provided_by` in `settings`).",
    "Names: `debounce-fixed` / `fps-fixed` are flash-time modules. The `ko1 cfg` settings named `debounce` and `fps` are the live ones of the legacy `db` bundle. They are different things.",
    "Costs are executed instructions against stock, measured with work/hotpath_ledger.py at 4 kHz with the link up. A slot end happens 8000 times a second at 4 kHz.",
    "Planned features are not selectable. Do not substitute a legacy feature for a planned one without saying so.",
]

# id -> entry. Fields: title, group, status, family (module | legacy | dongle | diagnostic), kind (fixed | live | both | none), what (one paragraph),
# cost (by context), options (fixed, flash time), settings (live, `ko1 cfg` names), replaces / replaced_by, notes.
MOUSE = {
    "fix-a": dict(title="DPI downshift fix A", group="Sensor", status="current", family="module", kind="fixed",
                  what="Stops the sensor from dropping its DPI after a pause: the downshift DPI registers 0x4E/0x4F/0x51/0x52 are set high in every mode script.",
                  cost={"hot path": "+0", "where": "sensor scripts (mode or DPI change)"}),
    "fix-b": dict(title="DPI downshift fix B", group="Sensor", status="current", family="module", kind="fixed",
                  what="The second part of the same fix: sensor register 0x0544 = 0x45 in every mode script.",
                  cost={"hot path": "+0", "where": "sensor scripts"}),
    "lod": dict(title="Lift-off distance control", group="Sensor", status="current", family="module", kind="live",
                what="Any raw lift-off code and the panel presets, saved per profile by the stock settings store, plus the sensor poke / peek tools.",
                cost={"hot path": "+0", "where": "settings commands (the research handlers rewritten in place)"},
                settings=["lod", "lod-mm", "lod-raw"]),
    "sds": dict(title="Short set-down window", group="Sensor", status="current", family="module", kind="fixed",
                what="The shorter set-down window (page 0x0C reg 0x4D 0x90 -> 0x02, what the 1 kHz script already uses) as immediates in scripts B, C, D.",
                cost={"hot path": "+0", "where": "sensor scripts"}, replaces=["the click bundle's live set-down-smoothing switch"]),
    "debounce-fixed": dict(title="Debounce, fixed at flash time", group="Buttons", status="current", family="module", kind="fixed",
                           what="The four debounce times (press defer, release defer, press lockout, release lockout) chosen when building. The profile loader stores them "
                                "instead of the profile's values; the stock getters and the stock debounce engine run unchanged. The vendor's longer press delay while the "
                                "mouse is lifted is kept. Default: the press is reported at the first edge (pre 0) and the panel's debounce value moves to the release.",
                           cost={"hot path": "+0", "buttons": "+0 (same getters as stock)"},
                           options={"debounce-fixed.pre": "press defer: stock | 0..100 ms (default 0)", "debounce-fixed.post": "release defer: stock | panel | 0..100 ms (default panel)",
                                    "debounce-fixed.plock": "lockout after a press: stock | 0..100 ms (default stock)", "debounce-fixed.relock": "lockout after a release: stock | 0..100 ms (default stock)"},
                           notes=["Whole milliseconds only; sub-ms values need the planned debounce-live + us-timers.",
                                  "The panel's debounce setting still exists; with post = panel it sets the release delay."]),
    "fps-fixed": dict(title="Sensor frame rate, fixed at flash time", group="Sensor", status="current", family="module", kind="fixed",
                      what="A frame-rate preset chosen when building: the five frame registers' immediates in scripts B, C, D and copy2.",
                      cost={"hot path": "+0", "where": "sensor scripts"},
                      options={"fps-fixed": "a preset name (`ko1 cfg fps-list` explains them; default 20k)"}),
    "plock": dict(title="Phase lock (plock)", group="Timing", status="experimental", family="module", kind="live",
                  what="Times the sensor read a lead before the radio frame build. The read period moves to timer compare 1 and the phase is held by a timer clear, "
                       "at most once per 65 radio-timer interrupts, idle and moving alike (so idle tracking is included). Lead and on/off are live and not saved "
                       "(on, 80 us at power-up); the lead must stay under half the report period minus 8 us (116 us at 4 kHz).",
                  cost={"slot end": "+9 (all before the stock slot handler); the full path ~+60 once per 65", "elsewhere": "+0"},
                  settings=["lock", "lock-lead"], commands=["ko1 cfg plockstat", "ko1 cfg plockref", "ko1 cfg plocktrace", "ko1 cfg plockclk"], replaces=["lock", "track"],
                  options={"plock.lead": "the lead at power-up, us: 8..116 in steps of 4 (default 80); `ko1 cfg set lock-lead` still changes it live"},
                  notes=["On the mouse since 2026-11-02. The first build cleared at nearly every check (a constant ~-10 us capture-to-clear offset, plus ~5 % one-slot jumps while moving; out/analysis/lean_lock.md section 5).",
                         "Since then the lock learns that offset at each clear and acts only on deviations from it; a jump above 16 us needs a second, agreeing check. Simulated: corrections at the drift rate. `ko1 cfg plockstat` shows the learned offset and the skipped outliers.",
                         "2026-11-05: with a stock dongle radio core the rate stayed at 373/s (the dongle is ruled out), and the stock radio handler's running time varied 4..15 us, which the after-handler measurement took for phase error. The lock now measures at interrupt entry by default; `ko1 cfg plockref entry|after` switches it live (not saved) for an A/B. Simulated with 4..15 us handler jitter: entry 14..26 corrections/s, after 49..57/s (out/analysis/lean_lock.md section 6).",
                         "Second run the same day: entry 414/s, after 401/s, both with a steady ~-9 us gap between the learned offset and the checks: the clear lands later than the capture fired with it. The build now has three live modes (`ko1 cfg plockref entry|measure|learn`): measure never clears (is the grid steady?), learn takes the offset from the first check after a clear (the candidate fix; simulated with a 9 us gap: 14..20 corrections/s against 134/s for entry). `ko1 cfg plockstat` shows the post-clear histogram, `ko1 cfg plocktrace` the error over time (section 7)."]),
    "xtal": dict(title="Crystal read clock", group="Timing", status="experimental", family="module", kind="fixed",
                 what="The sensor read timer counts FLL16M, which the stock firmware never requests: it stays in open loop (rated 20000 ppm; on the mouse ~2000 ppm off "
                      "and wandering against the crystal-timed radio slots). This requests it at 30 ppm (bypass from the crystal) right after the radio's start-up "
                      "crystal request and gives it back right before the power-down release, so the crystal is on for the same span as stock.",
                 cost={"hot path": "+0", "start-up / power-down": "one driver request / release each"},
                 notes=["2026-11-05 on the mouse (plock build, `ko1 cfg plockclk xtal`): the lock's learned trim went from -10.8 ticks (-2700 ppm) to 0.0 and the phase "
                        "held within +-1 us with nothing correcting it. Without a lock it should take the periodic read/frame slips (~8 a second at 4 kHz) down to rare; "
                        "not measured yet. The dongle has the same driver left the same way (to do)."]),
    "path": dict(title="Direct motion path", group="Timing", status="experimental", family="module", kind="fixed",
                 what="The read interrupt runs the motion callback itself when wireless, instead of handing the sample to a thread (wired keeps the thread). "
                      "Measured with the LAT build in the click bundle: read-to-callback 65 us mean with a long tail -> 46 us.",
                 cost={"sample to queue": "+16 instructions, and no thread switch", "SPI end interrupt": "the callback (~89) moves into it"},
                 replaces=["the click bundle's live path switch"]),
    "abs": dict(title="Absolute positions (module)", group="Motion", status="experimental", family="module", kind="fixed",
                what="Running position totals instead of deltas, so a lost frame costs no counts and a retry needs no ACK for position. The stock sums are never cleared "
                     "on the radio path (they are the totals); the radio's motion queue holds one token at most (a sample queues one only when the queue is empty), "
                     "so no backlog can build; the frame builder reads the live totals (x and y in one load) into every frame it builds, button and wheel frames "
                     "included, with header 0x0A. Plugging the cable in zeroes the sums before the first wired report. Same-size edits only: no cave, no RAM, no setting.",
                cost={"motion send": "-5", "idle sample": "-1", "frame build": "+0 (wheel frame -3)", "slot end, read, SPI": "+0", "wired sample": "-6"},
                replaces=["abslite", "the click bundle's live abs switch"],
                notes=["Always on: flash it with a dongle that has `abs` (RXABS, RXABSSOF, RXSERVO). A stock or RXSOF-only dongle reads totals as movement.",
                       "Open (dongle): the dongle keeps its baseline across a mouse reset (power switch, cable unplugged); the first frame after it can jump. See out/abs_patch.py `dongle`.",
                       "A resend carries the totals it was built with (one slot old); the next frame catches up. Refreshing the resend would need code in the slot-end path.",
                       "Not yet run on the mouse."]),
    "click-core": dict(title="Two-contact click modes, fixed at flash time", group="Buttons", status="experimental", family="module", kind="fixed",
                       what="The SPDT click logic of the legacy click build as a module, with each button's mode chosen when building. fast: the press follows the top "
                            "(NC) contact once it has held 300 us. safe: a latch, pressed when NC opens and NO closes, released on the reverse, so contact bounce adds "
                            "nothing even with no debounce. Clicks are reported from the button interrupt and checked at every read tick; the stock debounce "
                            "engine keeps running, its own report for a fast / safe button is dropped. Needs Speed Click on: this build makes it the factory "
                            "default (after a factory reset); otherwise `ko1 cfg set speed-click on`.",
                       cost={"read tick": "+40 with one safe button, +67 with safe + fast (the core polls and filters the non-stock switches)", "press edge": "+26", "elsewhere": "+0"},
                       options={"click-core.left": "fast | safe | stock (default safe)", "click-core.right": "fast | safe | stock (default safe)"},
                       replaces=["the click bundle's live click-mode switch"],
                       notes=["Same core, hooks and reference model as the legacy click build, checked on this build's fixed modes; not yet run on the mouse as a module.",
                              "`ko1 cfg set speed-click off` breaks fast / safe clicks on this build (the live coupling of the legacy click build does not apply here).",
                              "The core is generated for the chosen modes: no mode decoding, no code for a stock button, no division (the legacy core: +92 per read tick with modes on)."]),
    "anti-slam": dict(title="Anti-slam: the landing window of the buttons", group="Buttons", status="experimental", family="module", kind="fixed",
                      what="Putting the mouse down hard, or jerking it up, can close a switch with no finger on it. The stock firmware already locks every button out for 28 ms after "
                           "a landing (the lift-off thread; the stock debounce engine ignores edges for that long and looks at the pin again at the end; Speed Click's timer path makes "
                           "the same decisions), but click-core's reports do not go through that engine, so they bypass it. This module makes the window's length an option and, with "
                           "click-core: (1) holds a fast / safe press that starts inside the window: it is reported when the window is over if the contacts still say pressed, and never "
                           "if they are back by then; (2) vetoes a press made while the other button is in the middle of a throw (its NC open, not yet reported pressed): a slam throws "
                           "both plungers at once, a real click almost never does. The veto adds no wait to any other press; a vetoed press is looked at again after anti-slam.pair ms, "
                           "so a real one is delayed, not lost. (3) Optionally (anti-slam.lifted) holds a press while the mouse is lifted. Only a lift that lasted anti-slam.minlift "
                           "arms the window, so lift-flag flutter on the pad does not delay clicks by a whole window; a bounce inside a window re-arms it. Releases of reported presses "
                           "are never held. The landing event is the vendor's own (the lifted flag going from 1 to 0).",
                      cost={"window option": "+0 on every path (one immediate)", "with click-core: press change": "+13 instructions in the core (+16 with lifted, +5 without the veto)", "release": "+4 (+2 without the veto)", "unchanged tick": "+0",
                            "lift / landing": "once per lift and per landing in the lift-off thread (off every deadline path): it waits out minlift / the window on its own semaphore",
                            "elsewhere": "+0"},
                      options={"anti-slam.window": "1..255 ms (default 28, the vendor's own landing lockout)",
                               "anti-slam.minlift": "0..255 ms (default 5; with click-core): a shorter lift is flutter and arms no window; 0 = every lift does",
                               "anti-slam.pair": "0..31 ms (default 5; with click-core, both buttons fast / safe): veto a press made while the other button is in the middle of a throw, look at it again after this long; 0 = no veto",
                               "anti-slam.lifted": "on | off (default off; with click-core): also hold a press while the mouse is lifted (clicks in the air wait for the landing)"},
                      replaces=[],
                      notes=["Alone it only sets the window of the stock lockout (the default 28 ms changes nothing); the new behaviour needs click-core.",
                             "Needs the lifted flag: profile +0x19 (the vendor's lifted press delay, 20 ms by default, not exposed by the panel as far as is known) must not be 0, or the firmware never sees a lift or a landing.",
                             "The flag follows the sensor's Lift_Stat, a threshold on a quality that only halves when lifted (SQUAL about 145 on the pad, 60..72 lifted): landing may be reported "
                             "at or after touch-down; the pair veto does not depend on the flag at all, so it also covers a slam that never trips the lift sensor.",
                             "Pin logger, 2026-11-04: 34 of 40 slam throws moved the other button within 0.5 ms, against 1 of 22 real clicks; slam throws keep NO closed <= 2.5 ms, real clicks >= 43 ms.",
                             "A real press made while the other button is mid-throw (a fast chord) is reported anti-slam.pair ms late; every other press has no added wait.",
                             "With anti-slam.lifted=on a press made in the air waits for the landing plus the window; off by default, so clicks in the air are not delayed.",
                             "Analysis, emulation of the stock lockout and of Speed Click's path, and the hardware test (pin logger): out/analysis/anti_slam.md, work/anti_slam_probe.py.",
                             "Emulation only; not yet run on the mouse. The window (28 ms) and minlift (5 ms) defaults have no slam measurement behind them yet; the pair default (5 ms) rests on the pin-logger traces."]),
    # ---- legacy: the bundled generator (out/stats_patch.py), the main build
    "lock": dict(title="Phase lock (legacy)", group="Timing", status="legacy", family="legacy", kind="live",
                 what="The main build's phase lock: rewrites the read period at a slot end after a frame build, with restore and rescue rules.",
                 cost={"slot end": "+124 per idle slot end with track on (34 before the stock handler), +128 at a frame build"},
                 settings=["lock", "lock-lead"], replaced_by=["plock"]),
    "db": dict(title="Debounce engine and settings area (legacy bundle)", group="Buttons", status="legacy", family="legacy", kind="live",
               what="Four things in one: live debounce overrides (µs codes), µs button timers, live frame-rate presets, and the saved-settings area (also holds the "
                    "legacy lock's lead and on/off).",
               cost={"buttons": "+47 per press edge, +60 per release edge, +22 per release timer", "slot end": "+2..4 through the legacy lock"},
               settings=["debounce", "fps"], replaced_by=["debounce-fixed", "fps-fixed", "store (planned)", "debounce-live (planned)", "us-timers (planned)", "fps-live (planned)"]),
    "track": dict(title="Idle tracking (legacy)", group="Timing", status="legacy", family="legacy", kind="live",
                  what="A second copy of the legacy lock's correction that runs on idle slot ends.",
                  cost={"slot end": "+30 per idle slot end when on"}, settings=["lock-track"], replaced_by=["plock"]),
    "click": dict(title="Two-contact click logic (legacy bundle)", group="Buttons", status="legacy", family="legacy", kind="live",
                  what="Click modes stock / fast / safe and Speed Click handling, plus the live switches for absolute positions, the motion path and set-down smoothing. "
                       "Needs track only because of how the bundle was built, not functionally.",
                  cost={"read tick": "+30 (even in stock click mode)", "buttons": "+100 per press edge", "motion": "+32 (abs, path tests)", "slot end": "+16"},
                  settings=["click-mode", "abs", "path", "set-down-smoothing", "lock-track"],
                  replaced_by=["click-core", "abs", "path", "sds"]),
    "rx": dict(title="Dock screen status (legacy)", group="Dock", status="legacy", family="legacy", kind="fixed",
               what="Sends the mouse's status (lock lead, channel) to the dongle's dock screen. Its code sits in cave space laid out for the legacy builds.",
               cost={"hot path": "+0", "radio": "extra status messages every ~2 s"}, replaced_by=["rx (planned module)"]),
    "abslite": dict(title="Absolute positions, lite (standalone)", group="Motion", status="rejected", family="legacy", kind="fixed",
                    what="Four in-place edits: the stock sums become running totals. Smaller hot path than stock. Pairs only with the dongle's abslite.",
                    cost={"motion": "-5"}, replaced_by=["abs"],
                    notes=["Rejected on feel (towed on a string); cause unknown. Confounded: its dongle (RXABSLITE) also dropped the SOF fix and the servo.",
                           "From the code: per-sample totals queued behind a resend age every later frame by a slot until a slot without a sample; a refused last send waits for the next movement; button frames carry 0, 0; plugging the cable in jumps."]),
}

PLANNED = {
    "click-live": dict(title="Two-contact click modes, live", group="Buttons", what="click-core with the mode switchable on the mouse (`ko1 cfg click-mode`), at the cost of its test."),
    "store": dict(title="Saved settings area", group="Settings", what="The saved block for live settings that must survive power-off; only modules with saved settings need it."),
    "debounce-live": dict(title="Debounce, live", group="Buttons", what="The debounce times changeable on the mouse (`ko1 cfg set debounce`)."),
    "us-timers": dict(title="Microsecond button timers", group="Buttons", what="Sub-millisecond debounce resolution (1 ms floor on hardware)."),
    "fps-live": dict(title="Sensor frame rate, live", group="Sensor", what="Frame-rate presets changeable on the mouse (`ko1 cfg set fps`)."),
    "rx-module": dict(title="Dock screen status (module)", group="Dock", what="The status feed without the legacy layout."),
}

DONGLE = {
    "layout": dict(title="Dock screen layout", group="Screen", status="current", family="dongle", kind="fixed", what="The new layout on the dongle's application core.", cost={"hot path": "+0 (screen core)"}),
    "abs": dict(title="Absolute positions (dongle)", group="Radio", status="current", family="dongle", kind="fixed",
                what="The receiving half of absolute positions: a frame with header bit 3 carries running totals and is turned back into a delta (a lost frame "
                     "then costs no counts). Delta frames (every mouse build without abs: the modules, stock) pass as stock. Pairing: a mouse that sends totals "
                     "NEEDS this; this does not need anything on the mouse. Independent of sof and servo since 2026-11-02: leave it out with a delta-only mouse.",
                cost={"dispatcher (radio thread)": "+15 per delta frame, +37 per totals frame; +0 when left out"},
                notes=["With a module mouse without abs it is pure overhead: build the dongle with sof and servo but without abs (RXSOF / RXSOFSERVO). The mouse's `abs` module needs it.",
                       "Open: the baseline survives a mouse reset (power switch, cable unplugged), so the first totals frame after it hands on new - old baseline unless a step of 16384 resyncs (out/abs_patch.py dongle). Fix: invalidate the baseline when the link drops."]),
    "sof": dict(title="SOF phase fix", group="Radio", status="current", family="dongle", kind="fixed",
                what="The USB interrupt captures the SOF-sync timer itself instead of after the thread hop. Needs nothing else (before 2026-11-02 it was built on abs).",
                cost={"USB interrupt": "+8 per SOF"}),
    "servo": dict(title="Host SOF servo at 4 kHz", group="Radio", status="current", family="dongle", kind="live",
                  what="The stock host-SOF servo enabled at 4 kHz, a live setting (`ko1 cfg rxservo`), on from power-up. Needs sof (it shifts sof's capture); with or without abs.",
                  cost={"USB interrupt": "+18 per SOF (with sof)"}),
    "abslite": dict(title="Absolute positions, lite (dongle)", group="Radio", status="rejected", family="dongle", kind="fixed",
                    what="The receiver side of the mouse's standalone abslite; drops sof and servo.", notes=["Rejected with the mouse's abs lite."]),
    "fine": dict(title="Fine servo", group="Radio", status="diagnostic", family="dongle", kind="live", what="1 us arrival-phase corrections at 4 kHz; emulation only, never held on hardware.",
                 cost={"radio interrupt": "+34"}),
    "timelog": dict(title="Dongle timing log", group="Radio", status="diagnostic", family="dongle", kind="live", what="A measurement build (`ko1 cfg rxlog`); excludes servo."),
    "xtal": dict(title="Crystal 16 MHz (dongle)", group="Radio", status="experimental", family="dongle", kind="fixed",
                 what="The radio core's FLL16M (the clock of TIMER130 and of the SOF-sync timer TIMER131 the USB servo measures with) switched from open loop to "
                      "bypass from the crystal, right after the start-up crystal request; the dongle never releases the crystal. Three LRCCONF register writes, "
                      "as the clock driver's own mode switch, without its request record (no dongle RAM is proven free). A checked variant of whichever radio core "
                      "is built (out/xtal_patch.py), the stock one too.",
                 cost={"hot path": "+0", "start-up": "three register writes"},
                 notes=["The mouse's same clock ran ~2000 ppm off and wandered (2026-11-05). On the dongle the servo work (R3: the fine servo never held, levels "
                        "jumping ~9 times a second) measured with this clock: the first thing to re-test with it on."]),
}

BUILDS = {
    "main": dict(profile="ABLODLOCKDBTRACKCLICKRX", status="legacy", what="`ko1 install mouse`: the legacy bundle (fix-a, fix-b, lod, lock, db, track, click, rx). The everyday build until modules replace it."),
    "minimal": dict(profile="ABLODSDS", status="current", what="fix-a, fix-b, lod, sds: nothing on the report path."),
    "dongle-noabs": dict(profile="RXLAYOUT + RXSOFSERVO", status="current", what="The dongle for a mouse without abs (every module build): layout, sof, servo; the dispatcher stays stock."),
    "stock": dict(profile=None, status="current", what="The official firmware (`ko1 install --build stock`)."),
}


def catalog():
    import ko1_features as kf
    sys.path.insert(0, os.path.join(HERE, "out"))
    try:
        import modbuild
        mod_opts = {n: m.options for n, m in modbuild.MODULES.items()}
        mod_cost = {n: m.cost for n, m in modbuild.MODULES.items()}
    except Exception:  # noqa: BLE001  (frozen exe without the generator's assembler: the catalogue still lists everything)
        mod_opts, mod_cost = {}, {}
    out = {"version": CATALOG_VERSION, "updated": UPDATED, "rules": RULES, "statuses": {
        "current": "use it", "experimental": "use it, not yet confirmed on the mouse", "legacy": "main build / comparison only; use replaced_by",
        "diagnostic": "measurement builds only", "planned": "not built yet; not selectable", "rejected": "tried and rejected; reference only"},
        "devices": {}}
    for dev, table in (("mouse", MOUSE), ("dongle", DONGLE)):
        reg = kf.REGISTRY[dev]
        feats = []
        for fid, e in table.items():
            r = reg[fid]
            f = {"id": fid, **{k: e[k] for k in ("title", "group", "status", "family", "kind", "what")},
                 "selectable": e["status"] in ("current", "experimental"),
                 "in_main_build": r["main"], "needs": list(r.get("needs", ())), "conflicts": list(r.get("conflicts", ())),
                 "cost": e.get("cost", {}), "options": e.get("options", {}), "settings": e.get("settings", []), "commands": e.get("commands", []),
                 "replaces": e.get("replaces", []), "replaced_by": e.get("replaced_by", []), "notes": e.get("notes", [])}
            if dev == "mouse" and fid in mod_opts:
                f["module_cost_declared"] = mod_cost[fid]
            feats.append(f)
        if dev == "mouse":
            feats += [{"id": pid, **p, "status": "planned", "family": "module", "selectable": False, "kind": "", "needs": [], "conflicts": [],
                       "cost": {}, "options": {}, "settings": [], "commands": [], "replaces": [], "replaced_by": [], "notes": [], "in_main_build": False}
                      for pid, p in PLANNED.items()]
        out["devices"][dev] = {"features": feats}
    # live settings -> the features that provide them
    prov = {}
    for f in out["devices"]["mouse"]["features"]:
        for s in f["settings"]:
            prov.setdefault(s, []).append(f["id"])
    out["settings"] = [{"name": k, "provided_by": v} for k, v in sorted(prov.items())]
    out["builds"] = BUILDS
    out["how_to_build"] = {
        "cli": "ko1 install mouse --mouse-features=fix-a,fix-b,lod,sds,debounce-fixed,plock --mouse-options debounce-fixed.post=6",
        "check_only": "ko1 features build mouse --mouse-features=... --mouse-options ...   (builds and runs every check, never flashes)",
        "features_file": {"mouse": {"features": "fix-a,fix-b,lod,sds,fps-fixed", "options": {"fps-fixed": "13.3k"}}},
        "generator": "out/modbuild.py (modules); out/stats_patch.py (legacy bundle)"}
    return out


def markdown(c):
    L = [f"# hyperdrako features (catalogue v{c['version']}, {c['updated']})", "",
         "Generated by `feature_catalog.py` (`ko1 features catalog`). Machine-readable: FEATURES.json. Do not edit by hand.", "", "## Rules", ""]
    L += [f"* {r}" for r in c["rules"]] + ["", "## Status", ""] + [f"* **{k}**: {v}" for k, v in c["statuses"].items()]
    for dev, d in c["devices"].items():
        L += ["", f"## {dev.capitalize()}", "", "| id | status | kind | title | cost | options / settings | replaced by |", "|---|---|---|---|---|---|---|"]
        for f in d["features"]:
            cost = "; ".join(f"{k}: {v}" for k, v in f["cost"].items())
            os_ = ", ".join(list(f["options"]) + [f"`{s}` (live)" for s in f["settings"]])
            L.append(f"| `{f['id']}` | {f['status']} | {f['kind']} | {f['title']} | {cost} | {os_} | {', '.join(f['replaced_by'])} |")
        L += [""]
        for f in d["features"]:
            L += [f"### `{f['id']}`: {f['title']} ({f['status']})", "", f["what"]]
            if f["needs"] or f["conflicts"]:
                L.append(f"\nNeeds: {', '.join(f['needs']) or 'nothing'}. Conflicts: {', '.join(f['conflicts']) or 'none'}.")
            for k, v in f["options"].items():
                L.append(f"\n* option `{k}`: {v}")
            for n in f["notes"]:
                L.append(f"\n* {n}")
            L.append("")
    L += ["## Live settings and what provides them", "", "| `ko1 cfg` setting | provided by |", "|---|---|"]
    L += [f"| `{s['name']}` | {', '.join(s['provided_by'])} |" for s in c["settings"]]
    L += ["", "## Builds", "", "| name | profile | status | what |", "|---|---|---|---|"]
    L += [f"| {k} | {v['profile'] or '(official)'} | {v['status']} | {v['what']} |" for k, v in c["builds"].items()]
    L += ["", "## How to build", "", "```", c["how_to_build"]["cli"], c["how_to_build"]["check_only"], "```", "",
          "Features file: `" + json.dumps(c["how_to_build"]["features_file"]) + "`", ""]
    return "\n".join(L)


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--md", action="store_true")
    ap.add_argument("--write", action="store_true", help="write FEATURES.json and FEATURES.md next to this file")
    a = ap.parse_args(argv)
    c = catalog()
    if a.write:
        with open(os.path.join(HERE, "FEATURES.json"), "w") as f:
            json.dump(c, f, indent=1)
            f.write("\n")
        with open(os.path.join(HERE, "FEATURES.md"), "w") as f:
            f.write(markdown(c))
        print("wrote FEATURES.json, FEATURES.md")
    elif a.md:
        print(markdown(c))
    else:
        print(json.dumps(c, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
