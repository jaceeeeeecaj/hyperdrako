#!/usr/bin/env python3
"""video_to_dock.py -- play any video on the dock's 128x64 screen (dongle feature `display`; ko1_screen / ko1_scene).

    python3 samples/video_to_dock.py stream VIDEO [--rate 10] [--dither fs|bayer|none] [--fill]     # live, real time, frames dropped to keep up
    python3 samples/video_to_dock.py loop   VIDEO [--start 3 --seconds 2 --fps 10 --size 64x32] [--save]   # a short clip, played by the dongle itself
    python3 samples/video_to_dock.py preview VIDEO [--dither ...]                                    # in the terminal, no device

VIDEO is anything ffmpeg opens: a file, a URL, a webcam (/dev/video0 with --format v4l2). Needs ffmpeg on the PATH, or `pip install imageio-ffmpeg`.
Run it with the ko1 venv (./.ko1-venv/bin/python3) and access to the receiver (sudo, or the udev rule from `ko1 fw udev-rule`).

stream: every frame goes as host pixels. Only the bytes that changed since the last frame are sent, one 64-byte report per 53 bytes; the reports are
  paced to --rate per second (default 10, the `ko1 screen` default: the receiver serves the mouse at 8 kHz with the same USB interrupt). A full change is
  ~21 reports, so busy video shows at ~0.5 frames per second at the default rate, a talking head or a slide much faster. Raise --rate only after the
  e2e A/B in AGENT_TASK_dongle_display.md (gate D3). Ctrl-C: the dock goes back to its face (and does so by itself 3 s after the stream stops).
loop: the clip becomes a scene animation (ko1_scene `anim`), uploaded once (a few seconds); the dongle then plays it on its own at up to 20 frames per
  second, with no traffic, and --save keeps it across power cycles. A scene is at most 65535 bytes (12000 on a dongle installed before hyperdrako's engine
  version 3) and an animation at most 255 frames: a W x H frame costs W * ceil(H / 8) bytes, so 64x32 holds 255 frames, 96x48 ~113, 120x64 ~68.
The picture fills the dock's visible area (x 8..127; the first 8 columns are behind its window), letterboxed (--fill: cropped instead).
"""
import argparse
import os
import shutil
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import ko1_screen as ks  # noqa: E402

VIS_X, VIS_W, H = ks.HIDDEN_LEFT, ks.W - ks.HIDDEN_LEFT, ks.H         # 8, 120, 64
BAYER = [[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]]


def ffmpeg_exe():
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError:
        sys.exit("needs ffmpeg: install it, or `pip install imageio-ffmpeg` (into the ko1 venv: ./.ko1-venv/bin/python3 -m pip install imageio-ffmpeg)")


def frames(src, w, h, fps=None, start=0.0, seconds=None, realtime=False, fill=False, fmt=None):
    """Grey w x h frames (bytes, one per pixel) from ffmpeg, as fast as it decodes them (realtime: at the video's own pace)."""
    scale = (f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}" if fill
             else f"scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2")
    vf = (f"fps={fps}," if fps else "") + scale
    cmd = [ffmpeg_exe(), "-loglevel", "error", "-nostdin"] + (["-re"] if realtime else []) + (["-ss", str(start)] if start else []) \
        + (["-f", fmt] if fmt else []) + ["-i", src] + (["-t", str(seconds)] if seconds else []) + ["-vf", vf, "-f", "rawvideo", "-pix_fmt", "gray", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE)
    n = w * h
    try:
        while True:
            buf = p.stdout.read(n)
            if len(buf) < n:
                break
            yield buf
    finally:
        p.kill()
        p.wait()


def to_bits(grey, w, h, dither="fs", threshold=128, invert=False):
    """Grey pixels -> rows of 0/1 (lit = 1), Floyd-Steinberg / ordered (Bayer) / plain threshold."""
    px = [float(v) for v in grey]
    rows = []
    for y in range(h):
        row = []
        for x in range(w):
            i = y * w + x
            v = px[i]
            if dither == "bayer":
                on = v > (BAYER[y & 3][x & 3] + 0.5) * 16
            else:
                on = v >= threshold
                if dither == "fs":
                    err = v - (255 if on else 0)
                    if x + 1 < w:
                        px[i + 1] += err * 7 / 16
                    if y + 1 < h:
                        if x > 0:
                            px[i + w - 1] += err * 3 / 16
                        px[i + w] += err * 5 / 16
                        if x + 1 < w:
                            px[i + w + 1] += err * 1 / 16
            row.append(1 if on != invert else 0)
        rows.append(row)
    return rows


def canvas_of(rows):
    c = ks.Canvas()
    for y, row in enumerate(rows):
        for x, on in enumerate(row):
            if on:
                c.pixel(VIS_X + x, y)
    return c


# ------------------------------------------------------------------------------------------------ modes
def stream(a):
    d = ks.Display.open(max_rate=a.rate)
    latest, done = [None], threading.Event()

    def reader():                                   # decodes at the video's pace; the sender always takes the newest frame (older ones are dropped)
        for f in frames(a.video, VIS_W, H, realtime=True, fill=a.fill, fmt=a.format):
            latest[0] = f
        done.set()
    threading.Thread(target=reader, daemon=True).start()
    shown, t0, sent0 = 0, time.monotonic(), d.sent
    last = None
    try:
        while not (done.is_set() and latest[0] is last):
            f = latest[0]
            if f is None or f is last:
                time.sleep(0.005)
                continue
            last = f
            d.show(canvas_of(to_bits(f, VIS_W, H, a.dither, a.threshold, a.invert)), keepalive=3.0)
            shown += 1
            dt = time.monotonic() - t0
            print(f"\r{shown} frames in {dt:5.1f} s = {shown / dt:4.1f} fps on the dock, {(d.sent - sent0) / dt:4.1f} reports/s", end="", flush=True)
    except KeyboardInterrupt:
        pass
    print()
    d.face()


def clip_frames(a):
    w, h = (int(v) for v in a.size.lower().split("x"))
    if not (1 <= w <= VIS_W and 1 <= h <= H):
        sys.exit(f"--size must fit the visible area ({VIS_W}x{H})")
    per_frame = w * ((h + 7) // 8)
    room = (ks_scene().SCENE_MAX - 40) // per_frame
    n = min(255, room, int(a.seconds * a.fps) if a.seconds else room)
    fr = [to_bits(f, w, h, a.dither, a.threshold, a.invert) for f in frames(a.video, w, h, fps=a.fps, start=a.start, seconds=n / a.fps + 1, fill=a.fill, fmt=a.format)][:n]
    if not fr:
        sys.exit("no frames: check the file, --start and --seconds")
    return w, h, fr


def ks_scene():
    import ko1_scene
    return ko1_scene


def loop_scene(w, h, fr, fps):
    period = max(1, round(20 / fps))                # the dongle draws 20 frames per second; an animation frame lasts `period` of them
    return {"about": f"video loop, {len(fr)} frames of {w}x{h} at {20 / period:g} fps (samples/video_to_dock.py)",
            "elements": [{"type": "anim", "name": "Video", "asset": "video", "x": VIS_X + (VIS_W - w) // 2, "y": (H - h) // 2, "period": period}],
            "assets": {"video": {"frames": [["".join("#" if v else "." for v in row) for row in f] for f in fr]}}}


def loop(a):
    sc = ks_scene()
    w, h, fr = clip_frames(a)
    scene = loop_scene(w, h, fr, a.fps)
    s = sc.compile_scene(scene)
    reports = -(-len(s) // 53) + 1
    print(f"{len(fr)} frames of {w}x{h}: {len(s)} bytes, {reports} reports to upload (about {reports / 10:.0f} s at the 10 per second cap)")
    if a.json:
        import json
        with open(a.json, "w") as f:
            json.dump(scene, f)
        print(f"wrote {a.json} (open it in the panel's Screen studio, or `ko1 screen scene {a.json}`)")
    d = ks.Display.open()
    t0 = time.monotonic()

    def progress(f):
        print(f"\ruploading {f * 100:3.0f} %  ({time.monotonic() - t0:4.1f} s)", end="", flush=True)
    d.upload_scene(s, run=True, on_progress=progress)
    print(f"\rplaying on the dock (the dongle runs it; nothing more is sent). Upload took {time.monotonic() - t0:.1f} s")
    if a.save:
        e = d.save()
        print(f"saved in slot {e['store_slot']}: it plays from power-up")


def preview(a):
    try:
        for f in frames(a.video, VIS_W, H, realtime=True, fill=a.fill, fmt=a.format):
            rows = to_bits(f, VIS_W, H, a.dither, a.threshold, a.invert)
            out = ["".join("█" if hi and lo else "▀" if hi else "▄" if lo else " " for hi, lo in zip(rows[y], rows[y + 1])) for y in range(0, H, 2)]   # 2 rows per line
            sys.stdout.write("\x1b[H\x1b[2J" + "\n".join(out) + "\n")
            sys.stdout.flush()
    except KeyboardInterrupt:
        pass


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__.split("\n\n", 1)[1])
    sub = ap.add_subparsers(dest="mode", required=True)
    for name in ("stream", "loop", "preview"):
        p = sub.add_parser(name)
        p.add_argument("video")
        p.add_argument("--dither", choices=("fs", "bayer", "none"), default="fs", help="Floyd-Steinberg (default), ordered, or a plain threshold")
        p.add_argument("--threshold", type=int, default=128)
        p.add_argument("--invert", action="store_true")
        p.add_argument("--fill", action="store_true", help="crop to fill instead of letterboxing")
        p.add_argument("--format", help="ffmpeg input format, e.g. v4l2 for a webcam")
        if name == "stream":
            p.add_argument("--rate", type=float, default=10.0, help="reports per second (default 10; see above before raising it)")
        if name == "loop":
            p.add_argument("--start", type=float, default=0.0, help="seconds into the video")
            p.add_argument("--seconds", type=float, help="clip length (default: as many frames as fit)")
            p.add_argument("--fps", type=float, default=10.0, help="clip frame rate (20 / a whole number: 20, 10, 6.67, 5, ...)")
            p.add_argument("--size", default="64x32", help="frame size, at most 120x64 (default 64x32)")
            p.add_argument("--save", action="store_true", help="keep it in the dongle's MRAM (plays from power-up)")
            p.add_argument("--json", help="also write the scene JSON here")
    a = ap.parse_args(argv)
    try:
        {"stream": stream, "loop": loop, "preview": preview}[a.mode](a)
    except ks.ScreenError as x:
        sys.exit(f"video_to_dock: {x}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
