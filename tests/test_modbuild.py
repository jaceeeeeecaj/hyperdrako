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
                                     (("abs",), {}), (("fix-a", "fix-b", "lod", "sds", "plock", "path", "abs", "click-core"), {})])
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
