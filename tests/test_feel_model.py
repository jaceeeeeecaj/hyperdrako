"""work/feel_model.py: the properties out/analysis/state_review_20261111.md relies on."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "work"))
import feel_model as fm  # noqa: E402

S = 4.0


def test_no_late_frames_no_backlog():
    r = fm.run(noack=0.0, seconds=S)
    assert r["backlog_pct"] < 1.0
    assert 330 < r["age_mean_us"] < 470              # the hand budget: ~278 us data to poll + ~125 us poll to display


def test_one_late_frame_leaves_a_standing_backlog():
    clean = fm.run(noack=0.0, seconds=S)
    late = fm.run(seconds=S)
    assert late["backlog_pct"] > 80.0
    assert 180 < late["age_mean_us"] - clean["age_mean_us"] < 320   # about one 4 kHz poll


def test_coalesce_is_stock_at_depth_one():
    a = fm.run(seconds=S, seed=3)
    b = fm.run(seconds=S, seed=3, ring="coalesce")
    assert a == b


def test_stock_clock_empties_polls():
    r = fm.run(lock="stock", seconds=S)
    assert 0.1 < r["late_pct"] < 0.35                 # ~2000 ppm slow reads: ~8 empty polls a second at 4 kHz


def test_poll_rate_dominates_display_jitter():
    k1 = fm.run(rate=1000, seconds=S)["err_std_pct"]
    k4 = fm.run(seconds=S)["err_std_pct"]
    k8 = fm.run(rate=8000, fps=62.5, lead=54, seconds=S)["err_std_pct"]
    assert k1 > 2 * k4 > 2 * k8 * 0.9


def test_fps_ratio_is_small_at_the_display():
    a = fm.run(seconds=S, seed=2)["err_std_pct"]
    b = fm.run(seconds=S, seed=2, fps=75.0)["err_std_pct"]
    assert abs(a - b) < 0.5


def test_gap_dominates_and_abs_turns_it_into_a_jump():
    stock = fm.run(gap_ms=11.0, gap_every=2.0, seconds=S)
    absm = fm.run(gap_ms=11.0, gap_every=2.0, gap_mode="abs", seconds=S)
    assert stock["err_max_pct"] > 50.0
    assert absm["err_max_pct"] > 150.0


def test_empty_slots_drain_the_backlog():
    none = fm.run(seconds=S, seed=4)["backlog_pct"]
    some = fm.run(seconds=S, seed=4, empty=0.03)["backlog_pct"]
    assert some < none - 30.0
