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


def _sim(M1, P1, M2, cap, drift, pulses=None, extra=()):
    import mouse_build as sb, selections, chain2, dongle
    on, opts = selections.SELECTIONS["a"]
    M = sb.moved(on, dict(opts, **{"motion-queue": "1"}), irq_level=4, clock=128, motion=True, to_ram=sb.HOT_RAM, ramdelta=0x100000, phase_lock=40, grid125=True, pll=True, slot16=True)
    D = dongle.moved([m for m in dongle.YOURS if m != "chainstat"] + ["usbdirect", "pll"], channels=(78,), grid125=True, extra_defines=list(extra))
    def mot(t):
        if pulses and t >= M1:                             # (single-count pulses every `pulses` us after M1: isolated frames)
            k = int((t - M1) // pulses); return (40 + M1 * 0.02 + 3 * k, 0.0)
        tm = t if t < M1 else M1 if t < P1 else M1 + (t - P1)
        a = tm / 1e6 * 5.5 * 2 * math.pi
        return (40 * math.cos(a) + tm * 0.02, 40 * math.sin(a))
    def tw(s):
        raw = s.d.uc._uc if hasattr(s.d.uc, "_uc") else s.d.uc
        raw.mem_write(PL, struct.pack("<I", 0x504C4C31) + bytes([cap, cap]) + bytes(0x7A))
    s = chain2.Sim2(M, D, period=250, radio=125, seed=3, hops=[78] * 5, drift=drift, tweak=tw, slot16=True, motion=mot, **chain2.HW_2026_12)
    raw = s.d.uc._uc if hasattr(s.d.uc, "_uc") else s.d.uc
    errs, last = [], [0]
    def samp():
        b = bytes(raw.mem_read(PL, 0x40)); nf = struct.unpack_from("<I", b, 0x20)[0]
        if nf != last[0]: last[0] = nf; errs.append((s.now, struct.unpack_from("<i", b, 0x30)[0] / 16))
        s.at(s.now + 20, samp)
    s.at(0, samp)
    s.run(M2)
    q = bytes(raw.mem_read(PQ, 0x140))
    return s, errs, struct.unpack_from("<i", q, 292)[0]


def test_slot_clock_trim_holds_the_phase_through_a_pause():
    """plan/40 A: the mouse's slot clock 30 ppm off; the receiver learns the trim from the long baselines (short ones here) and sends it
    (0xAD, capability 0xC7); after a 250 ms pause the frames are where they were (the receiver's error within 1.5 us), every report on time.
    Without the trim (capability 0xC6) the same pause leaves them ~8 us off and two reports a microframe late."""
    ex = ["PL_HS_BASE=1000", "PQ_RATE_N0=1500", "PQ_RATE_N=3000", "PQ_RATE_H=1000", "PQ_RATE_LIM0=127", "PQ_RATE_LIM=127"]   # (short baselines, no step limit: the simulated time)
    s, errs, rate = _sim(300000.0, 550000.0, 640000.0, 3, 30.0, extra=ex)
    after = [e for t, e in errs if t >= 550000.0][:8]
    print("trim", rate, "errors after the pause", after)
    assert -127 <= rate <= -100                            # (~-30 ppm in 1/4 ppm)
    assert after and max(abs(e) for e in after) < 1.5
    assert not [x for x in s.stage if x[0] > 550000.0 and x[3] - x[1] > 125]


def test_keepalives_keep_isolated_frames_in_phase():
    """plan/40: the loop measures the mouse's keep-alives too (the same slot, the same length): single motion frames 25 ms apart (each the
    first after a gap, the movement-start case) all go with the poll after their arm."""
    s, errs, rate = _sim(150000.0, 150000.0, 150000.0 + 10 * 25000.0 + 2000, 2, -18.0, pulses=25000.0)
    a2t = [x[3] - x[1] for x in s.stage if x[0] > 151000.0]
    print("arm -> take of the pulses", a2t)
    assert len(a2t) >= 8 and max(a2t) < 40


def test_penalty_comes_back_down_after_a_transient():
    """2026-12-04: the penalty (the target moved earlier after misses in use) only ever went up: one transient (a re-link, a re-lock, a target
    set by hand) held the target up to 16 us early until the receiver restarted. Now four clean windows in a row (misses at most 1/1024) take
    1 us back (and a miss rate above 1/256 adds 1 us; 1/64 before). Here: after the idle calibration the penalty is set to 2 us by hand, the mouse moves at 4 kHz with no misses (judged: a report
    in the endpoint at a SOF with nothing armed since, so 4 kHz judges every other microframe; 8 kHz, an arm in each, hardly any); four
    windows later it is 1 us, and no report waited a microframe."""
    import mouse_build as sb, selections, chain2, dongle
    on, opts = selections.SELECTIONS["a"]
    M = sb.moved(on, dict(opts, **{"motion-queue": "1"}), irq_level=4, clock=128, motion=True, to_ram=sb.HOT_RAM, ramdelta=0x100000, phase_lock=40, grid125=True, pll=True, slot16=True)
    D = dongle.moved([m for m in dongle.YOURS if m != "chainstat"] + ["usbdirect", "pll"], channels=(78,), grid125=True)
    def mot(t):
        if t < IDLE: return (0.0, 0.0)
        tm = t - IDLE; a = tm / 1e6 * 5.5 * 2 * math.pi
        return (40 * math.cos(a) + tm * 0.02, 40 * math.sin(a))
    def tw(s):
        raw = s.d.uc._uc if hasattr(s.d.uc, "_uc") else s.d.uc
        raw.mem_write(PL, struct.pack("<I", 0x504C4C31) + bytes([2, 2]) + bytes(0x7A))
    s = chain2.Sim2(M, D, period=250, radio=125, seed=3, hops=[78] * 5, drift=-18.0, tweak=tw, slot16=True, motion=mot,
                    **dict(chain2.HW_2026_12, poll=lambda r: 4.0 + abs(r.gauss(0, 1.0))))
    raw = s.d.uc._uc if hasattr(s.d.uc, "_uc") else s.d.uc
    w = lambda o: struct.unpack_from("<i", bytes(raw.mem_read(PQ + o, 4)))[0]
    seen = {}
    def force():
        seen["tgt0"] = w(272)
        raw.mem_write(PQ + 268, struct.pack("<H", 32))     # (pen: 2 us)
        raw.mem_write(PQ + 260, struct.pack("<II", 0, 0))  # (a fresh window)
    s.at(IDLE + 20000, force)
    us = IDLE + 2600000
    s.run(us)
    pen = struct.unpack_from("<H", bytes(raw.mem_read(PQ + 268, 2)))[0]
    tail = [x[3] - x[1] for x in s.stage if x[0] > IDLE + 20000]
    print("judged", w(252), "missed", w(256), "window", w(260), w(264), "pen_ok", bytes(raw.mem_read(PQ + 294, 1))[0])
    print("pen", pen / 16, "target", seen["tgt0"] / 16, "->", w(272) / 16, "arm->take max", max(tail))
    assert pen == 16, pen
    assert max(tail) < 40
