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
        for stock, prof in ((RX_APP, "RXCANARY_APP"), (RX_RAD, "RXCANARY_RAD"), (STOCK, "CANARY")):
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
    for tool, stock, name, hexname in (("rx_layout_patch.py", RX_APP, "RXLAYOUT_APP", "patched_RXLAYOUT_APP.hex"),
                                       ("rx_link_patch.py", STOCK, "ABLODLOCKDBTRACKCLICKRX", "patched_ABLODLOCKDBTRACKCLICKRX.hex")):
        spec = os.path.join(d, name + ".json")
        base = ["--base", "ABLODLOCKDBTRACKCLICK"] if name.endswith("CLICKRX") else []
        r = run_(os.path.join(out, tool), "spec", stock, *base, "-o", spec)
        assert r.returncode == 0, r.stdout + r.stderr
        assert open(spec, "rb").read() == open(os.path.join(out, f"patch_spec_{name}.json"), "rb").read()
        hexout = os.path.join(d, hexname)
        r = run_(os.path.join(out, "apply_patch.py"), stock, spec, hexout)
        assert r.returncode == 0 and hashlib.sha256(open(hexout, "rb").read()).hexdigest() == sums[hexname]
        r = run_(os.path.join(out, tool), "check", stock, hexout, *(["--spec", spec] if base else []))
        assert r.returncode == 0 and "RESULT: PASS" in r.stdout, r.stdout[-3000:]
        r = run_(os.path.join(out, tool), "check", stock, stock, *(["--spec", spec] if base else []))
        assert r.returncode != 0, tool + " must fail on the stock image"
    # the mouse build also passes the independent verifier and the lock/debounce checker
    hexout = os.path.join(d, "patched_ABLODLOCKDBTRACKCLICKRX.hex")
    r = run_(os.path.join(out, "verify_patch.py"), STOCK, hexout, os.path.join(out, "patch_spec_ABLODLOCKDBTRACKCLICKRX.json"))
    assert r.returncode == 0, r.stdout[-3000:]
    # the two long lock/debounce checks (this build and the dynamic-lead build) run side by side
    hexa = os.path.join(d, "patched_ABLODLOCKDBTRACKCLICKRX.hex")
    slow = [subprocess.Popen([sys.executable, os.path.join(out, "stats_patch.py"), "check", STOCK, h],
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) for h in (hexa,)]
    # the status message end to end: mouse -> radio fragments -> dock Cpurad -> shared block -> dock app core -> screen
    r = run_(os.path.join(out, "rx_e2e.py"), "check", STOCK, hexout, os.path.join(ROOT, "official-firmware",
             "54H_dongle_Cpurad_App_v01.09.02.05.hex"), RX_APP, os.path.join(d, "patched_RXLAYOUT_APP.hex"))
    assert r.returncode == 0 and "RESULT: PASS" in r.stdout, r.stdout[-3000:]
    r = run_(os.path.join(out, "rx_e2e.py"), "check", STOCK, hexout, os.path.join(ROOT, "official-firmware",
             "54H_dongle_Cpurad_App_v01.09.02.05.hex"), RX_APP, RX_APP)
    assert r.returncode != 0, "the stock dock app core must fail the pair check"
    # the click build with the feed: full lock/track/click/debounce check and the pair check
    r = run_(os.path.join(out, "rx_e2e.py"), "check", STOCK, hexa, os.path.join(ROOT, "official-firmware",
             "54H_dongle_Cpurad_App_v01.09.02.05.hex"), RX_APP, os.path.join(d, "patched_RXLAYOUT_APP.hex"))
    assert r.returncode == 0 and "RESULT: PASS" in r.stdout, r.stdout[-3000:]
    # and the receiver build passes the receiver verifier
    r = run_(os.path.join(out, "rx_verify_patch.py"), RX_APP, os.path.join(d, "patched_RXLAYOUT_APP.hex"),
             os.path.join(out, "patch_spec_RXLAYOUT_APP.json"), "--boot-steps", "20000")
    assert r.returncode == 0, r.stdout[-3000:]
    for proc, want in zip(slow, ("", "")):
        text = proc.communicate()[0]
        assert proc.returncode == 0 and "RESULT: PASS" in text and want in text, text[-3000:]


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


def test_track_build_reproducible_and_checked():
    import hashlib, subprocess
    try:
        import unicorn, capstone, keystone  # noqa: F401
    except ImportError:
        print("  (skipped: unicorn/capstone/keystone not installed; ./ko1 setup)")
        return
    out = os.path.join(ROOT, "out")
    sums = {l.split()[1]: l.split()[0] for l in open(os.path.join(out, "SHA256SUMS")) if len(l.split()) == 2}
    d = tempfile.mkdtemp()
    # click build: the spec regenerates, the hex matches; the full check runs in test_rx_layout_builds_reproducible_and_checked on the build with RX
    spec3 = os.path.join(d, "s3.json")
    r = subprocess.run([sys.executable, os.path.join(out, "stats_patch.py"), "spec", STOCK, "--base", "ABLOD",
                        "--features", "lock,db,track,click", "-o", spec3], capture_output=True, text=True)
    assert r.returncode == 0 and open(spec3, "rb").read() == open(os.path.join(out, "patch_spec_ABLODLOCKDBTRACKCLICK.json"), "rb").read()
    hex3 = os.path.join(d, "t3.hex")
    r = subprocess.run([sys.executable, os.path.join(out, "apply_patch.py"), STOCK, spec3, hex3], capture_output=True, text=True)
    assert r.returncode == 0 and hashlib.sha256(open(hex3, "rb").read()).hexdigest() == sums["patched_ABLODLOCKDBTRACKCLICK.hex"]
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
    assert code == 0 and "polling" in out and "set-down-smoothing" in out and "stock 20k" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "options", "click-left"])
    assert code == 0 and "stock fast safe" in out and "ko1 cfg set click-left VALUE" in out, out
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
    # idle tracking (ABLODLOCKDBTRACK): absent on this simulated build, then present
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "lock-track", "on"])
    assert code != 0 and "ABLODLOCKDBTRACK" in out, out
    sim.track = True
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "lock-track"])
    assert code == 0 and "idle tracking off" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "lock-track", "on"])
    assert code == 0 and "idle tracking on" in out and sim.stats[177] == 1, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "lock-track", "off"])
    assert code == 0 and "lock-track: off  OK" in out and sim.stats[177] == 0, out
    # click build (ABLODLOCKDBTRACKCLICK): absent on this simulated build, then present with its own settings block
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "click-mode", "fast"])
    assert code != 0 and "ABLODLOCKDBTRACKCLICK" in out, out
    sim.track = False
    sim.click = True
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "click-mode"])
    assert code == 0 and "left stock, right stock" in out and sim.hd_flags == 0 and sim.hd_lead == 0, out    # a fresh block: stock clicks, tracking on
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "lock-track"])
    assert code == 0 and "idle tracking on" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "click-mode", "fast"])               # a mode alone sets both buttons
    assert code == 0 and "left fast, right fast" in out and sim.hd_flags == 0x0A, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "click-mode", "left", "safe"])
    assert code == 0 and "left safe, right fast" in out and sim.hd_flags == 0x0C, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "click-right", "stock"])
    assert code == 0 and "left safe, right stock  OK" in out and "saved on the mouse" in out and sim.hd_flags == 0x04, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "lock-track", "off"])
    assert code == 0 and "idle tracking off" in out and sim.hd_flags == 0x05, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "get", "click-left"])
    assert code == 0 and "safe" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "get", "click-mode"])
    assert code == 0 and "left safe, right stock" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "lock-lead", "84"])                  # 0..252 us; every us up to 127, above that steps of 4
    assert code == 0 and "lead 84 us" in out and sim.hd_lead == 84 and sim.hd_flags == 0x05, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "lock-lead", "83"])
    assert code == 0 and "lead 83 us" in out and sim.hd_lead == 83 and sim.hd_flags == 0x05, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "lock-lead", "127"])
    assert code == 0 and "lead 127 us" in out and sim.hd_lead == 127, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "lock-lead", "129"])
    assert code == 0 and "lead 128 us" in out and sim.hd_lead == 128, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "lock-lead", "252"])
    assert code == 0 and "lead 252 us" in out and sim.hd_lead == 252, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "click-mode", "both", "stock"])
    assert code == 0 and "left stock, right stock" in out and sim.hd_flags == 0x01 and sim.hd_lead == 252, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "lock-track", "on"])
    assert code == 0 and "idle tracking on" in out and sim.hd_flags == 0 and sim.hd_lead == 252, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "click-mode", "right", "fast"])
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "get", "abs"])
    assert code == 0 and "off" in out and sim.hd_flags & 0x40 == 0, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "abs", "on"])
    assert code == 0 and "absolute positions on" in out and sim.hd_flags & 0x40, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "abs", "off"])
    assert code == 0 and "abs: off  OK" in out and sim.hd_flags & 0x40 == 0, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "abs", "on"])
    assert code == 0 and "abs: on  OK" in out and "RXABS" in out and sim.hd_flags & 0x40, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "get", "set-down-smoothing"])
    assert code == 0 and "stock" in out and sim.hd_flags & 0x80 == 0, out
    # the latency log (diagnostic build): read, summarise, switch the path
    sim.lat = [0] * 48
    sim.lat[0:12] = [0, 5, 20, 0, 0, 0, 0, 0, 0, 0, 0, 0]                       # A: 25 samples, 5 in 10..19 us and 20 in 20..29 us
    sim.lat[36:48] = [0, 0, 0, 0, 0, 0, 0, 0, 10, 80, 9, 1]                     # T: 100 samples, mostly 90..99 us
    sim.lat_path = 0
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "latstat", "--seconds", "0.01"])
    assert code == 0 and "path thread" in out and "n     25" in out and "n    100" in out and "p50  90" in out and "no samples" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "latstat", "--seconds", "0.01", "--path", "direct"])
    assert code == 0 and sim.lat_path == 1 and sim.lat == [0] * 48 and "path direct" in out, (out, sim.lat_path)
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "latpath", "thread"])
    assert code == 0 and "path: thread" in out and sim.lat_path == 0, out
    assert ko1_cfg.lat_summary([0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 4]) == (4, 115.0, 110, 110, 110, 110)
    assert ko1_cfg.lat_summary([0] * 12)[0] == 0
    # the saved motion path setting (flags bit 5)
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "get", "path"])
    assert code == 0 and "thread" in out and sim.hd_flags & 0x20 == 0, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "path", "direct"])
    assert code == 0 and "path: direct  OK" in out and sim.hd_flags & 0x20, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "get", "path"])
    assert code == 0 and "direct" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "abs", "on"])                 # another flag bit must keep it
    assert code == 0 and sim.hd_flags & 0x20 and sim.hd_flags & 0x40, (out, hex(sim.hd_flags))
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "path", "sideways"])
    assert code != 0 and "thread or direct" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "path", "thread"])
    assert code == 0 and "path: thread  OK" in out and sim.hd_flags & 0x20 == 0, out
    sim.sync = [7, 3, 2, 1, 1, 0x28]
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "syncstat", "--seconds", "0.01"])
    assert code == 0 and "0 correction frames" in out and "last value 40" in out and "counters since reset: total 7" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "syncstat", "--seconds", "0.01", "--reset"])
    assert code == 0 and sim.sync == [0] * 6 and "0 correction frames" in out, (out, sim.sync)
    lines = []

    class _FakeSync:                                            # two readings, the counter wraps between them
        reads = iter(({"total": 65534, "c40": 0, "c50": 0, "big": 0, "other": 0, "last": 0}, {"total": 3, "c40": 1, "c50": 0, "big": 1, "other": 0, "last": 125}))

        def sync_counters(self, reset=False):
            return next(self.reads)
    ko1_cfg.do_syncstat(_FakeSync(), 5, out=lines.append, sleep=lambda s: None)
    assert "5 correction frames (1.00 per second)" in lines[0] and "40 us 1, 50 us 0, 100..125 us 1, other 0" in lines[1], lines
    sim.sync = [0] * 6
    sim.pokes = []
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "polling", "1000"])
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "set-down-smoothing", "reduced"])        # 1 kHz: the script already writes 0x02, no poke
    assert code == 0 and "set-down-smoothing: reduced  OK" in out and sim.hd_flags & 0x80 and sim.hd_flags & 0x40 and sim.pokes == [], (out, sim.pokes)
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "polling", "2000"])
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "set-down-smoothing", "reduced"])        # 2 kHz: also written to the running sensor
    assert code == 0 and sim.pokes == [(0x0C, 0x4D, 0x02)], (out, sim.pokes)
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "get", "set-down-smoothing"])
    assert code == 0 and "reduced" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "set-down-smoothing", "stock"])
    assert code == 0 and "set-down-smoothing: stock  OK" in out and sim.hd_flags & 0x80 == 0 and sim.hd_flags & 0x40, out
    assert sim.pokes[-1] == (0x0C, 0x4D, 0x90), sim.pokes
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "set-down", "stock"])                  # short name
    assert code == 0 and "set-down-smoothing: stock  OK" in out and sim.hd_flags & 0x80 == 0, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "get", "set-down"])
    assert code == 0 and "stock" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "set-down", "reduced"])
    assert code == 0 and "set-down-smoothing: reduced  OK" in out and sim.hd_flags & 0x80, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "set-down-smoothing", "maybe"])
    assert code != 0 and "stock or reduced" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "set", "set-down-smoothing", "reduced"])
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "click-mode", "left", "safe"])          # the modes and the tracking switch keep working beside it
    assert code == 0 and "left safe, right" in out and sim.hd_flags & 0x40, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "show"])
    assert code == 0 and "abs                : on" in out, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "click-reset"])
    assert code == 0 and "reset" in out and sim.hd_flags == 0xE0 and sim.hd_lead == 0, out       # (the defaults: path direct, abs on, reduced set-down)
    sim.click = False
    # button-pin logger (ABLODLOCKDBPINLOG, diagnostic)
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "pinlog", "start"])
    assert code != 0 and "ABLODLOCKDBPINLOG" in out, out
    sim.pinlog = True
    sim.pl = bytearray(168)
    sim.pincnf = [0x00000002] * 12
    sim.pincnf[2] = 0x000C0008 | 0x00030004                       # P0.08: pull-up, sense low (as an example)
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "pinlog", "start"])
    assert code == 0 and "logging" in out and sim.pl[0] == 1, out
    bit = ko1_cfg.PL_BIT
    idle = (1 << bit["P0.08"]) | (1 << bit["P2.10"])                  # both main pins high (released)
    # a left click: P0.08 goes low, P2.10 stays high; later P0.08 goes high again
    for k, (st, ts) in enumerate(((idle, 1), (idle & ~(1 << bit["P0.08"]), 40), (idle, 70))):
        sim.pl[12 + 8 * k:20 + 8 * k] = st.to_bytes(4, "little") + ts.to_bytes(4, "little")
    sim.pl[8:12] = (100).to_bytes(4, "little")
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "pinlog", "show", "--rate", "2000"])
    assert code == 0 and "3 state changes in 100 ticks (one tick = 500 us)" in out, out
    assert "P0.08 1->0" in out and "P0.08 0->1" in out and "P2.10 1->0" not in out, out
    assert " 19500 " in out and "34500 " in out, out                   # (40 - 1) and (70 - 1) ticks of 500 us
    assert sim.pl[0] == 0
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "pinlog", "cfg"])
    assert code == 0 and "P0.08  0x000f000c" in out and "up" in out and "low" in out, out
    sim.pinlog = False
    # radio-slot logger (ABLODLOCKDBRADIOLOG, diagnostic)
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "radiolog", "start"])
    assert code != 0 and "ABLODLOCKDBRADIOLOG" in out, out
    sim.radiolog = True
    sim.rl = bytearray(168)
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "radiolog", "start"])
    assert code == 0 and "logging" in out and sim.rl[0] == 1, out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "radiolog", "show"])
    assert code == 0 and "no slot ends logged" in out and sim.rl[0] == 0, out
    sim.rl[4:8] = (1234).to_bytes(4, "little")
    for cls, bins in ((1, {8: 900, 7: 40, 9: 35, 12: 3}), (2, {8: 10, 4: 1}), (0, {8: 200})):          # e2 bins (index = e2 + 8)
        for i, c in bins.items():
            o = 32 + 34 * cls + 2 * i
            sim.rl[o:o + 2] = c.to_bytes(2, "little")
    sim.rl[1] = 1                                                      # ring head 1: entry 1 is the oldest
    sim.rl[136 + 4:136 + 8] = (77 | (0xF4 << 16) | (1 << 24)).to_bytes(4, "little")      # e2 = -12 after an ack, slot 77
    sim.rl[136:136 + 4] = (400 | (9 << 16) | (2 << 24)).to_bytes(4, "little")             # e2 = +9 after a miss, slot 400 (newer)
    sim.rl[20 + 4:20 + 8] = (-1180).to_bytes(4, "little", signed=True)                   # ack sum of e1: 978 samples -> -1.207 us/slot
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "radiolog", "show", "--rate", "2000"])
    assert code == 0 and "1234 slot ends counted" in out, out
    assert "ack" in out and "miss" in out and "idle" in out and "  900 " in out, out
    assert "e2 -12 us  after a slot with outcome ack" in out and "e2 +9 us  after a slot with outcome miss" in out, out
    assert out.index("slot    77") < out.index("slot   400"), out                             # oldest first
    assert "ack: -1.207 us per slot  (-4826 ppm), over 978 slots" in out, out                 # (half a read period at 2 kHz = 250 us)
    sim.radiolog = False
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
        and "debounce           : pre 0 ms (default), post 6 ms (default)" in out and "{" not in out, out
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
    assert code == 0 and "fps                : 16k: fixed 16.0k fps" in out, out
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
    assert code == 0 and "debounce           : pre 0 ms, post 1.7 ms, plock 0 ms, relock 9.9 ms" in out, out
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
    # debounce text -> code -> text is the identity for every saved byte
    for raw in range(256):
        txt = ko1_cfg._db_text({"raw": raw})
        back = ko1_cfg.db_code(txt)                    # the same time (1.0 ms has two codes: whole and fine)
        assert back == raw or ko1_cfg.code_us(back) == ko1_cfg.code_us(raw), raw
    sim, *_ = fresh_sim()
    sim.stats = bytearray(192); sim.track = False; sim.click = True
    sim.db, sim.db_stock, sim.db_panel = [0, 0, 0, 0], [6, 0, 10, 10], 6
    sim.fps_presets = len(ko1_cfg.FPS_PRESETS)
    for a in (["set", "polling", "1000"], ["set", "speed-click", "on"], ["set", "click-left", "fast"],
              ["set", "debounce-post", "2.3"], ["set", "path", "direct"], ["set", "lock-lead", "40"], ["set", "angle-snap", "on"]):
        assert run(ko1_cfg.main, ["--backend", "hidapi"] + a)[0] == 0, a
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "preset", "save", "mine"])
    assert code == 0 and (tmp_path / "mine.json").exists(), out
    d = json.loads((tmp_path / "mine.json").read_text())
    s = d["settings"]
    assert d["ko1_preset"] == 1 and d["name"] == "mine" and d["schema"] == sc["hash"], d
    assert s["polling"] == 1000 and s["speed-click"] == [True, True] and s["click-mode"]["left"] == "fast" \
        and s["debounce"]["post"] == "2.3" and s["path"] == "direct" and s["lock-lead"] == 40 and s["angle-snap"] is True, s
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "preset", "list"])
    assert code == 0 and "mine" in out, out
    # change things, then load the preset back: only the differing settings are written
    for a in (["set", "polling", "2000"], ["set", "click-mode", "stock"], ["set", "speed-click", "off"], ["set", "path", "thread"], ["set", "angle-snap", "off"]):
        assert run(ko1_cfg.main, ["--backend", "hidapi"] + a)[0] == 0, a
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "preset", "load", "mine", "--dry-run"])
    assert code == 0 and "polling" in out and "would change 2000 -> 1000" in out and "nothing was written" in out \
        and sim.speed_click == (0, 0), out
    code, out = run(ko1_cfg.main, ["--backend", "hidapi", "preset", "load", "mine"])
    assert code == 0 and "FAILED" not in out and "polling" in out and "2000 -> 1000  OK" in out \
        and "lock-lead" in out and "unchanged (40)" in out, out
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
    sim.regions[1] = (rb, ri + bytearray(b"\xff" * 0xFFC))          # room behind the stock Cpurad image, as on the device
    code, out = run(ko1.main, ["install", "dongle"])
    assert code == 1 and "aborted" in out and sim.erased == [], out
    code, out = run(ko1.main, ["install", "dongle"])
    assert code == 0 and "identical to the official firmware" in out and "dongle: done." in out, out
    assert sorted(sim.erased) == [0, 1], sim.erased
    for t, path in ((0, "patched_RXLAYOUT_APP.hex"), (1, _flashed("patched_RXSERVO_RAD.hex"))):
        base, img = ko1_flash.load_hex(path)
        assert sim.regions[t][0] == base and bytes(sim.regions[t][1][:len(img)]) == img, path
    assert len(list((tmp_path / "backups").glob("dongle-*_app.hex"))) == 1
    # mouse: --yes, no prompts; backup of what was on it, then the main build
    sim, base, img = fresh_sim()
    mb, mi = sim.regions[None]
    sim.regions[None] = (mb, mi + bytearray(b"\xff" * 0x1000))
    code, out = run(ko1.main, ["install", "mouse", "--yes"])
    assert code == 0 and "mouse: done." in out, out
    pb, pimg = ko1_flash.load_hex(_flashed("patched_ABLODLOCKDBTRACKCLICKRX.hex"))
    assert bytes(sim.regions[None][1][:len(pimg)]) == pimg and list((tmp_path / "backups").glob("mouse-*.hex")), out
    # dry run touches no device
    sim, base, img = fresh_sim()
    n = len(sim.erased) if hasattr(sim, "erased") else 0
    code, out = run(ko1.main, ["install", "mouse", "--dry-run"])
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


def test_cfg_couples_speed_click_and_click_mode():
    sim, *_ = fresh_sim()
    sim.stats = bytearray(192); sim.track = False; sim.click = True
    base = ["--backend", "hidapi"]
    assert run(ko1_cfg.main, base + ["set", "speed-click", "on"])[0] == 0
    code, out = run(ko1_cfg.main, base + ["set", "click-mode", "safe"])
    assert code == 0 and "speed-click:" not in out and sim.speed_click == (1, 1), out
    # Speed Click off puts the click modes back to stock
    code, out = run(ko1_cfg.main, base + ["set", "speed-click", "off"])
    assert code == 0 and "click-mode: left safe, right safe -> stock" in out and sim.hd_flags & 0x1E == 0 and sim.speed_click == (0, 0), out
    code, out = run(ko1_cfg.main, base + ["set", "speed-click", "off"])           # already stock: nothing more to do
    assert code == 0 and "click-mode:" not in out, out
    # a fast or safe mode turns Speed Click on (also one button only, and a half-on pair)
    code, out = run(ko1_cfg.main, base + ["set", "click-left", "fast"])
    assert code == 0 and "speed-click: off off -> on" in out and sim.speed_click == (1, 1), out
    assert run(ko1_cfg.main, base + ["set", "speed-click", "on", "off"])[0] == 0
    code, out = run(ko1_cfg.main, base + ["set", "click-mode", "stock"])
    assert code == 0 and "speed-click:" not in out and sim.speed_click == (1, 0), out      # stock needs nothing
    code, out = run(ko1_cfg.main, base + ["set", "click-right", "safe"])
    assert code == 0 and "speed-click: on off -> on" in out and sim.speed_click == (1, 1), out
    # a saved old combination still gets a warning in show
    sim.speed_click = (0, 0)
    code, out = run(ko1_cfg.main, base + ["show"])
    assert "WARNING" in out, out
    # a preset that asks for the broken combination is refused before anything is written
    import json
    pre = {"ko1_preset": 1, "settings": {"speed-click": [False, False], "click-mode": {"left": "safe", "right": "stock"}}}
    f = os.path.join(tempfile.mkdtemp(), "bad.json"); open(f, "w").write(json.dumps(pre))
    code, out = run(ko1_cfg.main, base + ["apply", f])
    assert code != 0 and "does not work" in out and sim.speed_click == (0, 0), out


def test_clock_patch_builds_reproducible_and_checked(tmp_path):
    import hashlib, subprocess, shutil, ko1
    out = os.path.join(ROOT, "out")
    run_ = lambda *a: subprocess.run([sys.executable, *a], capture_output=True, text=True)
    tool = os.path.join(out, "clock_patch.py")
    names = {128: "medlow", 256: "medhigh", 320: "high"}
    cwd = os.getcwd(); os.chdir(tmp_path)
    try:
        # `ko1 install --clock N` builds the variant of the mouse build and of the dongle's radio core with the same one-byte tool
        for src in ("patched_ABLODLOCKDBTRACKCLICKRX.hex", "patched_RXABSSOF_RAD.hex"):
            shutil.copyfile(os.path.join(ROOT, src), src)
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


def test_cfg_channels_report():
    class Fake:
        reads = iter((
            {"ack": [65530, 100, 0, 7, 0], "miss": [2, 0, 0, 3, 0], "table": [51, 18, 67, 37, 9], "freq": 51},
            {"ack": [14, 300, 0, 207, 0], "miss": [4, 50, 0, 3, 0], "table": [51, 18, 67, 37, 9], "freq": 18}))

        def chan_counters(self, reset=False):
            return next(self.reads)
    lines = []
    r = ko1_cfg.do_channels(Fake(), 10, out=lines.append, sleep=lambda s: None)
    assert r == {"acked": 20 + 200 + 200, "missed": 2 + 50}, (r, lines)                      # (the first counter wrapped: 65530 -> 14 is 20)
    text = "\n".join(lines)
    assert "2451 MHz (entry 0)" in text and "slots      22  acked      20  missed      2  ( 9.09 % missed)" in text, text
    assert "2418 MHz (entry 1)" in text and "(20.00 % missed)" in text and "no slots" in text and "radio FREQUENCY now 18" in text, text
    class Idle:
        def chan_counters(self, reset=False):
            return {"ack": [0] * 5, "miss": [0] * 5, "table": [0] * 5, "freq": 0}
    lines.clear()
    ko1_cfg.do_channels(Idle(), 1, out=lines.append, sleep=lambda s: None)
    assert "no slots with a frame in the window" in lines[-1], lines


def test_install_skip_tests_flag_and_builds(tmp_path, monkeypatch):
    import ko1
    monkeypatch.chdir(tmp_path)
    calls = []
    monkeypatch.setattr(ko1, "ensure_stock", lambda files: ["stock_a.hex", "stock_b.hex"][:len(files)])
    monkeypatch.setattr(ko1, "cmd_patch", lambda argv: calls.append(argv) or 0)
    monkeypatch.setattr(ko1, "check_deps", lambda: calls.append("deps") or False)        # would stop a normal install; must not be asked with --skip-tests
    monkeypatch.setattr(ko1, "_sha", lambda p: "0" * 64)
    monkeypatch.setattr(ko1, "_fw", lambda args: True)
    monkeypatch.setattr(ko1, "attach_manifest", lambda dev, src, info, skip=False: src)   # cmd_patch is faked: no image to attach to
    out = io.StringIO()
    for target in ("mouse", "dongle"):
        calls.clear()
        with contextlib.redirect_stdout(out):
            ok = ko1.install_target(target, True, True, False, skip_tests=True)
        assert ok and "deps" not in calls and calls and "--skip-tests" in calls[0], (target, calls)
    # --build: the mouse profile comes from the table; every name in it is a profile `ko1 patch` knows, with a spec in out/
    for build, (profile, _) in ko1.MOUSE_BUILDS.items():
        if profile is None:                    # `stock` flashes the official image: nothing is patched
            continue
        calls.clear()
        with contextlib.redirect_stdout(out):
            assert ko1.install_target("mouse", True, True, False, skip_tests=True, build=build)
        assert calls[0][0] == profile and "--skip-tests" in calls[0], (build, calls)
        assert profile in ko1.PROFILES and os.path.exists(os.path.join(ROOT, "out", f"patch_spec_{profile}.json")), profile
    # --screen-timeout: the dongle's application image is replaced by the variant, the radio core is untouched; the mouse refuses it
    flashed = []
    monkeypatch.setattr(ko1, "_fw", lambda args: flashed.append(args) or True)
    monkeypatch.setattr(ko1, "build_screen_variant", lambda src, t: f"{src[:-4]}_S{t}.hex")
    with contextlib.redirect_stdout(out):
        assert ko1.install_target("dongle", True, True, False, skip_tests=True, screen_timeout="10m")
    assert flashed[-1][-3:] == ["patched_RXLAYOUT_APP_S10m.hex", "patched_RXSERVO_RAD.hex", "--dry-run"], flashed[-1]
    code, text = _run_rc(ko1.main, ["install", "mouse", "--screen-timeout", "5m"])
    assert code != 0, text
    code, text = _run_rc(ko1.main, ["install", "dongle", "--screen-timeout", "banana"])
    assert code != 0, text
    code, text = _run_rc(ko1.main, ["install", "--list-builds"])
    assert code == 0 and "--build chan" in text and "ko1 cfg channels" in text, text
    code, text = _run_rc(ko1.main, ["install", "dongle", "--build", "chan"])
    assert code != 0, text
    calls.clear()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        ok = ko1.install_target("mouse", True, True, False)
    assert not ok and calls == ["deps"], calls                                             # normal install: no checks possible -> stops before building


def test_cfg_channels_watch():
    seq = [{"ack": [0] * 5, "miss": [0] * 5, "table": [14, 64, 76, 9, 49], "freq": 14}]
    for k, (a, mi) in enumerate(([[100, 100, 100, 100, 100], [1, 0, 0, 0, 0]], [[200, 200, 200, 200, 200], [1, 0, 0, 0, 0]],
                                 [[290, 290, 290, 290, 290], [40, 40, 40, 40, 40]])):
        seq.append({"ack": a, "miss": mi, "table": [14, 64, 76, 9, 49], "freq": 64})
    it = iter(seq)

    class Fake:
        def chan_counters(self, reset=False):
            return next(it)
    ticks = iter(i * 0.5 for i in range(100))
    lines = []
    ko1_cfg.do_channel_watch(Fake(), 3, 1, out=lines.append, sleep=lambda s: None, clock=lambda: next(ticks))
    text = "\n".join(lines)
    assert "hop table [14, 64, 76, 9, 49]" in lines[0], text
    assert "501 slots" in lines[1] and "1 missed ( 0.20 %)" in lines[1] and "burst" not in lines[1], text
    assert "burst" in lines[3] and "per entry [39, 40, 40, 40, 40]" in lines[3], text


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


def test_cfg_sensor_report():
    import struct
    raw = bytearray(104)
    put = lambda fmt, off, *v: struct.pack_into(fmt, raw, off - 16, *v)
    put("<IIIII", 16, 120000, 90000, 30000, 2400, 51000)                   # frames, motion, lifted, leaked frames, leaked counts
    put("<HHHHH", 36, 12, 12, 40, 7, 1); put("<H", 48, 3)                   # lift-offs, landings, spikes, bad checks
    put("<7H", 52, 0, 0, 3, 5, 4, 0, 0); put("<7H", 66, 1, 2, 4, 3, 2, 0, 0)  # landing delay / lift durations
    raw[85 - 16] = 2                                                        # ring head: entries 2.. are the oldest
    ring = [0] * 8
    ring[2] = (119000 & 0xFFFF) | 1 << 16; ring[3] = (119500 & 0xFFFF) | 3 << 16 | 40 << 24; ring[4] = (119900 & 0xFFFF) | 2 << 16
    for i, v in enumerate(ring):
        struct.pack_into("<I", raw, 88 - 16 + 4 * i, v)
    lines = []
    ko1_cfg.sens_report(bytes(raw), 4000, out=lines.append)
    text = "\n".join(lines)
    assert "120000 frames = 30.0 s at 4000 Hz" in text and "lift-offs 12, landings 12" in text, text
    assert "2400 frames" in text and "8.0 % of the lifted frames; 51000 counts leaked through (21.2 per frame)" in text, text
    assert "spikes (largest delta in one frame): >= 32 counts 40, >= 128 7, >= 512 1" in text and "failures 3" in text, text
    assert "landing to first motion: < 32 ms 3, < 128 ms 5, < 512 ms 4" in text and "lift durations: < 2 ms 1, < 8 ms 2, < 32 ms 4, < 128 ms 3, < 512 ms 2" in text, text
    assert "lift-off" in text and "landed" in text and "largest delta 160..163 counts" in text, text
    order = [l for l in lines if " s ago" in l]
    assert "lift-off" in order[0] and "spike" in order[1] and "landed" in order[2], order            # oldest first
    # an empty trace is words, not zeros everywhere
    lines.clear()
    ko1_cfg.sens_report(bytes(104), 2000, out=lines.append)
    assert "none yet" in "\n".join(lines) and " s ago" not in "\n".join(lines)
    # the command talks to the mouse: reset then read 52 words
    class M:
        def __init__(self):
            self.calls = []

        def sens_counters(self, reset=False):
            self.calls.append(reset)
            return bytes(104)

        def polling(self):
            return 4000
    class Torn(M):
        sens_torn = True
    out = []
    ko1_cfg.do_sensor(Torn(), False, out=out.append)
    assert out[0].startswith("WARNING: the mouse was lifted or landed while the counters were being read") and "sensor trace:" in out[1], out
    m = M(); out = []
    ko1_cfg.do_sensor(m, True, out=out.append); ko1_cfg.do_sensor(m, False, out=out.append)
    assert m.calls == [True, False] and "sensor trace reset" in out[0] and "sensor trace: 0 frames" in out[1], (m.calls, out)


def test_cfg_sensor_counters_detect_a_torn_read():
    import struct
    reads = {"n": 0}

    class Link:
        def xfer(self, req):
            k = req[7]
            reads["n"] += 1
            v = 21 if k in (10, 11) else k
            if reads["n"] > 52 and k in (10, 11):                       # the second reading of the event counters: the mouse landed meanwhile
                v = 22
            n = bytearray(64); n[3] = 3; n[6] = v & 0xFF; n[7] = v >> 8; n[8] = k
            return bytes(n)
    m = ko1_cfg.Mouse(Link(), 0, 1)
    raw = m.sens_counters()
    assert len(raw) == 104 and m.sens_torn is True and struct.unpack_from("<H", raw, 20)[0] == 21 and struct.unpack_from("<H", raw, 22)[0] == 21
    reads["n"] = 0
    class Calm(Link):
        def xfer(self, req):
            reads["n"] = 0
            return Link.xfer(self, req)
    m = ko1_cfg.Mouse(Calm(), 0, 1)
    m.sens_counters()
    assert m.sens_torn is False


def test_cfg_lod_trace():
    import struct

    class M:
        torn = False
        def __init__(self):
            self.lod, self.sets, self.reads = 0x99, [], 0
            self.false_lifts = {0x85: 12, 0x8F: 6, 0x99: 4, 0xA3: 1}

        def lod_raw(self):
            return self.lod

        def set_lod_raw(self, v):
            self.sets.append(v); self.lod = v

        def sens_counters(self, reset=False):
            raw = bytearray(104)
            if not reset:
                struct.pack_into("<III", raw, 0, 100000, 50000, 200)
                struct.pack_into("<H", raw, 36 - 16, self.false_lifts[self.lod])
            return bytes(raw)
    asked, lines, m = [], [], M()
    rows = ko1_cfg.do_lod_trace(m, [0x85, 0x8F, 0xA3], seconds=10, rounds=2, ask=lambda p: asked.append(p), out=lines.append, sleep=lambda s: None)
    assert m.sets == [0x85, 0x8F, 0xA3, 0xA3, 0x8F, 0x85, 0x99] and m.lod == 0x99, m.sets          # rounds alternate, the original value comes back
    assert len(asked) == 6 and [r[1] for r in rows] == [12, 6, 1, 1, 6, 12], rows
    text = "\n".join(lines)
    assert "lod-raw 0x85: 24 in 20 s  = 1.20 per s" in text and "lod-raw 0xa3: 2 in 20 s  = 0.10 per s" in text and "restored to 0x99" in text, text
    # no prompt by default: a countdown, the slide, a stop, all by timer (the sleeps are the only waiting)
    m2, naps, lines2 = M(), [], []
    ko1_cfg.do_lod_trace(m2, [0x8F], seconds=10, rounds=1, out=lines2.append, sleep=naps.append)
    assert naps == [3.0, 10, 1.0] and any("SLIDE for 10 s" in l for l in lines2) and any("STOP" in l for l in lines2), (naps, lines2)
    # a failure still restores the setting
    class Bad(M):
        def sens_counters(self, reset=False):
            raise ko1_cfg.CfgError("asleep")
    b = Bad()
    try:
        ko1_cfg.do_lod_trace(b, [0x85], seconds=1, rounds=1, ask=lambda p: None, out=lambda s: None, sleep=lambda s: None)
    except ko1_cfg.CfgError:
        pass
    assert b.lod == 0x99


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
    for prof in ("ABLODSTATSDB",):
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


def test_soak_detect_reboot():
    import ko1_soak
    base = dict.fromkeys(ko1_cfg.STATS_FIELDS, 0)
    row = lambda **kw: {"stats": dict(base, **kw), "lock_on": 1, "lock_lead": 80}
    assert ko1_soak.detect_reboot(None, row(ticks=5)) is None
    assert ko1_soak.detect_reboot(row(ticks=2000, enabled=1), row(ticks=2100, enabled=1)) is None, \
        "counters that keep climbing must not be flagged"
    r = ko1_soak.detect_reboot(row(ticks=2000, enabled=1), row(ticks=50, enabled=0))
    assert r and "ticks" in r, r
    r = ko1_soak.detect_reboot(row(ticks=2000, enabled=1), row(ticks=2050, enabled=0))
    assert r and "off" in r, r                                 # enabled flips off with no counter drop
    a, b = row(ticks=10), row(ticks=11)
    a["lock_on"], b["lock_on"], b["lock_lead"] = 0, 1, 80
    r = ko1_soak.detect_reboot(a, b)
    assert r and "lock" in r, r
    a2, b2 = row(ticks=10), row(ticks=11)
    a2["lock_on"], b2["lock_on"] = 1, 1                         # already on: no reboot signal
    assert ko1_soak.detect_reboot(a2, b2) is None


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


def test_soak_run_logs_reboot_and_link_drop():
    import ko1_soak
    m = ko1_cfg.Mouse(None, 2, 1)
    stats_plan = [dict(ticks=0, enabled=1),                                  # probe_capabilities
                  dict(ticks=1000, enabled=1), dict(ticks=2000, enabled=1),  # ticks 0, 1
                  dict(ticks=50, enabled=0), dict(ticks=60, enabled=0)]      # ticks 4, 5 (2,3 are down)
    stats_i = [0]

    def stats_fn():
        base = dict.fromkeys(ko1_cfg.STATS_FIELDS, 0)
        base.update(stats_plan[stats_i[0]]); stats_i[0] += 1
        return base
    m.stats = stats_fn
    m.lock_status = lambda: (True, 80)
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
    kinds = {e["kind"] for e in events}
    assert kinds == {"link_drop", "reboot"}, events
    drop = next(e for e in events if e["kind"] == "link_drop")
    assert (drop["start"], drop["end"], drop["duration_s"]) == (3.0, 5.0, 2.0), drop
    reboot = next(e for e in events if e["kind"] == "reboot")
    assert reboot["time"] == 5.0 and "ticks" in reboot["reason"], reboot
    assert os.path.exists(stem + ".csv") and os.path.exists(stem + ".json")
    rows = list(csv.reader(open(stem + ".csv")))
    assert rows[0][0] == "time" and len(rows) == 7                           # header + 6 ticks
    assert rows[3][2] == "0" and rows[5][2] == "1"                           # link_ok column, 0-based ticks 2/4

    summary = ko1_soak.summarize(stem, out=lambda *a: None)
    assert summary["rates"]["link_drop"]["count"] == 1 and summary["rates"]["reboot"]["count"] == 1
    cmp = ko1_soak.compare([stem], [stem], out=lambda *a: None)
    assert cmp["reboot"]["a"]["count"] == cmp["reboot"]["b"]["count"] == 1
    assert cmp["reboot"]["p"] == 1.0, "comparing a log against itself must not look significant"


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
    # the whole link: the patched mouse callback feeding the patched receiver dispatcher, with lost frames and a full send queue
    r = run_(os.path.join(out, "abs_e2e.py"), STOCK, os.path.join(out, "patched_ABLODLOCKDBTRACKCLICK.hex"), RX_RAD, built["abs"])
    assert r.returncode == 0 and "RESULT: PASS" in r.stdout, r.stdout[-1500:]
    badrx = os.path.join(d, "broken_rx.hex")
    run_(os.path.join(out, "rx_abs_patch.py"), "build", RX_RAD, "--mode", "abs", "--broken", "-o", badrx)
    r = run_(os.path.join(out, "abs_e2e.py"), STOCK, os.path.join(out, "patched_ABLODLOCKDBTRACKCLICK.hex"), RX_RAD, badrx)
    assert r.returncode != 0 and "FAIL" in r.stdout, "the end-to-end check must fail a receiver that subtracts the wrong way"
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



def test_irq_level_patch_checked_refuses_unsafe_and_installs(tmp_path, monkeypatch):
    import builtins, shutil, struct, subprocess, ko1
    out = os.path.join(ROOT, "out")
    tool = os.path.join(out, "irq_level_patch.py")
    run_ = lambda *a: subprocess.run([sys.executable, *a], capture_output=True, text=True)
    cwd = os.getcwd(); os.chdir(tmp_path)
    try:
        main = "patched_ABLODLOCKDBTRACKCLICKRX.hex"
        shutil.copyfile(os.path.join(ROOT, main), main)
        for level in (3, 4, 5, 6):
            v = ko1.build_irq_variant(main, level)
            assert v == main[:-4] + f"_Q{level}.hex" and os.path.exists(v) and not os.path.exists(v[:-4] + ".json")
            r = run_(tool, "check", main, v, "--level", str(level))
            assert r.returncode == 0 and "RESULT: PASS" in r.stdout and f"-> {level << 5:#x} (level {level}) on all three" in r.stdout and "IRQ 418, 421 and 308" in r.stdout, r.stdout
            assert run_(tool, "check", main, v, "--level", str(level % 4 + 3)).returncode != 0        # a wrong level fails
            assert run_(tool, "check", main, main, "--level", str(level)).returncode != 0            # the unchanged file fails
        # the stub: `movs r1, #P; b.w irq_connect`, and a damaged stub or a damaged call site fails the check
        v = main[:-4] + "_Q3.hex"
        base, img = ko1_flash.load_hex(v)
        stub = bytes(img).find(bytes.fromhex("0021e7f7fdbc"))
        assert stub > 0
        for off in (stub, stub + 3):
            bad = bytearray(img); bad[off] ^= 0x01
            base_, _ = ko1_flash.load_hex(main)
            assert not _hex_check_ok(tool, main, bytes(bad), base, tmp_path, 3), off
        # the button interrupt (IRQ 308) must move with the other two: a build that leaves only that site at stock fails the check
        site = 0x0E0699D0 - base
        assert bytes(img[site:site + 2]) == bytes.fromhex("0021"), bytes(img[site:site + 2]).hex()     # movs r1, #0 (level 3), was movs r1, #4
        bad = bytearray(img); bad[site] = 0x04
        assert not _hex_check_ok(tool, main, bytes(bad), base, tmp_path, 3)
        # refused: a level the kernel's interrupt lock would not mask, the stock level, a build without room, a second application
        for lv in ("2", "0", "7"):
            assert run_(tool, "spec", main, "--level", lv, "-o", "x.json").returncode != 0
        assert "kernel" in run_(tool, "spec", main, "--level", "2", "-o", "x.json").stderr
        r = run_(tool, "spec", os.path.join(ROOT, "patched_ABLODLOCKDBTRACKCLICKLATRX.hex"), "-o", "x.json")
        assert r.returncode != 0 and "no room" in r.stderr + r.stdout
        assert run_(tool, "spec", v, "-o", "x.json").returncode != 0
        assert run_(tool, "spec", RX_RAD, "-o", "x.json").returncode != 0                            # not the mouse image
        # the stock image works too, and a build with a little free tail (SENS: 14 bytes) takes the 8-byte stub
        for src in (STOCK, os.path.join(ROOT, "patched_ABLODLOCKDBTRACKCLICKSENSRX.hex")):
            r = run_(tool, "spec", src, "-o", "s.json")
            assert r.returncode == 0, r.stderr
    finally:
        os.chdir(cwd)
    # `ko1 install mouse --irq-level 3` flashes exactly that variant; the dongle refuses the flag
    monkeypatch.chdir(tmp_path)
    sim, base, img = fresh_sim()
    mb, mi = sim.regions[None]
    sim.regions[None] = (mb, mi + bytearray(b"\xff" * 0x1000))
    code, out_ = _run_rc(ko1.main, ["install", "mouse", "--yes", "--irq-level", "3"])
    assert code == 0 and "hardware level 3" in out_ and "mouse: done." in out_, out_
    pb, pimg = ko1_flash.load_hex(_flashed("patched_ABLODLOCKDBTRACKCLICKRX_Q3.hex"))
    assert bytes(sim.regions[None][1][:len(pimg)]) == pimg
    code, out_ = _run_rc(ko1.main, ["install", "dongle", "--irq-level", "3"])
    assert code != 0 and "--irq-level is for the mouse" in out_


def _hex_check_ok(tool, src, data, base, tmp_path, level):
    """Write `data` (an image at `base`) as a hex file next to src, and return whether irq_level_patch check accepts it."""
    import subprocess
    out = str(tmp_path / "damaged.hex")
    lines = []
    for off in range(0, len(data), 16):
        chunk = data[off:off + 16]
        a = base + off
        if off == 0 or (a >> 16) != ((a - 16) >> 16):
            lines.append(_ihex(0, 0, 4, struct.pack(">H", a >> 16)))
        lines.append(_ihex(len(chunk), a & 0xFFFF, 0, chunk))
    lines.append(":00000001FF")
    open(out, "w").write("\n".join(lines) + "\n")
    return subprocess.run([sys.executable, tool, "check", src, out, "--level", str(level)], capture_output=True, text=True).returncode == 0


def _ihex(n, addr, typ, data):
    body = bytes([n, addr >> 8, addr & 0xFF, typ]) + bytes(data)
    return ":" + body.hex().upper() + f"{(-sum(body)) & 0xFF:02X}"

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


def _pl_ring(changes, ts_now):
    """A pin-logger dump: the rest state at tick 1, then [(tick, {pin: level})] applied in order."""
    bit = ko1_cfg.PL_BIT
    lv = {"P0.08": 0, "P0.05": 1, "P2.10": 0, "P2.09": 1}
    raw = bytearray(ko1_cfg.PL_BYTES)
    raw[8:12] = ts_now.to_bytes(4, "little")
    rows = [(1, dict(lv))]
    for ts, ch in changes:
        lv.update(ch)
        rows.append((ts, dict(lv)))
    for k, (ts, l) in enumerate(rows):
        st = sum(v << bit[n] for n, v in l.items())
        raw[ko1_cfg.PL_RING_AT + 8 * k:ko1_cfg.PL_RING_AT + 8 * k + 8] = st.to_bytes(4, "little") + ts.to_bytes(4, "little")
    return bytes(raw)


def test_slam_capture_reads_presses_and_the_summary_compares_them():
    # 8 kHz: one tick 125 us. A slam: both NC open 1 tick apart, left also closes NO for 2 ticks, all back within 1 ms.
    slam = _pl_ring([(100, {"P0.08": 1, }), (101, {"P2.10": 1}), (102, {"P0.05": 0}), (104, {"P0.05": 1}), (106, {"P0.08": 0}), (107, {"P2.10": 0})], 400)
    c = ko1_cfg.slam_capture(slam, 125.0)
    assert [p["full"] for p in c["L"]] == [True] and [p["full"] for p in c["R"]] == [False]
    assert c["L"][0]["ms"] == 0.75 and c["L"][0]["travel_ms"] == 0.25 and c["L"][0]["no_ms"] == 0.25 and c["both_ms"] == 0.125
    assert "both buttons, 0.12 ms apart" in ko1_cfg.slam_line(c) or "both buttons, 0.13 ms apart" in ko1_cfg.slam_line(c)
    # a real click: left only, 40 ms; one still held when the capture ends
    click = ko1_cfg.slam_capture(_pl_ring([(10, {"P0.08": 1}), (14, {"P0.05": 0}), (330, {"P0.05": 1}), (334, {"P0.08": 0})], 600), 125.0)
    assert click["L"][0]["ms"] == 40.5 and click["both_ms"] is None and not click["R"]
    held = ko1_cfg.slam_capture(_pl_ring([(10, {"P0.08": 1}), (12, {"P0.05": 0})], 210), 125.0)
    assert held["L"][0]["held"] and held["L"][0]["ms"] == 25.0
    lines = ko1_cfg.slam_summary([("slam", c), ("slam", c), ("air", click), ("pad", click)])
    text = "\n".join(lines)
    assert "Slam, no finger on the buttons (2 captures)" in text and "both buttons within 2 ms: 2" in text
    assert "1. full throws: 2 of 4 slam presses" in text and "Safe mode alone is not enough" in text
    assert "2. length separates them: the longest slam press is 0.75 ms, the shortest real click 40.50 ms" in text and "N = 20.6 ms" in text
    assert "3. both buttons at once: 2 of 2 slams, 0 of 2 clicks. A usable sign" in text
    # overlap: a slam as long as a click
    long_slam = ko1_cfg.slam_capture(_pl_ring([(10, {"P0.08": 1}), (11, {"P0.05": 0}), (400, {"P0.05": 1}), (401, {"P0.08": 0})], 500), 125.0)
    assert "length does not separate them" in "\n".join(ko1_cfg.slam_summary([("slam", long_slam), ("pad", click)]))
    # NC only slams: safe mode already rejects them
    nc_only = ko1_cfg.slam_capture(_pl_ring([(10, {"P0.08": 1}), (12, {"P0.08": 0})], 100), 125.0)
    assert "Safe mode already rejects every slam" in "\n".join(ko1_cfg.slam_summary([("slam", nc_only), ("pad", click)]))
    assert "no slam closed a contact" in "\n".join(ko1_cfg.slam_summary([("slam", ko1_cfg.slam_capture(_pl_ring([], 100), 125.0)), ("pad", click)]))


def test_slamtest_session_runs_the_groups_in_turn_and_saves(tmp_path):
    class M:
        def __init__(self, dumps):
            self.dumps, self.log = list(dumps), []
        def pinlog_start(self):
            self.log.append("start")
        def pinlog_stop(self):
            self.log.append("stop")
        def pinlog_read(self):
            return self.dumps.pop(0)
    slam = _pl_ring([(100, {"P0.08": 1}), (101, {"P2.10": 1}), (102, {"P0.05": 0}), (104, {"P0.05": 1}), (106, {"P0.08": 0}), (107, {"P2.10": 0})], 400)
    click = _pl_ring([(10, {"P0.08": 1}), (14, {"P0.05": 0}), (330, {"P0.05": 1}), (334, {"P0.08": 0})], 600)
    m = M([slam, slam, slam, click, click])                         # the second slam capture is redone
    answers = iter(["", "", "", "r", "", "", "", "", "s", "", "", "s"])    # slam 1; slam 2 redone, then taken; air 1; air 2 skipped; pad 1; pad 2 skipped
    out, save = [], str(tmp_path / "s.json")
    caps = ko1_cfg.slamtest(m, ["slam", "air", "pad"], 2, 8000, ask=lambda p: next(answers), say=out.append, save=save)
    assert [g for g, _ in caps] == ["slam", "slam", "air", "pad"] and m.log.count("start") == 5
    text = "\n".join(out)
    assert "Click in the air" in text and "2. length separates them" in text and "saved to" in text
    out2 = []
    again = ko1_cfg.slamtest_from(save, say=out2.append)
    assert [g for g, _ in again] == ["slam", "slam", "air", "pad"] and out2 == out[-len(out2):]
    code, o = run(ko1_cfg.main, ["slamtest", "--from", save])
    assert code == 0 and "3. both buttons at once: 2 of 2 slams" in o, o
    out4 = []
    ko1_cfg.slamtest(M([click]), ["pad"], 1, 8000, ask=lambda p: "", say=out4.append, save=save)      # an existing file is never overwritten
    assert len(ko1_cfg.slamtest_from(save, say=lambda l: None)) == 4                                   # the first session is still there
    newer = [f for f in os.listdir(tmp_path) if f.startswith("s-") and f.endswith(".json")]
    assert len(newer) == 1 and len(ko1_cfg.slamtest_from([save, str(tmp_path / newer[0])], say=lambda l: None)) == 5
    out3 = []
    ko1_cfg.slamtest(M([]), ["slam"], 3, 4000, ask=lambda p: "q", say=out3.append)
    assert "stopped early" in "\n".join(out3) and "set 8 kHz first" in "\n".join(out3)
