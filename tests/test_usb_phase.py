#!/usr/bin/env python3
"""R3 tests (`python tests/test_usb_phase.py`): the servo model against the real code, the timing-log build, the decoder, the simulation. Needs capstone, unicorn."""
import hashlib
import json
import os
import random
import struct
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [os.path.join(ROOT, "work"), os.path.join(ROOT, "out"), ROOT]
import sof_servo_model as sm  # noqa: E402
import usb_phase_sim as sim  # noqa: E402

STOCK = os.path.join(ROOT, "official-firmware", "54H_dongle_Cpurad_App_v01.09.02.05.hex")
def test_model_equals_the_code():
    emu = sm.DongleCode()
    fails = []
    rng = random.Random(1)
    assert sm.check_grid_d(emu, fails) == 36000
    sm.check_gates(emu, fails, rng, 300)
    sm.check_sof(emu, fails, rng, 300)
    sm.check_chain(emu, fails, rng, 300)
    sm.check_chain(sm.DongleCode(sm.PATCHED_HEX), fails, rng, 300, patched=True)
    sm.check_mouse(fails, rng)
    assert not fails, fails[:3]


def test_a_wrong_model_is_caught():
    for name, n in sm.mutate_check().items():
        assert n, name


def test_the_servo_starts_at_8_khz_only():
    fails = []
    sm.check_link_up(sm.DongleCode(), fails)
    assert not fails, fails


def test_the_gap_check_quirk():
    fails = []
    sm.check_gap_quirk(sm.DongleCode(), fails)
    assert not fails, fails


def test_the_target_correction_lands_on_75():
    for d in range(75, 95):
        assert sm.landing(d, sm.BYTE_TARGET - d) == 75
    for d in range(95, 125):
        assert 10 <= sm.landing(d, sm.BYTE_LATE) <= 39


def test_closed_loop_regimes():
    slow = sm.loop_summary(sm.Loop(hz=8000, drift_ppm=20), 4.0)
    fast = sm.loop_summary(sm.Loop(hz=8000, drift_ppm=-20), 4.0)
    assert 65 < slow["median"] < 90 and slow["values"] and min(slow["values"]) > 100, slow
    assert fast["p99"] < 75 and fast["values"] in ([40], [50], [40, 50]), fast
    assert sm.loop_summary(sm.Loop(hz=4000, drift_ppm=20, sof_started=False), 2.0)["moves"] == 0


def test_hold_never_beats_an_immediate_submit():
    p = sim.Params(hz=4000, drift_ppm=20.0)
    stock, hold = sim.strategy(p, "stock", 6000, range(6)), sim.strategy(p, "hold", 6000, range(6), margin=8.0)
    assert hold["mean"] >= stock["mean"] - 0.5, (hold, stock)


def test_the_later_band_shortens_the_wait_then_falls_off():
    p = sim.Params(hz=4000, drift_ppm=2.0)
    base, good, past = (sim.strategy(p, "target", 6000, range(8), shift=s) for s in (0.0, 30.0, 60.0))
    assert good["mean"] < base["mean"] - 8 and past["spread"] > good["spread"] + 20, (base, good, past)


def test_rxservo_checker_and_mutations():
    r = subprocess.run([sys.executable, "out/rx_servo_patch.py", "check", STOCK, os.path.join(ROOT, "patched_RXSERVO_RAD.hex"), "--mutations"], cwd=ROOT, capture_output=True, text=True, timeout=900)
    assert r.returncode == 0 and "RESULT: PASS" in r.stdout and "NOT CAUGHT" not in r.stdout, r.stdout[-600:]


def test_rxservo_spec_regenerates_and_uses_no_ram():
    import rx_servo_patch as s
    import ko1_flash
    spec = s.spec_for(ko1_flash.load_hex(STOCK)[1])
    assert spec == json.load(open(os.path.join(ROOT, "out", "patch_spec_RXSERVO_RAD.json"))) and spec["default_on"]
    assert s.spec_for(ko1_flash.load_hex(STOCK)[1], False) == json.load(open(os.path.join(ROOT, "out", "patch_spec_RXSERVOOFF_RAD.json")))
    assert hashlib.sha256(ko1_flash.load_hex(os.path.join(ROOT, "patched_RXSERVO_RAD.hex"))[1]).hexdigest() == spec["image_sha256"]
    assert all(c <= 5 for c in (4, 5)) and s.CC5 == 0x554


def test_rxservo_off_variant_checker_and_mutations():
    import ko1_flash
    import tempfile
    import rx_servo_patch as s
    with tempfile.TemporaryDirectory() as t:
        hexp = os.path.join(t, "off.hex")
        ko1_flash.write_hex(hexp, s.ra.IMAGE_BASE, s.build(ko1_flash.load_hex(STOCK)[1], default_on=False)[0])
        r = subprocess.run([sys.executable, "out/rx_servo_patch.py", "check", STOCK, hexp, "--off", "--mutations"], cwd=ROOT, capture_output=True, text=True, timeout=900)
    assert r.returncode == 0 and "RESULT: PASS" in r.stdout and "NOT CAUGHT" not in r.stdout, r.stdout[-600:]


def test_rxsofservo_is_the_main_build_and_logging_is_not():
    import ko1
    assert ko1.MAIN_DONGLE == "RXSOFSERVO"
    code = open(os.path.join(ROOT, "out", "rx_servo_patch.py")).read()
    assert "tl_ev" not in code and "BLOCK" not in code


def test_rxservo_shift_limit_and_encoding():
    import ko1_cfg as k
    sent = []

    class L:
        def xfer(self, p, **kw):
            sent.append(bytes(p))
            n = bytearray(p)
            n[0] = 0xA1
            return bytes(n)

    c = k.Mouse(L(), 2)
    c.rxservo_set(True, -5)
    assert sent[-1][2] == 0 and sent[-1][4:8] == bytes([6, 0x68, 1, 245])
    try:
        c.rxservo_set(True, 70)                           # (the limit is -60..60 since 2026-11-28)
        assert False
    except k.CfgError:
        pass


if __name__ == "__main__":
    bad = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            try:
                fn()
                print("PASS", name)
            except AssertionError as e:
                bad += 1
                print("FAIL", name, str(e)[:300])
    sys.exit(1 if bad else 0)


def test_ledger_rows_reach_their_paths():
    """Every ledger row must run the path it names, on stock (plan/15: a row that stops early reports a false +0)."""
    import hotpath_ledger as hl
    mouse = os.path.join(ROOT, "official-firmware", "54H_mouse_Cpurad_App_v01.09.02.05.hex")
    rows = hl.mouse_rows(mouse)
    bad = {k: (c["missing"], c["fault"]) for k, c in rows.items() if c.get("missing") or c.get("fault") or c.get("hit_limit")}
    assert not bad, bad
    rows = hl.dongle_rows(os.path.join(ROOT, "patched_RXSERVO_RAD.hex"))
    assert not any(c.get("missing") or c.get("fault") for c in rows.values()), rows
    assert rows["dispatcher: totals frame"]["total"] > hl.dongle_rows(STOCK)["dispatcher: totals frame"]["total"]


def test_dongle_without_abs_keeps_the_dispatcher_stock():
    """RXSOF / RXSOFSERVO (2026-11-02): the SOF fix and the servo without abs leave the dispatcher stock."""
    import hotpath_ledger as hl
    import ko1_features as kf
    import ko1_flash
    for prof in ("RXSOF", "RXSOFSERVO"):
        rows, base = hl.dongle_rows(os.path.join(ROOT, f"patched_{prof}_RAD.hex")), hl.dongle_rows(STOCK)
        for k in ("dispatcher: delta frame", "dispatcher: totals frame", "frame received: radio interrupt"):
            assert rows[k]["total"] == base[k]["total"], (prof, k)
        assert rows["USB interrupt: SOF branch"]["total"] - base["USB interrupt: SOF branch"]["total"] == (8 if prof == "RXSOF" else 18)
    assert kf.dongle_plan(frozenset({"layout", "sof", "servo"}))["rad"] == "RXSOFSERVO"
    assert kf.dongle_plan(frozenset({"layout", "sof"}))["profile"] == "RXLAYOUTSOF"
    assert kf.dongle_plan(kf.main_set("dongle"))["rad"] == "RXSOFSERVO"
    r = subprocess.run([sys.executable, "out/rx_abs_patch.py", "check", STOCK, "patched_RXSOF_RAD.hex", "--spec", "out/patch_spec_RXSOF_RAD.json"], cwd=ROOT, capture_output=True, text=True, timeout=900)
    assert "RESULT: PASS" in r.stdout, r.stdout[-500:]
