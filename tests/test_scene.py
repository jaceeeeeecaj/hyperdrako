"""Dock scenes (ko1_scene + out/display/host.c): the real engine, fed through the real relay (out/display_patch.Pipe) by the real SDK (ko1_screen.Display),
must draw exactly what ko1_scene.Model draws, for random scenes; scenes are CRC-checked and validated on the dongle; the variables the engine computes are
the expected ones; the MRAM store saves, survives a power cycle, survives a power cut at any point of a save, and alternates slots."""
import os
import random
import struct
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "out"), os.path.join(ROOT, "work")]
import ko1_scene as sc  # noqa: E402
import ko1_screen as ks  # noqa: E402

pytest.importorskip("unicorn")
import display_patch as dp  # noqa: E402

STOCK_APP = os.path.join(ROOT, "official-firmware", "54H_dongle_Cpuapp_App_v01.09.02.05.hex")
STATUS = bytes([0, 0x5A, 81, 0x06, 0x40, 0x40, 77, 0, 0xC5, 80, 12, 0])      # profile 2, stage 3, battery 81, DPI 1600, 4000 Hz, quality 77, lock 80, ch 12
VARS_AT = 0x2F010480


@pytest.fixture(scope="module")
def image():
    img = dp.load(STOCK_APP)
    return dp.expected_image(img, dp.make_spec(STOCK_APP, "display"))


class _Link:
    def __init__(self, p):
        self.p = p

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


class Dongle:
    """Both cores driven through the SDK, with the status block and the kernel tick count under control. `store`: MRAM contents kept from an earlier
    Dongle (a power cycle: RAM is lost, MRAM is not)."""

    def __init__(self, image, store=None):
        self.p = p = dp.Pipe(image)
        if store is not None:
            p.a.uc.mem_write(dp.STORE_A, store)
        p.r.uc.mem_write(0x2F0BFC00, STATUS)
        p.a.poke(0x2F0BFC00, STATUS)
        p.a.ticks = 1000 * 31250
        assert p.passes(1)                                      # boot: the engine's first pass initialises its state and loads the MRAM store
        self.d = ks.Display(_Link(p), max_rate=0, sleep=lambda s: p.passes(5))

    def store(self):
        return bytes(self.p.a.uc.mem_read(dp.STORE_A, dp.STORE_END - dp.STORE_A))

    def frame(self):
        assert self.p.frame()
        return self.p.a.fb()

    def vars(self):
        return list(struct.unpack("<112i", self.p.a.uc.mem_read(VARS_AT, 448)))

    def frame_no(self):
        return struct.unpack("<I", self.p.a.uc.mem_read(dp.HS + 4, 4))[0] // dp.FRAME_CALLS


def model_frame(scene, vars_, frame):
    m = sc.Model()
    m.vars[:] = vars_
    m.run(scene, frame)
    return bytes(m.fb), m.vars


# ------------------------------------------------------------------------------------------------ random scenes
# ------------------------------------------------------------------------------------------------ tests
def test_font_header_matches_the_sdk_font():
    text = open(os.path.join(ROOT, "out", "display", "font35.h")).read()
    rows = [line for line in text.splitlines() if line.strip().startswith("{0x")]
    assert len(rows) == 64
    for c, row in zip(range(0x20, 0x60), rows):
        assert tuple(int(t, 16) for t in row.split("}")[0].strip(" {").split(",")) == ks.FONT.get(chr(c), ks.FONT["?"])


def test_engine_draws_exactly_what_the_model_draws(image):
    rng = random.Random(11)
    dn = Dongle(image)
    dn.d.status()
    dn.p.passes(5)
    dn.d.set_clock(45296)                                         # 12:34:56
    dn.d.vars({"host0": 7, "host1": -40, "host2": 55, "host3": 100000})
    for trial in range(80):
        s = sc.compile_scene(sc.random_scene(rng))
        e = dn.d.upload_scene(s)
        assert e["mode"] == "scene" and e["scene_len"] == len(s), (trial, e)
        dn.p.a.ticks += rng.randrange(0, 31250 * 7)
        host_before = dn.vars()[16:]
        fb = dn.frame()
        after = dn.vars()
        # the engine computes 0..15 and 48..63 itself each frame (before the scene runs); 16..47 and 64..111 carry over (host / SET / ADD)
        want, want_vars = model_frame(s, after[:16] + host_before[:32] + after[48:64] + host_before[48:], dn.frame_no())
        assert fb == want, f"trial {trial}: the engine and the model draw different pixels"
        assert after[16:] == want_vars[16:], f"trial {trial}: SET / ADD differ"


def test_engine_variables_are_the_expected_ones(image):
    dn = Dongle(image)
    dn.d.status()
    dn.p.passes(5)
    dn.d.set_clock(86400 * 3 + 7 * 3600 + 5 * 60 + 9)
    dn.d.upload_scene(sc.compile_scene({"elements": [{"type": "text", "x": 8, "y": 0, "text": "X"}]}))
    dn.p.a.ticks += 31250 * 125                                   # 2 min 5 s later
    dn.frame()
    v = dn.vars()
    b = STATUS
    assert v[:8] == [81, 1600, 4000, 77, 80, 12, (b[1] & 7) + 1, (b[1] >> 6) + 1]
    assert v[8:11] == [7, 7, 14] and v[11] == dn.frame_no() and v[12] == 0 and v[13] == 1 and v[14] == 1 and v[15] == 1
    # 48..54: the rest of the status block, uptime, mouse connected
    assert v[48:53] == [b[7] & 1, b[7] >> 1 & 1, b[7] >> 2 & 3, b[7] >> 4, b[1] >> 3 & 7]
    assert v[53] == dn.p.a.ticks // 31250 and v[54] == 0          # no IPC 0x09 yet in this harness: the stock no-mouse flag is still set
    dn.p.a.poke(0x2F000E92, b"\x00")                               # (the radio core's "mouse connected")
    dn.frame()
    assert dn.vars()[54] == 1
    # cfg variables (64..111) come only from the host: VARS takes them, and 48..63 / 0..15 stay the engine's
    dn.d.vars({"cfg_lod": 12, "cfg_sleep": 10})
    dn.d.put(bytes([0x06, 2]) + struct.pack("<Bi", 48, 99) + struct.pack("<Bi", 3, 99))
    dn.p.passes(5)
    dn.frame()
    v = dn.vars()
    assert v[sc.VARS["cfg_lod"]] == 12 and v[sc.VARS["cfg_sleep"]] == 10 and v[48] == b[7] & 1 and v[3] == 77


def test_bad_scenes_are_refused_and_the_running_one_stays(image):
    dn = Dongle(image)
    dn.d.status()
    dn.p.passes(5)
    good = sc.compile_scene({"elements": [{"type": "rect", "x": 10, "y": 10, "w": 20, "h": 20}]})
    dn.d.upload_scene(good)
    fb = dn.frame()
    bad_cases = {
        "op past the code": struct.pack("<H", 3) + bytes([0x02, 1, 2]),
        "bad op": struct.pack("<H", 1) + bytes([0x33]),
        "asset outside": struct.pack("<H", 6) + bytes([0x04, 0xFF, 0x00, 1, 1, 0]),
        "jump outside": struct.pack("<H", 3) + bytes([0x0E, 9, 0]),
        "bad variable": struct.pack("<H", 6) + bytes([0x0B, 112, 0, 0, 0, 0]),
    }
    for what, s in bad_cases.items():
        with pytest.raises(ks.ScreenError, match="refused"):
            dn.d.upload_scene(s)
        assert dn.frame() == fb, what
    # a corrupted upload (the CRC sent does not match the bytes the dongle got)
    for off in range(0, len(good), 53):
        chunk = bytearray(good[off:off + 53])
        chunk[0] ^= 1
        dn.d.put(bytes([0x04, off, 0, len(chunk)]) + bytes(chunk))
    dn.d.put(bytes([0x05]) + struct.pack("<HI", len(good), sc.crc32(good)))
    assert dn.d.wait_engine()["scene_error"] == 7 and dn.frame() == fb


def test_save_survives_a_power_cycle_and_alternates_slots(image):
    dn = Dongle(image)
    dn.d.status()
    dn.p.passes(5)
    assert dn.d.mram_test() == "ok"
    s1 = sc.compile_scene({"elements": [{"type": "text", "x": 8, "y": 8, "scale": 3, "text": "ONE"}]})
    dn.d.upload_scene(s1)
    e = dn.d.save()
    assert e["saved_ok"] and e["store_slot"] == "A"
    want1 = dn.frame()
    # power cycle: a fresh dongle with only the MRAM kept boots straight into the scene, with no host
    dn2 = Dongle(image, dn.store())
    assert dn2.frame() == want1
    # a second save goes to slot B with a newer sequence; the next boot takes B
    dn2.d.status()
    dn2.p.passes(5)
    s2 = sc.compile_scene({"elements": [{"type": "rect", "x": 20, "y": 20, "w": 30, "h": 10}], "assets": {}})
    dn2.d.upload_scene(s2)
    assert dn2.d.save()["store_slot"] == "B"
    want2 = dn2.frame()
    dn3 = Dongle(image, dn2.store())
    assert dn3.frame() == want2 and dn3.frame() != want1
    # forget: the next boot shows the face
    dn3.d.status()
    dn3.p.passes(5)
    dn3.d.forget()
    dn3.d.wait_engine()
    dn4 = Dongle(image, dn3.store())
    dn4.p.a.set_status(81, 1600)                                            # (the face reads the stock unpack's state: feed it through the real unpack)
    face = dn4.frame()
    assert sum(dp.fb_rows(face)[56][10:88]) == 81 * 78 // 100              # the built-in face (battery 81)


def test_a_power_cut_at_any_point_of_a_save_leaves_a_valid_scene(image):
    dn = Dongle(image)
    dn.d.status()
    dn.p.passes(5)
    old = sc.compile_scene({"elements": [{"type": "text", "x": 8, "y": 8, "scale": 2, "text": "OLD"}]})
    dn.d.upload_scene(old)
    dn.d.save()
    want_old = dn.frame()
    new = sc.compile_scene({"elements": [{"type": "text", "x": 8, "y": 30, "scale": 2, "text": "NEW SCENE"}] * 6})
    dn.d.upload_scene(new)
    want_new = dn.frame()
    store_before = dn.store()
    units = (len(new) + 15) // 16 + 2
    rng = random.Random(5)
    for cut in sorted(set([0, 1, units - 2, units - 1, units] + [rng.randrange(units + 1) for _ in range(6)])):
        d = Dongle(image, store_before)
        d.d.status()
        d.p.passes(5)
        d.d.upload_scene(new)
        d.d.put(bytes([0x08]))                                  # SAVE, then exactly `cut` lcd_app passes (one 16-byte unit each) before the power goes
        # the save started inside the passes the link already ran; count the units written so far and stop at `cut`
        while struct.unpack("<I", d.p.a.uc.mem_read(dp.HS + 13 * 4, 4))[0] < cut and d.p.a.uc.mem_read(dp.HS + 11 * 4, 1)[0] & 4:
            d.p.passes(1)
        after = Dongle(image, d.store())
        got = after.frame()
        assert got in (want_old, want_new), f"cut after {cut} units: neither the old nor the new scene"
        if cut < units - 1:
            assert got == want_old, f"cut after {cut} units (header not yet written): the old scene must stay"


def test_stock_font_is_the_firmwares_own():
    """Digits = the stock number renderer's glyphs; letters cut from the stock label bitmaps (out/display/font57.h is generated from ko1_scene)."""
    sys.path.insert(0, os.path.join(ROOT, "work"))
    from dongle_dis import Image
    import rx_screen_images as R
    im = Image(STOCK_APP)
    off = 0x0E045AD4 - 0x2F000F68
    rd = lambda a, n: im.bytes_at(a + off if 0x2F000000 <= a < 0x2F010000 else a, n)
    ptrs, widths = im.word(0x0E03B9BC), rd(im.word(0x0E03B9B4), 10)
    for d in range(10):
        p = int.from_bytes(rd(ptrs + 4 * d, 4), "little")
        assert sc.stock_columns(str(d)) == [c & 0x7F for c in rd(p, widths[d])], f"digit {d}"     # (bit 7, an 8th row, is never drawn: digit height 7)
    labels = {0x07: "DPI", 0x0b: "HZ", 0x0d: "ON", 0x0e: "OFF", 0x0f: "SPEED CLICK", 0x11: "LEFT", 0x12: "RIGHT", 0x14: "CE MODE", 0x0a: "%"}
    for (i, _x, _y, w, h, _ram, flash) in R.images(im):
        if i not in labels:
            continue
        bm = im.bytes_at(flash, ((h + 7) // 8) * w)
        cols = [sum(1 << r for r in range(h) if bm[(r >> 3) * w + c] >> (r & 7) & 1) for c in range(w)]
        segs, cur = [], []
        for v in cols + [0]:
            if v:
                cur.append(v)
            elif cur:
                segs.append(cur)
                cur = []
        letters = [c for c in labels[i] if c != " "]
        assert len(segs) == len(letters), labels[i]
        for ch, seg in zip(letters, segs):
            assert sc.stock_columns("z" if (i == 0x0b and ch == "Z") else ch) == seg, f"{ch} of {labels[i]}"
    text = open(os.path.join(ROOT, "out", "display", "font57.h")).read()
    rows = [line for line in text.splitlines() if line.strip().startswith("{0x")]
    for c, row in zip(range(0x20, 0x60), rows):
        cols = sc.stock_columns(chr(c))
        assert [int(t, 16) for t in row.split("}")[0].strip(" {").split(",")][:len(cols)] == cols, chr(c)


def test_cfg_values_from_a_preset():
    import json
    p = json.load(open(os.path.join(ROOT, "presets", "admixues.json")))["settings"]
    v = ks.cfg_values(p, {"battery": 64, "charging": True, "panel-debounce": 4, "profile": 2})
    g = lambda n: v[sc.VARS[f"cfg_{n}"]]
    assert g("polling") == 4000 and g("dpi1") == 2500 and g("dpi_active") == 1 and g("lod_raw") == 138 and g("lod") == 15
    assert g("hyper") == 1 and g("angle_snap") == 0 and g("angle_tune") == -1 and g("sleep") == 1 and g("speed_click") == 3
    assert (g("debounce_pre"), g("debounce_post"), g("debounce_plock")) == (-1, 2000, 5000)
    import ko1_cfg
    assert g("fps") == (["stock"] + [x[0] for x in ko1_cfg.FPS_PRESETS]).index("13.3k")
    assert g("lock") == 1 and g("lock_lead") == 92 and g("click_left") == 1 and g("click_right") == 2 and g("abs") == 1
    assert g("set_down_smoothing") == 1 and g("path") == 1 and g("battery") == 64 and g("charging") == 1 and g("profile") == 2
    assert all(64 <= k < sc.NVARS for k in v)
