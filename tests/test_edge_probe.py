"""ko1_probe.run_edge (`ko1 cfg edgeprobe`, plan/17 WP6 step 5): the tier-A route GPIOTE130 -> DPPIC130 -> IPCT -> DPPIC020 -> TIMER021, against a model
of those blocks (the system controller's IPCT map, a core that may or may not enable a global DPPI channel, the MOTION edge while moving)."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT]
import ko1_probe as kp  # noqa: E402


class Hw:
    def __init__(self, links=None, grant130=True, moving=True, used=(3, 4, 5), publish_carries=True, ipct_subscribe_works=True):
        self.publish_carries, self.ipct_subscribe_works = publish_carries, ipct_subscribe_works
        self.r = {}
        self.links = links if links is not None else {4: [6]}
        self.grant130, self.moving, self.t = grant130, moving, 0
        for k in used:
            self.r[kp.GPIOTE130 + kp.G_CFG + 4 * k] = 0x00020051 + k
        self.r[kp.DPPI130 + kp.CHEN] = 5
        self.started = False

    def g(self, a):
        return self.r.get(a, 0)

    def probe(self, op, a, v=0):
        if op == kp.R32:
            return self.g(a)
        if a == kp.DPPI130 + kp.CHENSET:
            if self.grant130:
                self.r[kp.DPPI130 + kp.CHEN] = self.g(kp.DPPI130 + kp.CHEN) | v
            return 0
        if a == kp.DPPI130 + kp.CHENCLR:
            self.r[kp.DPPI130 + kp.CHEN] = self.g(kp.DPPI130 + kp.CHEN) & ~v
            return 0
        if a in (kp.DPPI020 + kp.CHENSET, kp.DPPI020 + kp.CHENCLR):
            c = self.g(kp.DPPI020 + kp.CHEN)
            self.r[kp.DPPI020 + kp.CHEN] = c | v if a == kp.DPPI020 + kp.CHENSET else c & ~v
            return 0
        if kp.IPCT130 + kp.IP_SEND <= a < kp.IPCT130 + kp.IP_SEND + 32:
            n = (a - kp.IPCT130) // 4
            if n in self.links:
                for m in self.links[n]:
                    self.r[kp.IPCT020 + kp.IP_EVT + 4 * m] = 1
            return 0
        if a == kp.T021 + kp.START:
            self.started = True
            return 0
        if a == kp.T021 + kp.STOP:
            self.started = False
            return 0
        if a in (kp.T021 + kp.CLEAR,):
            return 0
        self.r[a] = v
        return v

    def sleep(self, s):
        self.t += int(s * 1e6)
        if not self.moving:
            return
        for ch in range(8):
            if self.g(kp.GPIOTE130 + kp.G_CFG + 4 * ch) == kp.MOTION_CFG:
                self.r[kp.GPIOTE130 + kp.G_EVT + 4 * ch] = 1
                pub = self.g(kp.GPIOTE130 + kp.G_PUB + 4 * ch)
                if not pub >> 31:
                    continue
                c = pub & 0xFF
                if not self.g(kp.DPPI130 + kp.CHEN) >> c & 1 or not self.publish_carries:
                    continue
                for g in range(2):                         # channel group DIS subscribed to c: its channels go off
                    if self.g(kp.DPPI130 + kp.CHG_SUB_DIS + 8 * g) == 0x80000000 | c:
                        self.r[kp.DPPI130 + kp.CHEN] = self.g(kp.DPPI130 + kp.CHEN) & ~self.g(kp.DPPI130 + kp.CHG + 4 * g)
                if not self.ipct_subscribe_works:
                    continue
                for n, ms in self.links.items():
                    if self.g(kp.IPCT130 + kp.IP_SUB + 4 * n) == 0x80000000 | c:
                        for m in ms:
                            self.r[kp.IPCT020 + kp.IP_EVT + 4 * m] = 1
                            pk = self.g(kp.IPCT020 + kp.IP_PUB + 4 * m)
                            if pk >> 31 and self.g(kp.DPPI020 + kp.CHEN) >> (pk & 0xFF) & 1 and self.started \
                                    and self.g(kp.T021 + kp.SUB_CAPTURE + 4 * kp.EDGE_CC) == pk:
                                self.r[kp.T021 + kp.CC + 4 * kp.EDGE_CC] = self.t & 0xFFFFFFFF


def run(hw):
    lines = []
    res = kp.run_edge(hw.probe, sleep=hw.sleep, out=lines.append)
    return res, lines


def test_route_works_and_everything_is_put_back():
    hw = RadioHw()
    res, lines = run(hw)
    assert all(res[k]["ok"] for k in ("edge-channel", "edge-publish", "ipct-map", "radio-half", "edge-route")), lines
    assert "dppi-canary" not in res
    assert res["edge-channel"]["data"]["channel"] == 0 and res["ipct-map"]["data"]["links"] == {"4": [6]}
    assert "tier A works" in lines[-1] or any("tier A works" in x for x in lines)
    assert hw.g(kp.GPIOTE130 + kp.G_CFG) == 0 and hw.g(kp.GPIOTE130 + kp.G_PUB) == 0
    assert hw.g(kp.IPCT130 + kp.IP_SUB + 16) == 0 and hw.g(kp.IPCT020 + kp.IP_PUB + 24) == 0 and hw.g(kp.T021 + kp.SUB_CAPTURE + 4 * kp.EDGE_CC) == 0
    assert hw.g(kp.DPPI130 + kp.CHEN) == 5 and not hw.g(kp.DPPI020 + kp.CHEN) >> kp.EDGE_K & 1 and not hw.started
    assert [hw.g(kp.GPIOTE130 + kp.G_CFG + 4 * k) for k in (3, 4, 5)] == [0x20054, 0x20055, 0x20056]   # (the stock channels never touched)


def test_no_link_closes_tier_a():
    res, lines = run(Hw(links={}))
    assert res["ipct-map"]["ok"] is False and "tier A is closed" in res["ipct-map"]["text"]
    assert res["edge-route"]["ok"] is False


def test_global_dppi_refused():
    res, lines = run(Hw(grant130=False))
    assert res["edge-publish"]["ok"] is False and "DPPIC130 ignores" in res["edge-publish"]["text"]
    assert res["edge-route"]["ok"] is False                     # the link exists, but no edge gets onto it


def test_not_moving_is_named():
    res, lines = run(Hw(moving=False))
    assert res["edge-channel"]["ok"] is False and "was the mouse moving" in res["edge-channel"]["text"]


def test_a_lost_reply_ends_the_run():
    hw = Hw()

    def probe(op, a, v=0):
        if a == kp.IPCT130 + kp.IP_SEND:
            raise kp.ProbeLost("reset")
        return hw.probe(op, a, v)
    lines = []
    res = kp.run_edge(probe, sleep=hw.sleep, out=lines.append)
    assert res["ipct-map"] == {"lost": True} and "edge-route" not in res


def test_publish_accepted_but_not_carried():
    hw = Hw(publish_carries=False)
    res = kp.run_edge(hw.probe, sleep=hw.sleep, out=lambda *_: None, only=["edge-publish", "dppi-canary", "ipct-map", "edge-route"])
    assert res["edge-publish"]["ok"] and res["dppi-canary"]["ok"] is False and "never reached" in res["dppi-canary"]["text"]
    assert res["edge-route"]["ok"] is False


def test_carried_but_bridge_subscription_dead():
    hw = Hw(ipct_subscribe_works=False, links={0: [0], 2: [2]})
    res = kp.run_edge(hw.probe, sleep=hw.sleep, out=lambda *_: None, only=["edge-publish", "dppi-canary", "ipct-map", "edge-route"])
    assert res["dppi-canary"]["ok"] and res["ipct-map"]["ok"] and res["edge-route"]["ok"] is False
    assert "0->0" in res["edge-route"]["text"] and "2->2" in res["edge-route"]["text"]


def test_second_link_works_when_the_first_does_not():
    hw = Hw(links={0: [0], 2: [2]})
    real = hw.probe

    def probe(op, a, v=0):                                  # IPCT130 channel 0's subscription is dead, channel 2's is live
        if a == kp.IPCT130 + kp.IP_SUB and op != kp.R32:
            hw.r[a] = v
            hw.r["dead0"] = True
            return v
        return real(op, a, v)
    orig = hw.sleep

    def sleep(s):
        save = hw.r.get(kp.IPCT130 + kp.IP_SUB, 0)
        hw.r[kp.IPCT130 + kp.IP_SUB] = 0
        orig(s)
        hw.r[kp.IPCT130 + kp.IP_SUB] = save
    lines = []
    res = kp.run_edge(probe, sleep=sleep, out=lines.append)
    assert res["edge-route"]["ok"] and "IPCT130 2 -> radio 2" in res["edge-route"]["text"]


def test_fixed_route_is_opt_in_and_finds_fixed_wiring():
    hw = Hw(links={0: [0], 2: [2]}, ipct_subscribe_works=False)
    res, _ = run(hw)
    assert "edge-route-fixed" not in res                     # not run unless asked
    hw = Hw(links={0: [0], 2: [2]}, ipct_subscribe_works=False)
    orig = hw.sleep

    def sleep(s):                                           # the fixed wiring: an edge published on DPPIC130 channel n (enabled) sends IPCT130 n
        orig(s)
        pub = hw.g(kp.GPIOTE130 + kp.G_PUB)
        n = pub & 0xFF
        if pub >> 31 and n in hw.links and hw.g(kp.DPPI130 + kp.CHEN) >> n & 1 and hw.started:
            m = hw.links[n][0]
            hw.r[kp.IPCT020 + kp.IP_EVT + 4 * m] = 1
            pk = hw.g(kp.IPCT020 + kp.IP_PUB + 4 * m)
            if pk >> 31 and hw.g(kp.DPPI020 + kp.CHEN) >> (pk & 0xFF) & 1 and hw.g(kp.T021 + kp.SUB_CAPTURE + 4 * kp.EDGE_CC) == pk:
                hw.r[kp.T021 + kp.CC + 4 * kp.EDGE_CC] = hw.t
    res = kp.run_edge(hw.probe, sleep=sleep, out=lambda *_: None, only=["edge-route-fixed"])
    assert res["edge-route-fixed"]["ok"] and "fixed channel" in res["edge-route-fixed"]["text"]
    assert hw.g(kp.GPIOTE130 + kp.G_PUB) == 0 and hw.g(kp.DPPI130 + kp.CHEN) == 5      # put back; stock's channels left enabled


class RadioHw(Hw):
    """A hand-made send also goes through the radio half when it is wired (radio IPCT publish -> DPPIC020 -> TIMER021)."""

    def __init__(self, radio_works=True, **k):
        super().__init__(**k)
        self.radio_works = radio_works

    def probe(self, op, a, v=0):
        r = super().probe(op, a, v)
        if op != kp.R32 and kp.IPCT130 + kp.IP_SEND <= a < kp.IPCT130 + kp.IP_SEND + 32 and self.radio_works:
            for m in self.links.get((a - kp.IPCT130) // 4, []):
                pk = self.g(kp.IPCT020 + kp.IP_PUB + 4 * m)
                if pk >> 31 and self.g(kp.DPPI020 + kp.CHEN) >> (pk & 0xFF) & 1 and self.started and self.g(kp.T021 + kp.SUB_CAPTURE + 4 * kp.EDGE_CC) == pk:
                    self.r[kp.T021 + kp.CC + 4 * kp.EDGE_CC] = self.t
        return r


def test_radio_half_alone():
    hw = RadioHw(ipct_subscribe_works=False)
    res, lines = run(hw)
    assert res["radio-half"]["ok"] and "radio half works" in res["radio-half"]["text"] and res["edge-route"]["ok"] is False
    res, lines = run(RadioHw(radio_works=False))
    assert res["radio-half"]["ok"] is False and "does not carry" in res["radio-half"]["text"]


def test_control_runs_on_a_started_timer():
    """The radio half's control (the local route) must find TIMER021 running: the step stops it after its own loop."""
    seen = []
    hw = RadioHw(radio_works=False)
    real = hw.probe

    def probe(op, a, v=0):
        if op == kp.R32 and a == kp.T020 + kp.CC + 12:          # the control's first read
            seen.append(hw.started)
        return real(op, a, v)
    kp.run_edge(probe, sleep=hw.sleep, out=lambda *_: None)
    assert seen and all(seen)
