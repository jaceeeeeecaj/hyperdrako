"""out/rx_chanset_patch.py + `ko1 link channels`: the dongle's link channels by setting, on the real generator, and the host's command end to end."""
import os
import struct
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "out"), os.path.join(ROOT, "work")]
STOCK = os.path.join(ROOT, "official-firmware", "54H_dongle_Cpurad_App_v01.09.02.05.hex")
SET = [4, 28, 52, 76, 40]


@pytest.fixture(scope="module")
def cs():
    import rx_chanset_patch
    return rx_chanset_patch


@pytest.fixture(scope="module")
def base(cs):
    return cs.load(STOCK)


@pytest.mark.parametrize("channels", [SET, None, "auto"])
def test_checks_pass_on_stock(cs, base, channels):
    img, _, _ = cs.build(base, channels)
    F = []
    n, costs = cs.check_image(base, img, F.append, steps=600, channels=channels)
    assert n > 600 and not F, F[:3]
    assert all(hi <= 250 for _, hi in costs.values())                                    # once per link-up, never per frame
    assert cs.built_in(img) == channels


SCAN_MUTS = ("nopeak", "nosum", "sguard", "tie", "norestore", "nomask", "keepovr", "noauto")


@pytest.mark.parametrize("mut", ["nostock", "noguard", "range", "pair", "nomagic", "noconf", "copy4", "nostatus", "noclear", "cmdcopy", "switch4", "nswcount",
                                 *SCAN_MUTS, "spage", "hsingle4", "hnocur", "hnofreq", "hreloc1", "hreloc2", "hret"])
def test_every_mutation_is_caught(cs, base, mut):
    ch = None if mut == "noconf" else "auto" if mut in SCAN_MUTS else SET
    img, _, _ = cs.build(base, ch, mut)
    F = []
    cs.check_image(base, img, F.append, steps=400, exact=False, channels=ch if mut != "noconf" else SET)
    assert F, f"mutation {mut} not caught"


def test_stored_code_matches_the_assembler(cs):
    pytest.importorskip("keystone")
    for name, f in cs.PARTS:
        assert cs.ks_asm(f()).hex() == cs.STORED[name], name
        assert cs.ks_asm(f(), 0x0E0C9F30) == cs.ks_asm(f(), 0x0E0C8800), name          # position independent (4-aligned placement)


def test_stock_facts(cs, base):
    """hop_static.md S1: the generator's entry, its sub-band tables, and both callers reach it."""
    at = lambda a, n: bytes(base[a - cs.IMAGE_BASE:a - cs.IMAGE_BASE + n])
    assert at(cs.GEN_FLASH, 8) == cs.GEN_HEAD and cs.GEN_RAM % 4 == 0
    tabs = [at(0x0E0C421D + 21 * k, 21) for k in range(5)]
    assert [t[0] for t in tabs] == [6, 7, 7, 7, 7]
    assert sorted(tabs[3][1:8]) == list(range(4, 11))                                   # 2404..2410
    import rx_relink_patch as rr
    site = 0x23001B92 - cs.RAM_DELTA                                                       # the connect reply: bl 0x23000E90 (RAM to RAM)
    hw1, hw2 = struct.unpack("<HH", at(site, 4))
    assert rr.bl_target(hw1, hw2, site) + cs.RAM_DELTA == cs.GEN_RAM
    lit = 0x0E0B4B8A                                                                       # link start: ldr r3, =0x23000E91; blx r3
    off = (base[lit - cs.IMAGE_BASE] * 4) + ((lit + 4) & ~3)
    assert struct.unpack("<I", at(off, 4))[0] == cs.GEN_RAM | 1


def test_channel_parsing(cs):
    assert cs.parse_channels("2404,2428,2452,2476,2440") == SET
    assert cs.parse_channels("4,28,52,76,40") == SET
    assert cs.parse_channels("auto") == "auto" and cs.spacing_warnings("auto") == []
    assert cs.parse_channels("2478") == [78] * 5 and cs.parse_channels("78") == [78] * 5          # single-channel mode
    assert len(cs.spacing_warnings([78] * 5)) == 1 and "single channel" in cs.spacing_warnings([78] * 5)[0]
    for bad in ("2404,2428", "2401,2428,2452,2476,2440", "2404,2404,2452,2476,2440", "2404,2428,2452,2476,2481", "2401", "2481"):
        with pytest.raises(ValueError):
            cs.parse_channels(bad)
    assert cs.spacing_warnings(SET) == []                                                   # 24, 24, 24, 36, 36 MHz apart (cyclic)
    assert cs.spacing_warnings([4, 10, 52, 76, 40]) == ["2404 -> 2410 MHz are only 6 MHz apart"]
    assert cs.guard_ok(SET, [11, 31, 0, 0], 0) and not cs.guard_ok(SET, [26, 31, 0, 0], 0) and cs.guard_ok(SET, [4, 4, 4, 4], 2)


def test_layout_and_compose(cs):
    import ko1_features as kf
    import rx_linkstat_patch as ls
    assert cs.OVR >= ls.BLOCK + ls.BLOCK_LEN and cs.OVR + cs.OVR_LEN <= 0x23028200                # behind linkstat, before the tracer's control
    p = kf.dongle_plan({"layout", "abs", "sof", "servo", "xtal", "coalesce", "linkstat", "chanset"})
    assert p.get("chanset") and p.get("linkstat") and p.get("coalesce")


class FakeLink:
    def __init__(self, cs, d, at):
        self.cs, self.d, self.at = cs, d, at

    def xfer(self, req, rounds=3, poll=5):
        uc = self.d.uc
        uc.mem_write(self.cs.REPLY, bytes(64))
        uc.mem_write(self.cs.REPLY, bytes([0xA0]) + bytes(req[1:64]))
        self.d.call(self.at)
        return bytes(uc.mem_read(self.cs.REPLY, 64))


def test_end_to_end_set_takes_effect_at_link_up(cs, base, tmp_path):
    """ko1 link channels set -> the next link-up (the real generator) walks the override; clear -> the built-in set again."""
    import ko1_flash
    import ko1_linkview as lv
    import sof_servo_model as sm
    img, _, addrs = cs.build(base, SET)
    p = tmp_path / "cs.hex"
    ko1_flash.write_hex(str(p), cs.IMAGE_BASE, img)
    d = sm.DongleCode(str(p))
    d.uc.mem_write(cs.SEARCH, bytes([11, 61, 0, 0]))
    d.b(cs.SMODE, 0)
    d.w(0x23006DB4, 0x12345678)
    r = lv.Reader(FakeLink(cs, d, addrs["CMD"]))
    assert r.chanset(0)["builtin"] == SET and r.chanset(0)["override"] is None
    d.call(cs.GEN_RAM, count=200000)
    assert list(d.uc.mem_read(cs.HOP_TAB, 5)) == SET
    new = [2, 26, 50, 74, 38]
    got = r.chanset(1, new)
    assert got["override"] == new
    d.call(cs.GEN_RAM, count=200000)
    s = r.chanset(0)
    assert s["table"] == new and s["last"] == cs.ST_OVR
    assert any("2402" in line for line in lv.chanset_lines(s))
    r.chanset(2)
    d.call(cs.GEN_RAM, count=200000)
    assert r.chanset(0)["table"] == SET
    single = [78] * 5                                                                     # single channel: the dongle takes duplicates as they are
    r.chanset(1, single)
    d.call(cs.GEN_RAM, count=200000)
    s = r.chanset(0)
    assert s["table"] == single and s["last"] == cs.ST_OVR and "single channel" in lv.chanset_lines(s)[0]
    bad = [2, 26, 50, 74, 60]                                                             # 2460: within 2 MHz of the search channel 2461
    r.chanset(1, bad)
    d.call(cs.GEN_RAM, count=200000)
    s = r.chanset(0)
    assert s["last"] == cs.ST_REFUSED and s["table"] != bad


def test_switch_now_moves_the_table_at_once(cs, base, tmp_path):
    """op 3: the override goes into the hop table without a link-up (the dongle's next stock hop takes it); refused without an override."""
    import ko1_flash
    import ko1_cfg as kc
    import ko1_linkview as lv
    import sof_servo_model as sm
    img, _, addrs = cs.build(base, None)
    p = tmp_path / "cs.hex"
    ko1_flash.write_hex(str(p), cs.IMAGE_BASE, img)
    d = sm.DongleCode(str(p))
    d.uc.mem_write(cs.HOP_TAB, bytes([24, 59, 74, 4, 44]))
    d.uc.mem_write(cs.OVR, bytes(cs.OVR_LEN))
    r = lv.Reader(FakeLink(cs, d, addrs["CMD"]))
    with pytest.raises(kc.CfgError):
        r.chanset(3)                                                                      # no override: refused, table kept
    assert list(d.uc.mem_read(cs.HOP_TAB, 5)) == [24, 59, 74, 4, 44]
    r.chanset(1, [25] * 5)
    s = r.chanset(3)
    assert s["table"] == [25] * 5 and d.b(cs.OVR + cs.O_SW) == 1


def test_auto_scan_read_back_end_to_end(cs, base, tmp_path):
    """--channels auto: the scan block (as the scan leaves it) read through the real command stub, decoded and shown; GEN takes the pick."""
    import ko1_flash
    import ko1_linkview as lv
    import sof_servo_model as sm
    img, _, addrs = cs.build(base, "auto")
    p = tmp_path / "csa.hex"
    ko1_flash.write_hex(str(p), cs.IMAGE_BASE, img)
    d = sm.DongleCode(str(p))
    d.uc.mem_write(cs.SEARCH, bytes([11, 61, 0, 0]))
    d.b(cs.SMODE, 0)
    d.uc.mem_write(cs.OVR, bytes(cs.OVR_LEN))
    lvl = {f: 100 - (f % 7) for f in range(2, 81, 2)}
    lvl[26] = 109                                                                         # the quietest
    blk = cs.scan_model(lambda f, k: lvl[f], [11, 61, 0, 0], 0)
    d.uc.mem_write(cs.SCAN, blk)
    r = lv.Reader(FakeLink(cs, d, addrs["CMD"]))
    sc = r.scan()
    assert sc["status"] == 0 and sc["best"] == 26 and sc["peak"][12] == 109 and sc["passes"] == cs.NPASS
    lines = lv.scan_lines(sc)
    assert "pick: 2426 MHz" in lines[0] and any(line.strip().startswith("2426") and "<- pick" in line for line in lines)
    d.call(cs.GEN_RAM, count=200000)
    s = r.chanset(0)
    assert s["table"] == [26] * 5 and s["last"] == cs.ST_AUTO and s["builtin"] == "auto"
    assert any("auto" in line for line in lv.chanset_lines(s))


def test_single_mode_skips_the_hop_step(cs, base):
    """--channels F: the dongle's slot-timer interrupt runs as stock except the hop step, which single mode skips (checked against stock)."""
    img, _, _ = cs.build(base, [78] * 5)
    F = []
    import random
    import sof_servo_model as sm
    cs.SENTINEL = sm.SENTINEL
    n, costs = cs.check_hop(base, img, F.append, random.Random(5), steps=800)
    assert not F and n > 600, F[:2]
    assert costs["slot end, single"][1] <= 35 and costs["slot end, hop step"][1] <= 40


def test_connect_tunes_the_radio_as_stock(cs, base):
    """Hardware 2026-11-16: the first single-mode version left the dongle on the search channel after a connect (the mouse never linked).
    The connect scenario must pass on the fix and fail on that version (`hnofreq`)."""
    import random
    import sof_servo_model as sm
    cs.SENTINEL = sm.SENTINEL
    good, _, _ = cs.build(base, [78] * 5)
    F = []
    assert cs.check_connect(base, good, F.append, random.Random(1)) > 20 and not F, F[:1]
    old, _, _ = cs.build(base, [78] * 5, "hnofreq")
    F = []
    cs.check_connect(base, old, F.append, random.Random(1))
    assert F and "None slot ends" in F[0]
