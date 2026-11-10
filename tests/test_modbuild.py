"""out/modbuild.py: the mouse firmware as independent modules."""
import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "out"), os.path.join(ROOT, "work")]
STOCK = os.path.join(ROOT, "official-firmware", "54H_mouse_Cpurad_App_v01.09.02.05.hex")


@pytest.fixture(scope="module")
def mb():
    import modbuild
    return modbuild


@pytest.fixture(scope="module")
def stock(mb):
    return mb.sp.load_image(STOCK)


def test_composer_reproduces_the_shipped_builds(mb, stock):
    import ko1_flash
    for on, hexf in ((("fix-a", "fix-b", "lod", "sds"), "patched_ABLODSDS.hex"), (("fix-a", "fix-b", "lod", "sds", "plock", "path"), "patched_ABLODSDSPLOCKPATH.hex"),
                     (("fix-a", "fix-b", "lod", "sds", "plock"), "patched_ABLODSDSPLOCK.hex")):
        assert mb.compose(stock, on)[0] == bytes(ko1_flash.load_hex(os.path.join(ROOT, hexf))[1]), hexf


@pytest.mark.parametrize("on,opts", [(("debounce-fixed",), {}), (("debounce-fixed",), {"debounce-fixed.pre": "stock", "debounce-fixed.post": "12", "debounce-fixed.plock": "3"}),
                                     (("fps-fixed",), {"fps-fixed": "13.3k-b"}), (("sds",), {}), (("path",), {}), (("plock",), {}),
                                     (("lod", "debounce-fixed", "fps-fixed", "path"), {"fps-fixed": "8k", "debounce-fixed.post": "6"}),
                                     (("click-core",), {"click-core.right": "fast"}), (("fix-a", "fix-b", "lod", "sds", "plock", "path", "click-core"), {}),
                                     (("abs",), {}), (("fix-a", "fix-b", "lod", "sds", "xtal"), {}), (("fix-a", "fix-b", "lod", "sds", "ce-static", "fps-fixed"), {"fps-fixed": "13.3k-b"}), (("fix-a", "fix-b", "lod", "sds", "plock", "xtal", "path"), {"plock.lead": "104"}), (("fix-a", "fix-b", "lod", "sds", "plock", "path", "abs", "click-core"), {}),
                                     (("anti-slam",), {"anti-slam.window": "40"}), (("click-core", "anti-slam"), {}),
                                     (("click-core", "anti-slam"), {"anti-slam.window": "60", "click-core.left": "fast"}),
                                     (("click-core", "anti-slam"), {"anti-slam.minlift": "0", "click-core.right": "fast"}),
                                     (("click-core", "anti-slam"), {"anti-slam.pair": "0", "anti-slam.lifted": "on"}),
                                     (("click-core", "anti-slam"), {"click-core.left": "fast", "click-core.right": "fast", "anti-slam.pair": "12"}),
                                     (("click-core", "anti-slam"), {"click-core.right": "stock"}),
                                     (("path", "eager-wake"), {}), (("path", "eager-wake"), {"eager-wake.idle": "3"}),
                                     (("fix-a", "fix-b", "lod", "sds", "plock", "path", "eager-wake", "click-core"), {}),
                                     (("fix-a", "fix-b", "lod", "sds", "debounce-fixed", "fps-fixed", "plock", "path", "abs", "click-core", "anti-slam"), {"anti-slam.window": "35", "anti-slam.minlift": "12"})])
def test_each_module_and_mixes_pass_and_catch_their_mutations(mb, stock, on, opts, tmp_path):
    img, _, addrs = mb.compose(stock, on, opts)
    fails = []
    mb.check(stock, img, on, opts, fails.append, verbose=False)
    assert not fails, fails[:4]
    clean = img
    for m in on:
        for mut in mb.MODULES[m].mutations:
            mi, _, ma = mb.compose(stock, on, opts, (m, mut))
            if mi == clean:
                continue
            f = []
            mb.check(stock, mi, on, opts, f.append, addrs=ma, verbose=False)
            assert f, (m, mut)
    s = mb.spec(stock, on, opts)
    sj, hx = tmp_path / "s.json", tmp_path / "p.hex"
    json.dump(s, open(sj, "w"))
    r = subprocess.run([sys.executable, "out/apply_patch.py", STOCK, str(sj), str(hx)], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    r = subprocess.run([sys.executable, "out/verify_patch.py", STOCK, str(hx), str(sj)], cwd=ROOT, capture_output=True, text=True, timeout=600)
    assert "RESULT: PASS" in r.stdout, r.stdout[-600:]


def test_fixed_modules_cost_nothing(mb, stock, tmp_path):
    import hotpath_ledger as hl
    import ko1_flash
    p = str(tmp_path / "p.hex")
    ko1_flash.write_hex(p, mb.IMAGE_BASE, mb.compose(stock, ("fix-a", "fix-b", "lod", "sds", "debounce-fixed", "fps-fixed"), {"fps-fixed": "13.3k"})[0])
    a, b = hl.mouse_rows(p), hl.mouse_rows(STOCK)
    assert all((a[k]["total"], a[k]["periph"]) == (b[k]["total"], b[k]["periph"]) for k in b)


def test_anti_slam_is_the_stock_window_alone_and_a_hold_with_click_core(mb, stock):
    """Alone at the default it changes nothing; the window is one immediate at the landing lockout; with click-core it adds a landing hook, a lift hook and the hold
    test (lifted or window open), and with the window closed and the mouse down the core is indistinguishable from the selection without it (the check counts the
    instructions). minlift, pair and lifted are click-core options: refused without it; pair also needs both buttons in fast / safe mode, and turns itself off
    by default when one is stock."""
    assert mb.compose(stock, ("anti-slam",))[0] == bytes(stock)
    img, edits, _ = mb.compose(stock, ("anti-slam",), {"anti-slam.window": "40"})
    assert [(e["address"], e["new_bytes"]) for e in edits] == [("0x0E068A5A", "28")]
    assert img[mb.AS_SITE - mb.IMAGE_BASE:mb.AS_SITE - mb.IMAGE_BASE + 2] == bytes([40, 0x21])
    with_as, _, addrs = mb.compose(stock, ("click-core", "anti-slam"))
    without, _, _ = mb.compose(stock, ("click-core",))
    assert "WLND" in addrs and "WLFT" in addrs and with_as != without
    assert mb.compose(stock, ("click-core", "anti-slam"), {"anti-slam.window": "28"})[0] == with_as          # the default is the stock 28 ms
    for bad in ("0", "256", "abc", "-3"):
        with pytest.raises(ValueError):
            mb.compose(stock, ("anti-slam",), {"anti-slam.window": bad})
    with pytest.raises(ValueError):
        mb.compose(stock, ("click-core",), {"anti-slam.window": "40"})                 # an option for a module that is not selected
    assert mb.compose(stock, ("click-core", "anti-slam"), {"anti-slam.minlift": str(mb.AS_MINLIFT)})[0] == with_as
    assert mb.compose(stock, ("click-core", "anti-slam"), {"anti-slam.minlift": "0"})[0] != with_as
    for bad in ("-1", "256", "x"):
        with pytest.raises(ValueError):
            mb.compose(stock, ("click-core", "anti-slam"), {"anti-slam.minlift": bad})
    with pytest.raises(ValueError):
        mb.compose(stock, ("anti-slam",), {"anti-slam.minlift": "5"})                  # without click-core the stock lockout runs on every landing
    assert mb.compose(stock, ("click-core", "anti-slam"), {"anti-slam.pair": str(mb.AS_PAIR), "anti-slam.lifted": "off"})[0] == with_as   # the defaults
    assert mb.compose(stock, ("click-core", "anti-slam"), {"anti-slam.pair": "0"})[0] != with_as
    for k, bad in (("anti-slam.pair", "32"), ("anti-slam.pair", "-1"), ("anti-slam.lifted", "yes")):
        with pytest.raises(ValueError):
            mb.compose(stock, ("click-core", "anti-slam"), {k: bad})
    for k, v in (("anti-slam.pair", "5"), ("anti-slam.lifted", "on")):
        with pytest.raises(ValueError):
            mb.compose(stock, ("anti-slam",), {k: v})
    with pytest.raises(ValueError):
        mb.compose(stock, ("click-core", "anti-slam"), {"click-core.right": "stock", "anti-slam.pair": "5"})    # a stock button is not read by the core
    assert mb.AntiSlam().pair(mb.Ctx(stock, ("click-core", "anti-slam"), {"click-core.right": "stock"})) == 0


def test_eager_wake_needs_path_and_its_window(mb, stock):
    with pytest.raises(ValueError):
        mb.compose(stock, ("eager-wake",))                                        # the arming runs in the direct path
    for bad in ("0", "201", "x"):
        with pytest.raises(ValueError):
            mb.compose(stock, ("path", "eager-wake"), {"eager-wake.idle": bad})
    img, _, addrs = mb.compose(stock, ("path", "eager-wake"))
    assert mb.compose(stock, ("path", "eager-wake"), {"eager-wake.idle": "8"})[0] == img          # 8 is the default
    assert img[mb.EW_VEC - mb.IMAGE_BASE:mb.EW_VEC - mb.IMAGE_BASE + 4] == (addrs["WEWV"] | 1).to_bytes(4, "little")
    assert all(addrs[f] >= mb.sp.TAIL for f in ("WEWV", "WEWA", "WEWI"))
    assert mb.compose(stock, ("path",))[0] != img and mb.compose(stock, ("path",))[0][mb.EW_VEC - mb.IMAGE_BASE:mb.EW_VEC - mb.IMAGE_BASE + 4] == (mb.EW_SHIM | 1).to_bytes(4, "little")


def test_bad_options_and_clashes_are_refused(mb, stock):
    with pytest.raises(ValueError):
        mb.compose(stock, ("debounce-fixed",), {"debounce-fixed.post": "500"})
    with pytest.raises(ValueError):
        mb.compose(stock, ("debounce-fixed",), {"debounce-fixed.pre": "panel"})
    with pytest.raises(ValueError):
        mb.compose(stock, ("fps-fixed",), {"fps-fixed": "99k"})
    with pytest.raises(ValueError):
        mb.compose(stock, ("sds",), {"fps-fixed": "8k"})            # an option for a module that is not selected
    with pytest.raises(ValueError):
        mb.compose(stock, ("click-core",), {"click-core.left": "stock", "click-core.right": "stock"})
    with pytest.raises(ValueError):
        mb.compose(stock, ("click-core",), {"click-core.left": "turbo"})


def test_features_plan_and_options():
    import ko1_features as kf
    on, _ = kf.resolve("mouse", "lod,debounce-fixed,fps-fixed")
    p = kf.mouse_plan(on, ROOT, {"fps-fixed": "13.3k"})
    assert p["profile"] is None and p["generate"]["modular"] and p["name"].startswith("LODDBFFPSF_")
    assert kf.mouse_plan(*kf.resolve("mouse", "fix-a,fix-b,lod,sds")[:1], ROOT)["profile"] == "ABLODSDS"
    with pytest.raises(kf.FeatureError):
        kf.mouse_plan(on, ROOT, {"fps-fixed": "99k"})
    with pytest.raises(kf.FeatureError):
        kf.resolve("mouse", "debounce-fixed,db")
    with pytest.raises(kf.FeatureError):
        kf.mouse_plan(kf.resolve("mouse", "lock,db")[0], ROOT, {"fps-fixed": "8k"})
    assert kf.options_from({}, "debounce-fixed.post=8,fps-fixed=8k") == {"debounce-fixed.post": "8", "fps-fixed": "8k"}
    # abs: the module combines with the others and needs an abs dongle; the rejected standalone is `abslite` now
    on, _ = kf.resolve("mouse", "fix-a,fix-b,lod,sds,plock,path,abs")
    assert kf.mouse_plan(on, ROOT)["generate"]["modular"]
    assert kf.mouse_plan(kf.resolve("mouse", "abslite")[0], ROOT)["profile"] == "ABSLITE"
    with pytest.raises(kf.FeatureError):
        kf.resolve("mouse", "abs,abslite")
    assert any("abs" in m for lvl, m in kf.warnings(on, frozenset({"layout", "sof", "servo"})) if lvl == "warning")
    assert not [m for lvl, m in kf.warnings(on, frozenset({"layout", "abs", "sof", "servo"})) if lvl == "warning"]
    assert kf.options_from({"mouse": {"features": "fps-fixed", "options": {"fps-fixed": "8k"}}}, None) == {"fps-fixed": "8k"}
    on, _ = kf.resolve("mouse", "fix-a,fix-b,sds,click-core,anti-slam")
    assert kf.mouse_plan(on, ROOT, {"anti-slam.window": "40"})["generate"]["modular"]
    with pytest.raises(kf.FeatureError):
        kf.resolve("mouse", "anti-slam,lock")                                           # the module and the legacy bundle clash, like the other modules
