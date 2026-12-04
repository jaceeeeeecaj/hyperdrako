#!/usr/bin/env python3
"""Hardware-free tests: run `python tests/test_ko1.py` (or pytest) from the repo root.

They drive the real ko1_flash / ko1_cfg code through the hidapi backend against the
simulated mouse in fake_hid.py (Windows/macOS-style behaviour), and check the Linux
hidraw ioctl numbers did not change in the refactor.
"""
import contextlib
import csv
import io
import struct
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

# an image that differs from stock (the flasher's round trips): stock with a few bytes of its sensor script changed
sys.path.insert(0, os.path.join(ROOT, "out"))
_TMP = tempfile.mkdtemp(prefix="ko1test_")
PATCHED = os.path.join(_TMP, "patched.hex")
_b, _img = ko1_flash.load_hex(STOCK)
_img = bytearray(_img); _img[0x1F000:0x1F004] = bytes(x ^ 0x5A for x in _img[0x1F000:0x1F004])
ko1_flash.write_hex(PATCHED, _b, bytes(_img))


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


def test_whole_dump_holds_the_code_behind_the_stock_image():
    """A patched image runs past the stock length; `dump --whole` (ko1 install's backup) has all of it, a plain --like dump does not; the stock image stays as it was."""
    sim, base, img = fresh_sim()
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "a.hex")
        sim.flash[:] = sim.flash[:] + bytearray(b"\xff" * max(0, len(img) + 0x4000 - len(sim.flash)))
        code, out = run(ko1_flash.main, ["--yes", "dump", "--whole", "--like", STOCK, "-o", p])
        assert code == 0 and ko1_flash.load_hex(p) == (base, img), out
        more = bytes(range(1, 200)) * 9
        sim.flash[len(img):len(img) + len(more)] = more
        code, out = run(ko1_flash.main, ["--yes", "dump", "--whole", "--like", STOCK, "-o", p])
        b, got = ko1_flash.load_hex(p)
        assert code == 0 and b == base and bytes(got[:len(img) + len(more)]) == bytes(img) + more and bytes(got[len(img) + len(more):]).strip(b"\xff") == b"", out
        code, out = run(ko1_flash.main, ["--yes", "dump", "--like", STOCK, "-o", p])
        assert len(ko1_flash.load_hex(p)[1]) == len(img)
        real = ko1_flash.Link.read32 if hasattr(ko1_flash, "Link") else None
        if real:                                           # the device refuses what is behind the image: the old backup, with a warning
            def read32(self, addr):
                if addr >= base + len(img) + 32:
                    raise RuntimeError("refused")
                return real(self, addr)
            ko1_flash.Link.read32 = read32
            try:
                code, out = run(ko1_flash.main, ["--yes", "dump", "--whole", "--like", STOCK, "-o", p])
            finally:
                ko1_flash.Link.read32 = real
            assert code == 0 and "WARNING" in out and len(ko1_flash.load_hex(p)[1]) == len(img), out


RX_APP = os.path.join(ROOT, "official-firmware", "54H_dongle_Cpuapp_App_v01.09.02.05.hex")
RX_RAD = os.path.join(ROOT, "official-firmware", "54H_dongle_Cpurad_App_v01.09.02.05.hex")
RXCAN_APP = os.path.join(_TMP, "patched_RXCANARY_APP.hex")
RXCAN_RAD = os.path.join(_TMP, "patched_RXCANARY_RAD.hex")
import apply_patch                   # noqa: E402
_argv = sys.argv
for _stock, _prof, _out in ((RX_APP, "RXCANARY_APP", RXCAN_APP), (RX_RAD, "RXCANARY_RAD", RXCAN_RAD)):
    sys.argv = ["apply_patch", _stock, os.path.join(ROOT, "out", f"patch_spec_{_prof}.json"), _out]
    with contextlib.redirect_stdout(io.StringIO()):
        apply_patch.main()
sys.argv = _argv


def fresh_rx_sim():
    abase, aimg = ko1_flash.load_hex(RX_APP)
    rbase, rimg = ko1_flash.load_hex(RX_RAD)
    sim = fake_hid.SimMouse(abase, aimg, fake_hid.RX_PID, fake_hid.RX_BL_PID,
                            regions={0: (abase, aimg), 1: (rbase, rimg)})
    fake_hid.install(sim)
    ko1_hid._HidapiBackend._mod = None
    ko1_hid.set_backend("hidapi")
    return sim


def panel_packets(path, target):
    """Line-by-line port of the CRDRAKO panel's hex reader ($he) and packet builder (bse) in
    index-fc0939af.js, plus programByDataParams' target byte: the packets the panel would send."""
    text = open(path, newline="").read()
    uppers, data, addrs = [], "", []
    d, u, p = "", 0, 0
    for S in text.replace("\n", "").split("\r"):
        if S[7:9] == "04":
            uppers.append(int(S[9:13], 16))
        else:
            f = int(S[3:7] or "0", 16)
            if f == 0:
                u, d = 0, S
            if u == 0:
                u, d = f, S
            else:
                g = f - u
                if g != 16:
                    data += "00" * max(0, g - p)
                elif d[1:3] != "10":
                    data += "00" * (16 - int(d[1:3], 16))
                u, d = f, S
        if S[:1] == ":":
            if S[1:9] == "00000001":
                break
            if S[8:9] in ("0", "1"):
                data += S[9:len(S) - 2]
                p = (len(S) - 11) // 2
                addrs.append(int(S[3:7], 16))
    v = bytes.fromhex(data)
    start = addrs[0] + (uppers[0] << 16)
    k = (len(v) + 15) // 16
    m = [16] * (k - 1) + [len(v) % 16 or 16]
    y = [start + 16 * i for i in range(k)]
    out, c, di = [], 0, 0
    npk = (len(m) + 1) // 2
    for f in range(npk):
        if len(m) % 2 == 0 or f < npk - 1:
            o = m[2 * f] + m[2 * f + 1]
            addr = y[di]
            di += o // 16 if o % 16 == 0 else 2
        else:
            o = m[-1]
            addr = y[di]
        pk = bytearray(64)
        pk[2], pk[3], pk[4], pk[5], pk[6] = target, o + 5, 0xB0, 2, o
        pk[7:11] = addr.to_bytes(4, "big")
        chunk = v[c:c + o]
        pk[11:11 + len(chunk)] = chunk
        c += o
        for i in range(11, 64):
            pk[i] ^= 0x55
        out.append(bytes(pk))
    return out


def test_program_packets_match_the_panel():
    for path, target in ((STOCK, 0), (RX_APP, 0), (RX_RAD, 1), (RXCAN_APP, 0), (RXCAN_RAD, 1)):
        base, img = ko1_flash.load_hex(path)
        ours = [p for _, _, p in ko1_flash.build_program_packets(base, img, target)]
        assert ours == panel_packets(path, target), path


def test_receiver_canaries_reproducible():
    import hashlib, json
    sums = {l.split()[1]: l.split()[0] for l in open(os.path.join(ROOT, "out", "SHA256SUMS")) if len(l.split()) == 2}
    for stock, path, prof in ((RX_APP, RXCAN_APP, "RXCANARY_APP"), (RX_RAD, RXCAN_RAD, "RXCANARY_RAD")):
        assert hashlib.sha256(open(path, "rb").read()).hexdigest() == sums[f"patched_{prof}.hex"], prof
        (b0, a), (b1, b) = ko1_flash.load_hex(stock), ko1_flash.load_hex(path)
        diff = [b0 + i for i in range(len(a)) if a[i] != b[i]]
        spec = json.load(open(os.path.join(ROOT, "out", f"patch_spec_{prof}.json")))
        assert b0 == b1 and len(a) == len(b) and diff == [int(spec["edits"][0]["address"], 16)], (prof, diff)
        assert b[diff[0] - b0] == 0x46 and spec["stock_sha256"] == hashlib.sha256(open(stock, "rb").read()).hexdigest()
    try:
        import capstone  # noqa: F401
    except ImportError:
        print("  (find_canary re-derivation skipped: capstone not installed)")
        return
    sys.path.insert(0, os.path.join(ROOT, "work"))
    cwd = os.getcwd()
    os.chdir(ROOT)
    try:
        import find_canary
        for stock, prof in ((RX_APP, "RXCANARY_APP"), (RX_RAD, "RXCANARY_RAD")):
            _, _, cands = find_canary.candidates(stock)
            addr = next(a for a, ok, *_ in cands if ok) + 1
            spec = json.load(open(os.path.join(ROOT, "out", f"patch_spec_{prof}.json")))
            assert addr == int(spec["edits"][0]["address"], 16), (prof, hex(addr))
    finally:
        os.chdir(cwd)


def test_receiver_dump_flash_verify_roundtrip():
    sim = fresh_rx_sim()
    code, out = run(ko1_flash.main, ["--device", "receiver", "info"])
    assert code == 0 and "firmware app" in out and "1.9.2.5" in out and "1.9.2.6" in out, out
    with tempfile.TemporaryDirectory() as d:
        stem = os.path.join(d, "backup")
        code, out = run(ko1_flash.main, ["--device", "receiver", "--yes", "dump", "-o", stem,
                                         "--like", RX_APP, "--like", RX_RAD])
        assert code == 0 and sim.mode == "app" and sim.exits == [1], out
        assert open(stem + "_app.hex", "rb").read() == open(RX_APP, "rb").read(), "Cpuapp backup != stock file"
        assert open(stem + "_rad.hex", "rb").read() == open(RX_RAD, "rb").read(), "Cpurad backup != stock file"

    code, out = run(ko1_flash.main, ["--device", "receiver", "--yes", "flash", RXCAN_RAD, RXCAN_APP])
    assert code == 0 and sim.mode == "app", out
    assert sim.erased == [0, 1] and sim.exits == [1, 1], (sim.erased, sim.exits)       # panel order, one exit
    for t, path in ((0, RXCAN_APP), (1, RXCAN_RAD)):
        base, img = ko1_flash.load_hex(path)
        assert sim.regions[t][0] == base and bytes(sim.regions[t][1]) == img, path
    assert "[app] verify OK" in out and "[rad] verify OK" in out and "running firmware rad" in out, out

    code, out = run(ko1_flash.main, ["--device", "receiver", "--yes", "verify", RXCAN_APP, RXCAN_RAD])
    assert code == 0 and out.count("device flash matches") == 2, out
    code, out = run(ko1_flash.main, ["--device", "receiver", "--yes", "verify", RX_APP])
    assert code != 0 and "verify mismatch at 0x0e03b2a0" in out, out             # the canary byte's 32-byte block
    run(ko1_flash.main, ["--device", "receiver", "exit-bl"])
    assert sim.mode == "app"


def test_receiver_flash_guards():
    sim = fresh_rx_sim()
    code, out = run(ko1_flash.main, ["--device", "receiver", "--yes", "flash", RXCAN_APP])
    assert code != 0 and "both receiver images" in out and sim.erased == [], out
    code, out = run(ko1_flash.main, ["--device", "receiver", "--yes", "flash", STOCK])
    assert code != 0 and "not where either receiver image starts" in out and sim.erased == [], out
    code, out = run(ko1_flash.main, ["--device", "receiver", "--yes", "flash", RX_APP, RX_APP])
    assert code != 0 and "two images" in out, out
    code, out = run(ko1_flash.main, ["--device", "receiver", "flash", RX_APP, RX_RAD, "--dry-run"])
    assert code == 0 and "dry run: nothing sent" in out and sim.mode == "app" and sim.erased == [], out
    assert "first packet (app): 00 00 00 25 b0 02 20" in out and "first packet (rad): 00 00 01 25 b0 02 20" in out, out
    code, out = run(ko1_flash.main, ["--device", "receiver", "--yes", "flash", RXCAN_RAD, "--single"])
    assert code == 0 and sim.erased == [1] and sim.exits == [1], (out, sim.erased)
    base, img = ko1_flash.load_hex(RX_APP)
    assert bytes(sim.regions[0][1]) == img, "--single rad must not touch the Cpuapp image"


def test_ko1_patch_and_fetch_receiver():
    import hashlib, urllib.request
    import ko1
    sums = {l.split()[1]: l.split()[0] for l in open(os.path.join(ROOT, "out", "SHA256SUMS")) if len(l.split()) == 2}
    cwd = os.getcwd()
    with tempfile.TemporaryDirectory() as d:
        os.chdir(d)
        try:
            code, out = run(ko1.main, ["patch", "RXCANARY", RX_RAD, RX_APP])
            assert code == 0 and out.count("byte diff OK: 1 byte(s)") == 2, out
            for name in ("patched_RXCANARY_APP.hex", "patched_RXCANARY_RAD.hex"):
                assert hashlib.sha256(open(name, "rb").read()).hexdigest() == sums[name], name
            code, out = run(ko1.main, ["patch", "RXCANARY", RX_APP])
            assert code != 0 and "CPUAPP.hex CPURAD.hex" in out, out
            code, out = run(ko1.main, ["patch", "RXCANARY", RX_APP, STOCK])
            assert code != 0 and "Cpuapp and Cpurad stock hex" in out, out
            real = urllib.request.urlopen
            served = []

            class Resp(io.BytesIO):
                def __enter__(self): return self
                def __exit__(self, *a): return False

            def fake(url, timeout=None):
                served.append(url)
                return Resp(open(os.path.join(ROOT, "official-firmware", url.rsplit("/", 1)[1]), "rb").read())
            urllib.request.urlopen = fake
            try:
                code, out = run(ko1.main, ["fetch", "--receiver", "-o", "fw"])
            finally:
                urllib.request.urlopen = real
            assert code == 0 and out.count("SHA-256 OK") == 2, out
            assert all(u.startswith("https://panel.crdrako.com/Config/fwfiles/TD013/54H_dongle_") for u in served)
            assert open(os.path.join("fw", os.path.basename(RX_RAD)), "rb").read() == open(RX_RAD, "rb").read()
        finally:
            os.chdir(cwd)


def test_rxscreen_build_reproducible_and_checked():
    import hashlib, subprocess
    try:
        import unicorn, capstone, keystone  # noqa: F401
    except ImportError:
        print("  (skipped: unicorn/capstone/keystone not installed; ./ko1 setup)")
        return
    out = os.path.join(ROOT, "out")
    sums = {l.split()[1]: l.split()[0] for l in open(os.path.join(out, "SHA256SUMS")) if len(l.split()) == 2}
    d = tempfile.mkdtemp()
    spec = os.path.join(d, "spec.json")
    r = subprocess.run([sys.executable, os.path.join(out, "rx_screen_patch.py"), "spec", RX_APP, "-o", spec],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert open(spec, "rb").read() == open(os.path.join(out, "patch_spec_RXSCREEN_APP.json"), "rb").read(), \
        "spec regenerated from stock differs from the published one"
    hexout = os.path.join(d, "p.hex")
    r = subprocess.run([sys.executable, os.path.join(out, "apply_patch.py"), RX_APP, spec, hexout],
                       capture_output=True, text=True)
    assert r.returncode == 0 and hashlib.sha256(open(hexout, "rb").read()).hexdigest() == sums["patched_RXSCREEN_APP.hex"]
    r = subprocess.run([sys.executable, os.path.join(out, "rx_screen_patch.py"), "check", RX_APP, hexout],
                       capture_output=True, text=True)
    assert r.returncode == 0 and "RESULT: PASS" in r.stdout, r.stdout[-3000:]
    r = subprocess.run([sys.executable, os.path.join(out, "rx_screen_patch.py"), "check", RX_APP, RX_APP],
                       capture_output=True, text=True)
    assert r.returncode != 0, "the stock image must fail the screen-patch check"


def test_rx_verify_patch_passes_builds_and_fails_tampering():
    import subprocess
    try:
        import unicorn, capstone  # noqa: F401
    except ImportError:
        print("  (skipped: unicorn/capstone not installed; ./ko1 setup)")
        return
    out = os.path.join(ROOT, "out")
    script = os.path.join(out, "rx_verify_patch.py")
    rad = os.path.join(ROOT, "official-firmware", "54H_dongle_Cpurad_App_v01.09.02.05.hex")

    def verify(stock, patched, name):
        r = subprocess.run([sys.executable, script, stock, patched, os.path.join(out, f"patch_spec_{name}.json"),
                            "--boot-steps", "20000"], capture_output=True, text=True)
        return r.returncode, r.stdout
    for stock, name in ((RX_APP, "RXCANARY_APP"), (rad, "RXCANARY_RAD"), (RX_APP, "RXSCREEN_APP")):
        code, text = verify(stock, os.path.join(out, f"patched_{name}.hex"), name)
        assert code == 0 and "RESULT: PASS" in text, name + "\n" + text[-2500:]
    # stock passed off as the patched file fails
    code, text = verify(RX_APP, RX_APP, "RXSCREEN_APP")
    assert code != 0 and "[FAIL] G1 byte: every edit has the spec's new_bytes" in text, text[-2500:]
    # a hand-tampered copy fails: flip one byte outside the spec, re-checksummed so only the verifier can notice
    d = tempfile.mkdtemp()
    lines = open(os.path.join(out, "patched_RXSCREEN_APP.hex"), "rb").read().split(b"\r\n")
    for i, ln in enumerate(lines):
        if ln.startswith(b":10") and i > 40:
            raw = bytearray(bytes.fromhex(ln[1:].decode()))
            raw[4] ^= 0x01
            raw[-1] = (-sum(raw[:-1])) & 0xFF
            lines[i] = b":" + raw.hex().upper().encode()
            break
    bad = os.path.join(d, "tampered.hex")
    open(bad, "wb").write(b"\r\n".join(lines))
    code, text = verify(RX_APP, bad, "RXSCREEN_APP")
    assert code != 0 and "[FAIL] G1 byte" in text, text[-2500:]


def test_rx_layout_builds_reproducible_and_checked():
    import hashlib, subprocess
    try:
        import unicorn, capstone, keystone  # noqa: F401
    except ImportError:
        print("  (skipped: unicorn/capstone/keystone not installed; ./ko1 setup)")
        return
    out = os.path.join(ROOT, "out")
    sums = {l.split()[1]: l.split()[0] for l in open(os.path.join(out, "SHA256SUMS")) if len(l.split()) == 2}
    d = tempfile.mkdtemp()

    def run_(*a):
        return subprocess.run([sys.executable, *a], capture_output=True, text=True)
    for tool, stock, name, hexname in (("rx_layout_patch.py", RX_APP, "RXLAYOUT_APP", "patched_RXLAYOUT_APP.hex"),):
        spec = os.path.join(d, name + ".json")
        r = run_(os.path.join(out, tool), "spec", stock, "-o", spec)
        assert r.returncode == 0, r.stdout + r.stderr
        assert open(spec, "rb").read() == open(os.path.join(out, f"patch_spec_{name}.json"), "rb").read()
        hexout = os.path.join(d, hexname)
        r = run_(os.path.join(out, "apply_patch.py"), stock, spec, hexout)
        assert r.returncode == 0 and hashlib.sha256(open(hexout, "rb").read()).hexdigest() == sums[hexname]
        r = run_(os.path.join(out, tool), "check", stock, hexout)
        assert r.returncode == 0 and "RESULT: PASS" in r.stdout, r.stdout[-3000:]
        r = run_(os.path.join(out, tool), "check", stock, stock)
        assert r.returncode != 0, tool + " must fail on the stock image"
    # and the receiver build passes the receiver verifier
    r = run_(os.path.join(out, "rx_verify_patch.py"), RX_APP, os.path.join(d, "patched_RXLAYOUT_APP.hex"),
             os.path.join(out, "patch_spec_RXLAYOUT_APP.json"), "--boot-steps", "20000")
    assert r.returncode == 0, r.stdout[-3000:]


def test_battery_replay_level_steps():
    """work/scenarios/battery_replay.py: the real battery thread on a scripted ADC series (stability task, stage 2)."""
    try:
        import unicorn  # noqa: F401
    except ImportError:
        print("  (skipped: unicorn not installed; ./ko1 setup)")
        return
    sys.path.insert(0, os.path.join(ROOT, "work", "scenarios"))
    import battery_replay as br
    raws = [3500] * 60 + list(range(3500, 3380, -1))
    res = br.run_series(STOCK, raws, [0] * len(raws))
    levels = [r[1] for r in res]
    steps = [(a, b) for a, b in zip(levels[20:], levels[21:]) if a != b]
    assert levels[-1] < 90 and all(b == a - 1 for a, b in steps), steps      # discharging: one % at a time, never up
    # every % step sends exactly one battery report (id 3) and nothing else
    assert all(r[2] == [3] for a, b, r in zip(levels[20:], levels[21:], res[21:]) if a != b)
    assert all(r[2] == [] for a, b, r in zip(levels[20:], levels[21:], res[21:]) if a == b)


def test_emu_harness_and_report_race():
    """out/emu_harness.py selftest; the H7 finding (stability task) as a regression: a second report call inside the
    3-instruction window after the ring index becomes 8 writes past the ring; at index 6 nothing does."""
    try:
        import unicorn  # noqa: F401
    except ImportError:
        print("  (skipped: unicorn not installed; ./ko1 setup)")
        return
    sys.path.insert(0, os.path.join(ROOT, "work", "scenarios"))
    import emu_harness
    emu_harness.selftest()
    import report_race as rr
    for idx, want in ((7, ["0xe06e6a8", "0xe06e6aa", "0xe06e6ac"]), (6, [])):
        hits = []
        for at, nth in rr.positions(STOCK, 1, idx, 3):
            _, _, w, cut = rr.outcome(STOCK, 1, idx, 3, 9, at, nth)
            if cut and w:
                hits.append(hex(at))
        assert hits == want, (idx, hits)


    # the diagnostic builds (SYNC, LAT, PINLOG, RADIOLOG) are kept as files with their SHA256SUMS entries but are not re-checked here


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
    assert code == 0 and "dpi                : " in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "dpi", "800", "1600", "6400x3200"])
    assert code == 0 and sim.stages == [(800, 800), (1600, 1600), (6400, 3200)], out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "polling", "2000"])
    assert code == 0, out
    assert sim.regs[(1, 0x80)] == ko1_cfg.POLL_CODE[2000], sim.regs


def test_cfg_options_and_show_names():
    sim, *_ = fresh_sim()
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "options"])
    assert code == 0 and "polling" in out and "speed-click" in out and "set-down-smoothing" not in out and "debounce-post" not in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "options", "angle-snap"])
    assert code == 0 and "on off" in out and "ko1 cfg set angle-snap VALUE" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "polling"])           # no value: shows the options
    assert code == 0 and "125 250 500" in out and "polling" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "options", "nope"])
    assert code != 0 and "options" in out, out
    # every row `show` prints is a name `get` accepts
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "show"])
    assert code == 0, out
    names = [l.split(":")[0].strip() for l in out.splitlines() if l.startswith("  ") and " : " in l]
    assert "polling" in names and "speed-click" in names and "panel-debounce" in names, names
    for n in names:
        code, o = run(ko1_cfg.main, ["--backend", "hidapi", "get", n])
        assert code == 0 or "unknown" not in o, (n, o)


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
    assert code != 0 and "rejected" in out and "source build" in out and "asleep" not in out, out


def test_cfg_speed_click():
    sim, *_ = fresh_sim()
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "speed-click", "on"])
    assert code == 0 and sim.speed_click == (1, 1) and "speed-click: off -> on  OK" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "speed-click", "on", "off"])
    assert code == 0 and sim.speed_click == (1, 0) and "-> on off  OK" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "get", "speed-click"])
    assert code == 0 and out.strip() == "on off", out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "show"])
    assert code == 0 and "speed-click        : slot 1 on, slot 2 off" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "speed-click", "off"])
    assert code == 0 and sim.speed_click == (0, 0), out


def test_cfg_schema_and_presets(tmp_path, monkeypatch):
    import json
    monkeypatch.setenv("KO1_PRESETS", str(tmp_path))
    # the registry: every name unique, every readable one accepted by `get` somewhere, hash stable
    sc = ko1_cfg.schema()
    names = [r["name"] for r in sc["settings"]]
    assert len(names) == len(set(names)) and sc["schema_version"] == 1 and sc == ko1_cfg.schema()
    code, out = run(ko1_cfg.main, ["schema", "--json"])
    assert code == 0 and json.loads(out) == sc, out
    sim, *_ = fresh_sim()
    for a in (["set", "polling", "1000"], ["set", "speed-click", "on"], ["set", "angle-snap", "on"]):
        assert run(ko1_cfg.main, ["--backend", "hidapi"] + a)[0] == 0, a
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "preset", "save", "mine"])
    assert code == 0 and (tmp_path / "mine.json").exists(), out
    d = json.loads((tmp_path / "mine.json").read_text())
    s = d["settings"]
    assert d["ko1_preset"] == 1 and d["name"] == "mine" and d["schema"] == sc["hash"], d
    assert s["polling"] == 1000 and s["speed-click"] == [True, True] and s["angle-snap"] is True, s
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "preset", "list"])
    assert code == 0 and "mine" in out, out
    # change things, then load the preset back: only the differing settings are written
    for a in (["set", "polling", "2000"], ["set", "speed-click", "off"], ["set", "angle-snap", "off"]):
        assert run(ko1_cfg.main, ["--backend", "hidapi"] + a)[0] == 0, a
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "preset", "load", "mine", "--dry-run"])
    assert code == 0 and "polling" in out and "would change 2000 -> 1000" in out and "nothing was written" in out \
        and sim.speed_click == (0, 0), out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "preset", "load", "mine"])
    assert code == 0 and "FAILED" not in out and "polling" in out and "2000 -> 1000  OK" in out, out
    assert sim.speed_click == (1, 1) and sim.regs[(1, 0x80)] == ko1_cfg.POLL_CODE[1000], out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "dump"])
    assert code == 0 and json.loads(out)["settings"] == s, out
    # --only / --skip, an invalid value writes nothing, an unknown setting is skipped
    bad = dict(d); bad["settings"] = dict(s, polling=3)
    (tmp_path / "bad.json").write_text(json.dumps(bad))
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "apply", str(tmp_path / "bad.json")])
    assert code != 0 and "polling" in out, out
    odd = dict(d); odd["settings"] = {"future-thing": 1, "angle-snap": False}
    (tmp_path / "odd.json").write_text(json.dumps(odd))
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "apply", str(tmp_path / "odd.json"), "--skip", "angle-snap"])
    assert code == 0 and "future-thing" in out and "unknown setting" in out and sim.regs[(1, 0x84)] == 1, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "preset", "delete", "mine"])
    assert code == 0 and not (tmp_path / "mine.json").exists(), out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "preset", "load", "mine"])
    assert code != 0 and "no preset" in out, out


def _flashed(path):
    """What install flashes for a patched image: the same image with the build manifest attached (X_M.hex, ko1.attach_manifest)."""
    m = path[:-4] + "_M.hex"
    assert os.path.exists(m), f"no build manifest was attached to {path}"
    return m


def _run_rc(fn, argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        try:
            code = fn(argv) or 0
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else 1
    return code, out.getvalue()


def _built(out):
    """The files `ko1 install` built and flashes, from its listing (`  FILE  sha256 xxxxxxxx`)."""
    import re
    return re.findall(r"^  (\S+\.hex)  sha256 [0-9a-f]{8}$", out, re.M)


def test_install_guided(tmp_path, monkeypatch):
    import builtins
    import ko1
    monkeypatch.chdir(tmp_path)
    run = lambda fn, argv: _run_rc(fn, argv)             # install returns its exit code instead of raising
    answers = iter(["NO", "YES", "YES"])
    monkeypatch.setattr(builtins, "input", lambda prompt="": next(answers))
    # dongle: refuses without YES, changes nothing; with YES backs up (identical to stock) and flashes the pair
    sim = fresh_rx_sim()
    rb, ri = sim.regions[1]
    sim.regions[1] = (rb, ri + bytearray(b"\xff" * 0x40000))        # room behind the stock Cpurad image, as on the device (the source radio core is longer)
    ab, ai = sim.regions[0]
    sim.regions[0] = (ab, ai + bytearray(b"\xff" * 0x10000))        # and behind the application core (the display engine's)
    code, out = run(ko1.main, ["install", "dongle", "--skip-tests"])
    assert code == 1 and "aborted" in out and sim.erased == [], out
    code, out = run(ko1.main, ["install", "dongle", "--skip-tests"])
    assert code == 0 and "identical to the official firmware" in out and "dongle: done." in out, out
    assert sorted(sim.erased) == [0, 1], sim.erased
    files = _built(out)
    assert len(files) == 2 and files[1].startswith("source_dongle_RAD"), files
    for t, path in enumerate(files):
        base, img = ko1_flash.load_hex(path)
        assert sim.regions[t][0] == base and bytes(sim.regions[t][1][:len(img)]) == img, path
    assert len(list((tmp_path / "backups").glob("dongle-*_app.hex"))) == 1
    # mouse: --yes, no prompts; backup of what was on it, then the source build
    sim, base, img = fresh_sim()
    mb, mi = sim.regions[None]
    sim.regions[None] = (mb, mi + bytearray(b"\xff" * 0x1000))
    code, out = run(ko1.main, ["install", "mouse", "--yes", "--skip-tests"])
    assert code == 0 and "mouse: done." in out, out
    files = _built(out)
    assert len(files) == 1 and files[0].startswith("source_mouse"), files
    pb, pimg = ko1_flash.load_hex(files[0])
    assert bytes(sim.regions[None][1][:len(pimg)]) == pimg and list((tmp_path / "backups").glob("mouse-*.hex")), out
    # dry run touches no device
    sim, base, img = fresh_sim()
    n = len(sim.erased) if hasattr(sim, "erased") else 0
    code, out = run(ko1.main, ["install", "mouse", "--dry-run", "--skip-tests"])
    assert code == 0 and "dry run" in out and (not hasattr(sim, "erased") or len(sim.erased) == n), out
    assert bytes(sim.regions[None][1][:len(img)]) == img


def test_link_evdev_capture():
    import struct
    import ko1_link
    text = ("I: Bus=0003 Vendor=373e Product=006b Version=0111\nN: Name=\"KO-ONE\"\nH: Handlers=mouse2 event7 \nB: EV=17\nB: REL=903\n\n"
            "I: Bus=0003 Vendor=373e Product=006b Version=0111\nH: Handlers=kbd event8 \nB: EV=120013\nB: REL=0\n\n"
            "I: Bus=0003 Vendor=046d Product=c52b Version=0111\nH: Handlers=mouse3 event9 \nB: EV=17\nB: REL=903\n")
    assert ko1_link.evdev_nodes(text) == ["/dev/input/event7"]
    assert ko1_link.evdev_nodes(text, all_mice=True) == ["/dev/input/event7", "/dev/input/event9"]
    r, w = os.pipe()
    cap = ko1_link.EvdevCapture(paths=[]); cap.fds[r] = "pipe"; cap.acc[r] = [0, 0]
    ev = lambda t, c, v, us: struct.pack(ko1_link.EVENT, 5, us, t, c, v)
    os.write(w, ev(2, 0, 3, 100) + ev(2, 1, -1, 100) + ev(0, 0, 0, 100)          # report 1: dx 3, dy -1
             + ev(2, 0, 4, 600) + ev(0, 3, 0, 600) + ev(2, 1, 2, 600) + ev(0, 0, 0, 600)    # dropped: accumulators reset
             + ev(2, 0, 1, 1100) + ev(0, 0, 0, 1100))
    cap.pump(0.05)
    assert cap.events == [(5.0001, 3, -1), (5.0006, 0, 2), (5.0011, 1, 0)], cap.events
    st = ko1_link.link_stats([(i * 0.0005, 1, 0) for i in range(100)], 0.0005)
    assert st["missed"] == 0
    os.close(r); os.close(w)


def _stream(seconds, period=0.0005, speed=20.0, delays=(), t0=100.0, recover=True):
    """Synthetic (t, dx, dy) reports: steady circular motion; `delays` = {index: extra seconds} before that report. With recover the delayed report carries the motion it was
    held up for (a link stall with absolute positions); without it the motion simply stops for that time (a pause)."""
    ev, t = [], t0
    delays = dict(delays)
    for i in range(int(seconds / period)):
        extra = delays.get(i, 0.0)
        t += period + extra
        k = 1 + extra / period if recover else 1
        ev.append((t, int(speed * k), int(speed * k)))
    return ev


def test_e2e_metrics_and_verdicts():
    import ko1_e2e
    period, dpi = 0.0005, 800
    need = ko1_e2e.MIN_SPEED_CM_S / 2.54 * dpi
    clean = _stream(12)
    kept, seen = ko1_e2e.steady_seconds(clean, need, period)
    m = ko1_e2e.metrics(kept[:8], period)
    assert len(kept) >= 8 and abs(m["rate_hz"] - 2000) < 5 and m["late_pct"] == 0 and m["stalls"] == 0, m
    assert ko1_e2e.verdict(m, 2000, 8)[0] == "PASS"
    # 3% of reports one slot late, one 60 ms hole: late is counted, the hole is a stall, and the run fails
    bad = _stream(12, delays={i: 0.0005 for i in range(100, 20000, 33)} | {5000: 0.06})
    kept, _ = ko1_e2e.steady_seconds(bad, need, period)
    mb = ko1_e2e.metrics(kept[:8], period)
    assert mb["late_pct"] > 2 and mb["stalls"] >= 1, mb
    v, why = ko1_e2e.verdict(mb, 2000, 8)
    assert v == "FAIL" and any("stall" in w for w in why), (v, why)
    # a pause (the hand stops: nothing is delivered late) is a hole, not a stall, and does not fail the run
    pause = _stream(12, delays={5000: 0.12}, recover=False)
    kp, _ = ko1_e2e.steady_seconds(pause, need, period)
    mp = ko1_e2e.metrics(kp[:8], period)
    assert mp["stalls"] == 0 and mp["holes"] == 1 and abs(mp["hole_max_ms"] - 120) < 1, mp
    assert ko1_e2e.verdict(mp, 2000, 8)[0] == "PASS"
    # slow motion is not judged (it would look like lost reports); too little steady motion is a FAIL with advice
    slow = _stream(12, speed=0.2)
    assert ko1_e2e.steady_seconds(slow, need, period)[0] == []
    assert ko1_e2e.verdict(ko1_e2e.metrics([], period), 2000, 8)[0] == "FAIL"
    # compare: medians over runs, inside-noise differences are 'same', a clear worsening is flagged
    run = lambda mm: {"schema": 1, "label": "x", "device": {"settings": {}}, "metrics": mm}
    a = [run(m), run(dict(m, late_pct=0.3))]
    assert all(r[3] == "same" for r in ko1_e2e.compare(a, [run(dict(m, late_pct=0.6))]))
    rows = {r[0]: r for r in ko1_e2e.compare(a, [run(dict(m, p99_us=m["p99_us"] + 2000, stalls=2))])}
    assert rows["p99_us"][3] == "worse" and rows["stalls"][3] == "worse" and rows["late_pct"][3] == "same", rows


def _slow_burst(t0, n=200, period=250e-6, every=8, step=1):
    """A clean slow burst: one report of `step` counts every `every` ticks."""
    return [(t0 + k * every * period, step, 0) for k in range(n)]


def test_e2e_slow_clean_stream():
    import pytest
    import ko1_e2e
    ev = [e for i in range(6) for e in _slow_burst(i * 0.3, n=100)]      # (bursts of 0.2 s: 0.1 s apart, not touching)
    b = ko1_e2e.bursts(ev)
    assert len(b) == 6
    m = ko1_e2e.slow_metrics(b, 250e-6)
    assert m["offgrid_pct"] == 0 and m["hitches"] == 0 and m["jumps"] == 0 and m["reversal_pct"] == 0 and m["bursts"] == 6
    assert m["first_gap_p50_us"] == pytest.approx(2000, abs=1)


def test_e2e_slow_sees_each_fault():
    import ko1_e2e
    p = 250e-6
    base = _slow_burst(0.0, n=200)
    clean = ko1_e2e.slow_metrics(ko1_e2e.bursts(base), p)
    # a hitch: 6 reports held up, then delivered in one report
    hitch = base[:100] + [(base[106][0], 7, 0)] + [(t + 0, x, y) for t, x, y in base[107:]]
    assert ko1_e2e.slow_metrics(ko1_e2e.bursts(hitch), p)["hitches"] == 1
    # a jump: the same pace, one report of 20 counts
    jump = list(base)
    jump[100] = (base[100][0], 20, 0)
    m = ko1_e2e.slow_metrics(ko1_e2e.bursts(jump), p)
    assert m["jumps"] == 1 and m["hitches"] == 0
    # off the grid
    off = [(t + (0.5 * p if k % 2 else 0.0), x, y) for k, (t, x, y) in enumerate(base)]
    assert ko1_e2e.slow_metrics(ko1_e2e.bursts(off), p)["offgrid_pct"] > 40 > clean["offgrid_pct"]
    # direction flips
    flip = [(t, (-1 if k % 10 == 0 else 1), 0) for k, (t, _, _) in enumerate(base)]
    assert ko1_e2e.slow_metrics(ko1_e2e.bursts(flip), p)["reversal_pct"] > 15
    # uneven speed
    uneven = [(t, 1 + 3 * (k // 8 % 2), 0) for k, (t, _, _) in enumerate(base)]
    assert ko1_e2e.slow_metrics(ko1_e2e.bursts(uneven), p)["speed_wobble_pct"] > clean["speed_wobble_pct"] + 20


def test_e2e_slow_bursts_and_short_ones():
    import ko1_e2e
    ev = _slow_burst(0.0, n=50) + _slow_burst(0.5, n=3) + [(0.6, 0, 0)] + _slow_burst(0.7, n=50)
    assert len(ko1_e2e.bursts(ev)) == 2
    assert ko1_e2e.bursts([]) == [] and ko1_e2e.slow_metrics([], 250e-6)["bursts"] == 0


def test_e2e_slow_compare_and_mode_note():
    import ko1_e2e
    m = {"offgrid_pct": 1.0, "hitch_per_s": 0.2, "reversal_pct": 3.0}
    run = lambda d: {"metrics": d, "capture": {"windows": 6}, "device": {}, "mode": "slow", "label": ""}
    rows = {r[0]: r for r in ko1_e2e.compare([run(m)], [run(dict(m, hitch_per_s=3.0))])}
    assert rows["hitch_per_s"][3] == "worse" and rows["offgrid_pct"][3] == "same" and "late_pct" not in rows


def test_e2e_smoke_on_fake_device(tmp_path, monkeypatch):
    import ko1_e2e
    sim, *_ = fresh_sim()
    sim.speed_click = (1, 1)
    sim.regs[(1, 0x80)] = ko1_cfg.POLL_CODE[2000]
    dev, _ = ko1_cfg.open_device("wired")
    m = ko1_cfg.Mouse(ko1_cfg.Link(dev, 0, False), 0, None)

    class Cap:                                              # delivers the stream on the first pump
        def __init__(self, stream):
            self.events, self.stream = [], stream
        def pump(self, s):
            if not self.events:
                self.events.extend(self.stream)
    out = []
    # clean: stops after the 2 minimum samples
    r = ko1_e2e.run_smoke(m, True, Cap(_stream(30)), window_s=6, label="t", out=out.append)
    assert r["verdict"] == "PASS" and r["capture"]["windows"] == 2 and r["device"]["polling"] == 2000, r
    assert r["device"]["settings"]["polling"] == 2000 and r["schema"] == 1 and r["window_verdicts"] == ["PASS", "PASS"]
    # one bad sample among clean ones: more samples are taken, the verdict is WARN (intermittent), not a pass
    delays = {i: 0.0005 for i in range(100, 12000, 7)}                   # many late reports in the 2nd window only
    ev = _stream(36); bad = _stream(6, delays=delays, t0=ev[0][0] + 6)
    mixed = ev[:12000] + bad + [(t + 3.0, x, y) for t, x, y in ev[24000:]]
    r2 = ko1_e2e.run_smoke(m, True, Cap(mixed), window_s=6, label="mix", out=out.append)
    assert r2["capture"]["windows"] > 2 and r2["verdict"] in ("WARN", "FAIL") and "FAIL" not in r2["window_verdicts"][:1], r2["window_verdicts"]
    # too little motion: FAIL with advice
    r3 = ko1_e2e.run_smoke(m, True, Cap(_stream(8, speed=0.2)), window_s=6, timeout=1, label="slow", out=out.append)
    assert r3["verdict"] == "FAIL" and "fast circles" in r3["reasons"][0]
    ko1_e2e.print_result(r, out=out.append)
    import json
    p = tmp_path / "a.json"; p.write_text(json.dumps(r))
    assert ko1_e2e.do_compare([str(p)], [str(p)], out=out.append) == 0 and any("same" in l for l in out)


def test_e2e_live_feedback():
    import ko1_e2e
    dpi, polling = 800, 2000
    assert ko1_e2e.live_status([], polling, dpi)[0] == "idle"
    lvl, text = ko1_e2e.live_status(_stream(2), polling, dpi)
    assert lvl == "ok" and "2000 Hz" in text and "cm/s" in text, (lvl, text)
    lvl, text = ko1_e2e.live_status(_stream(2, speed=0.2), polling, dpi)
    assert lvl == "slow" and "move faster" in text, (lvl, text)
    lvl, text = ko1_e2e.live_status(_stream(2, delays={3500: 0.06}), polling, dpi)
    assert lvl == "bad" and "STALL" in text, (lvl, text)
    lvl, _ = ko1_e2e.live_status(_stream(2, delays={i: 0.0005 for i in range(100, 4000, 25)}), polling, dpi)
    assert lvl == "warn", lvl
    # printer: a terminal rewrites one line, a log gets one line a second
    class Tty(io.StringIO):
        def isatty(self):
            return True
    t = Tty(); p = ko1_e2e.LivePrinter(stream=t); p.show("ok", "x"); p.show("ok", "y"); p.done()
    assert t.getvalue().count("\r") == 2 and t.getvalue().endswith("\n")
    lines = []; p = ko1_e2e.LivePrinter(out=lines.append, tty=False)
    for i in range(5):
        p.show("ok", "x", now=i * 0.4)
    assert len(lines) == 2, lines
    # live run on the fake device with a finite duration
    sim, *_ = fresh_sim()
    sim.regs[(1, 0x80)] = ko1_cfg.POLL_CODE[2000]
    dev, _ = ko1_cfg.open_device("wired")
    m = ko1_cfg.Mouse(ko1_cfg.Link(dev, 0, False), 0, None)

    class Cap:
        events = []
        def pump(self, s):
            if not self.events:
                self.events.extend(_stream(5))
    out = []
    met = ko1_e2e.run_live(m, True, Cap(), seconds=1, printer=ko1_e2e.LivePrinter(out=out.append, tty=False), out=out.append, tick=0.01)
    assert met["intervals"] > 1000 and any("summary" in l for l in out) and any("[ ok ]" in l for l in out), out


def test_clock_patch_builds_reproducible_and_checked(tmp_path):
    import hashlib, subprocess, shutil, ko1
    out = os.path.join(ROOT, "out")
    run_ = lambda *a: subprocess.run([sys.executable, *a], capture_output=True, text=True)
    tool = os.path.join(out, "clock_patch.py")
    names = {128: "medlow", 256: "medhigh", 320: "high"}
    cwd = os.getcwd(); os.chdir(tmp_path)
    try:
        # `ko1 install --clock N` builds the variant of the mouse build and of the dongle's radio core with the same one-byte tool
        for src_, src in ((STOCK, "mouse.hex"), (os.path.join(ROOT, "out", "patched_RXABSSOF_RAD.hex"), "patched_RXABSSOF_RAD.hex")):
            shutil.copyfile(src_, src)
            for mhz, freq in names.items():
                v = ko1.build_clock_variant(src, mhz)
                assert v == src[:-4] + f"_G{mhz}.hex" and os.path.exists(v) and not os.path.exists(v[:-4] + ".json"), v
                r = run_(tool, "check", src, v, "--freq", freq)
                assert r.returncode == 0 and "RESULT: PASS" in r.stdout, r.stdout
                # a wrong setting, and the unchanged file, must fail
                other = next(f for f in names.values() if f != freq)
                assert run_(tool, "check", src, v, "--freq", other).returncode != 0
                assert run_(tool, "check", src, src, "--freq", freq).returncode != 0
                a, b = open(src, "rb").read(), open(v, "rb").read()
                assert len(a) == len(b) and sum(x != y for x, y in zip(a, b)) <= 4                  # a few characters of one record line (the byte and its checksum)
    finally:
        os.chdir(cwd)
    # a file that is not a radio-core image is refused
    assert run_(tool, "spec", RX_APP, "-o", str(tmp_path / "x.json")).returncode != 0
    # both stock images have the same boot request (GDFS setting 3, 64 MHz): the tool finds it from the device structure in each
    for stock in (STOCK, RX_RAD):
        r = run_(tool, "spec", stock, "-o", str(tmp_path / "s.json"))
        assert r.returncode == 0 and "(320 MHz) instead of 3 (64 MHz)" in r.stdout, r.stdout + r.stderr


def test_install_refusals_and_build_stock(tmp_path, monkeypatch):
    import ko1
    monkeypatch.chdir(tmp_path)
    code, text = _run_rc(ko1.main, ["install", "mouse", "--screen-timeout", "5m"])
    assert code != 0, text
    code, text = _run_rc(ko1.main, ["install", "dongle", "--screen-timeout", "banana"])
    assert code != 0, text
    code, text = _run_rc(ko1.main, ["install", "mouse", "--build", "chan"])            # (the patched diagnostic builds are gone: plan/41)
    assert code != 0, text
    code, text = _run_rc(ko1.main, ["install", "mouse", "--mouse-features=-rx"])
    assert code != 0, text
    flashed = []
    monkeypatch.setattr(ko1, "ensure_stock", lambda files: [f"stock_{i}.hex" for i in range(len(files))])
    monkeypatch.setattr(ko1, "_sha", lambda p: "0" * 64)
    monkeypatch.setattr(ko1, "_fw", lambda args: flashed.append(args) or True)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert ko1.install_target("mouse", True, True, False, build="stock")
    assert flashed[-1] == ["flash", "stock_0.hex", "--dry-run"], flashed
    calls = []
    monkeypatch.setattr(ko1, "check_deps", lambda: calls.append("deps") or False)
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        ok = ko1.install_target("mouse", True, True, False, source=True)
    assert not ok and calls == ["deps"], calls                                             # a checked install without the checkers: stops before building


def test_screen_timeout_variants(tmp_path):
    import shutil, struct, subprocess, ko1
    sp = ko1._import_out("screen_patch")
    assert [sp.parse_seconds(t) for t in ("off", "90", "90s", "10m", "2h", "NEVER")] == [None, 90, 90, 600, 7200, None]
    for bad in ("0x", "banana", "100000", "-5m"):
        try:
            sp.parse_seconds(bad)
        except SystemExit:
            pass
        else:
            raise AssertionError(bad)
    cwd = os.getcwd(); os.chdir(tmp_path)
    try:
        shutil.copyfile(os.path.join(ROOT, "patched_RXLAYOUT_APP.hex"), "patched_RXLAYOUT_APP.hex")
        for text, label in (("45", "45s"), ("10m", "600s"), ("2h", "7200s"), ("off", "off")):
            v = ko1.build_screen_variant("patched_RXLAYOUT_APP.hex", text)
            assert v == f"patched_RXLAYOUT_APP_S{label}.hex" and os.path.exists(v) and not os.path.exists(v[:-4] + ".json"), v
            a, b = open("patched_RXLAYOUT_APP.hex", "rb").read(), open(v, "rb").read()
            assert len(a) == len(b) and 0 < sum(x != y for x, y in zip(a, b)) <= 40                    # a few record lines, nothing else
            r = subprocess.run([sys.executable, os.path.join(ROOT, "out", "screen_patch.py"), "check", "patched_RXLAYOUT_APP.hex", v, "--seconds", text],
                               capture_output=True, text=True)
            assert r.returncode == 0 and "RESULT: PASS" in r.stdout, r.stdout[-800:]
            # the check must notice a wrong build: the stock "mouse gone" constant left at 300 s (N) / the boot start left a start (off)
            base, img = sp.S.load(v)
            mut = bytearray(img)
            if text == "off":
                mut[sp.SITE_IPC8 - sp.S.BASE:sp.SITE_IPC8 - sp.S.BASE + 4] = sp._bl(sp.SITE_IPC8, sp.S.K_TIMER_START)
            else:
                struct.pack_into("<I", mut, sp.LIT_IPC8 - sp.S.BASE, sp.DEFAULT_TICKS)
            assert sp.behaviour(bytes(mut), sp.parse_seconds(text)), f"a wrong {text} build passed the behaviour check"
            # the same time on the same file, and the unchanged file, fail the exact-diff check
            assert subprocess.run([sys.executable, os.path.join(ROOT, "out", "screen_patch.py"), "check", "patched_RXLAYOUT_APP.hex", "patched_RXLAYOUT_APP.hex",
                                   "--seconds", text], capture_output=True, text=True).returncode != 0
        # refused: the default itself, and a file that is not a screen-patched app image
        for args in (("300",), ("5m",)):
            r = subprocess.run([sys.executable, os.path.join(ROOT, "out", "screen_patch.py"), "spec", "patched_RXLAYOUT_APP.hex", "--seconds", args[0], "-o", "x.json"],
                               capture_output=True, text=True)
            assert r.returncode != 0 and "default" in r.stdout + r.stderr, r.stdout + r.stderr
        r = subprocess.run([sys.executable, os.path.join(ROOT, "out", "screen_patch.py"), "spec", RX_APP, "--seconds", "60", "-o", "x.json"], capture_output=True, text=True)
        assert r.returncode != 0 and "screen-patched" in r.stdout + r.stderr, r.stdout + r.stderr
    finally:
        os.chdir(cwd)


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
    assert code != 0 and "sensor register access" in out, out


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


def test_soak_node_and_link_trackers():
    import ko1_soak
    nt = ko1_soak.NodeTracker(True, t0=0.0)
    assert nt.tick(True, 1.0) is None
    assert nt.tick(False, 2.0) is None                          # goes absent: no event yet
    ev = nt.tick(True, 5.0)
    assert ev == {"kind": "receiver_reset", "start": 2.0, "end": 5.0, "duration_s": 3.0}, ev
    nt.tick(False, 6.0)
    ev = nt.close(9.0)
    assert ev["duration_s"] == 3.0 and ev.get("open"), ev

    lt = ko1_soak.LinkTracker()
    assert lt.tick(True, 0.0) is None
    assert lt.tick(False, 1.0) is None
    assert lt.tick(False, 2.0) is None
    ev = lt.tick(True, 4.0)
    assert ev == {"kind": "link_drop", "start": 1.0, "end": 4.0, "duration_s": 3.0}, ev
    assert lt.close(10.0) is None


def test_soak_run_logs_link_drop():
    import ko1_soak
    m = ko1_cfg.Mouse(None, 2, 1)
    battery_i = [0]

    def battery_fn():
        battery_i[0] += 1
        if battery_i[0] in (3, 4):
            raise ko1_cfg.CfgError("no reply")
        return (0, 95)
    m.battery = battery_fn
    m.active_profile = lambda: 1

    clock_vals = iter([0, 1, 2, 3, 4, 5, 6, 7])
    sleeps = [0]

    def fake_sleep(_):
        sleeps[0] += 1
        if sleeps[0] >= 6:
            raise KeyboardInterrupt

    stem = os.path.join(tempfile.mkdtemp(), "soaktest")
    events = ko1_soak.run_soak(m, 0x006A, stem, 0, 1.0, find_nodes=lambda: [1],
                               clock=lambda: next(clock_vals), sleep=fake_sleep, out=lambda *a: None)
    assert {e["kind"] for e in events} == {"link_drop"}, events
    drop = events[0]
    assert (drop["start"], drop["end"], drop["duration_s"]) == (3, 5, 2), drop                # (ticks 2 and 3 got no reply)
    rows = list(csv.reader(open(stem + ".csv")))
    assert rows[0][0] == "time" and len(rows) == 7                           # header + 6 ticks
    assert rows[3][2] == "0" and rows[5][2] == "1"                           # link_ok column, 0-based ticks 2/4
    summary = ko1_soak.summarize(stem, out=lambda *a: None)
    assert summary["rates"]["link_drop"]["count"] == 1
    cmp = ko1_soak.compare([stem], [stem], out=lambda *a: None)
    assert cmp["link_drop"]["p"] == 1.0, "comparing a log against itself must not look significant"


def test_soak_statistics_helpers():
    import ko1_soak
    lo, hi = ko1_soak.poisson_ci(0)
    assert lo == 0.0 and hi > 0.0
    lo5, hi5 = ko1_soak.poisson_ci(5)
    assert lo5 < 5 < hi5
    p_same = ko1_soak.rate_compare_pvalue(10, 10.0, 10, 10.0)
    assert p_same > 0.5, p_same
    p_diff = ko1_soak.rate_compare_pvalue(2, 10.0, 40, 10.0)
    assert p_diff < 0.01, p_diff
    assert ko1_soak.rate_compare_pvalue(0, 0.0, 0, 5.0) == 1.0
    assert ko1_soak.battery_band(97) == "95-99%" and ko1_soak.battery_band(None) == "unknown"
    h = ko1_soak.gap_histogram([{"kind": "link_drop", "duration_s": 0.2},
                                {"kind": "link_drop", "duration_s": 45.0},
                                {"kind": "reboot"}], "link_drop")
    assert h["count"] == 2 and h["median_s"] == 45.0 and h["max_s"] == 45.0


def test_rxabs_receiver_hook_builds_checked_and_flashable():
    """RXHOOK0 / RXABS: the receiver's radio-core hook (out/rx_abs_patch.py). The specs and hexes regenerate byte for byte, the checker passes both
    against the real dispatcher and ring queue, fails a deliberately wrong build, and the longer image flashes and verifies on the simulated receiver
    when the flash behind the stock image end is erased (that is what the probe on the real receiver showed: 4092 bytes of 0xFF)."""
    try:
        import unicorn, capstone, keystone  # noqa: F401
    except ImportError:
        print("  (skipped: unicorn/capstone/keystone not installed; ./ko1 setup)")
        return
    import hashlib, subprocess
    out = os.path.join(ROOT, "out")
    sums = {l.split()[1]: l.split()[0] for l in open(os.path.join(out, "SHA256SUMS")) if len(l.split()) == 2}
    d = tempfile.mkdtemp()

    def run_(*a):
        return subprocess.run([sys.executable, *a], capture_output=True, text=True)
    built = {}
    for mode, prof in (("pass", "RXHOOK0"), ("abs", "RXABS"), ("sof", "RXABSSOF")):
        spec = os.path.join(d, f"{prof}.json")
        r = run_(os.path.join(out, "rx_abs_patch.py"), "spec", RX_RAD, "--mode", mode, "-o", spec)
        assert r.returncode == 0 and open(spec, "rb").read() == open(os.path.join(out, f"patch_spec_{prof}_RAD.json"), "rb").read(), r.stdout + r.stderr
        hexp = os.path.join(d, f"patched_{prof}_RAD.hex")
        r = run_(os.path.join(out, "rx_abs_patch.py"), "build", RX_RAD, "--mode", mode, "-o", hexp)
        assert r.returncode == 0 and hashlib.sha256(open(hexp, "rb").read()).hexdigest() == sums[f"patched_{prof}_RAD.hex"], r.stdout + r.stderr
        r = run_(os.path.join(out, "rx_abs_patch.py"), "check", RX_RAD, hexp, "--spec", spec)
        assert r.returncode == 0 and "RESULT: PASS" in r.stdout, r.stdout[-1500:]
        built[mode] = hexp
    # building and checking the receiver files must not need keystone (the Windows setup installs unicorn and capstone only): the assembled bytes come from the specs
    nok = ("import sys; sys.modules['keystone'] = None; sys.path.insert(0, %r); import rx_abs_patch as r; "
           "sys.exit(r.main(sys.argv[1:]))" % out)
    nk = os.path.join(d, "nokeystone.hex")
    r = subprocess.run([sys.executable, "-c", nok, "build", RX_RAD, "--mode", "abs", "-o", nk], capture_output=True, text=True)
    assert r.returncode == 0 and open(nk, "rb").read() == open(built["abs"], "rb").read(), r.stdout + r.stderr
    r = subprocess.run([sys.executable, "-c", nok, "check", RX_RAD, nk], capture_output=True, text=True)
    assert r.returncode == 0 and "RESULT: PASS" in r.stdout, r.stdout[-800:] + r.stderr[-800:]
    nks = os.path.join(d, "nokeystone_sof.hex")
    r = subprocess.run([sys.executable, "-c", nok, "build", RX_RAD, "--mode", "sof", "-o", nks], capture_output=True, text=True)
    assert r.returncode == 0 and open(nks, "rb").read() == open(built["sof"], "rb").read(), r.stdout + r.stderr
    # the SOF phase fix (diagnostic profile RXABSSOF = RXABS + the USB-interrupt capture): the combined image still does everything RXABS does (the checker re-runs the
    # dispatcher, ring queue and model tests on it), and deliberately wrong builds are rejected: the interrupt function capturing into the wrong register, the
    # callback with prev/cur swapped, the callback keeping its software capture, the bl pointing at the abs function
    bad_sof = os.path.join(d, "broken_sof.hex")
    run_(os.path.join(out, "rx_abs_patch.py"), "build", RX_RAD, "--mode", "sof", "--broken", "-o", bad_sof)
    r = run_(os.path.join(out, "rx_abs_patch.py"), "check", RX_RAD, bad_sof)
    assert r.returncode != 0 and "SOF function" in r.stdout, r.stdout[-1200:]
    base_, img_ = ko1_flash.load_hex(built["sof"])
    for name, off, new in (("swapped", 0x0E0C563C, bytes.fromhex("d0f84435" "284c" "2370" "d0f84835" "0b70" "00bf" "00bf")),
                           ("kept capture", 0x0E0C563C + 14, bytes.fromhex("0364" "00bf")),
                           ("wrong bl", 0x0E0B80CE, bytes.fromhex("00f0c0f9"))):
        img2 = bytearray(img_)
        img2[off - base_:off - base_ + len(new)] = new
        mut = os.path.join(d, f"mut_{name.replace(' ', '_')}.hex")
        ko1_flash.write_hex(mut, base_, bytes(img2))
        r = run_(os.path.join(out, "rx_abs_patch.py"), "check", RX_RAD, mut)
        assert r.returncode != 0 and "FAIL" in r.stdout, (name, r.stdout[-800:])
    # the checker must fail a wrong function and a stock image
    bad = os.path.join(d, "broken.hex")
    r = run_(os.path.join(out, "rx_abs_patch.py"), "build", RX_RAD, "--mode", "abs", "--broken", "-o", bad)
    r = run_(os.path.join(out, "rx_abs_patch.py"), "check", RX_RAD, bad)
    assert r.returncode != 0 and "FAIL" in r.stdout, r.stdout[-800:]
    r = run_(os.path.join(out, "rx_abs_patch.py"), "check", RX_RAD, RX_RAD)
    assert r.returncode != 0, "the stock image must not pass as a patched one"
    # the ko1 command (writes next to the cwd)
    import ko1
    cwd = os.getcwd()
    os.chdir(d)
    try:
        code, text = run(ko1.main, ["patch", "RXABS", RX_APP, RX_RAD])
        assert code == 0 and "RESULT: PASS" in text and "first functional change" in text, text
        assert hashlib.sha256(open("patched_RXABS_RAD.hex", "rb").read()).hexdigest() == sums["patched_RXABS_RAD.hex"]
        code, text = run(ko1.main, ["patch", "RXABS", RX_APP])
        assert code != 0, text
        code, text = run(ko1.main, ["patch", "RXLAYOUTABSSOF", RX_APP, RX_RAD])
        assert code == 0 and "RESULT: PASS" in text and "SOF phase fix" in text, text
        assert hashlib.sha256(open("patched_RXABSSOF_RAD.hex", "rb").read()).hexdigest() == sums["patched_RXABSSOF_RAD.hex"]
        assert hashlib.sha256(open("patched_RXLAYOUT_APP.hex", "rb").read()).hexdigest() == sums["patched_RXLAYOUT_APP.hex"]
    finally:
        os.chdir(cwd)
    # RXLAYOUTABS keeps the dock screen layout (Cpuapp) and adds the radio-core hook: the two outputs are the RXLAYOUT_APP and RXABS_RAD files
    os.chdir(d)
    try:
        code, text = run(ko1.main, ["patch", "RXLAYOUTABS", RX_APP, RX_RAD])
        assert code == 0 and "Cpuapp = RXLAYOUT" in text and "patched_RXLAYOUT_APP.hex patched_RXABS_RAD.hex" in text, text
        assert hashlib.sha256(open("patched_RXLAYOUT_APP.hex", "rb").read()).hexdigest() == sums["patched_RXLAYOUT_APP.hex"]
        assert hashlib.sha256(open("patched_RXABS_RAD.hex", "rb").read()).hexdigest() == sums["patched_RXABS_RAD.hex"]
        layout_app = os.path.join(d, "patched_RXLAYOUT_APP.hex")
    finally:
        os.chdir(cwd)
    # flash and verify on the simulated receiver: Cpurad flash is erased (0xFF) for 4 KiB behind the stock image
    abase, aimg = ko1_flash.load_hex(RX_APP)
    rbase, rimg = ko1_flash.load_hex(RX_RAD)
    sim = fake_hid.SimMouse(abase, aimg, fake_hid.RX_PID, fake_hid.RX_BL_PID,
                            regions={0: (abase, aimg), 1: (rbase, rimg + b"\xff" * 0xFFC)})
    fake_hid.install(sim)
    ko1_hid._HidapiBackend._mod = None
    ko1_hid.set_backend("hidapi")
    code, text = run(ko1_flash.main, ["--device", "receiver", "--yes", "flash", RX_APP, built["abs"]])
    assert code == 0 and "[rad] verify OK" in text and "[app] verify OK" in text, text
    pb, pimg = ko1_flash.load_hex(built["abs"])
    assert bytes(sim.regions[1][1][:len(pimg)]) == pimg and bytes(sim.regions[1][1][len(pimg):]) == b"\xff" * (0x1000 - 4 - (len(pimg) - len(rimg))), "flash content"
    assert bytes(sim.regions[0][1]) == aimg, "the Cpuapp image must stay stock"
    # and the combination: the patched Cpuapp (screen layout) with the patched Cpurad
    la_base, la_img = ko1_flash.load_hex(layout_app)
    code, text = run(ko1_flash.main, ["--device", "receiver", "--yes", "flash", layout_app, built["abs"]])
    assert code == 0 and "[rad] verify OK" in text and "[app] verify OK" in text, text
    assert bytes(sim.regions[0][1][:len(la_img)]) == la_img and bytes(sim.regions[1][1][:len(pimg)]) == pimg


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


