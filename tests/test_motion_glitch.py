"""work/motion_glitch.py and `ko1 e2e trace`: glitches in the report stream and how close they are to clicks."""
import os
import struct
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "work")]
import ko1_e2e  # noqa: E402
import ko1_link  # noqa: E402
import motion_glitch as mg  # noqa: E402


def test_selftest():
    assert mg.selftest(out=lambda *_: None)


def test_evdev_capture_keeps_button_events(tmp_path):
    """A press arrives in the same SYN group as motion: the report keeps its motion and the press is logged with its time."""
    p = tmp_path / "ev"
    ev = lambda s, u, typ, code, val: struct.pack(ko1_link.EVENT, s, u, typ, code, val)
    p.write_bytes(ev(5, 0, 2, 0, 3) + ev(5, 0, 1, 0x110, 1) + ev(5, 0, 0, 0, 0) + ev(5, 250, 2, 1, -2) + ev(5, 250, 0, 0, 0))
    cap = ko1_link.EvdevCapture(paths=[str(p)])
    cap.pump(0.05)
    cap.close()
    assert cap.events == [(5.0, 3, 0), (5.00025, 0, -2)] and cap.keys == [(5.0, 0x110, 1)]


def test_print_trace_ties_glitches_to_clicks():
    r = mg.synth(glitches=[(1.01, "reversal"), (2.02, "wrap"), (3.01, "spike")], clicks=[1.0, 2.0, 3.0])
    lines = []
    ko1_e2e.print_trace(r, out=lines.append)
    txt = "\n".join(lines)
    assert "tied to clicks" in txt and "wrap" in txt and "3 button presses" in txt
