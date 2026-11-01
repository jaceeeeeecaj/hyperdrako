#!/usr/bin/env python3
"""Tests for `ko1 e2e sweep` / `table` (ko1_e2e.py): variants, the glance table, the lead advice, and that settings are always put back.
Run: `python tests/test_e2e_sweep.py` or pytest, from the repo root."""
import io
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [ROOT, HERE, os.path.join(ROOT, "out")]

import ko1_cfg  # noqa: E402
import ko1_e2e  # noqa: E402
import test_ko1 as T  # noqa: E402


def patched_mouse():
    sim, *_ = T.fresh_sim()
    sim.speed_click = (1, 1)
    sim.regs[(1, 0x80)] = ko1_cfg.POLL_CODE[2000]
    sim.stats = bytearray(192)
    sim.click = True
    sim.track = False
    dev, _ = ko1_cfg.open_device("wired")
    return sim, ko1_cfg.Mouse(ko1_cfg.Link(dev, 0, False), 0, None)


class KneeCap:
    """A stream that is clean while the mouse's lock-lead is at least `knee` us and loses frames below it (a read that misses its frame is one slot late)."""
    def __init__(self, m, knee):
        self.m, self.knee, self.events = m, knee, []

    def pump(self, s):
        if not self.events:
            lead = ko1_cfg.read_typed(self.m, "lock-lead") or 80
            delays = {} if lead >= self.knee else {i: 0.0005 for i in range(50, 12000, 9)}
            self.events.extend(T._stream(12, delays=delays))


def quiet(*a):
    pass


def test_variants_and_values():
    base = {"lock": True, "abs": False, "path": "thread", "click-mode": {"left": "stock", "right": "stock"}}
    v = ko1_e2e.sweep_variants(base, ["lock", "abs", "path"], {})
    assert [x[1] for x in v] == ["base", "lock=off", "abs=on", "path=direct"]
    assert len(ko1_e2e.sweep_variants(base, ["lock", "abs", "path"], {}, factorial=True)) == 8            # 2^3 combinations incl. the baseline
    assert [x[1] for x in ko1_e2e.sweep_variants(base, ["click-mode"], {})] == ["base", "click-mode=fast", "click-mode=safe"]
    assert ko1_e2e.parse_values(["lock-lead=92,80,72", "abs=on"]) == {"lock-lead": [92, 80, 72], "abs": [True]}
    assert ko1_e2e.auto_lead_values(92) == [84, 76, 68, 60, 52] and ko1_e2e.auto_lead_values(36) == [28, 24] and ko1_e2e.auto_lead_values(20) == []


def test_glance_table_and_flags():
    good = {"intervals": 5000, "rate_hz": 2000, "late_pct": 0.1, "early_pct": 0.1, "missed_pct": 0.1, "p99_us": 540, "p999_us": 700, "max_us": 1500, "stalls": 0, "hist": [0, 1, 98, 0.5, 0.5, 0, 0]}
    bad = dict(good, late_pct=4.0, p99_us=1200, hist=[0, 1, 90, 2, 6, 1, 0])
    lines = []
    ko1_e2e.glance([{"label": "base", "metrics": good, "verdict": "PASS"}, {"label": "lock=off", "metrics": bad, "verdict": "WARN"}], out=lines.append)
    text = "\n".join(lines)
    assert "(baseline)" in text and "WORSE: late p99" in text and "distribution bins" in text
    assert ko1_e2e.spark(good["hist"])[2] == "█" and ko1_e2e.spark(good["hist"])[0] == " "          # a 98 % bin is full, an empty bin is blank
    assert ko1_e2e.spark(None) == "-" * 7
    h = ko1_e2e.hist([0.0005] * 98 + [0.0020] * 2, 0.0005)                                          # 1 x and 4 x the period: bins 0.9-1.1 and 2.5-5
    assert abs(h[2] - 98) < 1e-9 and abs(h[5] - 2) < 1e-9 and abs(sum(h) - 100) < 1e-9


def test_metrics_carry_the_distribution_and_aggregate_it():
    m = ko1_e2e.metrics([T._stream(2)[:3000]], 0.0005)
    assert len(m["hist"]) == 7 and abs(sum(m["hist"]) - 100) < 1e-6 and m["hist"][2] > 99
    agg = ko1_e2e.aggregate([m, m])
    assert abs(sum(agg["hist"]) - 100) < 1e-6


def test_sweep_restores_settings_and_finds_the_lead_knee():
    sim, m = patched_mouse()
    ko1_cfg.apply_typed(m, "lock-lead", 92)
    before = {n: ko1_cfg.read_typed(m, n) for n in ("lock", "lock-lead", "abs", "path")}
    out = []
    res = ko1_e2e.run_sweep(m, True, KneeCap(m, knee=68), names=["lock-lead"], seconds=3, out=out.append, sleep=lambda s: None, repeat=1)
    assert [r["label"] for r in res] == ["base", "lock-lead=84", "lock-lead=76", "lock-lead=68", "lock-lead=60", "lock-lead=52"]
    assert [r["verdict"] for r in res][:4] == ["PASS"] * 4 and all(r["verdict"] != "PASS" or r["metrics"]["late_pct"] < 1 for r in res[:4])
    assert res[4]["metrics"]["late_pct"] > 5 and res[5]["metrics"]["late_pct"] > 5            # below the knee the stream loses frames
    adv = ko1_e2e.lead_advice(res)
    assert "68 us was the lowest that held" in adv and "lock-lead 76" in adv                    # 68 + the 8 us margin
    assert {n: ko1_cfg.read_typed(m, n) for n in before} == before                              # put back


def _fake_results(rows):
    """rows: [(lead, late_pct, verdict, window late values)] -> sweep-shaped results, baseline first."""
    out = []
    for lead, late, verdict, wins in rows:
        w = [{"intervals": 15000, "late_pct": x, "missed_pct": 0.0, "stalls": 0, "rate_hz": 3990, "p99_us": 255, "p999_us": 700, "max_us": 1500, "early_pct": 0.0} for x in wins]
        out.append({"label": f"lead={lead}", "verdict": verdict, "device": {"settings": {"lock-lead": lead}}, "windows": w,
                    "metrics": {"intervals": 45000, "late_pct": late, "missed_pct": 0.0, "early_pct": 0.0, "rate_hz": 3990, "p99_us": 255, "p999_us": 700, "max_us": 1500, "stalls": 0, "hist": [0, 0, 99, 1, 0, 0, 0]}})
    return out


def test_lead_advice_on_the_users_first_real_sweep():
    """4 kHz, lead 94 -> 60: late 0.18 / 0.19 / 0.18 / 0.30 (a one-off FAIL verdict) / 0.19. No knee in the range, and the lone FAIL at 68 must not decide it."""
    rows = [(94, 0.18, "PASS", [0.17, 0.18, 0.19]), (84, 0.19, "PASS", [0.18, 0.19, 0.20]), (76, 0.18, "PASS", [0.17, 0.18, 0.19]),
            (68, 0.30, "FAIL", [0.20, 0.25, 0.45]), (60, 0.19, "PASS", [0.18, 0.19, 0.20])]
    adv = ko1_e2e.lead_advice(_fake_results(rows))
    assert "no knee down to 60" in adv and "--values lock-lead=56,52,48,44,40" in adv and "68 us is safe" in adv, adv
    assert "lock-lead 84" not in adv                                                          # the old logic stopped at the FAIL and kept 84
    # a real knee: two consecutive values clearly worse
    rows2 = [(94, 0.18, "PASS", [0.17, 0.18, 0.19]), (84, 0.19, "PASS", [0.18, 0.19, 0.20]), (76, 0.2, "PASS", [0.18, 0.2, 0.22]),
             (68, 1.4, "WARN", [1.3, 1.4, 1.5]), (60, 6.0, "FAIL", [5.8, 6.0, 6.2])]
    adv2 = ko1_e2e.lead_advice(_fake_results(rows2))
    assert "the knee is at 68 us" in adv2 and "76 us was the lowest that held" in adv2 and "lock-lead 84" in adv2, adv2
    # an isolated bad value between passes is called noise
    rows3 = [(94, 0.18, "PASS", [0.17, 0.18, 0.19]), (84, 0.19, "PASS", [0.18, 0.19, 0.2]), (76, 1.0, "WARN", [0.9, 1.0, 1.1]), (68, 0.19, "PASS", [0.18, 0.19, 0.2])]
    assert "noise" in ko1_e2e.lead_advice(_fake_results(rows3))


def test_sweep_line_shows_why_a_variant_did_not_pass():
    sim, m = patched_mouse()

    class NoMotion(KneeCap):
        def pump(self, s):
            pass
    out = []
    ko1_e2e.run_sweep(m, True, NoMotion(m, 0), names=["lock"], seconds=1, out=out.append, sleep=lambda s: None)
    assert any("<-" in l and "fast" in l for l in out), out


def test_sweep_restores_even_when_interrupted():
    sim, m = patched_mouse()
    before = {n: ko1_cfg.read_typed(m, n) for n in ("lock", "abs", "path")}

    class Boom(KneeCap):
        n = 0

        def pump(self, s):
            Boom.n += 1
            if Boom.n > 3:
                raise KeyboardInterrupt
            super().pump(s)
    try:
        ko1_e2e.run_sweep(m, True, Boom(m, 0), names=["lock", "abs", "path"], seconds=3, out=quiet, sleep=lambda s: None)
    except KeyboardInterrupt:
        pass
    assert {n: ko1_cfg.read_typed(m, n) for n in before} == before


def test_repeat_pools_samples_and_stock_firmware_says_so():
    sim, m = patched_mouse()
    res = ko1_e2e.run_sweep(m, True, KneeCap(m, 0), names=["lock"], seconds=3, out=quiet, sleep=lambda s: None, repeat=2)
    assert res[0]["capture"]["windows"] == 2 and "hist" in res[0]["metrics"]
    T.fresh_sim()                                                                              # a stock-like firmware has none of these settings
    dev, _ = ko1_cfg.open_device("wired")
    stock = ko1_cfg.Mouse(ko1_cfg.Link(dev, 0, False), 0, None)
    try:
        ko1_e2e.run_sweep(stock, True, KneeCap(stock, 0), names=["lock", "abs"], seconds=3, out=quiet, sleep=lambda s: None)
    except RuntimeError as e:
        assert "nothing to sweep" in str(e)
    else:
        raise AssertionError("expected RuntimeError")


def test_table_command_reads_saved_runs():
    sim, m = patched_mouse()
    res = ko1_e2e.run_sweep(m, True, KneeCap(m, 0), names=["lock"], seconds=3, out=quiet, sleep=lambda s: None)
    d = tempfile.mkdtemp()
    files = []
    for i, r in enumerate(res):
        f = os.path.join(d, f"{i}.json")
        json.dump(r, open(f, "w"))
        files.append(f)
    import contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = ko1_e2e.main(["table"] + files)
    assert rc == 0 and "base" in buf.getvalue() and "lock=off" in buf.getvalue() and "(baseline)" in buf.getvalue()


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
