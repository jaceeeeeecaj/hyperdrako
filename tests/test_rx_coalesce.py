"""coalesce (out/rx_coalesce_patch.py): a new motion report is merged into the newest queued HID report; checked on the real consumer, ring and IN-complete code."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "out"), os.path.join(ROOT, "work")]
import pytest  # noqa: E402

pytest.importorskip("unicorn")
pytest.importorskip("capstone")
import ko1_flash  # noqa: E402
import rx_abs_patch as ra  # noqa: E402
import rx_coalesce_patch as rc  # noqa: E402
import rx_relink_patch as rl  # noqa: E402
import rx_servo_patch as rs  # noqa: E402

STOCK = bytes(ko1_flash.load_hex(os.path.join(ROOT, "official-firmware", "54H_dongle_Cpurad_App_v01.09.02.05.hex"))[1])


def test_stored_body_matches_the_assembler():
    pytest.importorskip("keystone")
    assert rc.asm_check() == 0


def test_refuses_itself():
    img = rc.build(STOCK)[0]
    with pytest.raises(SystemExit):
        rc.locate(img)


@pytest.mark.parametrize("name", ["stock", "RXABS", "RXSERVO+relink"])
def test_model_and_stock_equivalence(name):
    base = STOCK if name == "stock" else ra.build_image(STOCK, "abs") if name == "RXABS" else rl.build(rs.build(STOCK)[0])[0]
    out = rc.build(base)[0]
    fails = []
    rc.check_image(base, out, fails.append, quick=True)
    assert not fails, fails[:5]


def test_mutations_are_caught():
    for m in rc.BROKEN:
        fails = []
        try:
            rc.check_image(STOCK, rc.build(STOCK, m)[0], fails.append, quick=True, expect=rc.body(m))
        except Exception as e:                       # a crash in emulation counts as caught
            fails.append(str(e))
        assert fails, m


def test_backlog_is_capped():
    import struct
    rep = lambda k: bytes([0]) + struct.pack("<bhh", (-1) ** k, 3 + k % 5, -2 - k % 7) + b"\0\0"
    ev = [("r", rep(k)) for k in range(30)] + [("r", rep(k)) if k % 2 == 0 else ("p", None) for k in range(40)]   # a stall of 30, then one report per poll
    stock, co = rc.run(STOCK, ev), rc.run(rc.build(STOCK)[0], ev)
    assert len(stock.ring()) > 20 and len(co.ring()) <= 2
    given = rc.totals([v for k, v in ev if k == "r"])
    assert rc.totals(rc.delivered(co)) == given
    assert rc.totals(rc.delivered(stock)) != given             # stock: the full ring (25) dropped the stall's last reports and their counts


def test_plan_places_it_as_a_post_pass():
    import ko1_features as kf
    assert kf.dongle_plan({"coalesce"})["coalesce"] is True and kf.dongle_plan({"coalesce"})["rad"] is None       # the stock radio core too
    p = kf.dongle_plan({"layout", "abs", "sof", "servo", "fine", "xtal", "relink", "coalesce"})
    assert (p["rad"], p.get("relink"), p.get("coalesce"), p.get("xtal")) == ("RXFINE", True, True, True)


def test_status_text():
    import ko1_cfg
    a = {"seen": 100, "merged": 0, "behind": 0, "edge": 0, "overflow": 0, "max_depth": 1, "ram_ok": True}
    b = dict(a, seen=40100, merged=30, behind=120, edge=2, max_depth=2)
    t = "\n".join(ko1_cfg.rxcoalesce_text(a, 10, b))
    assert "4000 motion reports/s" in t and "merged 30" in t and "button edge 2" in t and "a backlog formed" in t
    t = "\n".join(ko1_cfg.rxcoalesce_text(a, 10, dict(a, seen=40100)))
    assert "no merge in this window" in t and "collected every report in time" in t


def test_status_fields_match_the_block():
    import ko1_cfg
    import rx_coalesce_patch as c
    f = dict((k, (o, n)) for k, o, n in ko1_cfg.Mouse.COALESCE_FIELDS)
    assert f["seen"][0] == c.O_SEEN and f["merged"][0] == c.O_MERGED and f["behind"][0] == c.O_BEHIND and f["edge"][0] == c.O_EDGE \
        and f["overflow"][0] == c.O_OVF and f["max_depth"][0] == c.O_MAXD and c.CB_LEN <= 28
