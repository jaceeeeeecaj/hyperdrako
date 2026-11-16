#!/usr/bin/env python3
"""ko1_scene -- dock scenes: JSON -> the dongle engine's bytecode, and a pixel-exact model of the engine's VM (out/display/host.c has the format).

A scene is a list of elements drawn every frame (~20 per second) by the dongle itself, with live values bound in: it keeps running with no host, and once
saved (`ko1 screen scene FILE --save`) it runs from power-up. The model here is what tests/test_scene.py holds the real engine to (random scenes, both
must draw the same pixels), and what the panel's preview is ported from.

    {"elements": [
        {"type": "clock", "x": 20, "y": 4, "scale": 6},
        {"type": "if", "var": "battery", "op": "<", "value": 20, "then": [{"type": "text", "x": 10, "y": 44, "text": "LOW"}],
                                                                 "else": [{"type": "bar", "var": "battery", "x": 10, "y": 44, "w": 60, "h": 10}]},
        {"type": "number", "var": "dpi", "x": 127, "y": 50, "scale": 2, "align": "right"},
        {"type": "anim", "asset": "spinner", "x": 100, "y": 4, "period": 4}],
     "assets": {"spinner": {"frames": [[".#.", "###", ".#."], ["#.#", ".#.", "#.#"]]}}}

Elements: clear {value}, rect {x y w h fill clear}, line {x0 y0 x1 y1 clear}, image {asset x y clear}, anim {asset x y period}, number {var x y scale digits
align clear font}, text {x y scale text font}, bar {var min max x y w h}, clock {x y scale format: HH:MM | HH:MM:SS | MM:SS, font}, if {var op value and then else} ("and": [{var op value}, ...] more
conditions that must all hold), set / add {var value}, face {}. Any element may carry "name" (the studio's layer name) and "hidden": true (left out).
font: "small" (3x5, the default) or "stock" (the dock's own 7 px proportional font: STOCK_FONT).
States (optional): "states": [{"name", "enabled", "var", "op", "value", "and", "elements", "overlay"}, ...] -- screens for situations (boot: uptime < 3, mouse
disconnected: mouse_connected == 0, low battery, charging, your own); the first enabled one whose condition holds is drawn instead of "elements";
"overlay": true states are drawn on top of the shown screen instead, "on": ["@main", "Boot", ...] to only some screens (STATE_TEMPLATES; with_states). Variables (VARS): 0..15 and 48..63 the dongle keeps live (battery, dpi, polling, quality, lock, channel, stage, profile, hour, minute, second, frame,
status_flag, host_active, clock_set, status, ce, motion_sync, speed_click, status_nibble, dpi_stages, uptime, mouse_connected); host0..host31 (16..47,
`ko1 screen vars host0=42`); cfg_* (64..111, CFG_VARS: the mouse's settings as `ko1 cfg show` reads them, pushed by `ko1 screen feed` or the panel).
Assets: {"rows": ["#..#", ...]} (one picture), {"frames": [[rows], ...]} (an animation), or {"pbm": "file.pbm"}.
Columns 0..7 are behind the dock's window (draw from x = 8).
"""
import json
import os
import struct
import zlib

VARS = {"battery": 0, "dpi": 1, "polling": 2, "quality": 3, "lock": 4, "channel": 5, "stage": 6, "profile": 7, "hour": 8, "minute": 9, "second": 10,
        "frame": 11, "charging": 12, "host_active": 13, "clock_set": 14, "status": 15}
VARS.update({f"host{i}": 16 + i for i in range(32)})
VARS.update({"ce": 48, "motion_sync": 49, "speed_click": 50, "status_nibble": 51, "dpi_stages": 52, "uptime": 53, "mouse_connected": 54, "status_flag": 12})
CFG_VARS = ["polling", "dpi_active", "dpi1", "dpi2", "dpi3", "dpi4", "dpi5", "lod_raw", "lod", "angle_snap", "motion_sync", "ripple", "hyper", "competition",
            "dpi_xy", "angle_tune", "sleep", "speed_click", "panel_debounce", "profile", "battery", "charging", "debounce_pre", "debounce_post",
            "debounce_plock", "debounce_relock", "fps", "lock", "lock_lead", "lock_track", "click_left", "click_right", "abs", "set_down_smoothing", "path"]
VARS.update({f"cfg_{n}": 64 + i for i, n in enumerate(CFG_VARS)})     # 64..111: the mouse's settings, pushed by a host feeder (ko1_screen.cfg_values)
NVARS = 112
ALIASES = {"charging": "status_flag"}                                  # (the first scene format called status byte 2 bit 7 "charging"; it is an unknown flag)
OPS = {"<": 0, "<=": 1, "==": 2, "!=": 3, ">=": 4, ">": 5}
CLOCK_FMT = {"HH:MM": 0, "HH:MM:SS": 1, "MM:SS": 2}
OPLEN = [1, 2, 6, 6, 6, 7, 7, 5, 10, 5, 9, 6, 6, 1, 3]
SCENE_MAX = 65535                      # the scene format's 16-bit offsets and lengths (engine version 3)
SCENE_MAX_V2 = 12000                   # what an engine of version 2 holds
ENGINE_VERSION = 3                     # the dock engine's telemetry version (out/display/host.c VERSION): 2 = scenes, the store, variables; 3 = 64 KiB scenes


class SceneError(ValueError):
    pass

# The dock's own font (font "stock"): 7 px tall, proportional (1..8 px wide, 1 px gap). Digits = the stock number renderer's glyphs (0x0E03B740, pointer table
# 0x2F000574, widths 0x2F0007EE); C D E F G H I K L M N O P R S T % and the small z = cut from the stock label bitmaps (DPI, BATTERY, POLLING RATE, MOTION SYNC,
# SPEED CLICK, CE MODE, ON / OFF, BOTH / LEFT / RIGHT, Hz); A B Y = cut by hand from BATTERY (its letters touch); the rest drawn in the same style.
# tests/test_scene.py checks the stock glyphs against the firmware. out/display/font57.h and the panel's scene.js are generated from / checked against this.
STOCK_FONT = {
    " ": ["..", "..", "..", "..", "..", "..", ".."],
    "!": ["#", "#", "#", "#", "#", ".", "#"],
    '"': ["#.#", "#.#", "...", "...", "...", "...", "..."],
    "#": [".....", ".#.#.", "#####", ".#.#.", "#####", ".#.#.", "....."],
    "$": ["..#..", ".####", "#.#..", ".###.", "..#.#", "####.", "..#.."],
    "%": [".#...#..", "#.#.#...", "#.#.#...", ".#.##.#.", "...#.#.#", "...#.#.#", "..#...#."],
    "&": [".##..", "#..#.", "#.#..", ".#...", "#.#.#", "#..#.", ".##.#"],
    "'": ["#", "#", ".", ".", ".", ".", "."],
    "(": [".#", "#.", "#.", "#.", "#.", "#.", ".#"],
    ")": ["#.", ".#", ".#", ".#", ".#", ".#", "#."],
    "*": [".....", "#.#.#", ".###.", "#####", ".###.", "#.#.#", "....."],
    "+": [".....", "..#..", "..#..", "#####", "..#..", "..#..", "....."],
    ",": ["..", "..", "..", "..", "..", ".#", "#."],
    "-": ["...", "...", "...", "###", "...", "...", "..."],
    ".": [".", ".", ".", ".", ".", ".", "#"],
    "/": ["....#", "...#.", "...#.", "..#..", ".#...", ".#...", "#...."],
    "0": [".###.", "#...#", "#...#", "#...#", "#...#", "#...#", ".###."],
    "1": ["##.", ".#.", ".#.", ".#.", ".#.", ".#.", "###"],
    "2": [".##.", "#..#", "#..#", "...#", "..#.", ".#..", "####"],
    "3": ["###.", "...#", "...#", ".##.", "...#", "...#", "###."],
    "4": ["...#.", "..##.", ".#.#.", "#..#.", "#####", "...#.", "...#."],
    "5": ["####", "#...", "#...", "###.", "...#", "...#", "###."],
    "6": [".###.", "#....", "#....", "####.", "#...#", "#...#", ".###."],
    "7": ["####", "...#", "..#.", "..#.", ".#..", ".#..", ".#.."],
    "8": [".###.", "#...#", "#...#", ".###.", "#...#", "#...#", ".###."],
    "9": [".###.", "#...#", "#...#", ".####", "....#", "...#.", ".##.."],
    ":": [".", ".", "#", ".", ".", "#", "."],
    ";": ["..", "..", ".#", "..", "..", ".#", "#."],
    "<": ["...#", "..#.", ".#..", "#...", ".#..", "..#.", "...#"],
    "=": ["....", "....", "####", "....", "####", "....", "...."],
    ">": ["#...", ".#..", "..#.", "...#", "..#.", ".#..", "#..."],
    "?": [".##.", "#..#", "...#", "..#.", ".#..", "....", ".#.."],
    "@": [".###.", "#...#", "#.###", "#.#.#", "#.###", "#....", ".###."],
    "A": ["..#..", ".#.#.", ".#.#.", ".#.#.", ".###.", "#...#", "#...#"],
    "B": ["###.", "#..#", "#..#", "###.", "#..#", "#..#", "###."],
    "C": ["..##.", ".#..#", "#....", "#....", "#....", ".#..#", "..##."],
    "D": ["###..", "#..#.", "#...#", "#...#", "#...#", "#..#.", "###.."],
    "E": ["####", "#...", "#...", "###.", "#...", "#...", "####"],
    "F": ["####", "#...", "#...", "###.", "#...", "#...", "#..."],
    "G": [".###.", "#...#", "#....", "#.###", "#...#", "#...#", ".###."],
    "H": ["#...#", "#...#", "#...#", "#####", "#...#", "#...#", "#...#"],
    "I": ["#", "#", "#", "#", "#", "#", "#"],
    "J": ["...#", "...#", "...#", "...#", "...#", "#..#", ".##."],
    "K": ["#...#", "#..#.", "#.#..", "##...", "#.#..", "#..#.", "#...#"],
    "L": ["#...", "#...", "#...", "#...", "#...", "#...", "####"],
    "M": ["#...#", "##.##", "##.##", "##.##", "#.#.#", "#.#.#", "#...#"],
    "N": ["#...#", "##..#", "#.#.#", "#.#.#", "#.#.#", "#..##", "#...#"],
    "O": ["..##..", ".#..#.", "#....#", "#....#", "#....#", ".#..#.", "..##.."],
    "P": ["###.", "#..#", "#..#", "#..#", "###.", "#...", "#..."],
    "Q": ["..##..", ".#..#.", "#....#", "#....#", "#..#.#", ".#..#.", "..##.#"],
    "R": ["###.", "#..#", "#..#", "####", "#.#.", "#.#.", "#..#"],
    "S": [".##.", "#..#", "#...", ".##.", "...#", "#..#", ".##."],
    "T": ["#####", "..#..", "..#..", "..#..", "..#..", "..#..", "..#.."],
    "U": ["#...#", "#...#", "#...#", "#...#", "#...#", "#...#", ".###."],
    "V": ["#...#", "#...#", "#...#", ".#.#.", ".#.#.", ".#.#.", "..#.."],
    "W": ["#...#", "#.#.#", "#.#.#", "##.##", "##.##", "##.##", "#...#"],
    "X": ["#...#", ".#.#.", ".#.#.", "..#..", ".#.#.", ".#.#.", "#...#"],
    "Y": ["#...#", ".#.#.", ".#.#.", "..#..", "..#..", "..#..", "..#.."],
    "Z": ["####", "...#", "..#.", ".#..", ".#..", "#...", "####"],
    "[": ["##", "#.", "#.", "#.", "#.", "#.", "##"],
    "\\": ["#....", ".#...", ".#...", "..#..", "...#.", "...#.", "....#"],
    "]": ["##", ".#", ".#", ".#", ".#", ".#", "##"],
    "^": [".#.", "#.#", "...", "...", "...", "...", "..."],
    "_": ["....", "....", "....", "....", "....", "....", "####"],
}
STOCK_Z = ["....", "....", "####", "..#.", ".#..", ".#..", "####"]          # the small z of the stock "Hz" (drawn for 'z'; 'Z' is the capital)


def stock_columns(ch):
    """The stock glyph of a character as column bytes (bit 0 = top row); lower case is drawn as upper case, except z (the stock "Hz")."""
    rows = STOCK_Z if ch == "z" else STOCK_FONT.get(ch.upper() if "a" <= ch <= "z" else ch, STOCK_FONT["?"])
    return [sum(1 << r for r in range(7) if rows[r][c] == "#") for c in range(len(rows[0]))]


def text_width(text, scale=1, font="small"):
    """Pixels a text takes on the dock (the engine's layout): 4 per character at scale 1 in the small font, the glyph's width + 1 in the stock font,
    minus the trailing gap."""
    s = max(1, scale)
    if not text:
        return 0
    if font == "stock":
        return sum((len(stock_columns(c)) + 1) * s for c in text) - s
    return 4 * s * len(text) - s



# ------------------------------------------------------------------------------------------------ compiler
def _var(v):
    if isinstance(v, int) and 0 <= v < NVARS:
        return v
    v = ALIASES.get(v, v)
    if isinstance(v, str) and v in VARS:
        return VARS[v]
    raise SceneError(f"unknown variable {v!r} (one of {', '.join(list(VARS)[:16])}, host0..host31)")


def _u8(v, what):
    if not isinstance(v, int) or not 0 <= v <= 255:
        raise SceneError(f"{what} must be 0..255, not {v!r}")
    return v


def _scale(e):
    """The scale byte of a number / text / clock: bits 0..6 the scale (1..127), bit 7 the stock font."""
    s, font = e.get("scale", 1), e.get("font", "small")
    if not isinstance(s, int) or not 0 <= s <= 127:
        raise SceneError(f"scale must be 0..127, not {s!r}")
    if font not in ("small", "stock"):
        raise SceneError(f"font {font!r}: small or stock")
    return s | (0x80 if font == "stock" else 0)


def rows_to_asset(rows):
    """["#..#", ...] -> (w, h, bytes) in the engine's layout (byte = (row / 8) * w + column, bit = row % 8)."""
    h, w = len(rows), max((len(r) for r in rows), default=0)
    if not (0 < w <= 255 and 0 < h <= 255):
        raise SceneError("an image must be 1..255 pixels each way")
    data = bytearray(((h + 7) // 8) * w)
    for y, row in enumerate(rows):
        for x, ch in enumerate(row):
            if ch not in ". 0":
                data[(y >> 3) * w + x] |= 1 << (y & 7)
    return w, h, bytes(data)


def _pbm_rows(path):
    import ko1_screen
    c = ko1_screen.Canvas.from_pbm(path)
    data = open(path, "rb").read().split()
    w, h = int(data[1]), int(data[2])
    return ["".join("#" if c.get(x, y) else "." for x in range(min(w, 128))) for y in range(min(h, 64))]


def _conditions(e):
    """An if (or a state): its condition var / op / value plus the optional "and": [{"var", "op", "value"}, ...] -> [(var index, op code, value)].
    All must hold. Compiled as a run of IFs that each skip past the body (and the rest of the run) when false: plain bytecode, nothing new on the dongle."""
    extra = e.get("and", [])
    if not isinstance(extra, list) or not all(isinstance(c, dict) and "var" in c for c in extra):
        raise SceneError('"and" must be a list of conditions {"var", "op", "value"}')
    if len(extra) > 15:
        raise SceneError('"and": at most 15 extra conditions')
    out = []
    for c in [e] + extra:
        op = c.get("op", "==")
        if op not in OPS:
            raise SceneError(f"if op {op!r}: one of {', '.join(OPS)}")
        out.append((_var(c["var"]), OPS[op], int(c.get("value", 0))))
    return out


def with_states(scene):
    """The scene's top-level elements with its states folded in: the enabled states, in priority order, as an if / else chain in front of the main
    elements (the first state whose condition holds is drawn, else the main screen). A state: {"name", "enabled" (default true), "var", "op", "value",
    "and" (optional: more conditions that must all hold too), "elements", "overlay" (default false)}. An overlay state does not replace the screen: while its condition holds its elements are drawn on top of
    whichever screen is shown (overlays in list order, after it); "on": [...] limits it to some screens ("@main" = the main screen, else state names;
    absent = every screen). Such overlays are copied into the end of each listed screen's branch (pictures are shared, only the ops repeat).
    Plain bytecode: the dongle needs nothing new for states."""
    on = [x for x in scene.get("states", []) if x.get("enabled", True)]
    for st in on:
        if "var" not in st:
            raise SceneError(f"state {st.get('name', '?')!r}: no condition (var, op, value)")
        if "on" in st and not (isinstance(st["on"], list) and all(isinstance(n, str) for n in st["on"])):
            raise SceneError(f"state {st.get('name', '?')!r}: \"on\" must be a list of screen names")
    cond = lambda st: {"type": "if", "var": st["var"], "op": st.get("op", "=="), "value": st.get("value", 0), "then": st.get("elements", []),
                       **({"and": st["and"]} if st.get("and") else {})}
    overlays = [x for x in on if x.get("overlay")]
    per_screen = any("on" in x for x in overlays)                     # then every overlay goes into the branches, keeping their list order
    over = lambda key: [cond(o) for o in overlays if "on" not in o or key in o["on"]] if per_screen else []
    body = list(scene.get("elements", [])) + over("@main")
    for st in reversed([x for x in on if not x.get("overlay")]):
        body = [dict(cond(st), **{"then": st.get("elements", []) + over(st.get("name")), "else": body})]
    return body + ([] if per_screen else [cond(o) for o in overlays])


STATE_TEMPLATES = {      # the studio's "add state" choices (the panel has the same list); priority = their order in a scene's "states"
    "boot": {"name": "Boot", "var": "uptime", "op": "<", "value": 3,
             "elements": [{"type": "text", "name": "Logo", "x": 31, "y": 24, "font": "stock", "scale": 1, "text": "HYPERDRAKO"},
                          {"type": "line", "name": "Underline", "x0": 31, "y0": 34, "x1": 104, "y1": 34}]},
    "disconnected": {"name": "Mouse disconnected", "var": "mouse_connected", "op": "==", "value": 0,
                     "elements": [{"type": "text", "name": "Message", "x": 34, "y": 22, "font": "stock", "scale": 1, "text": "NO MOUSE"},
                                  {"type": "if", "var": "clock_set", "op": "==", "value": 1,
                                   "then": [{"type": "clock", "name": "Time", "x": 44, "y": 36, "font": "stock", "scale": 1, "format": "HH:MM"}]}]},
    "low_battery": {"name": "Low battery", "var": "battery", "op": "<", "value": 15,
                    "elements": [{"type": "text", "name": "Message", "x": 26, "y": 14, "font": "stock", "scale": 1, "text": "LOW BATTERY"},
                                 {"type": "bar", "name": "Battery", "var": "battery", "min": 0, "max": 100, "x": 28, "y": 30, "w": 72, "h": 10},
                                 {"type": "number", "name": "Percent", "var": "battery", "x": 64, "y": 46, "font": "stock", "align": "right"},
                                 {"type": "text", "name": "%", "x": 66, "y": 46, "font": "stock", "text": "%"}]},
    "charging": {"name": "Charging", "var": "cfg_charging", "op": "==", "value": 1,
                 "elements": [{"type": "text", "name": "Message", "x": 37, "y": 18, "font": "stock", "scale": 1, "text": "CHARGING"},
                              {"type": "bar", "name": "Battery", "var": "battery", "min": 0, "max": 100, "x": 28, "y": 32, "w": 72, "h": 10}]},
    "battery_badge": {"name": "Low battery badge", "overlay": True, "var": "battery", "op": "<", "value": 15,     # on top of whatever is shown
                      "elements": [{"type": "rect", "name": "Backing", "x": 108, "y": 0, "w": 20, "h": 9, "fill": True, "clear": True},
                                   {"type": "rect", "name": "Badge", "x": 108, "y": 0, "w": 20, "h": 9, "fill": False},
                                   {"type": "text", "name": "LOW", "x": 112, "y": 2, "text": "LOW"}]},
}


def compile_scene(scene, base_dir="."):
    """dict (or JSON text / path) -> scene bytes."""
    if isinstance(scene, str):
        if scene.lstrip().startswith("{"):
            scene = json.loads(scene)
        else:
            base_dir = os.path.dirname(os.path.abspath(scene))
            scene = json.load(open(scene))
    assets_in = scene.get("assets", {})
    code = bytearray()
    blobs, offsets, fixups = bytearray(), {}, []

    def asset(name, anim):
        key = (name, anim)
        if key in offsets:
            return key
        a = assets_in.get(name)
        if a is None:
            raise SceneError(f"unknown asset {name!r}")
        if anim:
            frames = [rows_to_asset(f) for f in a.get("frames", [])]
            if not frames or len(frames) > 255 or len({(w, h) for w, h, _ in frames}) != 1:
                raise SceneError(f"animation {name!r}: 1..255 frames, all the same size")
            w, h = frames[0][:2]
            blob = bytes([w, h, len(frames)]) + b"".join(f[2] for f in frames)
        else:
            rows = a["rows"] if "rows" in a else _pbm_rows(os.path.join(base_dir, a["pbm"])) if "pbm" in a else None
            if rows is None:
                raise SceneError(f"image {name!r}: give rows or pbm")
            w, h, data = rows_to_asset(rows)
            blob = bytes([w, h]) + data
        offsets[key] = len(blobs)
        blobs.extend(blob)
        return key

    def emit(elements):
        out = bytearray()
        for e in elements:
            if e.get("hidden"):                     # a layer hidden in the editor (the panel's Screen studio): not drawn, as there
                continue
            t = e.get("type")
            g = lambda k, d=0: e.get(k, d)
            if t == "clear":
                out += bytes([0x01, 1 if g("value") else 0])
            elif t == "rect":
                out += bytes([0x02] + [_u8(g(k), k) for k in ("x", "y", "w", "h")] + [(1 if g("fill", True) else 0) | (2 if g("clear") else 0)])
            elif t == "line":
                out += bytes([0x03] + [_u8(g(k), k) for k in ("x0", "y0", "x1", "y1")] + [1 if g("clear") else 0])
            elif t in ("image", "anim"):
                key = asset(e["asset"], t == "anim")
                fixups.append((out, len(out) + 1, key))
                if t == "image":
                    out += bytes([0x04, 0, 0, _u8(g("x"), "x"), _u8(g("y"), "y"), 1 if g("clear") else 0])
                else:
                    out += bytes([0x05, 0, 0, _u8(g("x"), "x"), _u8(g("y"), "y")]) + struct.pack("<H", max(1, int(g("period", 4))))
            elif t == "number":
                out += bytes([0x06, _var(e["var"]), _u8(g("x"), "x"), _u8(g("y"), "y"), _scale(e), _u8(g("digits", 0), "digits"),
                              (1 if g("align") == "right" else 0) | (2 if g("clear") else 0)])
            elif t == "text":
                s = str(g("text", "")).encode("ascii", "replace")[:255]
                out += bytes([0x07, _u8(g("x"), "x"), _u8(g("y"), "y"), _scale(e), len(s)]) + s
            elif t == "bar":
                out += bytes([0x08, _var(e["var"])]) + struct.pack("<hh", int(g("min", 0)), int(g("max", 100))) + \
                    bytes([_u8(g(k), k) for k in ("x", "y", "w", "h")])
            elif t == "clock":
                fmt = g("format", "HH:MM")
                if fmt not in CLOCK_FMT:
                    raise SceneError(f"clock format {fmt!r}: one of {', '.join(CLOCK_FMT)}")
                out += bytes([0x09, _u8(g("x"), "x"), _u8(g("y"), "y"), _scale(e), CLOCK_FMT[fmt]])
            elif t == "if":
                conds = _conditions(e)
                then, other = emit(e.get("then", [])), emit(e.get("else", []))
                jmp = struct.pack("<BH", 0x0E, len(other)) if other else b""
                for k, (v, op, value) in enumerate(conds):     # "and": one IF per condition, each false one skips the rest and the body
                    out += struct.pack("<BBBiH", 0x0A, v, op, value, 9 * (len(conds) - 1 - k) + len(then) + len(jmp))
                base = len(out)
                for buf, at, key in list(fixups):           # fixups inside the nested bodies move with them
                    if buf is then:
                        fixups.remove((buf, at, key))
                        fixups.append((out, base + at, key))
                out += then + jmp
                base = len(out)
                for buf, at, key in list(fixups):
                    if buf is other:
                        fixups.remove((buf, at, key))
                        fixups.append((out, base + at, key))
                out += other
            elif t in ("set", "add"):
                out += struct.pack("<BBi", 0x0B if t == "set" else 0x0C, _var(e["var"]), int(g("value")))
            elif t == "face":
                out += bytes([0x0D])
            else:
                raise SceneError(f"unknown element type {t!r}")
        return out

    code = emit(with_states(scene))
    if not code:
        code = bytearray([0x00])                    # nothing drawn (no elements, or all hidden): one END, so the scene is valid and blank
    code_len = len(code)
    if code_len > 0xFFFF:
        raise SceneError("scene code too long")
    asset_base = 2 + code_len
    for buf, at, key in fixups:
        assert buf is code
        struct.pack_into("<H", code, at, asset_base + offsets[key])
    s = struct.pack("<H", code_len) + bytes(code) + bytes(blobs)
    if len(s) > SCENE_MAX:
        raise SceneError(f"scene is {len(s)} bytes; the dongle holds {SCENE_MAX}")
    err = validate(s)
    if err:
        raise SceneError(f"compiled scene does not validate (code {err}): a compiler bug")
    return s


def crc32(b):
    return zlib.crc32(b) & 0xFFFFFFFF


# ------------------------------------------------------------------------------------------------ model of the engine (host.c), pixel for pixel
def u16(b, o):
    return b[o] | b[o + 1] << 8


def i32(b, o):
    return struct.unpack_from("<i", b, o)[0]


def _asset_ok(s, off, anim):
    if off < 2 or off + 2 + anim > len(s):
        return False
    w, h, n = s[off], s[off + 1], (s[off + 2] if anim else 1)
    return n > 0 and off + 2 + anim + n * ((h + 7) // 8) * w <= len(s)


def validate(s):
    if not 3 <= len(s) <= SCENE_MAX:
        return 1
    end, pc = 2 + u16(s, 0), 2
    if end > len(s):
        return 1
    while pc < end:
        op = s[pc]
        if op > 0x0E:
            return 2
        if op == 0:
            break
        if op == 0x07 and pc + 5 > end:
            return 3
        n = 5 + s[pc + 4] if op == 0x07 else OPLEN[op]
        if pc + n > end:
            return 3
        a = pc + 1
        if (op == 0x04 and not _asset_ok(s, u16(s, a), 0)) or (op == 0x05 and not _asset_ok(s, u16(s, a), 1)):
            return 4
        if op in (0x06, 0x08, 0x0A, 0x0B, 0x0C) and s[a] >= NVARS:
            return 6
        if (op == 0x0A and pc + n + u16(s, a + 6) > end) or (op == 0x0E and pc + n + u16(s, a) > end):
            return 5
        pc += n
    return 0


# the engine's MRAM store (out/display/host.c, engine version 3): from STORE_A the two slots' 32-byte headers {magic "SCN1", seq, len, crc32} (+16 zero bytes)
# side by side (A, then B), then their bodies of BODY_MAX each (the scene padded with 0xFF to 16 bytes); at power-up the newest valid slot runs.
# `ko1 install --scene` writes slot A into the flashed image (store_image).
STORE_A, BODY_MAX, STORE_MAGIC = 0x0E048000, 0x10000, 0x314E4353
STORE_HDR_B, STORE_BODY_A = STORE_A + 32, STORE_A + 64
STORE_BODY_B = STORE_BODY_A + BODY_MAX


def store_slot(code, seq=1):
    """A compiled scene -> (header, body) of one store slot as the engine's own save writes them. Refuses a scene the engine would not load."""
    if validate(code):
        raise SceneError(f"the scene does not validate (code {validate(code)}): the engine would not run it")
    if len(code) > SCENE_MAX:
        raise SceneError(f"scene is {len(code)} bytes; a store slot holds {SCENE_MAX}")
    return struct.pack("<4I", STORE_MAGIC, seq, len(code), crc32(code)) + bytes(16), bytes(code) + b"\xFF" * (-len(code) % 16)


def store_image(code):
    """What `ko1 install --scene` adds behind the application image: (address, bytes) from STORE_A: header A (seq 1), header B all 0xFF (so a slot B left
    from earlier saves, if the bootloader's erase does not reach it, is invalid), then the scene in body A. No padding past the scene."""
    head, body = store_slot(code)
    return STORE_A, head + b"\xFF" * 32 + body


class Model:
    """The VM over a 1024-byte framebuffer (the dock's layout)."""

    def __init__(self):
        from ko1_screen import FONT
        self.fb = bytearray(1024)
        self.vars = [0] * NVARS
        self.font = {c: FONT.get(chr(c), FONT["?"]) for c in range(0x20, 0x60)}
        self.stock = {c: stock_columns(chr(c)) for c in range(0x20, 0x80)}

    def dot(self, x, y, on):
        if 0 <= x < 128 and 0 <= y < 64:
            i, m = (y >> 3) * 128 + x, 1 << (y & 7)
            self.fb[i] = self.fb[i] | m if on else self.fb[i] & ~m & 0xFF

    def box(self, x, y, w, h, on):
        for yy in range(max(y, -1), min(y + h, 64)):
            for xx in range(max(x, -1), min(x + w, 128)):
                self.dot(xx, yy, on)

    def chr35(self, c, x, y, s, on):
        if 0x61 <= c <= 0x7A:
            c -= 32
        if not 0x20 <= c <= 0x5F:
            c = 0x3F
        g = self.font[c]
        for col in range(3):
            for r in range(5):
                if g[col] >> r & 1:
                    self.box(x + col * s, y + r * s, s, s, on)

    def glyph(self, c, x, y, s, on, font):
        """One character in the small (3x5) or the stock (7 px, proportional) font; returns the advance (its width + the 1 px gap, times s)."""
        if not font:
            self.chr35(c, x, y, s, on)
            return 4 * s
        cols = self.stock[c if 0x20 <= c < 0x80 else 0x3F]
        for col, bits in enumerate(cols):
            for r in range(7):
                if bits >> r & 1:
                    self.box(x + col * s, y + r * s, s, s, on)
        return (len(cols) + 1) * s

    def advance(self, c, s, font):
        return (len(self.stock[c if 0x20 <= c < 0x80 else 0x3F]) + 1) * s if font else 4 * s

    def num(self, v, x, y, s, minw, right, on, font=0):
        v = struct.unpack("<i", struct.pack("<I", v & 0xFFFFFFFF))[0]
        neg = v < 0
        u = (-v) & 0xFFFFFFFF if neg else v
        d = []
        while True:
            d.append(48 + u % 10)
            u //= 10
            if not u or len(d) >= 11:
                break
        while len(d) < minw and len(d) < 11:
            d.append(48)
        chars = ([45] if neg else []) + list(reversed(d))
        w = sum(self.advance(c, s, font) for c in chars) - s
        if right:
            x -= w
        for ch in chars:
            x += self.glyph(ch, x, y, s, on, font)
        return x

    def line(self, x0, y0, x1, y1, on):
        dx, sx = abs(x1 - x0), (1 if x0 < x1 else -1)
        dy, sy = -abs(y1 - y0), (1 if y0 < y1 else -1)
        err = dx + dy
        for _ in range(512):
            self.dot(x0, y0, on)
            if x0 == x1 and y0 == y1:
                break
            e2 = 2 * err
            if e2 >= dy:
                err += dy
                x0 += sx
            if e2 <= dx:
                err += dx
                y0 += sy

    def bitmap(self, s, off, w, h, x, y, on):
        for r in range(h):
            for c in range(w):
                if s[off + (r >> 3) * w + c] >> (r & 7) & 1:
                    self.dot(x + c, y + r, on)

    def run(self, s, frame):
        pc, end = 2, 2 + u16(s, 0)
        V = self.vars
        while pc < end:
            op, a = s[pc], pc + 1
            if op == 0:
                return
            n = 5 + s[a + 3] if op == 0x07 else OPLEN[op]
            if op == 0x01:
                self.fb[:] = (b"\xff" if s[a] else b"\0") * 1024
            elif op == 0x02:
                x, y, w, h, m = s[a:a + 5]
                on = not m & 2
                if m & 1:
                    self.box(x, y, w, h, on)
                elif w and h:
                    self.box(x, y, w, 1, on)
                    self.box(x, y + h - 1, w, 1, on)
                    self.box(x, y, 1, h, on)
                    self.box(x + w - 1, y, 1, h, on)
            elif op == 0x03:
                self.line(s[a], s[a + 1], s[a + 2], s[a + 3], not s[a + 4] & 1)
            elif op == 0x04:
                o = u16(s, a)
                self.bitmap(s, o + 2, s[o], s[o + 1], s[a + 2], s[a + 3], not s[a + 4] & 1)
            elif op == 0x05:
                o, per = u16(s, a), u16(s, a + 4)
                k = (frame // (per or 1)) % s[o + 2]
                self.bitmap(s, o + 3 + k * ((s[o + 1] + 7) // 8) * s[o], s[o], s[o + 1], s[a + 2], s[a + 3], True)
            elif op == 0x06:
                self.num(V[s[a]], s[a + 1], s[a + 2], (s[a + 3] & 0x7F) or 1, s[a + 4], s[a + 5] & 1, not s[a + 5] & 2, s[a + 3] >> 7)
            elif op == 0x07:
                sc, font, x = (s[a + 2] & 0x7F) or 1, s[a + 2] >> 7, s[a]
                for i in range(s[a + 3]):
                    x += self.glyph(s[a + 4 + i], x, s[a + 1], sc, True, font)
            elif op == 0x08:
                lo, hi = struct.unpack_from("<hh", s, a + 1)
                v = struct.unpack("<i", struct.pack("<I", V[s[a]] & 0xFFFFFFFF))[0]
                x, y, w, h = s[a + 5:a + 9]
                if w >= 3 and h >= 3:
                    self.box(x, y, w, 1, True)
                    self.box(x, y + h - 1, w, 1, True)
                    self.box(x, y, 1, h, True)
                    self.box(x + w - 1, y, 1, h, True)
                    if hi > lo:
                        v = min(max(v, lo), hi)
                        self.box(x + 2, y + 2, (v - lo) * (w - 4) // (hi - lo), h - 4, True)
            elif op == 0x09:
                sc, font, x = (s[a + 2] & 0x7F) or 1, s[a + 2] >> 7, s[a]
                f = [V[8], V[9], V[10]]
                first, last = (1 if s[a + 3] == 2 else 0), (1 if s[a + 3] == 0 else 2)
                for i in range(first, last + 1):
                    x = self.num(f[i], x, s[a + 1], sc, 2, 0, True, font)
                    if i < last:
                        x += self.glyph(ord(":"), x, s[a + 1], sc, True, font)
            elif op == 0x0A:
                v = struct.unpack("<i", struct.pack("<I", V[s[a]] & 0xFFFFFFFF))[0]
                k = i32(s, a + 2)
                c = [v < k, v <= k, v == k, v != k, v >= k, v > k][min(s[a + 1], 5)]
                if not c:
                    pc += u16(s, a + 6)
            elif op == 0x0B:
                V[s[a]] = i32(s, a + 1)
            elif op == 0x0C:
                V[s[a]] = (V[s[a]] + i32(s, a + 1) + 2 ** 31) % 2 ** 32 - 2 ** 31
            elif op == 0x0D:
                raise NotImplementedError("the model does not draw the built-in face")
            elif op == 0x0E:
                pc += u16(s, a)
            pc += n


# ------------------------------------------------------------------------------------------------ random scenes (the parity tests: engine, model, panel)
def _rows(rng, w, h):
    return ["".join(rng.choice("#..") for _ in range(w)) for _ in range(h)]


def _random_and(rng):
    return [dict(var=rng.choice(["battery", "host1", "frame", "second"]), op=rng.choice(list(OPS)), value=rng.randrange(-3, 90))
            for _ in range(rng.randrange(1, 3))]


def random_scene(rng, depth=0):
    """A random scene dict covering every element type, nesting, clipping and negative values (tests)."""
    els = []
    for _ in range(rng.randrange(1, 9 if depth == 0 else 4)):
        t = rng.choice(["rect", "rect", "line", "image", "anim", "number", "text", "bar", "clock", "if", "set", "add", "clear"])
        xy = lambda: rng.randrange(0, 140)
        if t == "rect":
            els.append(dict(type=t, x=xy(), y=xy() % 70, w=rng.randrange(0, 60), h=rng.randrange(0, 40), fill=rng.random() < .5, clear=rng.random() < .2))
        elif t == "line":
            els.append(dict(type=t, x0=xy(), y0=xy() % 70, x1=xy(), y1=xy() % 70, clear=rng.random() < .2))
        elif t == "image":
            els.append(dict(type=t, asset="img", x=xy(), y=xy() % 70, clear=rng.random() < .2))
        elif t == "anim":
            els.append(dict(type=t, asset="ani", x=xy(), y=xy() % 70, period=rng.randrange(1, 5)))
        elif t == "number":
            els.append(dict(type=t, var=rng.choice(list(VARS)), x=xy(), y=xy() % 70, scale=rng.randrange(0, 4), digits=rng.randrange(0, 4),
                            align=rng.choice(["left", "right"]), clear=rng.random() < .2, font=rng.choice(["small", "stock"])))
        elif t == "text":
            els.append(dict(type=t, x=xy(), y=xy() % 70, scale=rng.randrange(0, 4), font=rng.choice(["small", "stock"]),
                            text="".join(rng.choice("AZazjqwxy09:%-? {|@_") for _ in range(rng.randrange(0, 8)))))
        elif t == "bar":
            lo = rng.randrange(-50, 50)
            els.append(dict(type=t, var=rng.choice(["battery", "quality", "host3", "second"]), min=lo, max=lo + rng.randrange(-5, 150), x=xy(),
                            y=xy() % 70, w=rng.randrange(0, 90), h=rng.randrange(0, 20)))
        elif t == "clock":
            els.append(dict(type=t, x=xy(), y=xy() % 70, scale=rng.randrange(0, 4), format=rng.choice(list(CLOCK_FMT)), font=rng.choice(["small", "stock"])))
        elif t == "if" and depth < 2:
            e = dict(type=t, var=rng.choice(["battery", "host1", "frame", "minute"]), op=rng.choice(list(OPS)), value=rng.randrange(-3, 90),
                     then=random_scene(rng, depth + 1)["elements"])
            if rng.random() < .5:
                e["else"] = random_scene(rng, depth + 1)["elements"]
            if rng.random() < .3:
                e["and"] = _random_and(rng)
            els.append(e)
        elif t in ("set", "add"):
            els.append(dict(type=t, var=rng.choice([f"host{rng.randrange(4)}", f"cfg_{rng.choice(CFG_VARS)}"]), value=rng.randrange(-100, 100)))
        elif t == "clear":
            els.append(dict(type=t, value=rng.random() < .3))
    for e in els:
        if rng.random() < 0.08:
            e["hidden"] = True
    if depth == 0 and rng.random() < 0.35:
        states = [dict(name=f"s{k}", enabled=rng.random() < .8, var=rng.choice(["battery", "host1", "frame", "uptime", "mouse_connected"]),
                       op=rng.choice(list(OPS)), value=rng.randrange(-3, 90), overlay=rng.random() < .3, elements=random_scene(rng, 1)["elements"]) for k in range(rng.randrange(1, 4))]
        for st in states:
            if rng.random() < .3:
                st["and"] = _random_and(rng)
            if st["overlay"] and rng.random() < .5:
                st["on"] = rng.sample(["@main", "nope"] + [f"s{k}" for k in range(len(states))], rng.randrange(0, 3))
        return {"elements": els, "states": states, "assets": {"img": {"rows": _rows(rng, rng.randrange(1, 20), rng.randrange(1, 20))},
                                                              "ani": {"frames": [_rows(rng, 7, 9) for _ in range(rng.randrange(1, 5))]}}}
    return {"elements": els, "assets": {"img": {"rows": _rows(rng, rng.randrange(1, 20), rng.randrange(1, 20))},
                                        "ani": {"frames": [_rows(rng, 7, 9) for _ in range(rng.randrange(1, 5))]}}}
