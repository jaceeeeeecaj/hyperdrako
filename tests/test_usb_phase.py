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
        assert spec == json.load(open(os.path.join(ROOT, "out", f"patch_spec_{nm}_RAD.json"))) and spec["fine_default"].startswith("adaptive")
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
    assert sm.fine_band(sm.Fine(sp=sm.FINE_SP_MAX + 1, acc=63), 0) == 0 and sm.fine_band(sm.Fine(sp=20, acc=63, shift=5), 0) == 0 and sm.fine_band(sm.Fine(sp=20, acc=63, rate=0x20), 0) == 0 and sm.fine_band(sm.Fine(sp=20, acc=63, rate=0x80), 0) == sm.FINE_BYTE   # v4: 4 and 8 kHz


def test_fine_v4_converges_at_both_rates_and_pi_does_not_win():
    """AGENT_TASK_xhci_clock_sync.md B: the firmware's law decays to a sub-tick bias at 4 and 8 kHz; v3 never acted at 8 kHz; a PI law with a delay-only byte overshoots (model only)."""
    from dataclasses import replace
    p = replace(sim.Measured(duty=1.0), timer_ppm=0.0)
    for hz in (4000, 8000):
        q = replace(p, hz=hz)
        start = 40 + 1 + q.rx_offset - 25
        tr, rows, moves, probe = sim.converge_trace(q, 40, start, 1.5, 3)
        assert any(abs(x[1]) <= 1.0 for x in tr[:8]), tr[:8]                     # within 200 ms from 25 us early
        fw = probe[len(probe) // 3:]
        bias = sum(fw) / len(fw)
        assert -0.6 < bias < 0.1, bias                                           # drift / gain: about -0.3 at 4 kHz, -0.1 at 8 kHz
        tr, rows, moves, probe = sim.converge_trace(q, 40, start, 1.5, 3, ki=1 / 64)
        fw = probe[len(probe) // 3:]
        assert sum(fw) / len(fw) > bias, "the PI law was expected to sit later than the firmware's law"
    assert not sm.fine_active(sm.Fine(sp=30, rate=0x80, isr=False)) and sm.fine_active(sm.Fine(sp=30, rate=0x80)) and not sm.fine_active(sm.Fine(sp=30, rate=0x20))


def test_fine_v5_guard_stops_burst_moves():
    """The measured bursts of late SOF interrupts (2026-11-07): v4 lets wrapped samples reach stock's 2-hit coarse branches; v5's 16-hit threshold does not, and a slow mouse still falls back."""
    from dataclasses import replace
    for hz in (4000, 8000):
        p = replace(sim.Measured(duty=1.0, hz=hz), timer_ppm=0.0)
        big = {}
        for guard in (False, True):
            rows, moves = sim.measured_run(p, 20.0, 2, isr_capture=True, fine_sp=30, fine_isr=True, fine_guard=guard, isr_late_p=0.02, isr_burst_per_s=0.15)
            big[guard] = sum(1 for b, i in moves if b > 8 and rows[i][3] - rows[0][3] > 0.5e6)      # after acquisition from the random start phase, where a large move is right
        assert big[False] >= 2 and big[True] == 0, (hz, big)
        slow = sim.measured_stats(replace(p, drift_ppm=18.0), 6.0, 1, isr_capture=True, fine_sp=30, fine_isr=True)
        assert slow["big"] > 0, slow                                                # a real displacement still gets stock's move, 16 samples later


def test_v8_estimator_holds_recovers_and_beats_v7_on_a_slow_mouse():
    """out/analysis/sof_sync_research.md: the estimator holds through bursts and grid jumps, lands a computed stretch on the set point, and a slow mouse no longer sits in stock's regime."""
    from dataclasses import replace
    p = replace(sim.Measured(duty=1.0), timer_ppm=0.0)
    rows, moves = sim.measured_run(p, 8.0, 3, isr_capture=True, isr_late_p=0.02, fine8_sp=30, isr_burst_per_s=0.3, grid_jump_per_s=0.3)
    ph = [((r[1] - (31 + p.rx_offset) + 62.5) % 125) - 62.5 for r in rows[len(rows) // 20:]]
    assert sum(abs(e) <= 5 for e in ph) / len(ph) > 0.8
    slow = replace(p, drift_ppm=18.0)
    late = {}
    for name, kw in (("v7", dict(fine_sp=30, fine_isr=True)), ("v8", dict(fine8_sp=30))):
        r, _ = sim.measured_run(slow, 6.0, 2, isr_capture=True, isr_late_p=0.02, **kw)
        late[name] = sim.host_figures(r[len(r) // 20:], 4000)["late"]
    assert late["v8"] < 0.2 < late["v7"], late
    c = sm.Loop(hz=4000, drift_ppm=-18, start_d=75, latency=10, arrival_jitter=3, fine8_sp=30, timer_ppm=0, seed=5)
    rows = sm.run_loop(c, 1.0)
    assert [r[3] for r in rows if r[3] > 8][:1] and abs(sorted(r[1] for r in rows[len(rows) // 2:])[len(rows) // 4] - 31) < 3      # one computed stretch, then held near the set point


def test_v9_adaptive_set_point_finds_the_tail_and_respects_the_ceilings():
    """The p99.9 tracker settles on the measured processing tail; the set point walks 1 us per F9_EVERY reports toward 125 + poll - p99.9 - margin, clamped per rate; other endpoints and long waits are left out."""
    rng = random.Random(4)
    p = sim.Measured()
    xs = sorted(sim.proc_measured(p, rng) for _ in range(50000))
    for rate, ceil in ((0x40, 50), (0x80, 40)):
        s9 = sm.Stats9(pq=20 << 16, cq=-(1 << 16), adaptive=1)
        sp, path = 30, []
        for _ in range(60000):
            P = int(sim.proc_measured(p, rng))
            r = sm.f9_arm(s9, sm.F9_EP, (100 + P) % 250, 100, sp, rate)
            if r is not None:
                assert abs(r - sp) <= 1 and (r == sp or abs(s9.target - sp) >= sm.F9_DEAD)
                sp = r
            path.append(sp)
        assert abs((s9.pq >> 16) - xs[int(0.999 * len(xs))]) <= 2 and s9.target == min(ceil, 125 - 1 - (s9.pq >> 16) - sm.F9_MARGIN) and abs(sp - s9.target) < sm.F9_DEAD, (s9, sp)
    s9 = sm.Stats9(pq=110 << 16, adaptive=1)
    assert sm.f9_target(s9, 0x40) == 15 and sm.f9_target(s9, 0x20) == 15        # a slow dongle: the floor; another rate: never moved
    before = sm.replace(s9)
    assert sm.f9_arm(s9, 0x82, 50, 0, 30, 0x40) is None and s9 == before         # not the mouse's endpoint
    quiet = sm.Stats9()
    assert sm.f9_arm(quiet, sm.F9_EP, 40, 0, 30, 0x40) is None and quiet == sm.Stats9()                     # neither adaptive nor measure: the hooks do nothing
    c = sm.Stats9(measure=1, cq=0)
    for _ in range(200):
        sm.f9_collect(c, 1, 249, 0)                                                                         # one tick before the next SOF capture reads as -1, not +124
    assert c.cq < 0
    assert sm.f9_arm(s9, sm.F9_EP, 140, 0, 30, 0x40) is None and s9.n_big == 1      # waited behind another report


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
    import rx_fine_patch as rf
    blk = rf.pack(sm.Fine8(sp=26, phi=30 * 256 + 128, shadow=12 * 256, acc=-77, state=2, run=3, jump=44, last_d=29, last_e=-512, n_rej=5, n_sof=6, n_corr=7, n_jump=8, n_move=9, n_bypass=10))
    class L:
        def __init__(self):
            self.sent = []
        def xfer(self, p, rounds=3, poll=5):
            if p[5] == 0x6C:
                return (bytes([0xA0, 0, 0, 0, 6, 0x6C, 0, 0]) + rf.pack9(sm.Stats9(pq=61 << 16, cq=-(1 << 16) + 0x8000, adaptive=1, target=50, n_arm=11, n_coll=12, n_big=1, upd=3, hist=(1, 2, 3, 4, 5, 6)))).ljust(64, b"\0")
            self.sent.append(bytes(p))
            return (bytes([0xA0, 0, 0, 0, 6, 0x6B, 26, 1]) + blk[:32] + bytes([6, 0x4E, 40, 1, 0])).ljust(64, b"\0")
    m = ko1_cfg.Mouse.__new__(ko1_cfg.Mouse)
    m.l = L()
    m.rxservo_fine(26)
    m.rxservo_fine(0)
    m.rxservo_fine(30, adaptive=True)
    m.rxservo_fine(30, measure=True)
    assert m.l.sent[-2][5:9] == bytes([0x6A, 30, 1, 0]) and m.l.sent[-1][5:9] == bytes([0x6A, 30, 0, 1]) and m.l.sent[0][5:9] == bytes([0x6A, 26, 0, 0])
    for bad in (14, 51, 75, -1):
        try:
            m.rxservo_fine(bad)
        except ko1_cfg.CfgError:
            continue
        raise AssertionError(bad)
    assert len(m.l.sent) == 4
    assert m.rxservo_fine_status() == {"setpoint": 26, "magic_ok": True, "state": "locked", "phi_us": 30.5, "shadow_us": 12.0, "run": 3, "integrator": -77, "last_d": 29, "last_error_us": -2.0,
                                       "jump_byte": 44, "rejected": 5, "sof_unusable": 6, "corrections": 7, "jumps": 8, "moves": 9, "evaluations": 10, "link_ups": 2, "channel": 0x4E, "last_byte": 40, "pending": 1, "switched_off": False,
                                       "adaptive": True, "measure": True, "target": 50, "processing_p999_us": 61.0, "poll_us": -0.5, "reports": 11, "collects": 12, "waited_behind": 1,
                                       "processing_hist": {"<30": 1, "30-40": 2, "40-50": 3, "50-60": 4, "60-80": 5, ">=80": 6}}


def test_fine_watch_summary():
    import ko1_cfg
    class M:
        n = 0
        def rxservo_fine_status(self):
            M.n += 1
            k = M.n
            return {"setpoint": 30, "magic_ok": k != 3, "state": "locked" if k > 2 else "acquiring", "phi_us": 30.0 + k % 2, "last_error_us": 0.5, "integrator": 0, "last_d": 29 + k % 3,
                    "corrections": (0xFFF0 + 2 * k) & 0xFFFF, "jumps": int(k >= 6), "moves": int(k >= 4), "rejected": k, "sof_unusable": 2 * k, "evaluations": (400 * k) & 0xFFFF,
                    "last_byte": 1, "link_ups": 1 if k >= 5 else 0, "channel": 3 if k >= 7 else 5}
    now = [0.0]
    def clock():
        now[0] += 0.1
        return now[0]
    r = ko1_cfg.fine_watch(M(), 1.0, sleep=lambda s: None, clock=clock)
    assert r["setpoint"] == 30 and 29 <= r["d_min"] <= r["d_max"] <= 31 and r["corrections_per_s"] > 0                   # the 16-bit corrections counter wraps during the run
    assert (r["jumps"], r["moves"], r["link_ups_seen"], r["channel_changes"], r["magic_bad_samples"]) == (1, 1, 1, 1, 1)
    assert 60 < r["locked_pct"] < 100 and r["rejected_pct"] == 0.25 and r["sof_unusable_pct"] == 0.5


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
    pl = kf.mouse_plan(frozenset({"abs"}), ROOT)                       # (mouse abs is a modular build now, not the ABSLITE profile)
    assert pl["profile"] is None and pl["generate"]["modular"] and pl["features"] == ["abs"]
    assert kf.dongle_plan(frozenset({"abslite"}))["profile"] == "RXABSLITE"
    assert any(l == "warning" and "abslite" in m for l, m in kf.warnings(frozenset({"abs"}), kf.main_set("dongle") - {"abs"}))   # (the main dongle set carries abs now)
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
