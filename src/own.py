"""What of the mouse is our C besides the motion path (plan/26): files under fw/ and the stock functions they replace; the modules that are only values in them."""
import json, os
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
SCRIPTS = {"startup": 0x0E08335C, "mode_b": 0x0E083952, "mode_c": 0x0E083C50, "mode_d": 0x0E083F4E, "copy1": 0x0E084324, "copy2": 0x0E08464C, "copy3": 0x0E084978}
MOUSE = [("fw/mouse/queues.c", {"radio_queue_init": 0x0E0725C0}), ("fw/mouse/debounce.c", {"button_timing_load": 0x0E06A86C}), ("fw/sensor/scripts.c", {f"sensor_{n}": a for n, a in SCRIPTS.items()}), ("fw/sensor/paw_main.c", {"paw_main": 0x0E07CEAC}), ("fw/mouse/settings_cmd.c", {"settings_command": 0x0E06EE3C})]
VALUES = ("fix-a", "fix-b", "sds", "ce-static", "fps-fixed", "debounce-fixed", "motion-queue", "lod")      # modules that are values in this C
DB_SITES = ("pre", "post", "plock", "relock")             # debounce-fixed's four values (was out/modbuild.py DB_SITES: stock's loads of them)
DB_DEFAULT = {"pre": 0, "post": "panel", "plock": "stock", "relock": "stock"}


def defines(on, opts):
    d = []
    if "motion-queue" in on:
        d.append(f"MOTION_QUEUE_DEPTH={int(opts.get('motion-queue', 2))}")
    if "debounce-fixed" in on:
        for k in DB_SITES:
            v = str(opts.get(f"debounce-fixed.{k}", DB_DEFAULT[k]))
            if v != "stock": d.append(f"DB_{k.upper()}=" + ("p[7]" if v == "panel" else str(int(v))))
    return d


def sensor(on, opts):
    """{(script, row): value} of the selected modules"""
    V = json.load(open(os.path.join(HERE, "sensor_values.json"))); out = {}
    for m in on:
        k = f"fps-fixed={opts.get('fps-fixed', '20k')}" if m == "fps-fixed" else m
        for n, r, v in V.get(k, ()):
            assert out.get((n, r), v) == v, f"{m}: {n} row {r} is another module's too"
            out[n, r] = v
    return out
