"""out/manifest_patch.py + ko1_manifest.py: the build manifest in both firmwares, read through the real command sites, and `ko1 features installed`."""
import os
import struct
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "out"), os.path.join(ROOT, "work")]
DSTOCK = os.path.join(ROOT, "official-firmware", "54H_dongle_Cpurad_App_v01.09.02.05.hex")
MSTOCK = os.path.join(ROOT, "official-firmware", "54H_mouse_Cpurad_App_v01.09.02.05.hex")
INFO = {"ko1": "0.3.1+gabc1234", "built": "2026-11-17T12:00:00Z", "features": ["fix-a", "rlock", "xtal"], "base": "X",
        "options": {"clock": 128, "channels": [2478, 2478, 2478, 2478, 2478], "modules": {"rlock.lead": 64}}}


@pytest.fixture(scope="module")
def mp():
    import manifest_patch
    return manifest_patch


def test_round_trip_and_damage(mp):
    raw = mp.make(INFO)
    assert mp.parse(raw) == INFO and mp.total_len(raw[:12]) == len(raw)
    bad = bytearray(raw)
    bad[-1] ^= 1
    with pytest.raises(ValueError):
        mp.parse(bytes(bad))
    with pytest.raises(ValueError):
        mp.parse(b"\0" * 20)


@pytest.mark.parametrize("dev, path", [("dongle", DSTOCK), ("mouse", MSTOCK)])
def test_reader_through_the_real_site(mp, dev, path):
    if not os.path.exists(path):
        pytest.skip(f"{os.path.basename(path)} not built here")
    base, data = mp.load(path)
    img, loc = mp.build(dev, base, data, INFO)
    assert mp.find(dev, base, img) == dict(INFO, dev=dev, pre_sha256=loc["info"]["pre_sha256"])
    F = []
    n = mp.check_image(dev, base, data, img, F.append, info=INFO)
    assert n > 30 and not F, F[:3]
    if dev == "mouse":
        assert loc["stock"] == (path == MSTOCK)


@pytest.mark.parametrize("dev, path, mut", [("dongle", DSTOCK, m) for m in ("page", "bound", "copy")]
                         + [("mouse", MSTOCK, m) for m in ("bound", "squal", "nolen", "copy")])
def test_every_mutation_is_caught(mp, dev, path, mut):
    if not os.path.exists(path):
        pytest.skip(f"{os.path.basename(path)} not built here")
    base, data = mp.load(path)
    img, _ = mp.build(dev, base, data, INFO, mut)
    F = []
    try:
        mp.check_image(dev, base, data, img, F.append)
    except Exception as x:
        F.append(str(x))
    assert F, mut


def test_stored_code_matches_the_assembler(mp):
    pytest.importorskip("keystone")
    for name, f in mp.PARTS.items():
        assert mp.ks_asm(f(), 0x0E0C8800).hex() == mp.STORED[name], name
        assert mp.ks_asm(f(), 0x0E0C9F30) == mp.ks_asm(f(), 0x0E0C8800), name


def test_installed_end_to_end(mp):
    """ko1_manifest's page reads against the real readers in emulation: the dongle's command and the mouse's GET 0x96 site."""
    import ko1_manifest as km
    for dev, path, page in (("dongle", DSTOCK, mp.D_PAGE), ("mouse", MSTOCK, mp.M_PAGE)):
        base, data = mp.load(path)
        img, loc = mp.build(dev, base, data, INFO)
        e = mp.Emu(base, img)
        if dev == "dongle":
            e.uc.mem_write(mp.locate(dev, base, data)["target"], bytes.fromhex("4ff0ff337047"))

            def fetch(p):
                e.uc.mem_write(mp.D_REPLY, bytes([0xA0, 0, 0, 2, 6, mp.D_CMD, p]) + bytes(57))
                e.run(loc["stub"], 0x23030000, {"r3": 0, "lr": 0x23030001})
                n = bytes(e.uc.mem_read(mp.D_REPLY, 64))
                return bytes(n[8:8 + page]) if n[6] == mp.MARK and n[7] == p else None
        else:
            e.uc.mem_write(mp.M_SQUAL_POST, bytes.fromhex("7047"))

            def fetch(p):
                e.uc.mem_write(0x23020000, bytes([0, 0, 2, mp.M_REQ_LEN, 1, 0x96, 1, mp.MARK, p]) + bytes(55))
                r = e.run(mp.M_GET_SITE, mp.M_REPLY_DONE, {"r4": 0x23020000, "lr": 0x0E067101})
                n = bytes(e.uc.mem_read(0x23020000, 64))
                return bytes(n[8:8 + page]) if r["r3"] == mp.M_REP_LEN and n[6] == mp.MARK and n[7] == p else None
        m = km.read_pages(fetch, page)
        assert m["features"] == INFO["features"] and m["ko1"] == INFO["ko1"] and m["dev"] == dev
        assert any("rlock" in line for line in km.lines(dev, m))


def test_install_command_recorded(monkeypatch):
    """The manifest carries the `ko1 install` line that built it, with the build switches from the environment (not the job count) in front."""
    import ko1
    import ko1_manifest
    cmd = ko1.install_command(["mouse", "--frame-lock", "--click-left", "fast", "a b"],
                              {"KO1_MOUSE_LATREC": "1", "HYPERDRAKO_JOBS": "4", "HOME": "/root"})
    assert cmd == "KO1_MOUSE_LATREC=1 ko1 install mouse --frame-lock --click-left fast 'a b'"
    monkeypatch.setattr(ko1, "INSTALL_CMD", cmd)
    m = ko1.manifest_info("mouse", "source", {"on": None}, {"clock": 128})
    assert m["command"] == cmd
    assert any(line == "  install: " + cmd for line in ko1_manifest.lines("mouse", m))
    monkeypatch.setattr(ko1, "INSTALL_CMD", None)
    assert "command" not in ko1.manifest_info("mouse", "source", {"on": None}, {})
