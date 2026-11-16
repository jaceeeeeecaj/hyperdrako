"""out/rx_linkstat_patch.py + ko1_linkview.py: the dongle's link counters on the real wrappers, and the host's reading of them end to end."""
import os
import random
import struct
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "out"), os.path.join(ROOT, "work")]
STOCK = os.path.join(ROOT, "official-firmware", "54H_dongle_Cpurad_App_v01.09.02.05.hex")


@pytest.fixture(scope="module")
def ls():
    import rx_linkstat_patch
    return rx_linkstat_patch


@pytest.fixture(scope="module")
def base(ls):
    return ls.load(STOCK)


def test_checks_pass_on_stock(ls, base):
    img, _, _ = ls.build(base)
    F = []
    n, costs = ls.check_image(base, img, F.append, steps=1500)
    assert n > 1500 and not F, F[:3]
    assert costs["slot end"][1] <= 40 and costs["radio other"][1] <= 25 and costs["timer other"][1] <= 12


@pytest.mark.parametrize("mut", ["post", "noshort", "nostate", "nocrc", "noaddr", "nobucket", "nobest", "noworst", "nohop", "noempty", "norun", "nophase",
                                 "noseen", "noinit", "page"])
def test_every_mutation_is_caught(ls, base, mut):
    img, _, _ = ls.build(base, mut)
    F = []
    ls.check_image(base, img, F.append, steps=1500, exact=False)
    assert F, f"mutation {mut} not caught"


def test_stored_code_matches_the_assembler(ls):
    pytest.importorskip("keystone")
    for name, f in ls.PARTS:
        assert ls.ks_asm(f()).hex() == ls.STORED[name], name
        assert ls.ks_asm(f(), 0x0E0C9F32) == ls.ks_asm(f(), 0x0E0C8800), name          # position independent


def test_stock_facts(ls, base):
    """The shims call through the literals linkstat replaces, with r0 = 0, and the slot-timer interrupt dispatches COMPARE[2] to the missed-slot logic."""
    import sof_servo_model as sm  # noqa: F401
    at = lambda a, n: bytes(base[a - ls.IMAGE_BASE:a - ls.IMAGE_BASE + n])
    assert struct.unpack("<I", at(ls.LIT44, 4))[0] == ls.ISR44 and struct.unpack("<I", at(ls.LIT40, 4))[0] == ls.ISR40
    assert at(0x0E0B4AB0, 16) == bytes.fromhex("684620f0070185460bb5034b00209847")[:16] or at(0x0E0B4ABA, 4) == bytes.fromhex("034b0020")
    flash = lambda ram: ram - 0x14F3C2E4
    assert at(flash(0x230023B8), 4) == bytes.fromhex("d4f84831")                        # ldr.w r3, [r4, #0x148]: COMPARE[2]
    assert at(flash(0x230023C4), 4) == bytes.fromhex("fef788fe")                        # bl 0x230010d8


def test_layout_and_compose(ls):
    import ko1_features as kf
    assert ls.BLOCK >= 0x23028078 and ls.BLOCK + ls.BLOCK_LEN <= 0x2302C000             # behind fine / ruler / coalesce, inside RXTIMELOG's proven 16 KiB
    p = kf.dongle_plan({"layout", "abs", "sof", "servo", "xtal", "display", "coalesce", "linkstat"})
    assert p.get("linkstat") and p.get("coalesce") and p.get("display")


class FakeLink:
    """The receiver's HID link, answered by the real command stub in emulation."""

    def __init__(self, ls, uc, d, at):
        self.ls, self.uc, self.d, self.at = ls, uc, d, at

    def xfer(self, req, rounds=3, poll=5):
        self.uc.mem_write(self.ls.REPLY, bytes(64))
        self.uc.mem_write(self.ls.REPLY, bytes([0xA0]) + bytes(req[1:64]))
        self.d.call(self.at)
        return bytes(self.uc.mem_read(self.ls.REPLY, 64))


def test_end_to_end_the_table_shows_the_scripted_link(ls, base):
    """A scripted 8 kHz link on the real wrappers: channel 2 has 20 % CRC errors at good RSSI (interference), channel 4 weak RSSI and 5 % errors,
    phase 3 of 16 always empty (a periodic loss). The host's Reader / delta / table_lines on the real command stub must show exactly that."""
    import ko1_linkview as lv
    img, loc, addrs = ls.build(base)
    d = ls._emu(img)
    uc = d.uc
    uc.mem_write(ls.ISR44 & ~1, b"\x70\x47")
    uc.mem_write(ls.ISR40 & ~1, b"\x70\x47")
    uc.mem_write(loc["target"], b"\x70\x47")
    table = [6, 15, 29, 55, 77]
    uc.mem_write(ls.HOP_TAB, bytes(table))
    uc.mem_write(ls.LINK_ADDR, bytes([2]))
    w44 = struct.unpack("<I", bytes(img[ls.LIT44 - ls.IMAGE_BASE:ls.LIT44 - ls.IMAGE_BASE + 4]))[0] & ~1
    w40 = struct.unpack("<I", bytes(img[ls.LIT40 - ls.IMAGE_BASE:ls.LIT40 - ls.IMAGE_BASE + 4]))[0] & ~1
    rng = random.Random(3)
    W = lambda a, v: uc.mem_write(a, struct.pack("<I", v))
    reader = lv.Reader(FakeLink(ls, uc, d, addrs["CMD"]))

    def run(slots):
        for s in range(slots):
            idx = (s // 40) % 5                                         # a hop every 40 slots
            if s % 16 != 3:
                crc = 0 if (idx == 2 and rng.random() < 0.2) or (idx == 4 and rng.random() < 0.05) else 1
                W(ls.RADIO + 0x218, 1), uc.mem_write(ls.SLOT, bytes([ls.ST_FRAME])), W(ls.RADIO + 0x708, table[idx]), uc.mem_write(ls.HOP_IDX, bytes([idx]))
                W(ls.RADIO + 0xE0C, crc), W(ls.RADIO + 0xE10, 2), W(ls.RADIO + 0x718, 85 if idx == 4 else 45 + rng.randrange(4))
                d.call(w44)
            W(ls.T020 + 0x148, 1)
            d.call(w40)
    run(16)                                                             # (the first frame sets the block up; a multiple of 16 keeps the phases aligned)
    a = reader.read()
    run(16 * 200)
    b = reader.read()
    dl = lv.delta(a, b, 1.0)
    assert dl["slots"] == 3200 and dl["table"] == table
    bk = dl["buckets"]
    assert bk[2]["err"] > 0.12 and bk[0]["err"] == 0 and bk[1]["err"] == 0 and bk[3]["err"] == 0
    assert 0.01 < bk[4]["err"] < 0.12 and bk[4]["rssi"] == 85 and bk[4]["worst"] == 85 and 45 <= bk[2]["rssi"] <= 48
    assert bk[5]["frames"] == 0
    ph = dl["phases"]
    assert ph[3]["empty"] == 200 and ph[3]["good"] == 0 and all(p["empty"] == 0 for k, p in enumerate(ph) if k != 3)
    assert dl["hops"] >= 3200 // 40 - 1 and b["max_run"] == 1
    lines = lv.table_lines(dl)
    assert any("2429 MHz" in x for x in lines) and any("2477 MHz" in x for x in lines)
