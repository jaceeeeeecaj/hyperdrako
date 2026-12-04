#!/usr/bin/env python3
"""The receiver's patch selection (ko1_features.py, `ko1 features`): the grammar, dependencies, the plans, one build. The mouse has no selection
any more: it is built from source with a fixed one (src/selections.py, plan/41)."""
import io
import os
import contextlib
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [ROOT, HERE, os.path.join(ROOT, "out")]

import ko1  # noqa: E402
import ko1_features as kf  # noqa: E402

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


def test_registry_is_the_receiver_only():
    assert set(kf.REGISTRY) == {"dongle"}


def test_relative_exact_stock_and_errors():
    m = kf.main_set("dongle")
    assert kf.resolve("dongle")[0] == m and kf.resolve("dongle", "main")[0] == m
    assert kf.resolve("dongle", "-layout")[0] == m - {"layout"}
    assert kf.resolve("dongle", "layout,sof")[0] == frozenset({"layout", "sof"}) == kf.resolve("dongle", ["layout", "sof"])[0]
    assert kf.resolve("dongle", "STOCK")[0] == frozenset()
    assert "unknown patch 'layot'" in raises(kf.resolve, "dongle", "-layot") and "did you mean 'layout'" in raises(kf.resolve, "dongle", "-layot")
    assert "mix of relative" in raises(kf.resolve, "dongle", "+xtal,layout")
    assert "cannot be combined" in raises(kf.resolve, "dongle", "main,layout")


def test_dependencies_are_errors_naming_the_fix_and_resolve_repairs_them():
    msg = raises(kf.resolve, "dongle", "-sof")
    assert "'servo' needs 'sof'" in msg and "+sof" in msg and "-servo" in msg
    on, notes = kf.resolve("dongle", "servo", auto=True)
    assert "sof" in on and any("added 'sof'" in n for n in notes)


def test_dongle_plans():
    d = lambda sel, servo="on": kf.dongle_plan(kf.resolve("dongle", sel)[0], servo)
    assert d(None)["profile"] == "RXSOFSERVO" and d(None)["layout"] is True and d(None, "off")["profile"] == "RXSOFSERVOOFF"
    assert d("-servo")["profile"] == "RXLAYOUTSOF" and d("-servo,-layout")["profile"] == "RXSOF" and d("-servo,-layout")["rad"] == "RXSOF"
    p = d("-layout")
    assert p["profile"] == "RXSOFSERVO" and p["layout"] is False and p["tier"] == "servo"
    assert d("layout")["profile"] == "RXLAYOUT" and d("layout")["rad"] is None
    p = d("sof,servo,layout,linkstat,chanset,display,xtal")
    assert p["rad"] == "RXSOFSERVO" and all(p[k] for k in ("linkstat", "chanset", "display", "xtal"))
    assert d("xtal")["profile"] is None and d("xtal")["xtal"]
    assert "nothing to build" in raises(kf.dongle_plan, kf.resolve("dongle", "stock")[0])


def test_features_command_lists_resolves_and_refuses():
    rc, out, err = run_cli([])
    assert rc == 0 and "dongle:" in out and "build: profile RXSOFSERVO" in out, out
    rc, out, err = run_cli(["--dongle-features=-servo"])
    assert rc == 0 and "RXLAYOUTSOF" in out, out
    rc, out, err = run_cli(["--dongle-features=-sof"])
    assert rc == 2 and "needs 'sof'" in err
    rc, out, err = run_cli(["--dongle-features=-sof", "--resolve"])
    assert rc == 0 and "dropped" in out or "added" in out, out


def test_install_refuses_a_selection_other_than_the_source_one():
    import pytest
    with pytest.raises(SystemExit) as e:
        ko1.main(["install", "dongle", "--dry-run", "--dongle-features=-servo"])
    assert e.value.code == 2


def test_dongle_servo_without_the_screen_layout_builds_and_leaves_the_app_core_stock():
    d = tempfile.mkdtemp()
    cwd = os.getcwd()
    os.chdir(d)
    try:
        plan = kf.dongle_plan(kf.resolve("dongle", "-layout")[0], "on")
        rc, outs = ko1.build_dongle_selection(plan, [RX_APP, RX_RAD], skip_tests=True)
        assert rc == 0 and outs[0] == RX_APP and os.path.basename(outs[1]) == "patched_RXSOFSERVO_RAD.hex" and os.path.exists(outs[1])
        assert not os.path.exists("patched_RXLAYOUT_APP.hex")
    finally:
        os.chdir(cwd)


def test_restore_and_install_stock(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "backups").mkdir()
    for n in ("mouse-20260101-000000.hex", "dongle-20260101-000000_app.hex", "dongle-20260101-000000_rad.hex", "dongle-20260102-000000_app.hex"):
        (tmp_path / "backups" / n).write_text("")
    assert [s for s, _ in ko1._backup_sets("mouse")] == ["20260101-000000"]
    assert [s for s, _ in ko1._backup_sets("dongle")] == ["20260101-000000"]      # a lone _app without _rad is not a pair
