"""ruler (out/rx_ruler_patch.py): the fine servo's ruler on TIMER021 with the frame's ADDRESS captured in hardware (plan/17 WP5)."""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "out"), os.path.join(ROOT, "work")]
import rx_ruler_patch as rr  # noqa: E402

STOCK = os.path.join(ROOT, "official-firmware", "54H_dongle_Cpurad_App_v01.09.02.05.hex")


@pytest.fixture(scope="module")
def bases():
    import rx_fine_patch as fp
    stock = rr.load(STOCK)
    return {"RXFINE": fp.build(stock)[0], "RXFINEOFF": fp.build(stock, default_on=False)[0], "stock": stock}


@pytest.mark.parametrize("which", ("RXFINE", "RXFINEOFF"))
def test_check_passes(bases, which):
    base = bases[which]
    img, loc, _ = rr.build(base)
    fails = []
    assert rr.check_image(base, img, fails.append, cases=800) > 800 and not fails, fails[:3]
    assert loc["default_on"] == (which == "RXFINE")


@pytest.mark.parametrize("mut", rr.BROKEN)
def test_mutations_are_caught(bases, mut):
    base = bases["RXFINE"]
    img, _, _ = rr.build(base, mut)
    fails = []
    rr.check_image(base, img, fails.append, cases=400)
    assert [f for f in fails if not f.startswith("the image is not")], mut


def test_stored_stubs_are_the_source():
    pytest.importorskip("keystone")
    assert rr.ks_asm(rr.lines()).hex() == rr.STORED_HEX


def test_refuses_other_cores_and_twice(bases):
    with pytest.raises(SystemExit):
        rr.locate(bases["stock"])
    once = rr.build(bases["RXFINE"])[0]
    with pytest.raises(SystemExit):
        rr.locate(once)


def test_stacks_with_the_other_post_passes(bases):
    import rx_coalesce_patch as cp
    import rx_probe_patch as pp
    import rx_relink_patch as rl
    img = rr.build(bases["RXFINE"])[0]
    img = cp.build(rl.build(img)[0])[0]
    out, loc, s = pp.build(img)                       # (rxprobe conflicts with the ruler as a feature; this only shows the command chain stays well-formed)
    assert loc["at"] + len(s) <= rr.PAGE_END


def test_plan_and_host_text():
    import ko1_cfg
    import ko1_features as kf
    p = kf.dongle_plan({"layout", "abs", "sof", "servo", "fine", "ruler", "relink", "xtal"})
    assert (p["rad"], p.get("ruler"), p.get("relink"), p.get("xtal")) == ("RXFINE", True, True, True)
    with pytest.raises(kf.FeatureError):
        kf.resolve("dongle", "+fine,+ruler,+rxprobe")
    a = dict(armed=True, ram_ok=True, samples=100, age_rejects=0, rearms=1, k16=640, age_min=31, age_max=58, age_last=40)
    b = dict(a, samples=100 + 40000 % 65536)
    t = "\n".join(ko1_cfg.rxruler_text(a, 10, b))
    assert "armed" in t and "samples 4000.0/s" in t and "tracked mean 40.0 us" in t
