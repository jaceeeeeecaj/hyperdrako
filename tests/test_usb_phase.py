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
PATCHED = os.path.join(ROOT, "patched_RXTIMELOG_RAD.hex")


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


def test_spec_and_hex_regenerate():
    import rx_timelog_patch as t
    import ko1_flash
    stock = ko1_flash.load_hex(STOCK)[1]
    spec = t.spec_for(stock)
    assert spec == json.load(open(os.path.join(ROOT, "out", "patch_spec_RXTIMELOG_RAD.json")))
    assert hashlib.sha256(ko1_flash.load_hex(PATCHED)[1]).hexdigest() == spec["image_sha256"]
    sums = {l.split()[1]: l.split()[0] for l in open(os.path.join(ROOT, "out", "SHA256SUMS")) if len(l.split()) == 2}
    assert sums["patched_RXTIMELOG_RAD.hex"] == hashlib.sha256(open(PATCHED, "rb").read()).hexdigest()


def test_timelog_checker_and_mutations():
    r = subprocess.run([sys.executable, "out/rx_timelog_patch.py", "check", STOCK, PATCHED, "--mutations"], cwd=ROOT, capture_output=True, text=True, timeout=900)
    assert r.returncode == 0 and "RESULT: PASS" in r.stdout and "NOT CAUGHT" not in r.stdout, r.stdout[-600:]


def test_log_lives_above_every_static_object_and_inside_the_ram_region():
    import rx_timelog_patch as t
    assert 0x23020000 < t.BLOCK and t.BLOCK + 0x4000 < 0x23030000
    assert (t.RECORDS + t.N * 4) <= 0x4000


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


def test_rxfine_checker_and_mutations():
    r = subprocess.run([sys.executable, "out/rx_fine_patch.py", "check", STOCK, os.path.join(ROOT, "patched_RXFINE_RAD.hex"), "--mutations"], cwd=ROOT, capture_output=True, text=True, timeout=900)
    assert r.returncode == 0 and "RESULT: PASS" in r.stdout and "NOT CAUGHT" not in r.stdout, r.stdout[-600:]
    r = subprocess.run([sys.executable, "out/rx_fine_patch.py", "check", STOCK, os.path.join(ROOT, "patched_RXFINEOFF_RAD.hex"), "--off"], cwd=ROOT, capture_output=True, text=True, timeout=900)
    assert r.returncode == 0 and "RESULT: PASS" in r.stdout, r.stdout[-600:]


def test_rxfine_spec_regenerates_is_listed_and_is_not_main():
    import rx_fine_patch as f
    import ko1
    import ko1_features as kf
    import ko1_flash
    stock = ko1_flash.load_hex(STOCK)[1]
    sums = {l.split()[1]: l.split()[0] for l in open(os.path.join(ROOT, "out", "SHA256SUMS")) if len(l.split()) == 2}
    for on, nm in ((True, "RXFINE"), (False, "RXFINEOFF")):
        spec = f.spec_for(stock, on)
        assert spec == json.load(open(os.path.join(ROOT, "out", f"patch_spec_{nm}_RAD.json"))) and spec["fine_default"] == "off"
        for rel in (f"patched_{nm}_RAD.hex", f"patch_spec_{nm}_RAD.json"):
            path = os.path.join(ROOT, rel if rel.endswith(".hex") else "out/" + rel)
            assert sums[rel] == hashlib.sha256(open(path, "rb").read()).hexdigest(), rel
        assert hashlib.sha256(ko1_flash.load_hex(os.path.join(ROOT, f"patched_{nm}_RAD.hex"))[1]).hexdigest() == spec["image_sha256"]
    assert "fine" not in kf.main_set("dongle") and ko1.MAIN_DONGLE == "RXSERVO"
    assert kf.REGISTRY["dongle"]["fine"]["needs"] == ("servo", "abs")          # (it is built on RXSERVO; sof no longer brings abs, 2026-11-02)
    assert kf.dongle_plan(kf.main_set("dongle") | {"fine"})["profile"] == "RXFINE" and kf.dongle_plan(kf.main_set("dongle") | {"fine"}, "off")["profile"] == "RXFINEOFF"


def test_fine_law_holds_only_from_below():
    for sp in range(1, sm.FINE_SP_MAX + 1):
        for d in range(0, 75):
            assert sm.fine_band(sm.Fine(sp=sp, acc=63), d) in (0, sm.FINE_BYTE)
            if d >= sp:
                f = sm.Fine(sp=sp, acc=63)
                assert sm.fine_band(f, d) == 0 and f.count == 0
    assert sm.fine_band(sm.Fine(sp=sm.FINE_SP_MAX + 1, acc=63), 0) == 0 and sm.fine_band(sm.Fine(sp=20, acc=63, shift=5), 0) == 0 and sm.fine_band(sm.Fine(sp=20, acc=63, rate=0x80), 0) == 0


def test_measured_simulation_reproduces_the_teeth_and_falls_back():
    r = sim.tooth_fit(sim.Measured(hz=8000, duty=1.0))
    assert 32 <= r[0] <= 37 and 75 <= r[1] <= 81, r
    slow = sim.Measured(drift_ppm=18.0)
    c = sim.measured_stats(slow, 6.0, 2, isr_capture=True)
    f = sim.measured_stats(slow, 6.0, 2, isr_capture=True, fine_sp=20)
    assert f["mv"] <= c["mv"] * 1.3 + 1, (c, f)                # a slow mouse: the stock regime, no hunting
    h = sim.measured_stats(sim.Measured(), 6.0, 2, sp=30, isr_capture=True, fine_sp=20)
    assert h["lock_ok"] == 2 and h["big"] == 0 and h["spread"] < 25, h
    late = sim.measured_stats(sim.Measured(ontime=0.0), 6.0, 2, sp=30, isr_capture=True, fine_sp=20)         # the case that failed on the first hardware run: no frame refreshes arrival
    assert late["lock_ok"] == 2 and late["spread"] < 25, late


def test_rxfine_cfg_commands():
    import ko1_cfg
    class L:
        def __init__(self):
            self.sent = []
        def xfer(self, p, rounds=3, poll=5):
            self.sent.append(bytes(p))
            return bytes([0xA0, 0, 0, 0, 6, 0x6B, 26, 20, 0xF0, 249, 0x34, 0x12]).ljust(64, b"\0")
    m = ko1_cfg.Mouse.__new__(ko1_cfg.Mouse)
    m.l = L()
    m.rxservo_fine(26)
    m.rxservo_fine(0)
    for bad in (14, 51, 75, -1):
        try:
            m.rxservo_fine(bad)
        except ko1_cfg.CfgError:
            continue
        raise AssertionError(bad)
    assert len(m.l.sent) == 2
    assert m.rxservo_fine_status() == {"setpoint": 26, "last_d": 20, "error": 6, "integrator": -16, "age": 243, "blind_skipped": 0x34, "corrections": 0x12}


def test_fine_watch_summary():
    import ko1_cfg
    class M:
        n = 0
        def rxservo_fine_status(self):
            M.n += 1
            return {"setpoint": 20, "last_d": 18 + M.n % 3, "age": None if M.n % 2 else 4, "blind_skipped": 0, "corrections": M.n * 2}
    now = [0.0]
    def clock():
        now[0] += 0.1
        return now[0]
    r = ko1_cfg.fine_watch(M(), 1.0, sleep=lambda s: None, clock=clock)
    assert r["setpoint"] == 20 and r["d_min"] >= 18 and r["d_max"] <= 20 and r["age_max"] == 4 and r["corrections_per_s"] > 0


def test_fine_watch_raw_saves_outside_main():
    import tempfile
    import ko1_cfg
    with tempfile.TemporaryDirectory() as t:
        out = os.path.join(t, "w.json")
        assert ko1_cfg.fine_save(out, [(0.1, 40, 0, None, 1)]).startswith("saved")
        assert json.load(open(out))["samples"] == [[0.1, 40, 0, None, 1]]
    src = open(os.path.join(ROOT, "ko1_cfg.py")).read()
    body = src[src.index('elif a.cmd == "rxservo" and a.action == "fine":'):src.index('elif a.cmd == "rxservo":')]
    assert "json." not in body                                 # main() has a local `import json`, so any use in its body before that line fails


def test_abslite_is_smaller_than_stock_and_caught_when_wrong():
    mouse = os.path.join(ROOT, "official-firmware", "54H_mouse_Cpurad_App_v01.09.02.05.hex")
    r = subprocess.run([sys.executable, "out/abs_lite_patch.py", "check", mouse, STOCK, os.path.join(ROOT, "patched_ABSLITE.hex"), os.path.join(ROOT, "patched_RXABSLITE_RAD.hex"), "--mutations"], cwd=ROOT, capture_output=True, text=True, timeout=900)
    assert r.returncode == 0 and "RESULT: PASS" in r.stdout and "NOT CAUGHT" not in r.stdout, r.stdout[-600:]
    import hotpath_ledger as hl
    a, b = hl.mouse_rows(os.path.join(ROOT, "patched_ABSLITE.hex")), hl.mouse_rows(mouse)
    assert not any(c["fault"] for c in a.values())
    assert a["motion sample: sum and send"]["total"] < b["motion sample: sum and send"]["total"] and a["idle sample"]["total"] <= b["idle sample"]["total"]
    assert a["slot end: build the frame"]["mram"] <= b["slot end: build the frame"]["mram"]
    assert bytes.fromhex(a["slot end: build the frame"]["frame"])[2] == 0x0A and bytes.fromhex(b["slot end: build the frame"]["frame"])[2] == 0x02


def test_abslite_features():
    import ko1_features as kf
    assert "abs" not in kf.main_set("mouse") and "abslite" not in kf.main_set("dongle")
    assert kf.mouse_plan(frozenset({"abs"}), ROOT)["profile"] == "ABSLITE"
    assert kf.dongle_plan(frozenset({"abslite"}))["profile"] == "RXABSLITE"
    assert any(l == "warning" and "abslite" in m for l, m in kf.warnings(frozenset({"abs"}), kf.main_set("dongle")))
    assert not any("abslite" in m for l, m in kf.warnings(frozenset({"abs"}), frozenset({"abslite"})))
    assert any("no receiver" in m or "layout" in m for l, m in kf.warnings(kf.main_set("mouse"), frozenset({"abs"})))


def test_ablodsds_leaves_the_hot_path_exactly_as_stock():
    import set_down_patch as sd
    import hotpath_ledger as hl
    import ko1_features as kf
    mouse = os.path.join(ROOT, "official-firmware", "54H_mouse_Cpurad_App_v01.09.02.05.hex")
    assert sd.spec() == json.load(open(os.path.join(ROOT, "out", "patch_spec_ABLODSDS.json")))
    a, b = hl.mouse_rows(os.path.join(ROOT, "patched_ABLODSDS.hex")), hl.mouse_rows(mouse)
    for k in b:
        assert (a[k]["total"], a[k]["mram"], a[k]["periph"]) == (b[k]["total"], b[k]["mram"], b[k]["periph"]), k
    assert kf.mouse_plan(frozenset({"fix-a", "fix-b", "lod", "sds"}), ROOT)["profile"] == "ABLODSDS"
    assert "sds" not in kf.main_set("mouse")


def test_rxservo_is_the_main_build_and_logging_is_not():
    import ko1
    assert ko1.MAIN_DONGLE == "RXSERVO"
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
        c.rxservo_set(True, 40)
        assert False
    except k.CfgError:
        pass


def test_rxlog_decode():
    import ko1_cfg as k
    rec = lambda t_, ev, ph: (t_ & 0xFFFF) | ev << 16 | (ph & 0xFF) << 24
    words = []
    for n in range(10):
        t0 = 1000 + 250 * n
        words += [rec(t0, 1, 40), rec(t0 + 3, 2, 43), rec(t0 + 12, 3, 52), rec(t0 + 20, 4, 60), rec(t0 + 85, 5, 0), rec(t0 + 110, 6, 25)]
    st = dict(records=len(words), mask=0x7E, div=1, free_timer=1, running=False, sof_state=0, rate_code=0x40)
    r = k.rxlog_summary(words, st)
    assert r["chains"] == 10 and r["intervals"]["radio ISR -> host collected"][1] == 85 and r["intervals"]["submit -> endpoint armed"][2] == 8
    assert r["arrival_hist"][4] == 10 and r["collect_hist"][0] == 10
    text = "\n".join(k.rxlog_text(words, st))
    assert "the poll phase" in text and "0x40" in text


def test_rxlog_decode_at_the_250_wrap():
    import ko1_cfg as k
    st = dict(records=2, mask=0x7E, div=1, free_timer=0, running=False, sof_state=3, rate_code=0x80)
    w = [(245 & 0xFFFF) | 1 << 16 | 190 << 24, 5 | 5 << 16 | 40 << 24]          # the phase byte of a wrapped difference carries 6 too many
    d = k.rxlog_decode(w, st)
    assert d["wrap"] == 250 and d["chains"][0]["phase"] == 184 and k.tl_diff(245, 5, 250) == 10


def test_rxlog_over_the_link_uses_the_receiver_target():
    import ko1_cfg as k
    sent = []

    class L:
        def xfer(self, p, **kw):
            sent.append(bytes(p))
            n = bytearray(p)
            n[0] = 0xA1
            return bytes(n)

    c = k.Mouse(L(), 2) if hasattr(k, "Mouse") else None
    if c is None:
        return
    c.rxlog_stop()
    assert sent[0][2] == 0 and sent[0][4] == 6 and sent[0][5] == 0x61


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
    """Every ledger row must run the path it names, on stock and on the main build (plan/15: a row that stops early reports a false +0)."""
    import hotpath_ledger as hl
    mouse = os.path.join(ROOT, "official-firmware", "54H_mouse_Cpurad_App_v01.09.02.05.hex")
    for img in (mouse, os.path.join(ROOT, "patched_ABLODLOCKDBTRACKCLICKRX.hex")):
        rows = hl.mouse_rows(img)
        bad = {k: (c["missing"], c["fault"]) for k, c in rows.items() if c.get("missing") or c.get("fault") or c.get("hit_limit")}
        assert not bad, (img, bad)
    s, m = hl.mouse_rows(mouse), hl.mouse_rows(os.path.join(ROOT, "patched_ABLODLOCKDBTRACKCLICKRX.hex"))
    k = f"slot end: idle, mean of {hl.IDLE_SLOTS}"
    assert s[k]["pre"] == 0 and m[k]["pre"] > 0
    assert m["read timer interrupt"]["total"] > s["read timer interrupt"]["total"]          # the click core runs at every read tick
    rows = hl.dongle_rows(os.path.join(ROOT, "patched_RXSERVO_RAD.hex"))
    assert not any(c.get("missing") or c.get("fault") for c in rows.values()), rows
    assert rows["dispatcher: totals frame"]["total"] > hl.dongle_rows(STOCK)["dispatcher: totals frame"]["total"]


def test_dongle_without_abs_keeps_the_dispatcher_stock():
    """RXSOF / RXSOFSERVO (2026-11-02): the SOF fix and the servo without abs; the old builds are unchanged."""
    import hotpath_ledger as hl
    import ko1_features as kf
    import rx_abs_patch as ra
    import ko1_flash
    stock = ko1_flash.load_hex(STOCK)[1]
    assert ra.build_image(stock, "sof") == ko1_flash.load_hex(os.path.join(ROOT, "patched_RXABSSOF_RAD.hex"))[1]
    for prof in ("RXSOF", "RXSOFSERVO"):
        rows, base = hl.dongle_rows(os.path.join(ROOT, f"patched_{prof}_RAD.hex")), hl.dongle_rows(STOCK)
        for k in ("dispatcher: delta frame", "dispatcher: totals frame", "frame received: radio interrupt"):
            assert rows[k]["total"] == base[k]["total"], (prof, k)
        assert rows["USB interrupt: SOF branch"]["total"] - base["USB interrupt: SOF branch"]["total"] == (8 if prof == "RXSOF" else 18)
    assert kf.dongle_plan(frozenset({"layout", "sof", "servo"}))["rad"] == "RXSOFSERVO"
    assert kf.dongle_plan(frozenset({"layout", "sof"}))["profile"] == "RXLAYOUTSOF"
    assert kf.dongle_plan(kf.main_set("dongle"))["rad"] == "RXSERVO"
    r = subprocess.run([sys.executable, "out/rx_abs_patch.py", "check", STOCK, "patched_RXSOF_RAD.hex", "--spec", "out/patch_spec_RXSOF_RAD.json"], cwd=ROOT, capture_output=True, text=True, timeout=900)
    assert "RESULT: PASS" in r.stdout, r.stdout[-500:]
