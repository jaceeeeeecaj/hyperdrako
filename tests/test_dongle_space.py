"""plan/19 T0a: the dongle post-passes place and chain code past the old 4 KiB page limit (0x0E0C9000), up to the proven 0x0E0DE000."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "out"), os.path.join(ROOT, "work")]
STOCK = os.path.join(ROOT, "official-firmware", "54H_dongle_Cpurad_App_v01.09.02.05.hex")


def test_one_limit_for_every_pass():
    import rx_relink_patch as rr, rx_coalesce_patch as c, xtal_patch as x, rx_probe_patch as p, rx_display_patch as d, rx_ruler_patch as r
    assert rr.PAGE_END == 0x0E0DE000 and rr.OLD_PAGE_END == 0x0E0C9000
    assert {m.PAGE_END for m in (c, x, p, d, r)} == {rr.PAGE_END}


def test_passes_chain_past_the_old_page():
    """Stock padded with erased flash to past 0x0E0C9000, then the probe and the display relay on top of each other: each stub lands
    past the old page, each later pass recognises the earlier one's stub as a chained group-6 target, and each pass's own check passes."""
    import rx_relink_patch as rr, rx_probe_patch as p, rx_display_patch as d
    base = p.load(STOCK)
    pad = bytes(base) + b"\xff" * (0x0E0C9800 - rr.IMAGE_BASE - len(base))
    img1, loc1, _ = p.build(pad)
    assert loc1["at"] >= rr.OLD_PAGE_END
    F = []
    assert p.check_image(pad, img1, F.append, cases=60) and not F, F[:3]
    img2, loc2, _ = d.build(img1)
    assert loc2["target"] == loc1["at"] and loc2["at"] > loc1["at"]
