"""work/fine_vs_blocks.py: episodes of a `ko1 e2e raw` timeline against a `fine watch --raw` trace on one wall clock."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "work")]
import e2e_blocks as eb  # noqa: E402
import fine_vs_blocks as fb  # noqa: E402


def make(shift_inside=-20.0):
    t = eb.synth(250.0, 30.0, 7.0, 120.0, 6.0, seed=2, offset=50.0)
    run = {"t0_mono": 1000.0, "device": {"polling": 4000}, "segments": [[int(x - t[0]) for x in t]]}
    eps, _ = fb.episodes(run)
    rows, jumps = [], 0
    for k in range(1500):
        w = 999.0 + k * 0.02
        ins = any(a <= w <= b for a, b in eps)
        if any(abs(w - a) < 0.011 for a, _ in eps):
            jumps += 1
        rows.append({"t": w - 999.0, "wall": w, "last_d": 30, "phi_us": 30.0 + (shift_inside if ins else 0.0), "state": "locked", "corrections": k,
                     "sof_unusable": 0, "jumps": jumps, "moves": 0})
    return run, rows, eps


def test_episodes_line_up_with_the_servo():
    run, rows, eps = make()
    c = fb.correlate(run, rows)
    assert len(c["episodes"]) == len(eps) >= 3
    assert all(e["servo"]["phi_min"] <= 10.5 for e in c["episodes"]) and c["outside"]["phi_min"] >= 29.9
    assert c["events"] and all(inside for k, _, inside in c["events"])
    assert "jumps at" in "\n".join(fb.text(c))


def test_no_overlap_is_said():
    run, rows, _ = make()
    for r in rows:
        r["wall"] += 500.0
    assert "do not overlap" in "\n".join(fb.text(fb.correlate(run, rows)))
