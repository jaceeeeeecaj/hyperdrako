"""--abs (2026-12-05): motion as running totals, both ends built with it, in the calibrated chain (chain2.HW_2026_12) with lost frames and
lost ACKs. The receiver's state is set as pl_cap leaves it after an --abs mouse's connect (the simulator starts linked); the 0xAE handshake,
the totals and their decoding run in the real firmware. Every count must arrive; at 8 kHz a lost motion frame must cost its own slot only
(the merged resend carries the motion since: rel's p99 was 363 us here, abs 239)."""
import os, struct, sys
import pytest

HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path[:0] = [os.path.join(ROOT, d) for d in ("out", "src", "work")]
pytestmark = pytest.mark.skipif(not os.path.exists(os.path.join(ROOT, "official-firmware")), reason="no stock firmware")
PL = 0x23028700


def _run(period, loss, us=150000):
    import mouse_build as sb, selections, chain2, dongle
    on, opts = selections.SELECTIONS["a"]
    M = sb.moved(on, dict(opts, **{"motion-queue": "1"}), irq_level=4, clock=128, motion=True, to_ram=sb.HOT_RAM, ramdelta=0x100000, phase_lock=40, grid125=True, pll=True, slot16=True, abs_=True)
    D = dongle.moved([m for m in dongle.YOURS if m != "chainstat"] + ["usbdirect", "pll", "abs"], channels=(78,), grid125=True)
    def tw(s):
        raw = s.d.uc._uc if hasattr(s.d.uc, "_uc") else s.d.uc
        raw.mem_write(PL, struct.pack("<I", 0x504C4C31) + bytes([2, 2, 0, 0, 100, 0, 1, 1]) + bytes(0x74))
    s = chain2.Sim2(M, D, period=period, radio=125, seed=3, hops=[78] * 5, drift=-18.0, tweak=tw, slot16=True, loss=loss, ack_loss=loss, **chain2.HW_2026_12)
    s.run(us); r = s.result(40000)
    raw = s.d.uc._uc if hasattr(s.d.uc, "_uc") else s.d.uc
    p = bytes(raw.mem_read(PL, 16))
    return r, p


def test_abs_8k_loss_costs_one_slot():
    r, p = _run(125, 0.05)
    print(r["stages"]["age_read"], r["sensed"], r["delivered"])
    assert p[10] == 1 and p[11] == 0 and p[7] != 0xAE       # (an --abs mouse; 0xAE sent and taken)
    assert r["sensed"] == r["delivered"]
    assert r["stages"]["age_read"]["p99"] < 300


def test_abs_4k_loss_link_holds():
    r, p = _run(250, 0.05)
    assert p[11] == 0 and r["sensed"] == r["delivered"]
