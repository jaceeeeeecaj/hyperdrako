"""The lean phase lock (out/plock_patch.py): profiles ABLODSDSPLOCK and ABLODSDSPLOCKPATH."""
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "out"), os.path.join(ROOT, "work")]
STOCK = os.path.join(ROOT, "official-firmware", "54H_mouse_Cpurad_App_v01.09.02.05.hex")


def test_shipped_hexes_are_the_spec_and_pass_every_check():
    import plock_patch as pp
    import ko1_flash
    stock = pp.sp.load_image(STOCK)
    for prof, path in (("ABLODSDSPLOCK", False), ("ABLODSDSPLOCKPATH", True)):
        img = ko1_flash.load_hex(os.path.join(ROOT, f"patched_{prof}.hex"))[1]
        assert bytes(img) == pp.build(stock, path)[0]
        assert json.load(open(os.path.join(ROOT, "out", f"patch_spec_{prof}.json")))["image_sha256"] == __import__("hashlib").sha256(bytes(img)).hexdigest()
        fails = []
        pp.check(stock, bytes(img), fails.append, quick=True, verbose=False)
        assert not fails, fails[:5]
        r = subprocess.run([sys.executable, "out/verify_patch.py", STOCK, f"patched_{prof}.hex", f"out/patch_spec_{prof}.json"], cwd=ROOT, capture_output=True, text=True, timeout=600)
        assert "RESULT: PASS" in r.stdout, r.stdout[-800:]


def test_every_mutation_is_caught_by_a_check():
    import plock_patch as pp
    stock = pp.sp.load_image(STOCK)
    for mut in pp.BROKEN:
        img, addrs = pp.build(stock, True, mut)
        fails = []
        pp.check(stock, img, fails.append, quick=True, verbose=False, addrs=addrs)
        assert fails, mut


def test_hot_path_against_the_main_build():
    import hotpath_ledger as hl
    lean, main, base = (hl.mouse_rows(os.path.join(ROOT, f"patched_{p}.hex")) for p in ("ABLODSDSPLOCK", "ABLODLOCKDBTRACKCLICKRX", "ABLODSDS"))
    k = f"slot end: idle, mean of {hl.IDLE_SLOTS}"
    assert lean[k]["pre"] <= 10 < main[k]["pre"]
    assert lean[k]["total"] - base[k]["total"] <= 14 < main[k]["total"] - base[k]["total"]        # (the gate of out/plock_patch.py check_ledger)
    for row in ("read timer interrupt", "SPI end interrupt", "motion sample: sum and send", "button edge: left press"):
        assert lean[row]["total"] == base[row]["total"], row


def test_features_resolve_to_the_profiles():
    import ko1_features as kf
    on, _ = kf.resolve("mouse", "fix-a,fix-b,lod,sds,plock,path")
    assert kf.mouse_plan(on, ROOT)["profile"] == "ABLODSDSPLOCKPATH"
    on, _ = kf.resolve("mouse", "fix-a,fix-b,lod,sds,plock")
    assert kf.mouse_plan(on, ROOT)["profile"] == "ABLODSDSPLOCK"
    import pytest
    with pytest.raises(kf.FeatureError):
        kf.resolve("mouse", "fix-a,fix-b,lod,sds,plock,lock")
    on, _ = kf.resolve("mouse", "fix-a,fix-b,lod,path")              # (modules since 2026-11-02: path needs no lock)
    assert kf.mouse_plan(on, ROOT)["generate"]["modular"]
    import ko1
    assert "lean" not in ko1.MOUSE_BUILDS and "ABLODSDSPLOCKPATH" in ko1.PROFILES          # (no named build: it is the module selection fix-a,fix-b,lod,sds,plock,path)


def test_cfg_reads_the_counters():
    import ko1_cfg

    class L:
        mark = 0x52

        def xfer(self, p, **kw):
            n = bytearray(p)
            n[3] = 3
            if 0xE0 <= p[7] <= 0xE4:
                import struct
                blk = struct.pack("<36H", *([0] * 7 + [40, 2] + [0] * 7), *([0] * 8 + [42] + [0] * 7), 3, 61, 5, 0) + bytes(8)
                n[3] = 16
                n[6:22] = blk[16 * (p[7] - 0xE0):16 * (p[7] - 0xE0) + 16]
                return bytes(n)
            if p[7] == 0xE8:
                n[3], n[6] = 1, 1
                return bytes(n)
            n[6:9] = {0xF5: bytes([2, 0x34, 0x01]), 0xF4: bytes([0, 7, 0]), 0xFA: bytes([1, 80, 0]), 0xF3: bytes([0xFA, 0xF8, 0xFC]), 0xF2: bytes([0, 9, 0]), 0xEF: bytes([0, self.mark, 0])}[p[7]]
            return bytes(n)
    m = ko1_cfg.Mouse(L(), 0, 1)
    assert m.plock_counters() == {"corrections": 0x134, "faults": 2, "parity": 7, "expected": 0, "outlier_pending": 0, "outliers_skipped": 9}
    out = []
    ko1_cfg.do_plockstat(m, 1, out=out.append, sleep=lambda s: None)
    text = "\n".join(out)
    assert m.plock_ref() == "entry"
    assert "lead 80 us, measured entry" in out[0] and "min -8 us, max -4 us, last -6 us" in text and "learned offset +0 us" in text
    assert m.plock_errors() == {"last": -6, "min": -8, "max": -4}
    text = "\n".join(out)
    assert "-8..-1:40  +0..+7:2" in text and "+0..+7:42" in text and "handler time 3..61 us" in text and "still set after the handler: 5" in text, text


def test_cfg_reads_the_diagnostic_build():
    import ko1_cfg
    import struct
    state = {"mode": 0}

    class L:
        def xfer(self, p, **kw):
            n = bytearray(p)
            n[3] = 3
            c = p[7]
            if 0xE0 <= c <= 0xE4:
                blk = struct.pack("<36H", *([0] * 3 + [50, 7] + [0] * 11), *([0] * 5 + [60] + [0] * 10), 0xFFFF, 0, 0, 0) + bytes(8)
                n[3] = 16
                n[6:22] = blk[16 * (c - 0xE0):16 * (c - 0xE0) + 16]
                return bytes(n)
            if c in (0xF1, 0xF0, 0xEE, 0xE8):
                state["mode"] = {0xF1: 0, 0xF0: 1, 0xEE: 2}.get(c, state["mode"])
                n[3], n[6] = 1, 1
                return bytes(n)
            n[6:9] = {0xF5: bytes([0, 0, 0]), 0xF4: bytes([0xF5, 0, 0]), 0xFA: bytes([1, 80, 0]), 0xF3: bytes([0xEC, 0xEA, 0xEE]), 0xF2: bytes([0, 0, 0]),
                      0xEF: bytes([state["mode"], 0x53, 0])}[c]
            return bytes(n)
    m = ko1_cfg.Mouse(L(), 0, 1)
    assert m.plock_ref() == "entry" and m.plock_ref("measure") == "measure" and m.plock_ref("learn") == "learn"
    import pytest
    with pytest.raises(ko1_cfg.CfgError):
        m.plock_ref("after")
    out = []
    ko1_cfg.do_plockstat(m, 1, out=out.append, sleep=lambda s: None)
    text = "\n".join(out)
    assert "measured learn" in out[0] and "-10..-9:50  -8..-7:7" in text and "-24..-17:60" in text and "handler time" not in text, text


def test_cfg_reads_the_frequency_lock():
    import ko1_cfg
    import struct

    class L:
        def xfer(self, p, **kw):
            n = bytearray(p)
            n[3] = 3
            c = p[7]
            if 0xE0 <= c <= 0xE4:
                blk = struct.pack("<36H", *([0] * 16), *([0] * 5 + [60] + [0] * 10), 0xFFFF, 0, 0, 0) + bytes(8)
                n[3] = 16
                n[6:22] = blk[16 * (c - 0xE0):16 * (c - 0xE0) + 16]
                return bytes(n)
            if c in (0xF1, 0xF0, 0xE8):
                n[3], n[6] = 1, 1
                return bytes(n)
            n[6:9] = {0xF5: bytes([0, 2, 0]), 0xF4: bytes([0xF5, 0, 0]), 0xFA: bytes([1, 80, 0]), 0xF3: bytes([0xEC, 0xEA, 0xEE]), 0xF2: bytes([0, 0, 0]),
                      0xEF: bytes([0, 0x54, 0]), 0xED: bytes([7]) + struct.pack("<h", -2176), 0xEC: bytes([1, 0, 0])}[c]
            return bytes(n)
    m = ko1_cfg.Mouse(L(), 0, 1)
    assert m.plock_ref() == "entry" and m.plock_trim() == -8.5
    import pytest
    with pytest.raises(ko1_cfg.CfgError):
        m.plock_ref("learn")
    out = []
    ko1_cfg.do_plockstat(m, 1, out=out.append, sleep=lambda s: None)
    text = "\n".join(out)
    assert m.plock_clock() == {"state": "xtal", "done": True, "result": 0} and "read clock: xtal (switched)" in text
    assert "frequency trim -8.50 ticks per read (-0.531 us; -2125 ppm" in text and "-24..-17:60" in text and "first check after a clear" not in text, text
