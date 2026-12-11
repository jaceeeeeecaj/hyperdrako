"""`ko1 install mouse` over the air: which route it takes (ko1._ota_route) -- no device."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ko1
import ko1_cfg as kc
import ko1_ota


def _setup(monkeypatch, wired, receiver, answers):
    monkeypatch.setattr(kc, "find_nodes", lambda pid: ["x"] if (pid == kc.PID_WIRED and wired) or (pid == kc.PID_RECEIVER and receiver) else [])

    class FakeOta:
        def __init__(self, via, delay=0.001):
            self.via = via

        def status(self):
            if self.via not in answers:
                raise SystemExit("no answer")
            return {"state": 0, "size": 0, "crc": 0}
    monkeypatch.setattr(ko1_ota, "Ota", FakeOta)


def test_auto_on_cable_flashes_normally(monkeypatch):
    _setup(monkeypatch, wired=True, receiver=True, answers={"receiver", "wired"})
    assert ko1._ota_route(None) is None


def test_auto_without_cable_goes_over_the_air(monkeypatch):
    _setup(monkeypatch, wired=False, receiver=True, answers={"receiver"})
    assert ko1._ota_route(None) == "receiver"


def test_auto_without_cable_old_build_none(monkeypatch):
    _setup(monkeypatch, wired=False, receiver=True, answers=set())
    assert ko1._ota_route(None) is None


def test_forced_falls_back_to_the_cable_channel(monkeypatch):
    _setup(monkeypatch, wired=True, receiver=True, answers={"wired"})   # (on the cable the mouse does not answer over the radio)
    assert ko1._ota_route(True) == "wired"


def test_forced_never_auto_cable_check(monkeypatch):
    _setup(monkeypatch, wired=False, receiver=False, answers=set())
    assert ko1._ota_route(True) is None
