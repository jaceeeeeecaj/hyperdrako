# 10. Settings registry and schema export (later)

Idea (user, 2026-10-28): a lightweight, robust, standard map of the mouse's settings that any front end can use to build its UI, without changing UI code when the CLI gains or changes a setting.

## Problem today
Setting names, aliases, ranges and defaults are spread over `HD_SET`, `SET_ALIASES`, the argparse subcommands in `ko1_cfg.py`, the README settings table, and the frame-rate preset list (mirrored in `ko1_cfg.py` and `out/debounce_patch.py`, with a test that catches drift). A front end has to re-learn all of it.

## Proposal
1. **One registry**, the single source of truth, one entry per setting:
   * `name`, `aliases`, `group`, `label`, `help`
   * `type`: `bool`, `enum`, `int`, `us`, `ms`
   * `min`, `max`, `step`, `unit`, `default`
   * `saved` (persists on the mouse) or live only
   * `requires`: build features needed (`click`, `fps_presets`, ...)
   * `risk` hint for settings not yet tried on hardware
   * `fps` is an `enum`; its values and labels come from the preset table.
2. **Export commands**
   * `ko1 cfg schema --json`: the registry, with `schema_version` and a content hash.
   * `ko1 cfg info --json`: connected build and its features.
   * `ko1 cfg get/set --json`: structured values and error codes.
   * `ko1 cfg dump` / `apply`: a whole config as one JSON file.
3. **Generated, not hand-written:** argparse commands, `get`/`set` parsing and the README settings table are produced from the registry. A test round-trips every entry through the fake HID device (`tests/fake_hid.py`).
4. **Rules for front ends:** treat settings generically by `type`; hide settings whose `requires` the build lacks; ignore unknown fields. The schema is additive-only; `schema_version` bumps on any breaking change.
5. **Transport:** subprocess calls or the library import; for a long-running GUI, `ko1 cfg serve` speaks JSON lines on stdin/stdout so one device handle stays open.

A new setting then costs one registry entry plus its firmware command; front ends need no code change.

## First steps
* Steps 1 and 2 for the existing settings, no behaviour change.
* Then the generated README table (step 3).

Status (2026-10-28): steps 1 and 2 built for the existing settings: `registry()`, `schema [--json]`, `options`, `dump`, `apply`, `preset ...` in `ko1_cfg.py`, with tests. Not built yet: `get/set --json`, `info --json`, `serve`, generated argparse and README table (step 3).
