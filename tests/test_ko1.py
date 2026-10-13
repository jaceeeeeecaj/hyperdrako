#!/usr/bin/env python3
"""Hardware-free tests: run `python tests/test_ko1.py` (or pytest) from the repo root.

They drive the real ko1_flash / ko1_cfg code through the hidapi backend against the
simulated mouse in fake_hid.py (Windows/macOS-style behaviour), and check the Linux
hidraw ioctl numbers did not change in the refactor.
"""
import contextlib
import io
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [ROOT, HERE]

import fake_hid                      # noqa: E402
import ko1_hid                       # noqa: E402
import ko1_flash                     # noqa: E402
import ko1_cfg                       # noqa: E402

STOCK = os.path.join(ROOT, "official-firmware", "54H_mouse_Cpurad_App_v01.09.02.05.hex")
time.sleep = lambda s: None          # the simulator answers instantly

# patched_*.hex are not shipped in the repo: build them with the repo's own apply_patch.py
sys.path.insert(0, os.path.join(ROOT, "out"))
import apply_patch                   # noqa: E402
_TMP = tempfile.mkdtemp(prefix="ko1test_")
PATCHED = os.path.join(_TMP, "patched_AB.hex")        # AB is the default profile
PATCHED_B = os.path.join(_TMP, "patched_B.hex")
_argv = sys.argv
for _prof, _out in (("AB", PATCHED), ("B", PATCHED_B)):
    sys.argv = ["apply_patch", STOCK, os.path.join(ROOT, "out", f"patch_spec_{_prof}.json"), _out]
    with contextlib.redirect_stdout(io.StringIO()):
        apply_patch.main()
sys.argv = _argv


def fresh_sim():
    base, img = ko1_flash.load_hex(STOCK)
    sim = fake_hid.SimMouse(base, img)
    fake_hid.install(sim)
    ko1_hid._HidapiBackend._mod = None
    ko1_hid.set_backend("hidapi")
    return sim, base, img


def run(fn, argv):
    out = io.StringIO()
    code = 0
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        try:
            fn(argv)
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
            if isinstance(e.code, str):
                out.write(e.code + "\n")
    return code, out.getvalue()


def test_patched_hexes_match_published_sha256():
    import hashlib
    sums = {l.split()[1]: l.split()[0] for l in open(os.path.join(ROOT, "out", "SHA256SUMS")) if len(l.split()) == 2}
    for path, name in ((PATCHED, "patched_AB.hex"), (PATCHED_B, "patched_B.hex")):
        assert hashlib.sha256(open(path, "rb").read()).hexdigest() == sums[name], name


def test_hidraw_ioctl_numbers_unchanged():
    ioc = ko1_hid._HidrawDevice._ioc
    assert ioc(3, "H", 0x06, 65) == 0xC0414806      # HIDIOCSFEATURE(65)
    assert ioc(3, "H", 0x07, 65) == 0xC0414807      # HIDIOCGFEATURE(65)


def test_config_interface_picked_by_probe():
    sim, *_ = fresh_sim()
    nodes = ko1_hid.find_nodes(0x373E, 0x006A)
    assert len(nodes) == 4
    picked = ko1_hid.pick_config_node(nodes)         # two vendor pages: only one answers
    assert picked.raw == fake_hid.PATH_VENDOR_CFG, picked.describe()


def test_list_and_info():
    fresh_sim()
    code, out = run(ko1_flash.main, ["list"])
    assert code == 0 and "backend: hidapi" in out and "config interface" in out, out
    code, out = run(ko1_flash.main, ["info"])
    assert code == 0 and "firmware: 1.9.2.5" in out, out


def test_dump_flash_verify_roundtrip():
    sim, base, img = fresh_sim()
    with tempfile.TemporaryDirectory() as d:
        dump = os.path.join(d, "dump.hex")
        code, out = run(ko1_flash.main, ["--yes", "dump", "--like", STOCK, "-o", dump])
        assert code == 0 and sim.mode == "app", out
        assert ko1_flash.load_hex(dump) == (base, img), "dump differs from the stock image"

        code, out = run(ko1_flash.main, ["--yes", "flash", PATCHED])
        assert code == 0 and sim.mode == "app", out
        pbase, pimg = ko1_flash.load_hex(PATCHED)
        assert pbase == base and bytes(sim.flash[:len(pimg)]) == pimg, "flash content != patched image"
        assert "verify OK" in out and "running firmware version: 1.9.2.5" in out, out

        code, out = run(ko1_flash.main, ["--yes", "verify", PATCHED])
        assert code == 0 and "device flash matches" in out, out

        code, out = run(ko1_flash.main, ["--yes", "verify", STOCK])      # must notice the difference
        assert code != 0 and "verify mismatch" in out, out


def test_flash_dry_run_never_touches_device():
    fresh_sim()
    ko1_hid.set_backend("hidapi")
    code, out = run(ko1_flash.main, ["flash", PATCHED, "--dry-run"])
    assert code == 0 and "dry run: nothing sent" in out, out


def test_cfg_roundtrip():
    sim, *_ = fresh_sim()
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "list"])
    assert code == 0 and "config interface" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "info"])
    assert code == 0 and "wired" in out and "1.9.2.5" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "show"])
    assert code == 0 and "dpi stages" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "dpi", "800", "1600", "6400x3200"])
    assert code == 0 and sim.stages == [(800, 800), (1600, 1600), (6400, 3200)], out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "polling", "2000"])
    assert code == 0, out
    assert sim.regs[(1, 0x80)] == ko1_cfg.POLL_CODE[2000], sim.regs


def test_cfg_lod_raw_and_sweep():
    sim, *_ = fresh_sim()
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "lod-raw", "0x9F"])
    assert code == 0 and sim.regs[(1, 0x88)] == 0x9F and "OK" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "show"])
    assert "raw 0x9f" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "lod-raw", "0x10"])
    assert code == 0 and sim.regs[(1, 0x88)] == 0x10, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "lod-raw", "300"])
    assert code != 0 and "0..255" in out, out
    # sweep: next, next, keep -> third value stays; quit -> original restored
    dev, _ = ko1_cfg.open_device("wired")
    m = ko1_cfg.Mouse(ko1_cfg.Link(dev, 0, False), 0, None)
    answers = iter(["", "", "k"])
    with contextlib.redirect_stdout(io.StringIO()):
        kept = ko1_cfg.do_lod_sweep(m, 0x85, 0x91, 2, ask=lambda _: next(answers))
    assert kept == 0x8B and sim.regs[(1, 0x88)] == 0x8B      # 0x85, 0x89 (0x87 skipped), keep 0x8B
    answers = iter(["", "q"])
    with contextlib.redirect_stdout(io.StringIO()):
        ko1_cfg.do_lod_sweep(m, 0x90, 0xA0, 4, ask=lambda _: next(answers))
    assert sim.regs[(1, 0x88)] == 0x8B, "quit must restore the previous code"
    sim.stock_lod_gate = True                # unpatched mouse: clear error, not "asleep"
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "lod-raw", "0x9F"])
    assert code != 0 and "rejected" in out and "ABLOD" in out and "asleep" not in out, out


def test_cfg_stats():
    import struct
    sim, *_ = fresh_sim()
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "stats", "--once"])
    assert code != 0 and "ABLODSTATS" in out, out          # stock-like firmware: clean error
    sim.stats = bytearray(192)
    vals = {n: i * 3 + 1 for i, n in enumerate(ko1_cfg.STATS_FIELDS)}
    for i, n in enumerate(ko1_cfg.STATS_FIELDS):
        struct.pack_into("<I", sim.stats, 4 * i, vals[n])
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "stats", "--once"])
    assert code == 0 and "health_skip      7" in out and "script_copy2     52" in out and "enabled          on" in out \
        and "\nmiss_run" not in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "stats-reset"])
    assert code == 0 and sim.stats[:124] == bytearray(124) and sim.stats[124] == vals["enabled"] & 0xFF \
        and sim.stats[128:176] == bytearray(48), out
    sim.stats[176:180] = bytes(4)                                         # power-up state: lock on, lead 0
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "lock-status"])
    assert code == 0 and "phase lock on, lead 80 us" in out, out            # power-up default
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "lock-lead", "40"])
    assert code == 0 and "lead 40 us" in out and sim.stats[178] == 40, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "stats", "--once"])
    assert code == 0 and "lock             on, lead 40 us" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "lock-off"])
    assert code == 0 and "phase lock off" in out and sim.stats[176] == 1, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "lock-on"])
    assert code == 0 and "phase lock on" in out and sim.stats[176] == 0, out
    # inline forms: set/get lock, lock-lead
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "lock-lead", "96"])
    assert code == 0 and "lock-lead: 40 us -> 96 us  OK" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "lock", "off"])
    assert code == 0 and "lock: on -> off  OK" in out and sim.stats[176] == 1, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "lock", "on"])
    assert code == 0 and "lock: off -> on  OK" in out and sim.stats[176] == 0, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "get", "lock"])
    assert code == 0 and "on, lead 96 us" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "stats", "off"])
    assert code == 0 and "counting off" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "stats-off"])
    assert code == 0 and "off" in out and sim.stats[124] == 0, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "stats-on"])
    assert code == 0 and "counting on" in out and sim.stats[124] == 1, out
    # live loop with a fake clock: one interval, deltas and CSV
    import tempfile, os
    m = ko1_cfg.Mouse(None, 2, 1)
    snaps = [dict.fromkeys(ko1_cfg.STATS_FIELDS, 0), dict(vals)]
    m.stats = lambda: snaps.pop(0) if len(snaps) > 1 else snaps[0]
    ticks = iter([0.0, 1.0, 2.0, 2.0])
    lines = []
    log = os.path.join(tempfile.mkdtemp(), "s.csv")
    tot = ko1_cfg.do_stats(m, 1.5, 1.0, log, out=lines.append, clock=lambda: next(ticks), sleep=lambda s: None)
    assert tot["health_skip"] == 7 and any("skipped 7 " in l for l in lines), lines
    rows = open(log).read().splitlines()
    assert rows[0].startswith("time,dt,ticks") and len(rows) == 2, rows
    assert ko1_cfg.stats_delta({"ticks": 0xFFFFFFFF, "last_bad_status": 1}, {"ticks": 1, "last_bad_status": 5}) \
        == {"ticks": 2, "last_bad_status": 5}


def test_stats_build_reproducible_and_checked():
    import hashlib, json, subprocess, tempfile
    out = os.path.join(ROOT, "out")
    stock = os.path.join(ROOT, "official-firmware", "54H_mouse_Cpurad_App_v01.09.02.05.hex")
    tmp = os.path.join(tempfile.mkdtemp(), "s.hex")
    r = subprocess.run([sys.executable, os.path.join(out, "apply_patch.py"), stock,
                        os.path.join(out, "patch_spec_ABLODSTATS.json"), tmp], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    sums = {l.split()[1]: l.split()[0] for l in open(os.path.join(out, "SHA256SUMS")) if len(l.split()) == 2}
    assert hashlib.sha256(open(tmp, "rb").read()).hexdigest() == sums["patched_ABLODSTATS.hex"]
    r = subprocess.run([sys.executable, os.path.join(out, "stats_patch.py"), "check", stock, tmp],
                       capture_output=True, text=True)
    assert r.returncode == 0 and "RESULT: PASS" in r.stdout, r.stdout[-2000:]
    tmp2 = os.path.join(tempfile.mkdtemp(), "l.hex")
    r = subprocess.run([sys.executable, os.path.join(out, "apply_patch.py"), stock,
                        os.path.join(out, "patch_spec_ABLODLOCK.json"), tmp2], capture_output=True, text=True)
    assert r.returncode == 0 and hashlib.sha256(open(tmp2, "rb").read()).hexdigest() == sums["patched_ABLODLOCK.hex"]
    r = subprocess.run([sys.executable, os.path.join(out, "stats_patch.py"), "check", stock, tmp2],
                       capture_output=True, text=True)
    assert r.returncode == 0 and "lock build" in r.stdout and "RESULT: PASS" in r.stdout, r.stdout[-2000:]
    spec = json.load(open(os.path.join(out, "patch_spec_ABLODSTATS.json")))
    assert spec["stats"]["fields"] == ko1_cfg.STATS_FIELDS[:len(spec["stats"]["fields"])]
    assert 4 * len(ko1_cfg.STATS_FIELDS) <= spec["stats"]["length"] < 4 * len(ko1_cfg.STATS_FIELDS) + 16


def test_cfg_debounce():
    sim, *_ = fresh_sim()
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "debounce-status"])
    assert code != 0 and "debounce build" in out, out                     # stock-like firmware: clean error
    sim.db, sim.db_stock, sim.db_panel = [0, 0, 0, 0], [6, 0, 10, 10], 6  # power-up: build defaults
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "debounce-status"])
    assert code == 0 and "pre       0 ms  default    6 ms" in out \
        and "post      6 ms  default    0 ms" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "debounce-set", "--post", "8", "--relock", "stock"])
    assert code == 0 and sim.db == [0, 9, 0, 255] and "post      8 ms  set" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "debounce-stock"])
    assert code == 0 and sim.db == [255] * 4 and "pre       6 ms  stock" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "debounce-default"])
    assert code == 0 and sim.db == [0] * 4, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "debounce-set", "--pre", "300"])
    assert code != 0 and "0..100" in out, out
    assert ko1_cfg.db_code("stock") == 255 and ko1_cfg.db_code("default") == 0 and ko1_cfg.db_code("5") == 6
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "show"])
    assert code == 0 and "ms (panel setting)" in out and "hyperdrako" in out \
        and "click timing  : pre 0 ms (default), post 6 ms (default)" in out and "{" not in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "hyperfps-status"])
    assert code == 0 and "hyper-fps: off" in out, out
    sim.regs[(1, 0x93)] = 0; sim.regs[(1, 0x8B)] = 1                     # CE off, Hyper on
    sim.pokes = []
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "hyperfps-on"])
    assert code == 0 and sim.db_hf == 1 and "applied now" in out \
        and sim.pokes == [(6, 0x53, 0x02), (6, 0x6D, 0x98), (6, 0x6E, 0x80)], (out, sim.pokes)
    sim.regs[(1, 0x93)] = 1; sim.pokes = []                               # CE on: nothing poked
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "hyperfps-off"])
    assert code == 0 and sim.db_hf == 0 and "CE is on" in out and sim.pokes == [], (out, sim.pokes)
    # frame-rate presets (ABLODDB / ABLODLOCKDB): 14-byte reply, value 0 = stock, else index + 1
    sim.fps_presets = len(ko1_cfg.FPS_PRESETS); sim.regs[(1, 0x93)] = 0; sim.pokes = []
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "fps-set", "16k"])
    i16 = [p[0] for p in ko1_cfg.FPS_PRESETS].index("16k")
    assert code == 0 and sim.db_hf == i16 + 1 and "16k: fixed 16.0k fps" in out and "applied now" in out \
        and sorted(sim.pokes) == sorted([(7, 0x42, 25), (6, 0x53, 2), (6, 0x62, 2), (6, 0x6D, 0x8F), (6, 0x6E, 0x70)]), \
        (out, sim.pokes)
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "show"])
    assert code == 0 and "frame rate    : 16k: fixed 16.0k fps" in out, out
    sim.pokes = []
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "hyperfps-on"])
    assert code == 0 and sim.db_hf == 1 and "20k: fixed 20.0k fps" in out \
        and (6, 0x6D, 0x98) in sim.pokes and (7, 0x42, 0x14) in sim.pokes, (out, sim.pokes)
    sim.pokes = []
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "fps-set", "stock"])
    assert code == 0 and sim.db_hf == 0 and "stock" in out and (6, 0x62, 2) in sim.pokes, (out, sim.pokes)
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "fps-set", "10-20k", "--no-apply"])
    assert code == 0 and "10.0k-20.0k fps, variable" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "fps-set", "33k"])
    assert code != 0 and "fps-list" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "fps-list"])
    assert code == 0 and "4k" in out and "fixed 4.0k fps" in out, out
    # inline forms: set/get fps and debounce
    sim.pokes = []
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "fps", "8-16k"])
    i816 = [p[0] for p in ko1_cfg.FPS_PRESETS].index("8-16k")
    assert code == 0 and sim.db_hf == i816 + 1 and "fps: 10-20k -> 8-16k  OK" in out \
        and (7, 0x42, 25) in sim.pokes and (6, 0x53, 4) in sim.pokes, (out, sim.pokes)
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "get", "fps"])
    assert code == 0 and "8-16k: 8.0k-16.0k fps" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "debounce", "0", "2", "0", "10"])
    assert code == 0 and sim.db == [1, 3, 1, 11] and "relock   10 ms  set" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "debounce-post", "4"])
    assert code == 0 and sim.db == [1, 5, 1, 11], out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "get", "debounce-post"])
    assert code == 0 and "4 ms (set" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "debounce", "default"])
    assert code == 0 and sim.db == [0, 0, 0, 0], out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "debounce", "1", "2"])
    assert code != 0 and "PRE POST PLOCK RELOCK" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "get", "panel-debounce"])
    assert code == 0 and out.strip().isdigit(), out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "ce", "on"])
    assert code == 0 and "competition:" in out and "-> on  OK" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "get", "ce"])
    assert code == 0 and out.strip() == "on", out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "ce", "off"])
    assert code == 0 and "-> off  OK" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "polling", "1000", "2000"])
    assert code != 0 and "takes one value" in out, out
    # fine debounce (0.1 ms steps, frame-rate builds)
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "debounce", "0", "2.3", "0", "9.9"])
    assert code == 0 and sim.db == [1, 122, 1, 191] and "post    2.3 ms  set" in out \
        and "relock  9.9 ms  set" in out, (out, sim.db)
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "debounce-post", "1700us"])
    assert code == 0 and sim.db[1] == 117 and "1.7 ms" in out, (out, sim.db)
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "show"])
    assert code == 0 and "click timing  : pre 0 ms, post 1.7 ms, plock 0 ms, relock 9.9 ms" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "get", "debounce-relock"])
    assert code == 0 and "9.9 ms (set" in out, out
    assert ko1_cfg.db_code("17.4") == 18 and ko1_cfg.db_code("1.1") == 111 and ko1_cfg.db_code("16.9") == 254
    assert ko1_cfg.db_code("0.1") == 2 and ko1_cfg.db_code("500us") == 2 and ko1_cfg.code_us(102) == 1000
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "debounce-pre", "0.1"])
    assert code == 0 and sim.db[0] == 2 and "raised to 1 ms" in out, (out, sim.db)
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "debounce-pre", "0"])
    assert code == 0 and sim.db[0] == 1, out
    sim.db_fine = False                                                   # whole-ms build: 0.1 ms refused
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "debounce-post", "2.5"])
    assert code != 0 and "whole ms only" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "debounce-post", "3"])
    assert code == 0 and sim.db[1] == 4, out
    sim.db_fine = True
    sim.fps_presets = None                                                # on/off-only build: presets refused
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "fps-set", "16k"])
    assert code != 0 and "only has hyper-fps on/off" in out, out


def test_cfg_speed_click():
    sim, *_ = fresh_sim()
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "speed-click", "on"])
    assert code == 0 and sim.speed_click == (1, 1) and "speed-click: off -> on  OK" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "speed-click", "on", "off"])
    assert code == 0 and sim.speed_click == (1, 0) and "-> on off  OK" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "get", "speed-click"])
    assert code == 0 and out.strip() == "on off", out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "show"])
    assert code == 0 and "speed click   : slot 1 on, slot 2 off" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "speed-click", "off"])
    assert code == 0 and sim.speed_click == (0, 0), out


def test_cfg_resets():
    sim, *_ = fresh_sim()
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "reset-settings", "--yes"])
    assert code == 0 and "factory reset sent" in out and sim.resets == [bytes([2, 0, 0x00, 0xC0, 0x01])], (out, sim.resets)
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "reset-profile", "2", "--yes"])
    assert code == 0 and sim.resets[-1] == bytes([1, 0, 0x0D, 2, 0]), (out, sim.resets)
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "reset-profile", "9", "--yes"])
    assert code != 0 and "profile must be" in out, out
    import builtins
    real = builtins.input
    builtins.input = lambda prompt="": "no"
    try:
        n0 = len(sim.resets)
        code, out = run(ko1_cfg.main, ["--backend", "hidapi", "reset-settings"])
        assert code != 0 and "cancelled" in out and len(sim.resets) == n0, out
    finally:
        builtins.input = real


def test_debounce_builds_reproducible_and_checked():
    import hashlib, json, subprocess, tempfile
    out = os.path.join(ROOT, "out")
    stock = os.path.join(ROOT, "official-firmware", "54H_mouse_Cpurad_App_v01.09.02.05.hex")
    sums = {l.split()[1]: l.split()[0] for l in open(os.path.join(out, "SHA256SUMS")) if len(l.split()) == 2}
    for prof in ("ABLODDB", "ABLODLOCKDB", "ABLODSTATSDB"):
        tmp = os.path.join(tempfile.mkdtemp(), prof + ".hex")
        r = subprocess.run([sys.executable, os.path.join(out, "apply_patch.py"), stock,
                            os.path.join(out, f"patch_spec_{prof}.json"), tmp], capture_output=True, text=True)
        assert r.returncode == 0 and hashlib.sha256(open(tmp, "rb").read()).hexdigest() == sums[f"patched_{prof}.hex"]
        assert json.load(open(os.path.join(out, f"patch_spec_{prof}.json")))["debounce"]["defaults"]["pre"] == 0
    r = subprocess.run([sys.executable, os.path.join(out, "debounce_patch.py"), "check", stock, tmp],
                       capture_output=True, text=True)
    assert r.returncode == 0 and "RESULT: PASS" in r.stdout, r.stdout[-2000:]
    import importlib.util
    spec = importlib.util.spec_from_file_location("debounce_patch", os.path.join(out, "debounce_patch.py"))
    dp = importlib.util.module_from_spec(spec); spec.loader.exec_module(dp)
    # the configurator's preset table is the firmware's
    assert ko1_cfg.FPS_PRESETS == dp.FPS_PRESETS and ko1_cfg.FPS_FIELDS == dp.FPS_FIELDS \
        and ko1_cfg.FPS_STOCK == dp.FPS_STOCK
    assert all(ko1_cfg.fps_values(i) == dp.fps_values(i) for i in range(len(dp.FPS_PRESETS)))
    # the configurator's fine-debounce codes are the firmware's
    assert all(ko1_cfg.code_us(b) == dp.code_us(b) for b in range(256))
    assert all(ko1_cfg.db_code(str(t / 10)) == dp.us_code(t * 100) for t in range(0, 1001))
    # the model: eager press, chatter and release bounce filtered by post, double clicks kept
    for name, (edges, clicks) in dp.traces().items():
        ev = dp.model(edges, 0, 5, 10, 10)
        assert sum(1 for _, k in ev if k == "down") == clicks, (name, ev)
        assert ev[0][0] == sorted(edges)[0][0], (name, ev)


def test_link_stats():
    import ko1_link
    T = 0.0005
    ev, t = [], 0.0
    for i in range(2000):                      # steady 2 kHz with three faults
        if i == 500:
            t += T                             # one missed tick -> 1 ms gap
        if i == 900:                           # retried packet: 1.6 periods late, next one 0.4 later
            t += 1.6 * T; ev.append((t, 1, 1)); t += 0.4 * T; ev.append((t, 1, 1)); continue
        t += T
        ev.append((t, 1, 1))
    ev.append((t + 0.04, 1, 1))                # 40 ms hole while moving: a stall
    ev.append((t + 1.0, 1, 1))                 # long pause: ignored
    st = ko1_link.link_stats(ev, T)
    assert st["stalls"] == 1 and 39 < st["stall_max_ms"] < 41, st
    assert "STALLS" in ko1_link.format_stats(st)
    assert st["missed"] == 1 and st["late"] == 2 and st["early"] == 1, st
    assert abs(st["p50_us"] - 500) < 1 and 0 < st["miss_rate"] < 0.001, st
    assert "missed" in ko1_link.format_stats(st)
    assert ko1_link.link_stats([(0, 0, 0), (0.0005, 0, 0)], T)["intervals"] == 0


def test_cfg_poke_script():
    sim, *_ = fresh_sim()
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "poke-script", "copy2", "--pages", "0C,18"])
    assert code == 0, out
    assert (0x0C, 0x4D, 0x02) in sim.pokes and (0x18, 0x63, 0xFF) in sim.pokes, sim.pokes
    assert all(p in (0x0C, 0x18) for p, _, _ in sim.pokes) and (0x18, 0x7A) not in [(p, r) for p, r, _ in sim.pokes]
    n = len(sim.pokes)
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "poke-script", "B", "--dry-run"])
    assert code == 0 and len(sim.pokes) == n and "0x0C:0x4D <- 0x90" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "poke-script", "X"])
    assert code != 0


def test_cfg_poke_peek_watch():
    sim, *_ = fresh_sim()
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "poke", "0x0C", "0x4E", "0x08"])
    assert code == 0 and sim.pokes == [(0x0C, 0x4E, 0x08)], out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "lod-poke", "37"])
    assert code == 0 and sim.pokes[-1] == (0x18, 0x7A, 37), out
    sim.sensor = {0x0B: 0x42}
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "peek", "0x0B"])
    assert code == 0 and "= 0x42" in out and sim.peek_sel == 7, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "watch", "--count", "3"])
    assert code == 0 and out.count("SQUAL=") == 3, out
    class K:
        seq = iter(["", "2", ""])
        def get(self): return next(self.seq, None)
        def close(self): pass
    dev, _ = ko1_cfg.open_device("wired")
    mm = ko1_cfg.Mouse(ko1_cfg.Link(dev, 0, False), 0, None)
    sim.sensor = {0x07: 120, 0x0B: 0x08, 0x0C: 0x07}
    lines = []
    ko1_cfg.do_watch(mm, [0x07, 0x0B, 0x0C], 0, count=3, out=lines.append, keys=K())
    assert "---- step 2 ----" in lines and "Shutter= 1800" in lines[-1] and "[2]" in lines[-1], lines
    sim.stock_lod_gate = True
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "poke", "0x0C", "0x4E", "0x08"])
    assert code != 0 and "research build" in out, out


def test_setdown_math():
    samples = [(0.00, False), (0.01, True), (0.02, True), (0.03, False), (0.04, False),
               (0.05, True), (0.06, False), (0.07, False)]
    moves = [0.005, 0.0335, 0.20]
    ev = ko1_cfg.setdown_events(samples, moves)
    assert len(ev) == 2 and abs(ev[0][1] - 0.0035) < 1e-9 and abs(ev[1][1] - 0.14) < 1e-9 and abs(ev[0][2] - 0.02) < 1e-9, ev


def test_setdown_runs_with_fake_cursor():
    sim, *_ = fresh_sim()
    dev, _ = ko1_cfg.open_device("wired")
    mm = ko1_cfg.Mouse(ko1_cfg.Link(dev, 0, False), 0, None)
    t = [0.0]
    def clock():
        t[0] += 0.001; return t[0]
    lines = []
    ko1_cfg.do_setdown(mm, 0.05, out=lines.append, cursor=lambda: (0, 0), clock=clock)
    assert any("polled" in l for l in lines) and sim.peek_sel == 7, lines


def test_gap_stats():
    st = ko1_cfg.gap_stats([0.01, 0.02, 0.10, 0.11, 0.50], 0.0, 0.60)
    assert st["count"] == 3 and abs(st["lost"] - (0.08 + 0.39 + 0.10)) < 1e-9, st
    lines = []
    t = [0.0]
    def clock():
        t[0] += 0.001; return t[0]
    ko1_cfg.do_gaps(0.2, out=lines.append, cursor=lambda: (0, 0), clock=clock)
    assert "stalls" in lines[1], lines


def test_lod_mm_mapping():
    assert ko1_cfg.lod_mm_to_code(1.0) == 0x85 and ko1_cfg.lod_mm_to_code(2.0) == 0x8F
    assert ko1_cfg.lod_mm_to_code(1.5) == 0x8A and ko1_cfg.lod_mm_to_code(0.7) == 0x87
    assert ko1_cfg.lod_code_to_mm(0x89) == 1.4 and ko1_cfg.lod_code_to_mm(0x59) == 0.7
    assert ko1_cfg.lod_code_to_mm(0xFF) == 13.2 and ko1_cfg.lod_code_to_mm(2) == 2.0
    for bad in (1.2, 0.3, 20):
        try:
            ko1_cfg.lod_mm_to_code(bad); raise AssertionError(bad)
        except ko1_cfg.CfgError:
            pass
    sim, *_ = fresh_sim()
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "lod-mm", "1.5"])
    assert code == 0 and sim.regs[(1, 0x88)] == 0x8A and "OK" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "get", "lod-mm"])
    assert "1.5 mm" in out, out


def test_lod_patch_emulation():
    try:
        import unicorn, capstone  # noqa: F401
    except ImportError:
        print("  (skipped: unicorn/capstone not installed)")
        return
    import lod_patch, verify_patch
    for prof in ("LOD", "ABLOD"):
        out = os.path.join(_TMP, f"patched_{prof}.hex")
        spec = os.path.join(ROOT, "out", f"patch_spec_{prof}.json")
        sys.argv = ["apply_patch", STOCK, spec, out]
        with contextlib.redirect_stdout(io.StringIO()):
            apply_patch.main()
        code, txt = run(lambda a: (setattr(sys, "argv", ["v"] + a), verify_patch.main()), [STOCK, out, spec])
        assert code == 0 and "RESULT: PASS" in txt, txt
        code, txt = run(lod_patch.main, ["check", STOCK, out])
        assert code == 0 and "RESULT: PASS" in txt, txt
        code, txt = run(lod_patch.main, ["check", STOCK, STOCK])      # stock must FAIL the raw model
        assert code != 0, txt
    sys.argv = _argv


def test_missing_backend_gives_clean_error():
    sys.modules["hid"] = None            # import hid -> ImportError
    ko1_hid._HidapiBackend._mod = None
    ko1_hid.set_backend("hidapi")
    code, out = run(ko1_flash.main, ["list"])
    assert code != 0 and "pip install hidapi" in out, out


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("PASS", name)
            except Exception as e:           # noqa: BLE001
                failed += 1
                print("FAIL", name, "->", repr(e))
    sys.exit(1 if failed else 0)
