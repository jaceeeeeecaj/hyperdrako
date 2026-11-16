"""out/rx_space_probe.py: markers behind the dongle radio core's last page and the group-6 command that calls them (dongle feature rxspaceprobe)."""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "out"), os.path.join(ROOT, "work")]
STOCK = os.path.join(ROOT, "official-firmware", "54H_dongle_Cpurad_App_v01.09.02.05.hex")


@pytest.fixture(scope="module")
def rs():
    import rx_space_probe
    return rx_space_probe


@pytest.fixture(scope="module")
def base(rs):
    return rs.load(STOCK)


def test_checks_pass_on_stock(rs, base):
    img, _, _ = rs.build(base)
    F = []
    assert rs.check_image(base, img, F.append) > 50 and not F, F[:3]


@pytest.mark.parametrize("mut", ["cmd", "bound", "index", "value", "tag", "count"])
def test_every_mutation_is_caught_by_behaviour(rs, base, mut):
    img, _, _ = rs.build(base, mut)
    F = []
    try:
        rs.check_image(base, img, F.append, exact=False)
    except Exception as x:                                   # (a crash is not a catch)
        pytest.fail(f"check crashed: {x}")
    assert F, f"mutation {mut} not caught"


def test_stored_stub_matches_the_assembler(rs):
    pytest.importorskip("keystone")
    assert rs.ks_asm(rs.lines()).hex() == rs.STORED_HEX
    assert rs.ks_asm(rs.lines(), 0x0E0C8C30) == rs.ks_asm(rs.lines(), 0x0E0C8800)       # position independent


def test_layout_fits_the_flasher_and_the_survey(rs):
    """Markers in the surveyed erased range (0xFF from 0x0E0C8CD0 to 0x0E0E2000, M 2026-11-15) and under the flasher's 2x-stock limit."""
    import ko1_flash
    assert rs.FLASH_CAP == 2 * ko1_flash.RX_RAD.size
    assert all(rs.PAGE_END <= a and a + rs.BLOCK <= 0x0E0E2000 for a in rs.MARKS)
    assert rs.MARKS[-1] + rs.BLOCK - rs.IMAGE_BASE <= rs.FLASH_CAP
    assert len({a >> 12 for a in rs.MARKS}) == len(rs.MARKS)


def test_refuses_to_run_before_an_appending_pass(rs, base):
    img, _, _ = rs.build(base)
    with pytest.raises(SystemExit):
        rs.build(img)                                        # the image already reaches past its last page


def test_host_stops_at_the_first_bad_marker(rs):
    import ko1_cfg as kc

    class M:
        def __init__(self, bad=None, die=None):
            self.bad, self.die = bad, die

        def rxspaceprobe_call(self, k):
            if k == self.die:
                raise kc.CfgError("no reply")
            return k, rs.value(rs.MARKS[k]) ^ (k == self.bad), len(rs.MARKS)
    assert kc.rxspaceprobe_lines(M())[0].startswith(f"space probe: {len(rs.MARKS)} of {len(rs.MARKS)}")
    assert kc.rxspaceprobe_lines(M(bad=2))[0].startswith("space probe: 2 of")
    assert kc.rxspaceprobe_lines(M(die=3))[0].startswith("space probe: 3 of")


def test_feature_plan_puts_it_last(rs):
    import ko1_features as kf
    p = kf.dongle_plan({"layout", "abs", "sof", "servo", "xtal", "display", "coalesce", "rxspaceprobe"})
    assert p.get("rxspaceprobe") and p.get("xtal") and p.get("display") and p.get("coalesce")
