"""relink (out/rx_relink_patch.py): the dongle's abs baseline is invalidated at link-up; checked on the real radio interrupt and dispatcher."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "out"), os.path.join(ROOT, "work")]
import pytest  # noqa: E402

pytest.importorskip("unicorn")
pytest.importorskip("capstone")
import ko1_flash  # noqa: E402
import rx_abs_patch as ra  # noqa: E402
import rx_relink_patch as rl  # noqa: E402
import rx_servo_patch as rs  # noqa: E402

STOCK = bytes(ko1_flash.load_hex(os.path.join(ROOT, "official-firmware", "54H_dongle_Cpurad_App_v01.09.02.05.hex"))[1])


def test_stored_bodies_match_the_assembler():
    pytest.importorskip("keystone")
    assert rl.asm_check() == 0


def test_refuses_stock_and_itself():
    with pytest.raises(SystemExit):
        rl.locate(STOCK)
    img = rl.build(ra.build_image(STOCK, "abs"))[0]
    with pytest.raises(SystemExit):
        rl.locate(img)


@pytest.mark.parametrize("name", ["RXABS", "RXSERVO"])
def test_link_up_invalidates_and_nothing_else_changes(name):
    base = ra.build_image(STOCK, "abs") if name == "RXABS" else rs.build(STOCK)[0]
    out, loc, _ = rl.build(base)
    assert loc["mode"] == ("gate" if name == "RXABS" else "chain")
    fails = []
    rl.check_image(base, out, fails.append, quick=True)
    assert not fails, fails[:5]


def test_mutations_are_caught():
    base = ra.build_image(STOCK, "abs")
    for m in ("noclear", "nogate", "addr"):
        fails = []
        rl.check_image(base, rl.build(base, m)[0], fails.append, quick=True)
        assert fails, m


def test_reset_jumps_without_and_not_with():
    img = rs.build(STOCK)[0]
    assert rl.reset_case(img, invalidate=False, trials=6)[0] > 0
    assert rl.reset_case(img, invalidate=True, trials=6) == (0, 0)
