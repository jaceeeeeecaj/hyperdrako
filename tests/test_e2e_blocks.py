"""The latency-block analysis (work/e2e_blocks.py: hopping episodes and isolated glitches on the delivery model) and `ko1 e2e raw`'s timeline."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "work")]
import e2e_blocks as eb  # noqa: E402
import ko1_e2e  # noqa: E402


def test_selftest():
    assert eb.selftest(out=lambda *_: None)


def test_missed_reports_are_on_the_grid():
    t = [k * 250 for k in range(4000) if k % 97]
    r = eb.blocks(t, 250.0)
    assert r["odd"] == 0 and not r["episodes"] and r["glitches"] == 0


def test_episode_lengths_follow_the_ramp():
    """A slower ramp spends longer in the boundary's jitter zone: longer episodes, same spacing."""
    fast = eb.blocks(eb.synth(250.0, 30.0, 7.0, 120.0, 6.0, seed=2, offset=50.0), 250.0)
    slow = eb.blocks(eb.synth(250.0, 30.0, 7.0, 60.0, 6.0, seed=2, offset=95.0), 250.0)
    import statistics
    assert statistics.median(e["length_s"] for e in slow["episodes"]) > statistics.median(e["length_s"] for e in fast["episodes"])


def test_8khz_is_refused_honestly():
    assert "cannot be told" in eb.text(eb.blocks([k * 125 for k in range(2000)], 125.0), 125.0)[0]


def test_raw_segments_split_at_pauses_and_drop_still_reports():
    ev = [(10.0 + k * 250e-6, 1, 0) for k in range(1200)] + [(20.0 + k * 250e-6, 0, 1 if k % 2 else 0) for k in range(3000)]
    segs = ko1_e2e.raw_segments(ev)
    assert len(segs) == 2 and segs[0][0] == 0 and len(segs[0]) == 1200 and len(segs[1]) == 1500 and segs[0][1] == 250


def test_print_raw_reports_episodes_and_glitches():
    t = eb.synth(250.0, 30.0, 7.0, 120.0, 6.0, glitch_s=0.0, seed=2, offset=50.0)
    lines = []
    ko1_e2e.print_raw({"device": {"polling": 4000}, "capture": {"reports": len(t), "segments": 1}, "segments": [[int(x - t[0]) for x in t]], "reasons": []},
                      out=lines.append)
    txt = "\n".join(lines)
    assert "hopping episodes" in txt and "regular: a sawtooth" in txt


def test_rhythm_tells_a_grid_locked_loss_from_a_60hz_source():
    g = eb.rhythm(eb.synth(250.0, 20.0, 0.0, 0.0, 6.0, seed=7, offset=60.0, every=8, p=0.1), 250.0)
    assert g["grid_share"] > 0.9 and g["mains_coherence"] < 0.15
    m = eb.rhythm(eb.synth(250.0, 20.0, 0.0, 0.0, 6.0, seed=8, offset=60.0, period_us=1e6 / 60, p=0.1), 250.0)
    assert m["grid_share"] < 0.45 and m["mains_hz"] == 60 and m["mains_coherence"] > 0.5
    assert eb.rhythm(eb.synth(250.0, 20.0, 0.0, 0.0, 6.0, seed=9, offset=60.0), 250.0) is None      # clean: too few delays to say
    text = eb.text(eb.blocks(eb.synth(250.0, 20.0, 0.0, 0.0, 6.0, seed=7, offset=60.0, every=8, p=0.1), 250.0), 250.0)
    assert any("locked to the link's report grid" in x for x in text)
