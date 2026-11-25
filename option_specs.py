"""option_specs.py -- every flash-time module option as structured data (FEATURES.json `option_specs`, schema version 1).

The catalogue's `options` are words for people. These are the same options for programs: what kind of value, which values, the default,
how a UI should show it. The panel renders its pickers from them; each hyperdrako version carries its own, so the pickers follow the
version a build uses (older catalogues without them: the panel falls back to reading the words).

One spec:
    key        the option as ko1 takes it (`--mouse-options key=value`)
    label      a short name for a picker
    type       "choice" (one of `choices`), "int" (a whole number min..max in steps of `step`, plus any `specials`), "bool" (on / off)
    choices    [{value, label, help?}]                     (choice)
    min, max, step, unit                                    (int)
    specials   [{value, label}]: words an int option also takes ("stock", "panel", "0 = off" when 0 sits outside min..max)
    default    the value ko1 uses when the option is not given (a string, as ko1 takes it); None: it follows `inherits`
    inherits   the option whose value this one takes when not given (per-button overrides)
    level      "basic" or "advanced" (implementation choices, measurement switches, rarely changed tuning)
    help       the catalogue's words for it

`check()` keeps the two in step: every option of every offered feature has exactly one spec, and nothing else does.
"""

SCHEMA_VERSION = 1   # this file's schema; FEATURES.json says {"version", "min_reader"} under "option_schema"
MIN_READER = 1       # the oldest reader that still renders it correctly

# Versioning (the catalogue says which schema it uses: "option_schema": {"version": V, "min_reader": R}):
# * A new version only adds: new optional fields, new `type`s, new `level`s. Nothing is renamed, removed or changes meaning; min_reader stays.
# * A reader that knows version >= min_reader renders it: fields it does not know are ignored; a spec with a `type` it does not know is
#   shown as a text field with the spec's label, default and help (the build service still checks the value against the spec it knows).
# * A change a reader cannot ignore raises min_reader to the new version; older readers then fall back to the words in `options`.
# * No "option_schema" (hyperdrako before 0.4.7): no specs; readers use the words in `options` (the panel's old parser).


def _int(key, label, lo, hi, default, unit="", step=1, specials=(), level="basic", inherits=None):
    return {"key": key, "label": label, "type": "int", "min": lo, "max": hi, "step": step, "unit": unit,
            "specials": [{"value": v, "label": l} for v, l in specials], "default": default, "inherits": inherits, "level": level}


def _choice(key, label, choices, default, level="basic"):
    return {"key": key, "label": label, "type": "choice", "default": default, "level": level,
            "choices": [{"value": c[0], "label": c[1], **({"help": c[2]} if len(c) > 2 else {})} for c in choices]}


def _bool(key, label, default="off", level="basic"):
    return {"key": key, "label": label, "type": "bool", "default": default, "level": level}


def _fps_presets():
    try:
        import os
        import sys
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "out"))
        import debounce_patch as dp
        return [p[0] for p in dp.FPS_PRESETS]
    except Exception:  # noqa: BLE001  (no generator: the spec still says a choice, without its list)
        return []


STOCK = ("stock", "stock")
_B = ("fast", "fast", "pressed once the top contact has opened")
_S = ("safe", "safe", "pressed when the bottom contact closes")


def _mouse():
    return [
        _int("debounce-fixed.pre", "press defer", 0, 100, "0", "ms", specials=[STOCK]),
        _int("debounce-fixed.post", "release defer", 0, 100, "panel", "ms", specials=[STOCK, ("panel", "panel setting")]),
        _int("debounce-fixed.plock", "lockout after press", 0, 100, "stock", "ms", specials=[STOCK]),
        _int("debounce-fixed.relock", "lockout after release", 0, 100, "stock", "ms", specials=[STOCK]),
        _choice("fps-fixed", "frame rate", [(p, p) for p in _fps_presets()], "20k"),
        _int("motion-queue", "queue depth", 1, 8, "2", "entries"),
        _choice("motion-queue.read", "8 kHz read period", [("115", "115 us (stock)"), ("125", "125 us (one read a slot; wants xtal)")], "115", level="advanced"),
        _int("plock.lead", "lead at power-up", 8, 116, "80", "us", step=4),
        _int("eager-wake.idle-ms", "idle before arming", 1, 60, "50", "ms"),
        _int("eager-wake.idle", "idle before arming (reads)", 1, 200, None, "reads", level="advanced", inherits="eager-wake.idle-ms"),
        _choice("eager-wake.mode", "mode", [("retime", "retime"), ("request", "request")], "retime"),
        _bool("eager-wake.stats", "stats", level="advanced"),
        _int("pin-poll.period", "poll period", 8, 64, "16", "us"),
        _int("eager-busy.window", "window", 1, 255, "16", "reads"),
        _choice("buttons.left", "left", [_S, _B], "safe"),
        _choice("buttons.right", "right", [_S, _B], "safe"),
        _int("buttons.fast-us", "fast: top contact open", 0, 3000, "400", "us"),
        _int("buttons.fast-release-ms", "fast release", 1, 20, "3", "ms"),
        _int("buttons.fast-us.left", "fast: left only", 0, 3000, None, "us", level="advanced", inherits="buttons.fast-us"),
        _int("buttons.fast-us.right", "fast: right only", 0, 3000, None, "us", level="advanced", inherits="buttons.fast-us"),
        _bool("buttons.stats", "hang readout", level="advanced"),
        _choice("click-core.left", "left", [_B, _S, ("stock", "stock")], "safe"),
        _choice("click-core.right", "right", [_B, _S, ("stock", "stock")], "safe"),
        _int("click-core.relfb", "release fallback (safe)", 0, 20, "0", "ms", level="advanced"),
        _int("click-core.relfbf", "release fallback (fast)", 0, 7, "0", "ms", level="advanced"),
        _bool("click-core.fastguard", "fast guard", level="advanced"),
        _bool("click-core.deliver", "re-send untaken", default="on", level="advanced"),
        _int("click-core.refresh", "state refresh", 20, 1000, "100", "ms", specials=[("0", "off")], level="advanced"),
        _int("rlock.lead", "lead", 48, 92, "92", "us", step=2),
        _bool("rlock.diag", "entry-delay counters", level="advanced"),
        _int("crashlog.hang", "hang catcher", 100, 10000, "0", "ms", specials=[("0", "off")], level="advanced"),
        _int("click-irq.fast-us", "fast: top contact open", 0, 2000, "300", "us"),
        _int("click-irq.fast-us.left", "fast: left only", 0, 2000, None, "us", level="advanced", inherits="click-irq.fast-us"),
        _int("click-irq.fast-us.right", "fast: right only", 0, 2000, None, "us", level="advanced", inherits="click-irq.fast-us"),
        _int("anti-slam.window", "landing window", 1, 255, "28", "ms"),
        _int("anti-slam.minlift", "shortest lift", 0, 255, "5", "ms", level="advanced"),
        _int("anti-slam.pair", "pair veto", 0, 31, "5", "ms", level="advanced"),
        _bool("anti-slam.lifted", "hold while lifted", level="advanced"),
    ]


def impl_specs(c_default, asm_default):
    """`<module>.impl` for the modules built from both C and assembly (modbuild.IMPL_C_DEFAULT / IMPL_ASM_DEFAULT)."""
    out = {}
    for m in tuple(c_default) + tuple(asm_default):
        d = "c" if m in c_default else "asm"
        out[f"{m}.impl"] = (m, _choice(f"{m}.impl", "implementation", [("c", "C"), ("asm", "assembly")], d, level="advanced"),
                            f"c | asm (default {d}): the module built from C (fw/) or from its assembly; the same behaviour, checked against each other")
    return out


def specs(device):
    """key -> spec, for a device."""
    return {s["key"]: s for s in (_mouse() if device == "mouse" else [])}


def check(catalog):
    """Every option of every feature has one spec and every spec belongs to an option. -> list of problems."""
    bad = []
    for dev, d in catalog["devices"].items():
        for f in d["features"]:
            if f.get("status") not in ("current", "experimental", "diagnostic"):
                continue
            have = {s["key"] for s in f.get("option_specs", [])}
            want = set(f.get("options", {}))
            bad += [f"{dev} {f['id']}: option {k} has no spec" for k in sorted(want - have)]
            bad += [f"{dev} {f['id']}: spec {k} is not an option" for k in sorted(have - want)]
            for s in f.get("option_specs", []):
                if s["type"] == "int" and s["default"] is not None and s["default"] not in {x["value"] for x in s["specials"]}:
                    if not (s["min"] <= int(s["default"]) <= s["max"]):
                        bad.append(f"{dev} {s['key']}: default {s['default']} outside {s['min']}..{s['max']}")
                if s["type"] == "choice" and s["choices"] and s["default"] not in {c["value"] for c in s["choices"]}:
                    bad.append(f"{dev} {s['key']}: default {s['default']} is not a choice")
    return bad
