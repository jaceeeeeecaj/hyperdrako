"""ko1 clickwatch: device discovery, the evdev reader (on a FIFO), stuck / missed detection against fake mouse counters, the page's endpoints."""
import argparse
import json
import os
import struct
import sys
import threading
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import ko1_clickwatch as cw  # noqa: E402

DEVICES = """I: Bus=0003 Vendor=373e Product=006b Version=0111
N: Name="KO-ONE Receiver"
H: Handlers=sysrq kbd event5
B: KEY=1000000000007 ff9f207ac14057ff febeffdfffefffff fffffffffffffffe

I: Bus=0003 Vendor=373e Product=006b Version=0111
N: Name="KO-ONE Receiver Mouse"
H: Handlers=mouse2 event6
B: KEY=1f0000 0 0 0 0

I: Bus=0003 Vendor=046d Product=c52b Version=0111
N: Name="Other Mouse"
H: Handlers=mouse0 event2
B: KEY=1f0000 0 0 0 0
"""


def args(tmp, **k):
    d = dict(window_min=60, stuck_ms=300, poll_s=0.1, port=0, no_mouse=False, log_dir=str(tmp), mark_s=20)
    d.update(k)
    return argparse.Namespace(**d)


def test_finds_only_the_ko1_button_node():
    assert cw.find_event_nodes(DEVICES) == [("/dev/input/event6", "KO-ONE Receiver Mouse")]


def ev(t, typ, code, val):
    return struct.pack("llHHi", int(t), int((t % 1) * 1e6), typ, code, val)


def test_reader_records_clicks_wheel_motion_and_a_stuck_button(tmp_path):
    fifo = str(tmp_path / "ev")
    os.mkfifo(fifo)
    w = cw.Watch(args(tmp_path))
    mouse = {"press": (1, 0), "release": (1, 0), "state": ("released", "released"),
             "contacts": ("released (NC closed, NO open)", "released (NC closed, NO open)"), "delivery": None}
    w.read_mouse = lambda: mouse
    threading.Thread(target=w.reader, args=([(fifo, "fake")],), daemon=True).start()
    time.sleep(0.2)
    fd = os.open(fifo, os.O_WRONLY)
    t = time.time()
    os.write(fd, ev(t, 2, 0, 5) + ev(t, 2, 1, -3) + ev(t, 0, 0, 0) + ev(t, 1, 0x110, 1) + ev(t, 0, 0, 0) + ev(t + 0.05, 1, 0x110, 0)
             + ev(t + 0.06, 2, 8, -1) + ev(t + 0.07, 1, 0x111, 1))
    time.sleep(0.3)
    kinds = [(e["kind"], e.get("button")) for e in w.snapshot()[0]]
    assert ("down", "left") in kinds and ("up", "left") in kinds and ("wheel", None) in kinds and ("down", "right") in kinds
    assert w.snapshot()[1] and w.snapshot()[1][0][1] == 8
    w.held["right"] = (time.time() - 1.0, False)      # right held 1 s on the host; the mouse says released
    w._stuck_scan()
    stuck = [e for e in w.snapshot()[0] if e["kind"] == "STUCK"]
    assert stuck and stuck[0]["button"] == "right"
    os.close(fd)
    lines = [json.loads(l) for l in open(w.log_path)]
    assert any(l["kind"] == "STUCK" for l in lines)


def test_missed_needs_a_deficit_that_outlives_a_poll(tmp_path):
    w = cw.Watch(args(tmp_path))
    w.missed_step(1, "left", 3, 2)                     # one press counted by the mouse, its host event still on the way
    w.missed_step(2, "left", 0, 1)                     # it arrived: no deficit
    assert not [e for e in w.snapshot()[0] if e["kind"] == "MISSED"]
    w.missed_step(3, "left", 2, 1)
    w.missed_step(4, "left", 0, 0)                     # the deficit stays: one missed press
    m = [e for e in w.snapshot()[0] if e["kind"] == "MISSED"]
    assert len(m) == 1 and m[0]["count"] == 1
    w.missed_step(5, "left", 0, 0)
    assert len([e for e in w.snapshot()[0] if e["kind"] == "MISSED"]) == 1


def test_page_and_exports(tmp_path):
    w = cw.Watch(args(tmp_path))
    w.add(time.time(), "down", button="left")
    w.add(time.time(), "up", button="left", held_ms=12.5)
    srv = cw.serve(w, 0)
    port = srv.server_address[1]
    get = lambda p: urllib.request.urlopen(f"http://127.0.0.1:{port}{p}").read().decode()
    assert "<title>Click Watch</title>" in get("/")
    d = json.loads(get("/data?since=0"))
    assert [e["kind"] for e in d["events"]] == ["down", "up"]
    assert "held_ms" in get("/export.csv").splitlines()[0]
    assert len(json.loads(get("/export.json"))["events"]) == 2
    srv.shutdown()


def test_mark_saves_the_span_before_it(tmp_path):
    w = cw.Watch(args(tmp_path, mark_s=20, no_mouse=True))
    now = time.time()
    w.add(now - 30, "down", button="left")             # outside the 20 s
    w.add(now - 5, "down", button="right")
    w.add(now - 4, "up", button="right", held_ms=1000)
    srv = cw.serve(w, 0)
    port = srv.server_address[1]
    req = urllib.request.Request(f"http://127.0.0.1:{port}/mark", data=json.dumps({"note": "left felt stuck"}).encode(), method="POST")
    base = json.loads(urllib.request.urlopen(req).read())["saved"]
    clip = json.load(open(base + ".json"))
    assert [e["kind"] for e in clip["events"]] == ["down", "up", "MARK"] and clip["mark"]["note"] == "left felt stuck" and clip["mark"]["span_s"] == 20
    assert open(base + ".csv").read().count("\n") == 4                # (header, the two clicks, the mark itself; the press 30 s back is out)
    assert [e for e in w.snapshot()[0] if e["kind"] == "MARK"][0]["note"] == "left felt stuck"
    srv.shutdown()


def test_a_restart_or_a_transport_change_rebaselines():
    p0 = {"press": (184, 95), "release": (184, 95), "delivery": {"resent": 95, "transport": 1}}
    assert cw.Watch._reset(p0, {"press": (125, 1), "release": (125, 1), "delivery": {"resent": 0, "transport": 0}})
    assert cw.Watch._reset(p0, {"press": (185, 95), "release": (185, 95), "delivery": {"resent": 95, "transport": 0}})
    assert not cw.Watch._reset(p0, {"press": (190, 96), "release": (190, 96), "delivery": {"resent": 97, "transport": 1}})


def test_reader_picks_up_a_node_that_appears_later(tmp_path):
    fifo = str(tmp_path / "ev2")
    os.mkfifo(fifo)
    w = cw.Watch(args(tmp_path))
    found = []
    w.scan = lambda: list(found)
    threading.Thread(target=w.reader, args=([],), daemon=True).start()
    time.sleep(0.3)
    found.append((fifo, "wired"))                      # the cable goes in: a new node
    fd = None
    for _ in range(50):
        try:
            fd = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
            break
        except OSError:
            time.sleep(0.1)
    assert fd is not None
    os.write(fd, ev(time.time(), 1, 0x110, 1))
    time.sleep(0.5)
    assert ("down", "left") in [(e["kind"], e.get("button")) for e in w.snapshot()[0]]
    os.close(fd)


def test_a_page_that_did_not_answer_is_not_a_switch():
    p0 = {"press": (59, 9), "release": (59, 9), "delivery": {"resent": 3, "transport": 1}}
    assert not cw.Watch._reset(p0, {"press": (59, 10), "release": (59, 10), "delivery": None})
    assert not cw.Watch._reset({"press": (59, 9), "release": (59, 9), "delivery": None}, {"press": (59, 10), "release": (59, 10), "delivery": {"resent": 3, "transport": 1}})
