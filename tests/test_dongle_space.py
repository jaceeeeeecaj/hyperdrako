"""plan/19 T0a: the dongle post-passes place and chain code past the old 4 KiB page limit (0x0E0C9000), up to the proven 0x0E0DE000."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "out"), os.path.join(ROOT, "work")]
STOCK = os.path.join(ROOT, "official-firmware", "54H_dongle_Cpurad_App_v01.09.02.05.hex")


def test_one_limit_for_every_pass():
    import rx_relink_patch as rr, xtal_patch as x, rx_display_patch as d
    assert rr.PAGE_END == 0x0E0DE000 and rr.OLD_PAGE_END == 0x0E0C9000
    assert {m.PAGE_END for m in (x, d)} == {rr.PAGE_END}
