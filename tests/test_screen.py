"""ko1_screen (the host SDK / CLI) end to end against the real firmware code: every request the SDK builds goes through the real relay (radio core) and the
real `display` engine (screen core) in Unicorn (out/display_patch.Pipe), and the picture on the emulated panel is compared with the SDK's canvas."""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "out"), os.path.join(ROOT, "work")]
import ko1_screen as ks  # noqa: E402

pytest.importorskip("unicorn")
import display_patch as dp  # noqa: E402

STOCK_APP = os.path.join(ROOT, "official-firmware", "54H_dongle_Cpuapp_App_v01.09.02.05.hex")


class FakeLink:
    """xfer(request) through the emulated dongle: the relay runs on the request, then the screen core gets a few lcd_app passes (~2 ms)."""

    def __init__(self, pipe):
        self.p = pipe

    def xfer(self, req):
        p = self.p
        mb = bytes(p.a.uc.mem_read(dp.MBOX, 512))
        cur = bytes(p.r.uc.mem_read(dp.MBOX, 512))
        p.r.uc.mem_write(dp.MBOX, cur[:0x20] + mb[0x20:0x40] + cur[0x40:])
        rep, kept = p.r.run(req)
        assert kept
        new = bytes(p.r.uc.mem_read(dp.MBOX, 512))
        p.a.poke(dp.MBOX, new[:0x20] + mb[0x20:0x40] + new[0x40:])
        p.passes(2)
        return rep


@pytest.fixture()
def dongle():
    img = dp.load(STOCK_APP)
    full = dp.expected_image(img, dp.make_spec(STOCK_APP, "display"))
    p = dp.Pipe(full)
    p.a.set_status(81, 1600)
    p.r.uc.mem_write(0x2F0BFC00, bytes([0, 0x5A, 81, 0x06, 0x40, 0x40, 77, 0, 0xC5, 80, 12, 0]))   # what the radio core last wrote
    d = ks.Display(FakeLink(p), max_rate=0, sleep=lambda s: p.passes(5))
    return p, d


def test_status_reads_the_dock_and_the_engine(dongle):
    p, d = dongle
    assert d.status()["engine"] is None                                         # first request: the relay sets up the mailbox now
    p.passes(5)                                                                 # the engine's next poll publishes line 1
    st = d.status()
    assert st["battery"] == 81 and st["dpi"] == 1600 and st["polling_hz"] == 4000 and st["quality"] == 77 and st["lock_us"] == 80 and st["channel"] == 12
    assert st["engine"] is not None and st["engine"]["mode"] == "face"          # the engine published line 1 during the passes after the request


def test_show_draws_exactly_the_canvas_and_then_sends_only_changes(dongle):
    p, d = dongle
    d.status()
    c = ks.Canvas()
    c.text("12:34", 10, 6, 6)
    c.rect(8, 50, 64, 10, fill=False)
    n_full = d.show(c)
    p.frame()
    assert p.a.fb() == c.bytes()
    c2 = ks.Canvas(c.bytes())
    c2.rect(30, 6, 18, 30, on=False)
    c2.text("5", 34, 6, 6)
    want = sum(-(-len(run) // 53) for _o, run in ks.diff_runs(c.bytes(), c2.bytes())) + 1      # data messages + the SHOW
    n_diff = d.show(c2)
    p.frame()
    assert p.a.fb() == c2.bytes()
    assert n_full >= 21 and n_diff >= want and n_diff < n_full // 2, (n_full, n_diff, want)       # 20 x 53 bytes + SHOW (+ retries while the mailbox was full); then only the changed runs


def test_face_comes_back_on_request_and_on_keepalive(dongle):
    p, d = dongle
    d.status()
    c = ks.Canvas()
    c.text("HI", 20, 20, 4)
    d.show(c, keepalive=0.15)                               # 3 frames
    p.frame()
    assert p.a.fb() == c.bytes()
    for _ in range(4):
        p.frame()
    assert p.a.fb() != c.bytes() and sum(dp.fb_rows(p.a.fb())[56][10:88]) == 81 * 78 // 100
    d.show(c)
    p.frame()
    d.face()
    p.passes(5)
    p.frame()
    assert sum(dp.fb_rows(p.a.fb())[56][10:88]) == 81 * 78 // 100


def test_clock_face_renders_and_round_trips(dongle):
    import time
    p, d = dongle
    st = d.status()
    c = ks.clock_face(time.localtime(0), st)
    d.show(c)
    p.frame()
    assert p.a.fb() == c.bytes() and sum(map(sum, dp.fb_rows(c.bytes()))) > 200
    assert all(not c.get(x, y) for x in range(ks.HIDDEN_LEFT) for y in range(64))


def test_a_build_without_the_relay_is_reported():
    class Silent:
        def xfer(self, req):
            return bytes([0xA1]) + bytes(63)
    with pytest.raises(ks.ScreenError, match="not a build with `display`"):
        ks.Display(Silent(), max_rate=0).status()


def test_diff_runs_cover_every_change():
    import random
    rng = random.Random(3)
    for _ in range(200):
        old = bytes(rng.randrange(4) for _ in range(1024))
        new = bytearray(old)
        for _ in range(rng.randrange(0, 40)):
            new[rng.randrange(1024)] = rng.randrange(256)
        rebuilt = bytearray(old)
        for off, run in ks.diff_runs(old, bytes(new)):
            rebuilt[off:off + len(run)] = run
        assert bytes(rebuilt) == bytes(new)


def test_rate_cap_spaces_reports():
    t = [0.0]
    slept = []

    class Echo:
        def __init__(self):
            self.tag = None

        def xfer(self, req):
            r = bytearray(64)
            r[6], r[7], r[8] = 0x51, 0, req[63]
            return bytes(r)
    d = ks.Display(Echo(), max_rate=10, clock=lambda: t[0], sleep=lambda s: (slept.append(s), t.__setitem__(0, t[0] + s)))
    for _ in range(5):
        d.status()
    assert len(slept) == 4 and all(abs(s - 0.1) < 1e-9 for s in slept)


def test_polling_code_decodes_as_the_dock_does():
    assert [ks.polling_hz(c) for c in (0, 1, 2, 4, 8, 0x10, 0x20, 0x40, 0x80)] == [0, 1000, 500, 250, 125, 1000, 2000, 4000, 8000]


def test_pbm_reader(tmp_path):
    p = tmp_path / "x.pbm"
    p.write_bytes(b"P1\n# c\n3 2\n1 0 1\n0 1 0\n")
    c = ks.Canvas.from_pbm(str(p))
    assert [c.get(x, y) for y in range(2) for x in range(3)] == [1, 0, 1, 0, 1, 0]
