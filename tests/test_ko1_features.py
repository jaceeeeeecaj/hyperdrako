#!/usr/bin/env python3
"""Tests for per-patch on/off (ko1_features.py, `ko1 features`, `ko1 install --mouse-features / --dongle-features / --features-file`).
Run: `python tests/test_ko1_features.py` or pytest, from the repo root. The last tests build firmware and are slow (a minute or two each)."""
import io
import json
import os
import contextlib
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [ROOT, HERE, os.path.join(ROOT, "out")]

import ko1  # noqa: E402
import ko1_features as kf  # noqa: E402

STOCK = os.path.join(ROOT, "official-firmware", "54H_mouse_Cpurad_App_v01.09.02.05.hex")
RX_APP = os.path.join(ROOT, "official-firmware", "54H_dongle_Cpuapp_App_v01.09.02.05.hex")
RX_RAD = os.path.join(ROOT, "official-firmware", "54H_dongle_Cpurad_App_v01.09.02.05.hex")


def raises(fn, *a, **k):
    try:
        fn(*a, **k)
    except kf.FeatureError as e:
        return str(e)
    raise AssertionError("expected FeatureError")


def run_cli(argv):
    buf, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
        rc = ko1.cmd_features(argv)
    return rc, buf.getvalue(), err.getvalue()


# ---- grammar and dependencies --------------------------------------------------------------------------------------------------------------------
def test_default_is_the_main_build_and_identical_to_the_shipped_profile():
    on, _ = kf.resolve("mouse")
    assert on == kf.main_set("mouse") and len(on) == 8
    plan = kf.mouse_plan(on, ROOT)
    assert plan["profile"] == plan["name"] == ko1.MAIN_MOUSE and plan["generate"] is None            # the shipped spec, unchanged
    d, _ = kf.resolve("dongle")
    assert kf.dongle_plan(d, "on")["profile"] == ko1.MAIN_DONGLE
    assert kf.dongle_plan(d, "off")["profile"] == "RXSERVOOFF"


def test_relative_exact_stock_and_errors():
    assert kf.resolve("mouse", "-rx")[0] == kf.main_set("mouse") - {"rx"}
    assert kf.resolve("mouse", "-click,-track")[0] == kf.main_set("mouse") - {"click", "track"}
    assert kf.resolve("mouse", "lock,db")[0] == frozenset({"lock", "db"})
    assert kf.resolve("mouse", ["lock", "db", "track"])[0] == frozenset({"lock", "db", "track"})
    assert kf.resolve("mouse", "STOCK")[0] == frozenset() and kf.resolve("dongle", "main")[0] == kf.main_set("dongle")
    assert "unknown patch 'clik'" in raises(kf.resolve, "mouse", "-clik") and "did you mean 'click'" in raises(kf.resolve, "mouse", "-clik")
    assert "mix of relative" in raises(kf.resolve, "mouse", "+click,lock")
    assert "mix of relative" in raises(kf.resolve, "mouse", "main,-rx")
    assert "cannot be combined" in raises(kf.resolve, "mouse", "main,lock")


def test_dependencies_are_errors_naming_the_fix_and_resolve_repairs_them():
    msg = raises(kf.resolve, "mouse", "-track")
    assert "'click' needs 'track'" in msg and "+track" in msg and "-click" in msg and "--resolve" in msg
    assert "'rx' needs 'lod'" in raises(kf.resolve, "mouse", "-lod")
    assert "'servo' needs 'sof'" in raises(kf.resolve, "dongle", "-sof")
    on, notes = kf.resolve("mouse", "-track", auto=True)
    assert "track" in on and any("added 'track'" in n for n in notes)
    on, notes = kf.resolve("mouse", "click", auto=True)                                # an exact list gets what it needs
    assert on == frozenset({"click", "track", "lock", "db"}) and notes
    assert "cannot both be on" in raises(kf.resolve, "dongle", "layout,abs,sof,servo,timelog")
    on, notes = kf.resolve("dongle", "layout,abs,sof,servo,timelog", auto=True)
    assert not ({"servo", "timelog"} <= on) and any("conflicts" in n for n in notes)


# ---- what gets built --------------------------------------------------------------------------------------------------------------------------------
def test_mouse_plans():
    p = lambda sel: kf.mouse_plan(kf.resolve("mouse", sel)[0], ROOT)
    assert p("-rx")["profile"] == "ABLODLOCKDBTRACKCLICK"                                    # shipped
    g = p("-lod,-rx")
    assert g["profile"] is None and g["name"] == "ABLOCKDBTRACKCLICK" and g["generate"]["features"] == ["lock", "db", "track", "click"]
    g = p("-click,-track")
    assert g["generate"]["rx"] is True and g["name"] == "ABLODLOCKDBRX"                       # the status feed on a base that has no shipped spec: generated
    assert p("lock,db")["name"] == "LOCKDB"
    assert "nothing to build" in raises(kf.mouse_plan, kf.resolve("mouse", "stock")[0], ROOT)
    assert "'rx' needs 'fix-a'" in raises(kf.resolve, "mouse", "-fix-a")                                          # the dependency check stops it first
    assert "only available on the full-base builds" in raises(kf.mouse_plan, frozenset({"lock", "db", "rx"}), ROOT)    # defensive second line, bypassing resolve


def test_dongle_plans():
    d = lambda sel, servo="on": kf.dongle_plan(kf.resolve("dongle", sel)[0], servo)
    assert d(None)["profile"] == "RXSERVO" and d(None)["layout"] is True
    assert d("-servo")["profile"] == "RXLAYOUTABSSOF" and d("-servo,-sof")["profile"] == "RXLAYOUTABS"
    assert d("layout,abs,sof")["profile"] == "RXLAYOUTABSSOF"
    p = d("-layout,-servo")
    assert p["profile"] == "RXABSSOF" and p["layout"] is False and p["rad"] == "RXABSSOF"
    p = d("-layout")
    assert p["profile"] == "RXSERVO" and p["layout"] is False and p["tier"] == "servo"          # servo without the screen layout: built by the tail builder with layout=False
    assert d("layout")["profile"] == "RXLAYOUT" and d("layout")["rad"] is None
    assert d("abs")["profile"] == "RXABS"
    assert d("layout,abs,sof,timelog")["profile"] == "RXTIMELOG"
    assert "nothing to build" in raises(kf.dongle_plan, kf.resolve("dongle", "stock")[0])


def test_cross_device_warnings_distinguish_real_from_harmless():
    m, dg = kf.main_set("mouse"), kf.main_set("dongle")
    assert kf.warnings(m, dg) == []
    w = kf.warnings(m, dg - {"abs", "sof", "servo"})
    assert w and w[0][0] == "warning" and "abs" in w[0][1]                  # the mouse's abs setting defaults on
    assert any(l == "note" for l, _ in kf.warnings(m - {"rx"}, dg))


def test_config_file_and_argument_precedence(tmp_path=None):
    d = tempfile.mkdtemp()
    f = os.path.join(d, "p.json")
    json.dump({"mouse": {"features": "-click,-track"}, "dongle": ["layout", "abs"], "clock": 64, "irq_level": 3, "servo": "off"}, open(f, "w"))
    cfg = kf.load_config(f)
    assert kf.selection_from(cfg, "mouse", None) == "-click,-track" and kf.selection_from(cfg, "dongle", None) == ["layout", "abs"]
    assert kf.selection_from(cfg, "mouse", "-rx") == "-rx"                  # the argument wins
    json.dump({"mouse": "-rx", "bogus": 1}, open(f, "w"))
    assert "unknown key" in raises(kf.load_config, f)
    json.dump({"mouse": {"features": "-rx", "bogus": 1}}, open(f, "w"))
    assert "unknown key" in raises(kf.selection_from, kf.load_config(f), "mouse", None)


# ---- the CLI ------------------------------------------------------------------------------------------------------------------------------------------
def test_features_command_lists_resolves_and_refuses():
    rc, out, err = run_cli([])
    assert rc == 0 and "shipped profile " + ko1.MAIN_MOUSE in out and "profile RXSERVO" in out and "[on ] click" in out
    rc, out, err = run_cli(["--mouse-features=-click,-track", "--dongle-features=-servo"])
    assert rc == 0 and "[off] click" in out and "[off] servo" in out and "generated spec for ABLODLOCKDBRX" in out and "RXLAYOUTABSSOF" in out
    rc, out, err = run_cli(["--mouse-features=-track"])
    assert rc == 2 and "'click' needs 'track'" in err
    rc, out, err = run_cli(["--mouse-features=-track", "--resolve"])
    assert rc == 0 and "note: added 'track'" in out
    rc, out, err = run_cli(["--mouse-features=-fix-a"])
    assert rc == 2 and "'rx' needs 'fix-a'" in err
    rc, out, err = run_cli(["--mouse-features=stock"])
    assert rc == 0 and "not buildable" in out and "no patch is on" in out


def test_install_refuses_a_bad_selection_before_touching_anything(monkeypatch=None):
    rc = ko1.main(["install", "mouse", "--dry-run", "--mouse-features=-track"])
    assert rc == 2
    rc = ko1.main(["install", "dongle", "--dry-run", "--mouse-features=-rx"])
    assert rc == 2                                                          # a selection for the device that is not being installed
    rc = ko1.main(["install", "mouse", "--dry-run", "--mouse-features=-rx", "--build", "lat"])
    assert rc == 2                                                          # diagnostic builds are chosen with --build, not combined with feature toggles


# ---- building (slow) -----------------------------------------------------------------------------------------------------------------------------------
def test_generated_spec_in_process_equals_the_generator_run_directly():
    import subprocess
    plan = kf.mouse_plan(kf.resolve("mouse", "lock,db")[0], ROOT)
    d = tempfile.mkdtemp()
    out_a = os.path.join(d, "a.json")
    path, work = kf.generate_mouse_spec(plan, STOCK, out_a, ROOT)
    out_b = os.path.join(d, "b.json")
    subprocess.run([sys.executable, os.path.join(ROOT, "out", "stats_patch.py"), "spec", STOCK, "--base", "none", "--features", "lock,db", "-o", out_b], check=True, capture_output=True)
    assert json.load(open(path))["edits"] == json.load(open(out_b))["edits"]


def test_shipped_main_selection_builds_the_same_bytes_as_the_profile(tmp_path=None):
    """`-rx` is a shipped profile: the toggle layer must produce exactly what `ko1 patch` produces for it."""
    d = tempfile.mkdtemp()
    cwd = os.getcwd()
    os.chdir(d)
    try:
        rc, out = ko1.build_mouse_selection(kf.mouse_plan(kf.resolve("mouse", "-rx")[0], ROOT), STOCK, skip_tests=True)
        assert rc == 0
        rc = ko1.cmd_patch(["ABLODLOCKDBTRACKCLICK", STOCK, "-o", "ref.hex", "--skip-tests"])
        assert rc == 0 and open(out, "rb").read() == open("ref.hex", "rb").read()
    finally:
        os.chdir(cwd)


def test_generated_combinations_pass_the_full_verification():
    """A mouse combination without a shipped profile (no LOD, no RX; and the RX feed on a base without track/click) goes through the same verifier as a shipped one."""
    d = tempfile.mkdtemp()
    cwd = os.getcwd()
    os.chdir(d)
    try:
        for sel in ("-lod,-rx", "-click,-track"):
            rc, out = ko1.build_mouse_selection(kf.mouse_plan(kf.resolve("mouse", sel)[0], ROOT), STOCK, skip_tests=False)
            assert rc == 0 and os.path.getsize(out) > 400000, sel
            assert not any(f.endswith(".spec.json") for f in os.listdir(d)), "the generated spec is cleaned up"
    finally:
        os.chdir(cwd)


def test_dongle_servo_without_the_screen_layout_builds_and_leaves_the_app_core_stock():
    d = tempfile.mkdtemp()
    cwd = os.getcwd()
    os.chdir(d)
    try:
        plan = kf.dongle_plan(kf.resolve("dongle", "-layout")[0], "on")
        rc, outs = ko1.build_dongle_selection(plan, [RX_APP, RX_RAD], skip_tests=True)
        assert rc == 0 and outs[0] == RX_APP and os.path.basename(outs[1]) == "patched_RXSERVO_RAD.hex" and os.path.exists(outs[1])
        assert not os.path.exists("patched_RXLAYOUT_APP.hex")
    finally:
        os.chdir(cwd)


def test_install_honours_a_selection_and_a_config_file():
    """`ko1 install --dry-run` builds the selected firmware (not the main build) and says so; the config file's clock/irq_level are applied unless an argument overrides them."""
    import test_ko1
    d = tempfile.mkdtemp()
    cwd = os.getcwd()
    os.chdir(d)
    try:
        test_ko1.fresh_sim()
        code, out = test_ko1._run_rc(ko1.main, ["install", "mouse", "--dry-run", "--skip-tests", "--mouse-features=-rx"])
        assert code == 0 and "your patch selection" in out and "patched_ABLODLOCKDBTRACKCLICK.hex" in out and "[off] rx" in out, out
        assert not os.path.exists("patched_ABLODLOCKDBTRACKCLICKRX.hex")                  # the main build was NOT built
        f = os.path.join(d, "p.json")
        json.dump({"mouse": {"features": "-rx"}, "irq_level": 3}, open(f, "w"))
        test_ko1.fresh_sim()
        code, out = test_ko1._run_rc(ko1.main, ["install", "mouse", "--dry-run", "--skip-tests", "--features-file", f])
        assert code == 0 and "hardware level 3" in out and os.path.exists("patched_ABLODLOCKDBTRACKCLICK_Q3.hex"), out
        test_ko1.fresh_sim()
        code, out = test_ko1._run_rc(ko1.main, ["install", "dongle", "--dry-run", "--skip-tests", "--dongle-features=-layout,-servo"])
        assert code == 0 and "RXABSSOF" in out and "ko1 cfg set abs off" not in out and "patched_RXABSSOF_RAD.hex" in out, out
        test_ko1.fresh_sim()
        code, out = test_ko1._run_rc(ko1.main, ["install", "dongle", "--dry-run", "--skip-tests", "--dongle-features=-abs,-sof,-servo", "--mouse-features="])
        assert code != 0                                                                   # a mouse selection when only the dongle is installed
        code, out = test_ko1._run_rc(ko1.main, ["install", "dongle", "--dry-run", "--skip-tests", "--dongle-features=-abs,-sof,-servo", "--screen-timeout=10m"])
        assert code == 0 and "RXLAYOUT" in out, out
    finally:
        os.chdir(cwd)


if __name__ == "__main__":
    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("PASS", name)
            except Exception as e:                      # noqa: BLE001
                fails += 1
                print("FAIL", name, type(e).__name__, e)
    sys.exit(1 if fails else 0)


def test_restore_and_install_stock(tmp_path, monkeypatch):
    import ko1
    monkeypatch.chdir(tmp_path)
    (tmp_path / "backups").mkdir()
    for n in ("mouse-20260101-000000.hex", "dongle-20260101-000000_app.hex", "dongle-20260101-000000_rad.hex", "dongle-20260102-000000_app.hex"):
        (tmp_path / "backups" / n).write_text("")
    assert [s for s, _ in ko1._backup_sets("mouse")] == ["20260101-000000"]
    assert [s for s, _ in ko1._backup_sets("dongle")] == ["20260101-000000"]      # a lone _app without _rad is not a pair
    assert "stock" in ko1.MOUSE_BUILDS
