#!/usr/bin/env python3
"""Eager motion wake, stage 1 (`python tests/test_eager_wake.py`): the delay model, and the stock facts its design rests on, run on the real code.
Needs unicorn for the emulation checks. Notes: out/analysis/eager_wake.md."""
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [os.path.join(ROOT, "work"), os.path.join(ROOT, "out"), ROOT]
import eager_wake_model as ewm  # noqa: E402

# mouse (RAM code = flash + 0x14F7A1A4)
M_SLOT_START = 0x23002D10          # flash 0x0E088B6C: slot start / TX function
M_BUILDER = 0x23002BC4             # flash 0x0E088A20: frame builder
RSTATE = 0x2300B20E                # +1 connected, +2 radio active, +0x186 slot state
QBASE, QSTRIDE = 0x2300B4E9, 0x12A  # radio TX queues 0..2: [0] full, [1] empty, [2] write, [3] read, [4] capacity (queue 2 = 0x2300B73D)
B1F4, B1F5, B172, B200, B39C, B39D, B399, B173 = 0x2300B1F4, 0x2300B1F5, 0x2300B172, 0x2300B200, 0x2300B39C, 0x2300B39D, 0x2300B399, 0x2300B173
DPPI, RADIO, TIMER020 = 0x53022000, 0x5302C000, 0x53028000
# dongle (RAM code = flash + 0x14F3C2E4: flash 0x0E0C44BC -> 0x230007A0, length 0x3B48, as dongle_flow.md and sof_servo.md)
D_RADIO_ISR = 0x230019D8
D_RSTATE = 0x23006E18              # +0x189 radio state (6 = receive window)
D_PERIOD = 0x2300801A              # slot period (u16), 0x23008018 = 2 x period


# --- the model
def test_slot_helper():
    assert ewm.first_slot_at_or_after(0, 80, 125) == 80
    assert ewm.first_slot_at_or_after(80, 80, 125) == 80
    assert ewm.first_slot_at_or_after(81, 80, 125) == 205
    assert ewm.first_slot_at_or_after(-50, 80, 125) == -45


def test_model_orders_and_bounds():
    for rate in ewm.RATES:
        res = ewm.simulate(rate, n=20000)
        R, S = res["R"], res["S"]
        for a, b in zip(res["A"], res["B"]):
            assert b <= a + 1e-9                    # B only ever takes an earlier TX than A
        assert max(res["A"]) < 62 + 2 + S + 1e-9     # A: processing plus at most one slot
        assert min(res["stock"]) >= res["lead"] - 1e-9 or res["lead"] < 30   # stock always pays the tick wait plus the lead
        s, a = ewm.summary(res)["stock"]["mean"], ewm.summary(res)["A"]["mean"]
        assert a < s, (rate, s, a)


def test_model_4k_numbers():
    s = ewm.summary(ewm.simulate(4000, n=50000))
    assert 195 <= s["stock"]["mean"] <= 215 and 100 <= s["A"]["mean"] <= 120, s
    assert ewm.summary(ewm.simulate(4000, n=20000, guard=140))["B_offgrid_pct"] == 0.0   # guard >= S: B is A at 4 kHz


# --- stock facts on the real code
def _mouse():
    from emu_harness import Machine
    m = Machine("mouse_rad")
    for base in (DPPI, RADIO):
        m.uc.mem_map(base, 0x1000)
    return m


def _mouse_slot(queue_counts, idle=0, thresh=4, built=1):
    """One state-8 slot start with a frame the builder can build (`built`), the three queues holding `queue_counts`. Returns (state after, B172, CHENSET writes)."""
    from unicorn import UC_HOOK_MEM_WRITE
    m = _mouse()
    m.poke(RSTATE + 1, 1)
    m.poke(RSTATE + 2, 1)
    m.poke(RSTATE + 0x186, 8)
    for k, n in enumerate(queue_counts):
        q = QBASE + k * QSTRIDE
        m.poke(q, bytes([0, 1 if n == 0 else 0, n, 0, 8]))
    m.poke(B39C, idle)
    m.poke(B39D, thresh)
    m.poke(B399, 1)
    m.uc.mem_write(0x23009E8C, struct.pack("<I", 1000))   # hop divider: keep the idle path from hopping
    m.stub(M_BUILDER, ret=built)
    chenset = []
    m.uc.hook_add(UC_HOOK_MEM_WRITE, lambda u, acc, a, s, v, _: chenset.append(v), begin=DPPI + 0x504, end=DPPI + 0x507)
    m.call(M_SLOT_START)
    return m.mem(RSTATE + 0x186, 1)[0], m.mem(B172, 1)[0], chenset


def test_first_frame_goes_in_its_slot():
    """A frame built at a state-8 slot start goes out in that slot (B1F5 set) when any of the three queues is empty after the build: the stock
    pacing (B39C / B39D) does not delay the first motion frame after a pause."""
    for counts in ((0, 0, 0), (0, 3, 3), (3, 0, 3), (3, 3, 0)):
        state, _, chenset = _mouse_slot(counts)
        assert state == 4, counts
        assert 0x2 in chenset and 0x10 in chenset, (counts, chenset)


def test_backlog_is_paced():
    """All three queues still backlogged after the build: the frame waits for the idle counter to reach B39D (or B200)."""
    state, b172, chenset = _mouse_slot((3, 3, 3), idle=0, thresh=4)
    assert state == 8 and chenset == [] and b172 == 1
    state, _, chenset = _mouse_slot((3, 3, 3), idle=3, thresh=4)          # B39C becomes 4 >= B39D: sent
    assert state == 4 and 0x10 in chenset


def test_no_frame_no_tx():
    state, b172, chenset = _mouse_slot((0, 0, 0), built=0)
    assert state == 8 and chenset == [] and b172 == 1


def _dongle():
    from emu_harness import Machine, profile
    prof = dict(profile("dock_rad"))
    prof["ram_code"] = [["0x0E0C44BC", "0x230007A0", "0x3B48"]]
    prof["periph"] = [[hex(DPPI), "0x1000"], [hex(TIMER020), "0x1000"], [hex(RADIO), "0x1000"], ["0x53025000", "0x1000"]]
    return Machine(prof)


def test_dongle_clears_its_grid_at_address():
    """In the receive state (6) the radio interrupt captures CC4 and clears TIMER020 at EVENTS_ADDRESS, before any payload exists: a mark
    inside the payload cannot keep an off-grid frame from re-anchoring the dongle's grid. The next slot then runs as period - 19 when the
    address came on time (CC4 17..21), else as 2 x period - 19."""
    from unicorn import UC_HOOK_MEM_WRITE
    for cc4 in (17, 20, 21, 16, 22, 60, 124):
        m = _dongle()
        m.poke(D_RSTATE + 0x189, 6)
        m.uc.mem_write(D_PERIOD, struct.pack("<H", 125))
        m.uc.mem_write(D_PERIOD - 2, struct.pack("<H", 250))
        m.uc.mem_write(RADIO + 0x20C, struct.pack("<I", 1))             # EVENTS_ADDRESS
        m.uc.mem_write(TIMER020 + 0x550, struct.pack("<I", cc4))
        tw = []
        m.uc.hook_add(UC_HOOK_MEM_WRITE, lambda u, acc, a, s, v, _: tw.append((a - TIMER020, v)), begin=TIMER020, end=TIMER020 + 0xFFF)
        m.call(D_RADIO_ISR, count=4000)
        assert tw[:2] == [(0x50, 1), (0x0C, 1)], (cc4, tw[:4])          # TASKS_CAPTURE[4], then TASKS_CLEAR
        assert (0x54C, (125 if 17 <= cc4 <= 21 else 250) - 19) in tw, (cc4, tw)   # CC3: the next slot boundary


if __name__ == "__main__":
    fails = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("ok  ", name)
            except Exception as e:  # noqa: BLE001
                fails += 1
                print("FAIL", name, repr(e)[:300])
    sys.exit(1 if fails else 0)
