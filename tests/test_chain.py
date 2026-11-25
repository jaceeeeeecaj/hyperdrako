"""Both real images in one closed loop (out/chain.py): stock and C in all four combinations give the same air trace, host reports and RAM; motion in = motion out."""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "out"), ROOT]
import cbuild  # noqa: E402

try:
    cbuild.gcc()
    cbuild.zig()
except cbuild.CBuildError as e:
    pytest.skip(str(e), allow_module_level=True)
import chain  # noqa: E402
import motion_patch as mp  # noqa: E402

CASES = [dict(loss=.0), dict(loss=.1, ack_loss=.1, bursts=True, hdrift=80, seed=11), dict(loss=.05, bursts=True, outage=8, hop=12, seed=13),
         dict(loss=.05, badch=.95, bursts=True, hop=12, seed=14), dict(loss=.4, ack_loss=.4, bursts=True, hop=12, seed=20), dict(period=250, read=250, hdrift=100, bursts=True, seed=17)]


@pytest.mark.parametrize("kw", CASES, ids=str)
def test_all_combinations_equal(kw):
    bad, res, n, _ = chain.compare(40000, **kw)
    assert not bad, bad[0]
    assert res["end"] is None and res["sensed"] == res["delivered"] and n > 100


@pytest.mark.parametrize("dev,old,new", [("mouse", "HOPCNT = HOPCNT - 1;", "HOPCNT = HOPCNT;"), ("dongle", "SLOTCNT + 2", "SLOTCNT + 1"), ("dongle", "(u8)(0xC8 - f)", "(u8)(0xC6 - f)"),
                                         ("dongle", "set_slot(PERIOD - 0x13u);", "set_slot(PERIOD - 0x3u);"), ("mouse", "R8(0x2300B204) = (u8)(v ^ 1);", "R8(0x2300B204) = (u8)(v);")])
def test_planted_error_is_seen(dev, old, new):
    im, out = {dev: mp.build(dev, mut=(old, new))[0]}, []
    for k in (0, 1):
        s = chain.Sim(im.get("mouse") if k else None, im.get("dongle") if k else None, loss=.05, ack_loss=.05, seed=24 if "0xC8" in old else 14, hdrift=-400 if "0xC8" in old else 0, bursts=True, badch=.95, hop=12)
        try:
            s.run(60000)
        except RuntimeError as e:
            s.trace.append(str(e))
        out.append(s.trace)
    assert out[0] != out[1]
