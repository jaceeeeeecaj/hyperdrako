"""out/rx_chainstat_patch.py + ko1_chainview.py: the dongle's report chain statistics through the real hook sites, and the host's reading end to end."""
import os
import struct
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "out"), os.path.join(ROOT, "work")]
STOCK = os.path.join(ROOT, "official-firmware", "54H_dongle_Cpurad_App_v01.09.02.05.hex")
CHAINED = [os.path.join(ROOT, f) for f in ("patched_RXSERVO_RAD.hex", "patched_RXFINE_RAD.hex")]       # abs's SOF stub; fine's ARM / COLLECT stubs


@pytest.fixture(scope="module")
def ct():
    import rx_chainstat_patch
    return rx_chainstat_patch


@pytest.fixture(scope="module")
def base(ct):
    return ct.load(STOCK)


@pytest.mark.parametrize("clock", [128, 64])
def test_checks_pass_on_stock(ct, base, clock):
    img, loc, _ = ct.build(base, clock)
    assert loc["chain"] == {"ARM": ct.ARM_STOCK, "COL": None, "SOF": None}
    F = []
    n, costs = ct.check_image(base, img, F.append, steps=1500, clock=clock)
    assert n > 1400 and not F, F[:3]
    assert ct.clock_of(img) == clock
    assert all(hi <= 25 for k, (lo, hi) in costs.items() if k.endswith("off"))              # stopped: the magic check
    assert costs["COL on"][1] <= 170 and costs["RX on"][1] <= 70


@pytest.mark.parametrize("path", CHAINED)
def test_checks_pass_chained(ct, path):
    if not os.path.exists(path):
        pytest.skip(f"{os.path.basename(path)} not built here")
    b = ct.load(path)
    img, loc, _ = ct.build(b, 128)
    assert loc["chain"]["SOF"] is not None                                                   # both carry abs's SOF stub
    F = []
    n, _ = ct.check_image(b, img, F.append, steps=1500)
    assert n > 1400 and not F, F[:3]


@pytest.mark.parametrize("mut", ["noegu", "rxlate", "nomagic", "noep", "noxfer", "colload", "sofmovs", "noflags", "minmax", "bucket", "infl", "start", "page",
                                 "capreg", "nocap"])
def test_every_mutation_is_caught(ct, base, mut):
    img, _, _ = ct.build(base, 128, mut)
    F = []
    ct.check_image(base, img, F.append, steps=1500, exact=False)
    assert F, f"mutation {mut} not caught"


def test_nochain_is_caught_where_a_site_is_chained(ct):
    path = CHAINED[1]
    if not os.path.exists(path):
        pytest.skip("patched_RXFINE_RAD.hex not built here")
    b = ct.load(path)
    img, _, _ = ct.build(b, 128, "nochain")
    F = []
    ct.check_image(b, img, F.append, steps=1500, exact=False)
    assert F


def test_stored_code_matches_the_assembler(ct):
    pytest.importorskip("keystone")
    for name, f in ct.PARTS.items():
        assert ct.ks_asm(f()).hex() == ct.STORED[name], name
        assert ct.ks_asm(f(), 0x0E0C9F30) == ct.ks_asm(f(), 0x0E0C8800), name               # position independent (4-aligned placement)


def test_layout_and_compose(ct):
    import ko1_features as kf
    import rx_chanset_patch as cs
    assert ct.BLOCK >= cs.SCAN + cs.SCAN_LEN and ct.BLOCK + ct.BLOCK_LEN <= 0x2302C000
    p = kf.dongle_plan({"layout", "abs", "sof", "servo", "fine", "xtal", "linkstat", "chanset", "chainstat"})
    assert p.get("chainstat") and p.get("chanset") and p.get("linkstat")


class FakeLink:
    def __init__(self, ct, d, at):
        self.ct, self.d, self.at = ct, d, at

    def xfer(self, req, rounds=3, poll=5):
        uc = self.d.uc
        uc.mem_write(self.ct.REPLY, bytes(64))
        uc.mem_write(self.ct.REPLY, bytes([0xA0]) + bytes(req[1:64]))
        self.d.call(self.at)
        return bytes(uc.mem_read(self.ct.REPLY, 64))


def test_end_to_end_start_events_read(ct, base, tmp_path):
    """ko1 chain start through the real stub; a scripted report chain through the real hook sites; ko1 chain once's numbers."""
    import ko1_flash
    import ko1_chainview as cv
    import sof_servo_model as sm
    import unicorn.arm_const as C
    img, loc, addrs = ct.build(base, 128)
    p = tmp_path / "ct.hex"
    ko1_flash.write_hex(str(p), ct.IMAGE_BASE, img)
    d = ct._emu(img)
    r = cv.Reader(FakeLink(ct, d, addrs["CMD"]))
    uc = d.uc
    r.op(1)
    assert struct.unpack("<I", uc.mem_read(ct.T021 + ct.T_BITMODE, 4))[0] == 3
    cfg, rec = 0x23010000, 0x23011000
    uc.mem_write(cfg + ct.EP_ADDR_OFF, bytes([ct.EP_MOUSE]))
    uc.mem_write(rec + 4, struct.pack("<I", rec + 0x40))
    uc.mem_write(ct.DIEPINT1, struct.pack("<I", 1))

    def at(t_us, start, stop, **regs):
        for n in range(3):                                   # every capture register holds "now" (the emulator has no timer)
            uc.mem_write(ct.T021 + ct.T_CC + 4 * n, struct.pack("<I", t_us * 16))
        for k, v in regs.items():
            uc.reg_write(getattr(C, "UC_ARM_REG_" + k.upper()), v)
        uc.reg_write(C.UC_ARM_REG_SP, 0x2303E000)
        uc.reg_write(C.UC_ARM_REG_LR, sm.SENTINEL | 1)
        uc.emu_start(start | 1, stop, count=4000)
    for k in range(40):                                      # 4 kHz reports, the host polling 30 us after each arm, SOFs every 125 us
        t = 1000 + 250 * k
        at(t, ct.SITE_SOF, ct.SITE_SOF + 4, r4=rec)
        at(t + 10, ct.SITE_RX, sm.SENTINEL)
        at(t + 40, 0x230026B8, ct.SUB_OLD & ~1)
        at(t + 48, ct.SITE_ARM, loc["chain"]["ARM"], r1=cfg)
        at(t + 78, ct.SITE_COL, ct.SITE_COL + 4, r4=rec)
        at(t + 125, ct.SITE_SOF, ct.SITE_SOF + 4, r4=rec)
    dd = r.read()
    assert dd["on"] and dd["clock"] == 16
    dl = cv.delta(dict(dd, sofs=0, stats=[dict(s, n=0, sum=0, hist=[0] * 8) for s in dd["stats"]]), dd, 1.0)
    mean = {s["name"]: s["sum"] / s["n"] / 16 for s in dl["stats"] if s["n"]}
    assert abs(mean["rx_to_sub"] - 30) < 0.01 and abs(mean["sub_to_arm"] - 8) < 0.01 and abs(mean["arm_to_col"] - 30) < 0.01
    assert abs(mean["rx_to_col"] - 68) < 0.01 and abs(mean["col_gap"] - 250) < 0.01 and abs(mean["rx_gap"] - 250) < 0.01
    assert abs(mean["col_phase"] - 78) < 0.01 and abs(mean["sof_gap"] - 125) < 0.01 and abs(cv.cycles_per_us(dl) - 16) < 0.001
    lines = cv.table_lines(dl)
    assert any(line.strip().startswith("rx_to_col") for line in lines)
    r.op(2)
    assert not r.read()["on"]
