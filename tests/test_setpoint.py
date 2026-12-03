"""plan/40: the PLL's set point derived from the host (fw/dongle/pll.c pq_*), in the calibrated chain (chain2.HW_2026_12): hosts that poll at
different points of the microframe. The receiver probes with empty reports while the mouse is idle, finds the latest arm phase that still
makes the host's next poll, and sets the target from it; then the mouse moves. Every report must go with the poll after its arm, and the age
must be the low one for that host (a constant target is 60 us older on a host that polls late, and misses on one that polls early)."""
import math, os, struct, sys
import pytest

HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path[:0] = [os.path.join(ROOT, d) for d in ("out", "src", "work")]
pytestmark = pytest.mark.skipif(not os.path.exists(os.path.join(ROOT, "official-firmware")), reason="no stock firmware")

PL, PQ = 0x23028700, 0x23028800
IDLE = 350000.0


def _run(poll, us=520000.0):
    import mouse_build as sb, selections, chain2, dongle
    on, opts = selections.SELECTIONS["a"]
    M = sb.moved(on, dict(opts, **{"motion-queue": "1"}), irq_level=4, clock=128, motion=True, to_ram=sb.HOT_RAM, ramdelta=0x100000, phase_lock=40, grid125=True, pll=True, slot16=True)
    D = dongle.moved([m for m in dongle.YOURS if m != "chainstat"] + ["usbdirect", "pll"], channels=(78,), grid125=True)
    def mot(t):                                            # (idle first: the receiver calibrates; then circles)
        if t < IDLE: return (0.0, 0.0)
        tm = t - IDLE; a = tm / 1e6 * 5.5 * 2 * math.pi
        return (40 * math.cos(a) + tm * 0.02, 40 * math.sin(a))
    def tw(s):
        raw = s.d.uc._uc if hasattr(s.d.uc, "_uc") else s.d.uc
        raw.mem_write(PL, struct.pack("<I", 0x504C4C31) + bytes([2, 2]) + bytes(0x7A))
    s = chain2.Sim2(M, D, period=250, radio=125, seed=3, hops=[78] * 5, drift=-18.0, tweak=tw, slot16=True, motion=mot, **dict(chain2.HW_2026_12, poll=poll))
    raw = s.d.uc._uc if hasattr(s.d.uc, "_uc") else s.d.uc
    s.run(us)
    q = bytes(raw.mem_read(PQ, 0x120)); w = lambda o: struct.unpack_from("<i", q, o)[0]
    tail = [x[3] - x[1] for x in s.stage if x[0] > us - 120000]       # (arm -> taken by the host, the last 120 ms)
    r = s.result(us - 120000)
    return dict(edge=w(232) / 16, target=w(272) / 16, arm_take=tail, age=r["stages"]["age_read"], sensed=r["sensed"], delivered=r["delivered"])


@pytest.mark.parametrize("name,poll,edge,age_max", [
    ("early poller (SOF + 4 us)", lambda r: 4.0 + abs(r.gauss(0, 1.0)), (108, 118), 125),
    ("late poller (SOF + 70 us)", lambda r: 70.0 + abs(r.gauss(0, 1.5)), (50, 60), 125),
])
def test_set_point_from_the_host(name, poll, edge, age_max):
    r = _run(poll)
    print(name, {k: v for k, v in r.items() if k != "arm_take"}, "arm->take max", max(r["arm_take"]))
    assert edge[0] <= r["edge"] <= edge[1]
    assert r["target"] > 0
    assert max(r["arm_take"]) < 40                         # (every report with the poll after its arm: none waits a microframe)
    assert r["age"]["p50"] < age_max and r["sensed"] == r["delivered"]
