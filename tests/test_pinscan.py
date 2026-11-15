#!/usr/bin/env python3
"""Pin scan (ABLODLOCKDBPINSCAN, diagnostic; `python tests/test_pinscan.py`): the build passes its checker, three planted faults fail it on the
check meant for them, the published spec matches the generator, and `ko1 cfg pinscan` start / show / diff work against the simulated mouse.
The firmware checks need unicorn, capstone and keystone."""
import io
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [ROOT, HERE, os.path.join(ROOT, "out")]
STOCK = os.path.join(ROOT, "official-firmware", "54H_mouse_Cpurad_App_v01.09.02.05.hex")
SPEC = os.path.join(ROOT, "out", "patch_spec_ABLODLOCKDBPINSCAN.json")
TMP = tempfile.mkdtemp(prefix="pinscan_")


def _sp(*args):
    return subprocess.run([sys.executable, os.path.join(ROOT, "out", "stats_patch.py"), *args], cwd=ROOT, capture_output=True, text=True, timeout=900)


def _image(spec, name):
    out = os.path.join(TMP, name)
    r = subprocess.run([sys.executable, os.path.join(ROOT, "out", "apply_patch.py"), STOCK, spec, out], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    return out


def test_published_spec_is_the_generators():
    fresh = os.path.join(TMP, "spec.json")
    r = _sp("spec", STOCK, "--features", "lock,db,pinscan", "-o", fresh)
    assert r.returncode == 0, r.stdout + r.stderr
    assert open(fresh, "rb").read() == open(SPEC, "rb").read()


def test_build_passes_its_checker():
    r = _sp("check", STOCK, _image(SPEC, "patched_PINSCAN.hex"))
    assert "RESULT: PASS" in r.stdout and "pin scan: 600 tick cases" in r.stdout, r.stdout[-800:]


def test_planted_faults_fail():
    want = {"nores": "pinscan command 0xd1", "anypin": "pinscan command 0xd3", "nosat": "pinscan sample"}
    for m, msg in want.items():
        spec = os.path.join(TMP, f"spec_{m}.json")
        r = _sp("spec", STOCK, "--features", "lock,db,pinscan", "--pinscan-broken", m, "-o", spec)
        assert r.returncode == 0, r.stdout + r.stderr
        r = _sp("check", STOCK, _image(spec, f"p_{m}.hex"), "--pinscan-broken", m)
        assert "RESULT: FAIL" in r.stdout and msg in r.stdout, (m, r.stdout[-800:])


def test_cli_start_show_diff():
    import test_ko1 as tk                                 # (its fake mouse and runner)
    import ko1_cfg
    sim, _, _ = tk.fresh_sim()
    runs = os.path.join(TMP, "runs.json")
    sim.stats = bytearray(192)
    code, out = tk.run(ko1_cfg.main, ["--backend", "hidapi", "pinscan", "start"])
    assert code != 0 and "ABLODLOCKDBPINSCAN" in out, out          # not the scan build
    sim.pinscan = True
    sim.stats = bytearray(192)                                    # (the fake answers GET 0x96 length 2 only with a stats block)
    sim.ps = bytearray(108)
    sim.ps_cnf = [[2] * 16 for _ in range(4)]
    sim.ps_cnf[0][5] = sim.ps_cnf[0][8] = 0x0C                    # two pins the firmware configured (buttons): not touched
    code, out = tk.run(ko1_cfg.main, ["--backend", "hidapi", "pinscan", "start"])
    assert code == 0 and "48 untouched pins connected" in out, out
    code, out = tk.run(ko1_cfg.main, ["--backend", "hidapi", "pinscan", "start", "--mode", "readonly"])
    assert code == 0 and "0 untouched pins connected" in out, out

    def run_with(counts, label, ticks=8000):
        code, out = tk.run(ko1_cfg.main, ["--backend", "hidapi", "pinscan", "start"])
        assert code == 0 and "48 untouched pins connected" in out, out
        sim.ps[4:8] = ticks.to_bytes(4, "little")
        sim.ps[40:104] = bytes(64)
        for (k, p), c in counts.items():
            sim.ps[40 + 16 * k + p] = c
        code, out = tk.run(ko1_cfg.main, ["--backend", "hidapi", "pinscan", "show", "--label", label, "--rate", "4000", "--file", runs])
        assert code == 0 and f"run '{label}'" in out and "2.0 s" in out and "48 pins connected by the scan" in out, out
        return out
    # P1.04 toggles only while moving (the MOTION candidate), P6.02 always (an LED), P0.05 once while idle (a click)
    run_with({(1, 4): 120, (3, 2): 40}, "moving")
    run_with({(3, 2): 41, (0, 5): 2}, "idle")
    out = run_with({(1, 4): 255, (3, 2): 39}, "moving")
    assert "P1.04" in out and "255+" in out, out
    code, out = tk.run(ko1_cfg.main, ["--backend", "hidapi", "pinscan", "diff", "--file", runs])
    rows = {l.split()[0]: l for l in out.splitlines() if l.strip().startswith("P")}
    assert "MOTION candidate" in rows["P1.04"] and "every run" in rows["P6.02"] and "idle too" in rows["P0.05"], out
    assert sum("MOTION candidate" in l for l in out.splitlines()) == 1, out
    assert len(json.load(open(runs))["runs"]) == 3
    code, out = tk.run(ko1_cfg.main, ["--backend", "hidapi", "pinscan", "clear", "--file", runs])
    assert code == 0 and not os.path.exists(runs)
    sim.pinscan = False


if __name__ == "__main__":
    fails = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("ok  ", name)
            except Exception as e:  # noqa: BLE001
                fails += 1
                print("FAIL", name, repr(e)[:600])
    sys.exit(1 if fails else 0)
