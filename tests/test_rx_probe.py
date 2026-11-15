"""rxprobe (out/rx_probe_patch.py): the dongle's register peek / poke, a checked variant of whichever radio core is built (plan/17 WP2)."""
import os
import struct
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "out"), os.path.join(ROOT, "work")]
import rx_probe_patch as rp  # noqa: E402

STOCK = os.path.join(ROOT, "official-firmware", "54H_dongle_Cpurad_App_v01.09.02.05.hex")


@pytest.fixture(scope="module")
def stock():
    return rp.load(STOCK)


@pytest.fixture(scope="module")
def bases(stock):
    import rx_fine_patch as fp
    import rx_servo_patch as rs
    return {"stock": stock, "RXSERVO": rs.build(stock)[0], "RXFINE": fp.build(stock)[0]}


@pytest.mark.parametrize("which", ("stock", "RXSERVO", "RXFINE"))
def test_check_passes_on_every_base(bases, which):
    base = bases[which]
    out, loc, s = rp.build(base)
    fails = []
    assert rp.check_image(base, out, fails.append, cases=150) > 150 and not fails, fails[:3]
    assert loc["at"] + len(s) <= rp.PAGE_END


@pytest.mark.parametrize("mut", rp.BROKEN)
def test_mutations_are_caught(stock, mut):
    img, _, _ = rp.build(stock, mut)
    fails = []
    rp.check_image(stock, img, fails.append, cases=200)
    assert fails, mut


def test_stored_stub_is_the_source():
    pytest.importorskip("keystone")
    assert rp.ks_asm(rp.lines()).hex() == rp.STORED_HEX


def test_refuses_twice_and_unknown_states(stock):
    once = rp.build(stock)[0]
    with pytest.raises(SystemExit):
        rp.locate(once)
    odd = bytearray(stock)
    o = rp.SITE_CMD - rp.IMAGE_BASE
    odd[o:o + 4] = rp._bl(rp.SITE_CMD, 0x0E0B3000)                                # a group-6 call to somewhere unknown
    with pytest.raises(SystemExit):
        rp.locate(bytes(odd))


def test_plan_order():
    import ko1_features as kf
    p = kf.dongle_plan({"layout", "abs", "sof", "servo", "fine", "xtal", "relink", "coalesce", "rxprobe"})
    assert (p["rad"], p.get("relink"), p.get("coalesce"), p.get("rxprobe"), p.get("xtal")) == ("RXFINE", True, True, True, True)
    assert kf.dongle_plan({"rxprobe"})["rad"] is None and kf.dongle_plan({"rxprobe"})["rxprobe"] is True


class _StubLink:
    """The host's link with the real stub behind it: the protocol thread's copy, 0xA0 in [0], the group-6 call."""

    def __init__(self, img, loc, cut=None):
        self.e, self.cut = rp.Emu(img, loc), cut

    def xfer(self, req, **kw):
        req = bytes(req)
        if self.cut:
            req = req[:self.cut] + bytes(64 - self.cut)
        return self.e.run(bytes([0xA0]) + req[1:])


def test_host_round_trip_on_the_real_stub(stock):
    import ko1_cfg
    import ko1_probe as kp
    img, loc, _ = rp.build(stock)
    link = _StubLink(img, loc)
    m = ko1_cfg.Mouse(link, 0, 1)
    link.e.uc.mem_write(0x53029540, struct.pack("<I", 0x1234ABCD))
    assert m.rxprobe(0, 0x53029540) == 0x1234ABCD
    assert m.rxprobe(1, 0x53029544, 0xCAFEF00D) == 0xCAFEF00D
    link.e.uc.mem_write(0x53028540 + 28, struct.pack("<I", 0x00000777))
    link.e.uc.mem_write(0x53029540, struct.pack("<I", 0x00000555))
    assert m.rxprobe(5, 0x5302805C, 0x53029040) == 0x0555 << 16 | 0x0777
    with pytest.raises(kp.Refused):
        m.rxprobe(0, 0x23006D08)
    with pytest.raises(ko1_cfg.CfgError, match="shortened"):
        ko1_cfg.Mouse(_StubLink(img, loc, cut=15), 0, 1).rxprobe(0, 0x53029540)


def test_host_on_a_dongle_without_it():
    import ko1_cfg

    class L:
        def xfer(self, req, **kw):
            n = bytearray(req)
            n[0] = 0xA3
            return bytes(n)
    with pytest.raises(ko1_cfg.CfgError, match="not a build"):
        ko1_cfg.Mouse(L(), 0, 1).rxprobe(0, 0x53029000)
