"""out/live_delta_patch.py: every radio frame carries the motion not yet sent, as of its build (modbuild module live-delta)."""
import os
import random
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "out"), os.path.join(ROOT, "work")]
STOCK = os.path.join(ROOT, "official-firmware", "54H_mouse_Cpurad_App_v01.09.02.05.hex")
DAILY = ("fix-a", "fix-b", "lod", "sds", "debounce-fixed", "click-core", "anti-slam", "rlock", "path", "fps-fixed", "xtal")


@pytest.fixture(scope="module")
def ld():
    import live_delta_patch
    return live_delta_patch


@pytest.fixture(scope="module")
def stock(ld):
    return ld.sp.load_image(STOCK)


def test_module_passes_its_checks_on_the_real_code(ld, stock):
    F = []
    ld.check(stock, ld.apply(stock), F.append, verbose=False, scenarios=10)
    assert not F, F[:5]


@pytest.mark.parametrize("mut", ["clear", "token", "state7", "base", "half", "header", "wheel", "plug"])
def test_every_mutation_is_caught(ld, stock, mut):
    F = []
    ld.check(stock, ld.apply(stock, mut), F.append, verbose=False, scenarios=4)
    assert F, f"mutation {mut} not caught"


def test_builder_landing_inside_a_callback_conserves_motion(ld, stock):
    """The race the design is about: the slot interrupt's frame build at every instruction of a motion callback."""
    F = []
    ld.COVER.clear()
    n = ld.check_race(ld.apply(stock), F.append, random.Random(3), cases=2)
    assert n > 100 and not F, F[:3]


def test_base_is_not_used_by_any_other_module():
    """BASE = STATS + 144..147. The other modules' STATS offsets (the constants they are built from) must stay clear of it."""
    import modbuild as mb
    import plock_patch as pp
    import rlock_patch as rl
    used = []
    used += [(rl.BASE, rl.END)]                                            # rlock 148..183
    used += [(o, o + 2) for o in (pp.P_OFF, pp.P_LEAD, pp.P_CNT, pp.P_PER, pp.P_ADJ, pp.P_PAR, pp.P_FAIL)]
    used += [(mb.EW_IDLE, mb.EW_IDLE + 1), (mb.EW_CH, mb.EW_CH + 1), (mb.PRB_CNT, mb.PRB_CNT + 4)]
    used += [(mb.CKB - mb.sp.STATS, mb.CKB - mb.sp.STATS + 7), (mb.AS_HOLD - mb.sp.STATS, mb.AS_HOLD - mb.sp.STATS + 8)]
    used += [(0, rl.ME_PHI + 2), (mb.sp.HD_LEAD, mb.sp.HD_LEAD + 1), (mb.sp.HD_FLAGS, mb.sp.HD_FLAGS + 1)]
    import live_delta_patch as ld
    lo, hi = ld.BASE_OFF, ld.BASE_OFF + 4
    assert ld.BASE == mb.sp.STATS + 144 and hi <= mb.sp.STATS_LEN
    for a, b in used:
        assert b <= lo or a >= hi, f"STATS + {a}..{b - 1} overlaps live-delta's BASE"


def test_compose_refuses_abs_with_live_delta(stock):
    import modbuild as mb
    with pytest.raises(ValueError):
        mb.compose(stock, ["abs", "live-delta"])


def test_daily_selection_with_live_delta_passes_the_ledger_gate(stock):
    """The user's daily mouse selection plus live-delta: every check and the hot-path gate (no row grows; the motion send shrinks)."""
    import modbuild as mb
    on = list(DAILY) + ["live-delta"]
    img = mb.compose(stock, on)[0]
    F = []
    mb.check(stock, img, on, {}, F, verbose=False)
    assert not F, F[:5]
