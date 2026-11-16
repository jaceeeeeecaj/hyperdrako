"""samples/video_to_dock.py against the emulated dongle (out/display_patch.Pipe: the real relay and `display` engine): a test video made by ffmpeg is
decoded and dithered; in stream mode each frame shown by the sample is the engine's framebuffer; in loop mode the clip's scene plays on the engine frame
for frame as ko1_scene's model draws it. Needs ffmpeg (or imageio-ffmpeg) and unicorn."""
import os
import struct
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "out"), os.path.join(ROOT, "samples"), os.path.join(ROOT, "work")]
pytest.importorskip("unicorn")
import ko1_scene as sc  # noqa: E402
import ko1_screen as ks  # noqa: E402
import video_to_dock as v  # noqa: E402
import display_patch as dp  # noqa: E402

STOCK_APP = os.path.join(ROOT, "official-firmware", "54H_dongle_Cpuapp_App_v01.09.02.05.hex")


@pytest.fixture(scope="module")
def video(tmp_path_factory):
    try:
        exe = v.ffmpeg_exe()
    except SystemExit:
        pytest.skip("no ffmpeg")
    out = str(tmp_path_factory.mktemp("v") / "test.mp4")
    subprocess.run([exe, "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30:duration=2", "-pix_fmt", "yuv420p", out], check=True)
    return out


@pytest.fixture()
def dongle():
    img = dp.load(STOCK_APP)
    p = dp.Pipe(dp.expected_image(img, dp.make_spec(STOCK_APP, "display")))
    p.passes(1)
    d = ks.Display(dp.PipeLink(p), max_rate=0, sleep=lambda s: p.passes(5))
    d.status()
    p.passes(5)
    return p, d


def test_frames_decode_at_the_dock_size(video):
    fr = list(v.frames(video, v.VIS_W, v.H))
    assert len(fr) == 60 and all(len(f) == 120 * 64 for f in fr)
    rows = v.to_bits(fr[10], 120, 64, "fs")
    lit = sum(map(sum, rows))
    assert 0.1 < lit / (120 * 64) < 0.9                          # dithered: a real mix of lit and dark
    assert v.to_bits(bytes([255]) * 7680, 120, 64, "none") == [[1] * 120] * 64
    assert v.to_bits(bytes([255]) * 7680, 120, 64, "bayer", invert=True) == [[0] * 120] * 64


def test_stream_frames_reach_the_engine_exactly(video, dongle):
    p, d = dongle
    for f in list(v.frames(video, v.VIS_W, v.H, fps=5))[:4]:
        c = v.canvas_of(v.to_bits(f, 120, 64, "fs"))
        d.show(c, keepalive=3.0)
        p.passes(5)
        assert p.frame()
        assert p.a.fb() == c.bytes()
    assert all(not c.get(x, y) for x in range(8) for y in range(64))   # nothing behind the dock's window


def test_loop_scene_plays_on_the_engine_as_the_model_draws_it(video, dongle):
    p, d = dongle

    import argparse
    A = argparse.Namespace(video=video, size="64x32", fps=10.0, start=0.0, seconds=1.0, dither="fs", threshold=128, invert=False, fill=False, format=None)
    w, h, fr = v.clip_frames(A)
    assert (w, h) == (64, 32) and len(fr) == 10
    s = sc.compile_scene(v.loop_scene(w, h, fr, 10.0))
    assert len(s) <= sc.SCENE_MAX
    d.upload_scene(s)
    for _ in range(6):                                            # six engine frames: the animation advances every 2 (10 fps)
        assert p.frame()
        m = sc.Model()
        m.vars[:] = list(struct.unpack("<112i", p.a.uc.mem_read(0x2F010480, 448)))
        m.run(s, struct.unpack("<I", p.a.uc.mem_read(dp.HS + 4, 4))[0] // dp.FRAME_CALLS)
        assert p.a.fb() == bytes(m.fb)


def test_the_longest_loop_that_fits():
    """Frames as many as fit in a scene (the docstring's numbers): 64x32 reaches the 255-frame cap, 120x64 ~68."""
    for w, h, want in ((64, 32, 255), (120, 64, 68)):
        per = w * ((h + 7) // 8)
        n = min(255, (sc.SCENE_MAX - 40) // per)
        fr = [[[1] * w for _ in range(h)]] * n
        assert len(sc.compile_scene(v.loop_scene(w, h, fr, 10))) <= sc.SCENE_MAX and n == want
