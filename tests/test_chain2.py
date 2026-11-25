"""The preemptive whole-chain simulator (out/chain2.py, plan/25 step 1): conservation, preemption, the radio's gating by its registers, the host, C against stock, calibration."""
import json, os, sys
import numpy as np
import pytest
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "out"), os.path.join(ROOT, "work"), ROOT]
import chain, chain2  # noqa: E402

HWLOG = os.path.join(ROOT, "chain-8k.jsonl"); TRACES = os.path.join(ROOT, "e2e_results")


def sim(us=100000, **kw):
    s = chain2.Sim2(**kw); s.run(us); return s


@pytest.mark.parametrize("kw", [dict(), dict(loss=.05, ack_loss=.05), dict(loss=.3, ack_loss=.3, seed=2), dict(period=250), dict(outage=4, us=200000), dict(badch=.8), dict(drift=40, hdrift=-40), dict(cap=2), dict(miss=.02), dict(read_level=7)], ids=str)
def test_every_count_arrives(kw):
    r = sim(**kw).result(0)
    assert r["sensed"] == r["delivered"] and r["reads"] > 50 and r["reports"] > 50


def test_preemption_by_level():
    s = sim()
    for x in (s.m, s.d):
        assert sum(x.nest.values()) > 200
        lv = {l[0]: l[1] for l in x.lines}
        for (low, high) in x.nest: assert lv[high] < lv.get(low, 99), (low, high)      # nothing is preempted by its own level or below
    assert ("spi", "radio") in s.m.nest and ("motion thread", "slot") in s.m.nest


def test_masked_interrupts_wait():
    """irq_lock (basepri 0x60) holds off levels 3 and up: no 'read' / 'spi' inside a masked region, level 0 and 1 go through it."""
    s = chain2.Sim2(); o, bad, seen = s.m.take, [], set()
    def take(n):
        j = s.m.jobs[-1] if s.m.jobs else None
        if j and j.regs and j.regs["BASEPRI"]:
            seen.add(n)
            if s.m.pend[n][0] >= j.regs["BASEPRI"] >> 5: bad.append(n)
        return o(n)
    s.m.take = take; s.run(150000)
    assert not bad and seen & {"slot", "radio"}


def test_the_radio_by_its_registers():
    """Planted: without the receiver's START after the turnaround no ACK is heard; with a ramp longer than the mouse's own timing allows no frame goes out."""
    s = chain2.Sim2(tweak=lambda s: s.m.w32(chain2.RAD + 0x400, 0))
    try: s.run(60000)
    except RuntimeError: pass
    assert s.stat["mouse frames"] and not any(x[0] == "ack" and x[3][2] == 2 for x in s.trace) and s.result(0)["reports"] <= 3
    old = dict(chain2.T); chain2.T.update(ramp=45.0, ramp_switch=18.0)
    try: s = chain2.Sim2(); s.run(30000)
    except RuntimeError: pass
    finally: chain2.T.update(old)
    assert s.stat["mouse START in state 9"] > 5 and s.result(0)["reports"] == 0


def test_a_frame_on_another_channel_is_not_heard():
    s = chain2.Sim2(); s.quiet = 1e18
    s.run(30000); n = len(s.rxlog); s.d.w32(chain2.RAD + 0x708, 99); s.run(30400)
    assert s.stat["dongle did not hear: channel"] >= 1


def test_hop_and_retry():
    s = sim(loss=.1, ack_loss=.1, us=200000)
    f = [x for x in s.trace if x[0] == "air"]
    assert len({x[2] for x in f}) >= 2 and sum(a[3] == b[3] or a[3][2:] == b[3][2:] for a, b in zip(f, f[1:])) > 50      # it hops; resent frames


def test_grid_correction():
    s = sim(hdrift=20, seed=3, us=60000)
    aa = [x for x in s.trace if x[0] == "ack" and x[3][2] == 0xAA]
    assert aa
    t = aa[0][1]; b = [x[1] for x in s.trace if x[0] == "air" and x[1] < t][-1]; n = [x[1] for x in s.trace if x[0] == "air" and x[1] > t][0]
    assert abs((n - b) % 125 - aa[0][3][3] % 125) < 1          # the mouse's grid moved by the dongle's byte


def test_missed_polls_and_the_host():
    a, b = sim(us=150000), sim(us=150000, miss=.05)
    assert b.stat["polls missed"] > 20 and len(b.host) < len(a.host)


def test_c_images():
    im = chain.images(); a, b = sim(us=120000).result(), chain2.Sim2(im["mouse"], im["dongle"]).run(120000).result()
    assert b["sensed"] == b["delivered"] == a["delivered"] and abs(a["stages"]["age"]["p50"] - b["stages"]["age"]["p50"]) < 130 and a["reports"] == b["reports"]
    assert b["load"]["mouse"] <= a["load"]["mouse"] + .5 and b["load"]["dongle"] <= a["load"]["dongle"] + .5


def test_wrong_c_is_seen():
    """A planted wrong line in the mouse's C loses counts here too."""
    import motion_patch as mp
    s = chain2.Sim2(mp.build("mouse", mut=("out[0] = 7;", "out[0] = 6;"))[0])
    try: s.run(60000)
    except Exception: return
    r = s.result(0); assert r["sensed"] != r["delivered"]


def test_depth_and_age():
    a, b = sim(us=150000).result(), sim(us=150000, cap=2).result()
    assert 1000 < a["stages"]["age"]["p50"] < 1400 and 300 < b["stages"]["age"]["p50"] < 600


B = os.path.join(os.path.dirname(ROOT), "hyperdrako-buildB", "patched_ABLODSDSCESDBFFPSFXTLPATHEWCLKASLAMCIRQCRSH_378097_G128_Q4.hex")


@pytest.mark.skipif(not os.path.exists(B), reason="build B is not here")
def test_build_b():
    """Build B runs (path, eager-wake, click-core, click-irq, anti-slam, crash log): motion from rest goes out on the MOTION edge."""
    mo = lambda t: (0.0, 0.0) if (t / 1e5) % 2 < 1 else (3.0 * (t % 1e5) / 125, 0.0)
    s = chain2.Sim2(chain2.load("mouse", B), motion=mo); s.run(450000); r = s.result(0)
    assert r["sensed"] == r["delivered"] and r["reports"] > 1000 and s.stat["MOTION edges seen by the GPIOTE"] >= 1


@pytest.mark.skipif(not os.path.exists(HWLOG), reason="the hardware log is not here")
def test_reproduces_chainstat():
    """The dongle's stages at 8 kHz, with the phase the hardware shows (the arrival 68..72 us after the SOF): inside, or within 10 % of, the range of the hardware's 1.2 s windows."""
    import chain2_cal as cal
    os.chdir(ROOT); H = cal.hw()
    R = [cal.one(dict(seed=k + 1, f0=float(f), us=700000, hdrift=17.5, drift=18.7, loss=.0005, ack_loss=.0003)) for k, f in enumerate((18, 20, 21))]
    S = [x for r in R for x in r["stage"]]
    for k, v in dict(rx_to_sub=[s[1] - s[4] for s in S], sub_to_arm=[s[2] - s[1] for s in S], arm_to_col=[s[3] - s[2] for s in S], rx_to_col=[s[3] - s[4] for s in S]).items():
        m = [x[0] for x in H[k]]; assert .9 * min(m) <= np.mean(v) <= 1.1 * max(m), (k, np.mean(v), min(m), max(m))
    assert .6 < np.mean([s[1] - s[4] >= 56 for s in S]) <= 1


@pytest.mark.parametrize("trace,mouse,lo,hi", [("20261125-145005_trace-8k.json", dict(), 0, 0), ("20261125-153811_queue2-8k.json", dict(cap=2), 0, 0)])
def test_reproduces_missed_ticks(trace, mouse, lo, hi):
    """The user's own hand, replayed: the share of missed ticks in each speed band within a third of the hardware's (bands with enough of them)."""
    f = os.path.join(TRACES, trace)
    if not os.path.exists(f): pytest.skip("the trace is not here")
    import chain2_replay as rp
    R = json.load(open(f))["reports"]; P = rp.path(R); N = M = 0
    for i, t0 in enumerate((1.0, 4.0, 8.0, 11.0)):
        n, m, _ = rp.misses(rp.one((dict(mouse, seed=i + 1, f0=19.0, hdrift=17.5, drift=18.7, loss=.0005, ack_loss=.0003), P, t0, .8))["host"], P); N, M = N + n, M + m
    hn, hm = 0, 0
    for t0 in (1.0, 4.0, 8.0, 11.0):
        n, m, _ = rp.misses([r for r in R if t0 * 1e6 <= r[0] < (t0 + .8) * 1e6], P); hn, hm = hn + n, hm + m
    assert abs(M.sum() / N.sum() - hm.sum() / hn.sum()) < .25 * hm.sum() / hn.sum() + .002
    for j in range(len(N)):
        if hm[j] >= 25: assert abs(M[j] / N[j] - hm[j] / hn[j]) < .35 * hm[j] / hn[j], (rp.BINS[j], M[j] / N[j], hm[j] / hn[j])
