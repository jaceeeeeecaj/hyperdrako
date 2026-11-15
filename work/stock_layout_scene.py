"""Generate scenes/stock-layout.json (and the panel's copy): the dock's stock CRDRAKO screen as a scene, pixel for pixel.

    ./.ko1-venv/bin/python3 work/stock_layout_scene.py official-firmware/54H_dongle_Cpuapp_App_v01.09.02.05.hex [--write]

The labels and words are the firmware's own bitmaps (the image table, work/rx_screen_images.py; DEBOUNCE, which the stock code draws another way, is cut
from the stock redraw run in Unicorn, out/rx_layout_patch.Screen); the numbers are number elements in the stock font. What each row shows follows the
stock unpack (0x0E03C26C) and redraw (0x0E03BA48):
  signal icon   link quality (status byte 6): empty at 0, one segment per 25, nothing above 100            -> var quality
  DPI / BATTERY % / POLLING RATE Hz (0 draws no digits, as the stock number routine; debounce shows 0)      -> dpi, battery, polling
  (the stock digits space differently past DPI 50000 or battery 100: values the mouse never sends; the scene draws them evenly)
  MOTION SYNC   ON / OFF  (byte 7 bit 1)                                                                 -> motion_sync
  SPEED CLICK   OFF / LEFT / RIGHT / BOTH (byte 7 bits 2..3); DEBOUNCE n instead while byte 2 bit 7 is set (n = byte 7 >> 4)
                                                                                                         -> speed_click, status_flag, status_nibble
  CE MODE       ON / OFF  (byte 7 bit 0)                                                                 -> ce
tests/test_scene.py test_stock_layout_scene_is_the_stock_screen holds it to the stock redraw on random states.
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, ROOT, os.path.join(ROOT, "out")]
import rx_screen_images as ri  # noqa: E402
import rx_layout_patch as rl  # noqa: E402
from dongle_dis import Image  # noqa: E402

OUT = [os.path.join(ROOT, "scenes", "stock-layout.json"), os.path.join(ROOT, "..", "hyperdrako-panel", "web", "data", "scenes", "stock-layout.json")]
SPEED = {1: 0x11, 2: 0x12, 3: 0x10}          # speed click 1..3 -> the LEFT / RIGHT / BOTH images (checked against the stock redraw by the test)


def rows_of(fb, x, y, w, h):
    return ["".join("#" if fb[y + j][x + i] else "." for i in range(w)) for j in range(h)]


def build(path):
    img = Image(path)
    ims = {i: (x, y, w, h, ri.render(img, fl, w, h)) for i, x, y, w, h, _r, fl in ri.images(img)}
    assets = {}

    def image(i, name, key):
        x, y, w, h, rows = ims[i]
        assets[key] = {"rows": rows}
        return {"type": "image", "name": name, "asset": key, "x": x, "y": y}
    deb = rl.Screen(rl.load(path)).full(rl.pack_state(flag=1, number=0))
    assets["debounce"] = {"rows": rows_of(deb, 8, 47, 45, 7)}

    def cond(var, value, then, other=None, op="=="):
        e = {"type": "if", "var": var, "op": op, "value": value, "then": then}
        if other is not None:
            e["else"] = [other] if isinstance(other, dict) else other
        return e
    def number(name, var, x, y):                # the stock number routine draws nothing for 0
        return cond(var, 0, [{"type": "number", "name": name, "var": var, "x": x, "y": y, "font": "stock", "align": "right"}], op="!=")
    bars = [image(2 + k, f"Signal {k}/4", f"signal{k}") for k in range(5)]
    signal = cond("quality", 0, [bars[0]], cond("quality", 26, [bars[1]], cond("quality", 51, [bars[2]], cond("quality", 76, [bars[3]],
                  cond("quality", 101, [bars[4]], op="<"), op="<"), op="<"), op="<"))
    speed_value = cond("speed_click", 0, [image(0x13, "Off", "off_speed")],
                       cond("speed_click", 1, [image(SPEED[1], "Left", "left")], cond("speed_click", 2, [image(SPEED[2], "Right", "right")],
                                                                                    [image(SPEED[3], "Both", "both")])))
    elements = [
        image(1, "CRDRAKO", "crdrako"),
        dict(signal, name="Signal (link quality)"),
        image(7, "DPI label", "dpi"),
        number("DPI", "dpi", 128, 11),
        image(8, "Battery label", "battery"),
        number("Battery", "battery", 119, 20),
        image(0x0a, "%", "percent"),
        image(9, "Polling label", "polling"),
        number("Polling", "polling", 117, 29),
        image(0x0b, "Hz", "hz"),
        image(0x0c, "Motion sync label", "motion_sync"),
        dict(cond("motion_sync", 1, [image(0x0d, "On", "on")], [image(0x0e, "Off", "off")]), name="Motion sync"),
        dict(cond("status_flag", 1, [{"type": "image", "name": "Debounce label", "asset": "debounce", "x": 8, "y": 47},
                                     {"type": "number", "name": "Debounce", "var": "status_nibble", "x": 128, "y": 47, "font": "stock", "align": "right"}],
                  [image(0x0f, "Speed click label", "speed_click"), dict(speed_value, name="Speed click")]), name="Speed click / debounce"),
        image(0x14, "CE label", "ce"),
        dict(cond("ce", 1, [image(0x15, "On", "ce_on")], [image(0x16, "Off", "ce_off")]), name="CE mode"),
    ]
    return {"about": "The dock's stock CRDRAKO screen, pixel for pixel (its own label bitmaps and font; work/stock_layout_scene.py): signal, DPI, battery, "
                     "polling rate, motion sync, speed click (or debounce), CE mode. A starting point: edit it, or add state screens and overlays.",
            "elements": elements, "assets": assets}


if __name__ == "__main__":
    scene = build(sys.argv[1])
    text = json.dumps(scene, indent=1)
    if "--write" in sys.argv:
        for p in OUT:
            open(p, "w").write(text + "\n")
            print("wrote", os.path.relpath(p))
    else:
        print(text[:400], "...")
