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

    def __init__(self, image, store=None, status=True):
        self.p = p = dp.Pipe(image)
        if store is not None:
            p.a.uc.mem_write(dp.STORE_A, store)
        if status:
            self.deliver(STATUS)
        p.a.ticks = 1000 * 31250
        assert p.passes(1)                                      # boot: the engine's first pass initialises its state and loads the MRAM store
        self.d = ks.Display(_Link(p), max_rate=0, sleep=lambda s: p.passes(5))

    def deliver(self, status):
        """A status from the mouse as the dongle handles it: the radio core writes the block with its tag (0x0C), the stock unpack on the
        application core takes it into the screen state struct (and clears the tag)."""
        blk = bytes([0x0C]) + bytes(status[1:])
        self.p.r.uc.mem_write(0x2F0BFC00, blk)
        self.p.a.poke(0x2F0BFC00, blk)
        flag = bytes(self.p.a.uc.mem_read(dp.NO_MOUSE, 1))
        self.p.a.guard_on = False                               # the unpack writes the stock state; the guard is for the engine
        try:
            self.p.a.poke(dp.NO_MOUSE, b"\x00")                 # the stock unpack takes a status only with the mouse linked (no-mouse flag clear)
            self.p.a.call(dp.UNPACK)
        finally:
            self.p.a.poke(dp.NO_MOUSE, flag)                    # (the tests set the link state themselves; the status stays remembered)
            self.p.a.guard_on = True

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


def test_a_64k_scene_runs_saves_and_boots_from_both_slots(image):
    """Scenes up to 65535 bytes (engine version 3): a ~64 KB animation is taken, plays frame by frame as the model does, saves into slot A then B
    (64 KiB bodies) and boots from each after a power cycle. One byte more is refused by the compiler."""
    rng = random.Random(64)
    frames = [["".join(rng.choice("#.") for _ in range(120)) for _ in range(64)] for _ in range(68)]
    scene = {"elements": [{"type": "anim", "asset": "a", "x": 8, "y": 0, "period": 1}], "assets": {"a": {"frames": frames}}}
    code = sc.compile_scene(scene)
    assert 64000 < len(code) <= sc.SCENE_MAX
    dn = Dongle(image)
    dn.d.status()
    dn.p.passes(5)
    assert dn.d.upload_scene(code)["scene_len"] == len(code)
    for _ in range(3):
        f = dn.frame()
        k = struct.unpack("<I", bytes(dn.p.a.uc.mem_read(dp.MBOX + 0x20 + 8 + 12, 4)))[0]
        assert f in {model_frame(code, [0] * sc.NVARS, n)[0] for n in range(k - 2, k + 3)}, "a frame of the animation"
    e = dn.d.save()
    assert e["saved_ok"] and e["store_slot"] == "A" and e["scene_crc"] == sc.crc32(code)
    dn2 = Dongle(image, dn.store())
    dn2.d.status()                                                # (the relay sets up the mailbox on the first request after power-up)
    dn2.p.passes(5)
    e = dn2.d.wait_engine()
    assert e["scene_crc"] == sc.crc32(code) and e["store_slot"] == "A"
    code2 = sc.compile_scene(dict(scene, elements=scene["elements"] + [{"type": "rect", "x": 8, "y": 0, "w": 4, "h": 4}]))
    dn2.d.upload_scene(code2)
    assert dn2.d.save()["store_slot"] == "B"
    dn3 = Dongle(image, dn2.store())
    dn3.d.status()                                                # (the relay sets up the mailbox on the first request after power-up)
    dn3.p.passes(5)
    e = dn3.d.wait_engine()
    assert e["scene_crc"] == sc.crc32(code2) and e["store_slot"] == "B"
    frames.append(frames[0])
    with pytest.raises(sc.SceneError):
        sc.compile_scene(scene)


def test_an_old_engine_is_told_to_reinstall_for_a_big_scene():
    """A dongle with the version 2 engine (12000-byte scenes): ko1 refuses a bigger scene with the reason instead of sending it."""
    d = ks.Display(None, max_rate=0, sleep=lambda s: None)
    d.wait_engine = lambda *a, **k: {"version": 2}
    with pytest.raises(ks.ScreenError, match="version 2"):
        d.upload_scene(bytes(sc.SCENE_MAX_V2 + 1))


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


def test_state_screens_on_the_engine(image):
    """Boot (uptime < 3) at power-up, then 'mouse disconnected' while the no-mouse flag is set, then the main screen; a disabled state never shows;
    states survive a save and a power cycle (they are plain if / else bytecode)."""
    def scene(boot_on=True):
        return {"elements": [{"type": "text", "x": 8, "y": 0, "text": "MAIN"}],
                "states": [dict(sc.STATE_TEMPLATES["boot"], enabled=boot_on), sc.STATE_TEMPLATES["disconnected"], sc.STATE_TEMPLATES["low_battery"]]}
    look = {}
    for name, sub in (("main", {"elements": scene()["elements"]}), ("boot", {"elements": sc.STATE_TEMPLATES["boot"]["elements"]}),
                      ("disconnected", {"elements": sc.STATE_TEMPLATES["disconnected"]["elements"]})):
        m = sc.Model()
        m.run(sc.compile_scene(sub), 0)
        look[name] = bytes(m.fb)
    dn = Dongle(image)
    dn.p.a.ticks = 31250                                         # 1 s after power-up
    dn.d.status()
    dn.p.passes(5)
    dn.d.upload_scene(sc.compile_scene(scene()))
    dn.d.save()
    assert dn.frame() == look["boot"], "boot screen in the first 3 s"
    dn.p.a.ticks = 31250 * 5
    assert dn.frame() == look["disconnected"], "no mouse yet (the stock no-mouse flag is set at power-up)"
    dn.p.a.poke(0x2F000E92, b"\x00")                              # the radio core: mouse connected
    assert dn.frame() == look["main"], "mouse connected, battery 81 (not low): the main screen"
    dn2 = Dongle(image, dn.store())                              # power cycle: only the MRAM kept
    dn2.p.a.ticks = 31250
    assert dn2.frame() == look["boot"], "the saved scene boots into its boot screen with no host"
    dn3 = Dongle(image)
    dn3.p.a.ticks = 31250
    dn3.d.status()
    dn3.p.passes(5)
    dn3.d.upload_scene(sc.compile_scene(scene(boot_on=False)))
    assert dn3.frame() == look["disconnected"], "a disabled state is left out (boot off: straight to the next state that holds)"


def test_overlay_states_on_the_engine(image):
    """An overlay state draws on top of whichever screen is shown (here a 'NO MOUSE' badge over the main screen, then over the boot screen)
    instead of replacing it; switched off, it is left out."""
    badge = {"name": "Badge", "overlay": True, "var": "mouse_connected", "op": "==", "value": 0,
             "elements": [{"type": "rect", "x": 100, "y": 50, "w": 20, "h": 10, "fill": True}]}
    main = [{"type": "text", "x": 8, "y": 0, "text": "MAIN"}]

    def look(els):
        m = sc.Model()
        m.run(sc.compile_scene({"elements": els}), 0)
        return bytes(m.fb)
    dn = Dongle(image)
    dn.p.a.ticks = 31250 * 5                                     # past boot, no mouse yet
    dn.d.status()
    dn.p.passes(5)
    dn.d.upload_scene(sc.compile_scene({"elements": main, "states": [badge]}))
    assert dn.frame() == look(main + badge["elements"]), "the badge over the main screen"
    dn.p.a.poke(0x2F000E92, b"\x00")
    assert dn.frame() == look(main), "mouse connected: the main screen alone"
    dn.p.a.poke(0x2F000E92, b"\x01")
    dn.p.a.ticks = 31250
    dn.d.upload_scene(sc.compile_scene({"elements": main, "states": [sc.STATE_TEMPLATES["boot"], badge]}))
    assert dn.frame() == look(sc.STATE_TEMPLATES["boot"]["elements"] + badge["elements"]), "the badge over the boot screen"
    dn.d.upload_scene(sc.compile_scene({"elements": main, "states": [dict(badge, enabled=False)]}))
    assert dn.frame() == look(main), "a switched-off overlay is left out"


def test_and_conditions_on_the_engine(image):
    """"and": an if (with an else) and a state screen shown only while all their conditions hold; any one false -> the else / the next screen."""
    a = {"type": "rect", "x": 10, "y": 10, "w": 8, "h": 8}
    b = {"type": "rect", "x": 40, "y": 10, "w": 8, "h": 8}
    both = [{"type": "if", "var": "host0", "op": "==", "value": 1, "and": [{"var": "host1", "op": ">", "value": 5}, {"var": "host2", "op": "!=", "value": 0}],
             "then": [a], "else": [b]}]
    state = {"name": "Both", "var": "host0", "op": "==", "value": 1, "and": [{"var": "host1", "op": ">", "value": 5}],
             "elements": [{"type": "text", "x": 8, "y": 30, "text": "BOTH"}]}
    main = [{"type": "text", "x": 8, "y": 0, "text": "MAIN"}]

    def look(els):
        m = sc.Model()
        m.run(sc.compile_scene({"elements": els}), 0)
        return bytes(m.fb)
    dn = Dongle(image)
    dn.p.a.ticks = 31250 * 5
    dn.d.status()
    dn.p.passes(5)
    dn.d.upload_scene(sc.compile_scene({"elements": both}))
    for h0, h1, h2, want in ((1, 9, 3, a), (0, 9, 3, b), (1, 5, 3, b), (1, 9, 0, b)):
        dn.d.vars({"host0": h0, "host1": h1, "host2": h2})
        assert dn.frame() == look([want]), (h0, h1, h2)
    dn.d.upload_scene(sc.compile_scene({"elements": main, "states": [state]}))
    for h0, h1, want in ((1, 9, state["elements"]), (1, 2, main), (0, 9, main)):
        dn.d.vars({"host0": h0, "host1": h1})
        assert dn.frame() == look(want), (h0, h1)
    with pytest.raises(sc.SceneError):
        sc.compile_scene({"elements": [dict(both[0], **{"and": [{"op": "<"}]})]})


def test_overlay_on_some_screens_only(image):
    """"on": an overlay limited to the main screen shows over it but not over the boot screen; one on Boot only, the other way round."""
    badge = {"name": "Badge", "overlay": True, "var": "battery", "op": "<", "value": 100, "on": ["@main"],
             "elements": [{"type": "rect", "x": 100, "y": 50, "w": 20, "h": 10}]}
    main, boot = [{"type": "text", "x": 8, "y": 0, "text": "MAIN"}], sc.STATE_TEMPLATES["boot"]

    def look(els):
        m = sc.Model()
        m.run(sc.compile_scene({"elements": els}), 0)
        return bytes(m.fb)
    for on, at_boot, after in ((["@main"], look(boot["elements"]), look(main + badge["elements"])),
                               (["Boot"], look(boot["elements"] + badge["elements"]), look(main)),
                               ([], look(boot["elements"]), look(main))):
        dn = Dongle(image)
        dn.p.a.ticks = 31250
        dn.d.status()
        dn.p.passes(5)
        dn.d.upload_scene(sc.compile_scene({"elements": main, "states": [boot, dict(badge, on=on)]}))
        assert dn.frame() == at_boot, f"on {on}: the boot screen"
        dn.p.a.ticks = 31250 * 5
        assert dn.frame() == after, f"on {on}: past boot, the main screen"


def test_boot_draws_the_saved_scene_before_the_stock_logo_can_show(image):
    """lcd_app's setup redraw (0x0E03BF16, the stock CRDRAKO logo) goes to engine_boot: the very first call into the engine, before any loop pass, loads
    the saved scene and sends its first frame to the screen (the logo is never drawn). A warm reset that left the engine's RAM marker in place still
    starts fresh."""
    spec = dp.make_spec(STOCK_APP, "display")
    boot = int(spec["symbols"]["engine_boot"], 16)
    assert any(e["address"] == "0x0E03BF16" and e["new_bytes"] == dp._bl(0x0E03BF16, boot).hex() for e in spec["edits"])
    scene = {"elements": [{"type": "text", "x": 8, "y": 0, "text": "MAIN"}], "states": [sc.STATE_TEMPLATES["boot"]]}
    dn = Dongle(image)
    dn.d.upload_scene(sc.compile_scene(scene))
    dn.d.save()
    stored = dn.store()
    want = model_frame(sc.compile_scene({"elements": sc.STATE_TEMPLATES["boot"]["elements"]}), [0] * sc.NVARS, 0)[0]
    for warm in (False, True):
        p = dp.Pipe(image)
        p.a.uc.mem_write(dp.STORE_A, stored)
        if warm:
            p.a.poke(dp.HS, struct.pack("<I", struct.unpack("<I", dn.p.a.uc.mem_read(dp.HS, 4))[0]))   # the marker from before the reset
        p.a.ticks = 31250 // 2                                          # half a second after power-up
        ok, _ = p.a.call(boot, (0, 0, 0, 0))
        assert ok and not p.a.stray
        assert p.a.fb() == want, "the first thing on the screen is the saved scene's boot screen"
        assert len(p.a.spi) >= 8, "and it was sent to the display (the 8-page flush)"
        assert struct.unpack("<I", p.a.uc.mem_read(dp.HS + 4, 4))[0] == 0, "the loop's pass count starts from zero"


def _run_lcd_setup(img, store=None):
    """lcd_app's real setup (0x0E03BE5C: OLED reset and init, then its logo redraw) in emulation; GPIO registers mapped on demand, its ms sleeps stubbed."""
    from unicorn import UC_HOOK_MEM_UNMAPPED, UC_HOOK_CODE
    e = dp.Emu(img, guard=False)
    if store:
        e.uc.mem_write(dp.STORE_A, store)
    e.uc.hook_add(UC_HOOK_MEM_UNMAPPED, lambda u, acc, addr, size, val, _: (u.mem_map(addr & ~0xFFF, 0x1000), True)[1])
    e.uc.hook_add(UC_HOOK_CODE, lambda u, addr, size, _: e._ret(0), begin=0x0E03DAAC, end=0x0E03DAAC)
    ok, _ = e.call(0x0E03BE5C)
    assert ok
    return e


def test_the_real_lcd_setup_never_sends_the_stock_logo(image):
    """The stock setup on the stock image sends the CRDRAKO logo; on the display image, with a saved scene, the same setup sends that scene's boot screen
    and not one page of the logo."""
    stock = _run_lcd_setup(dp.load(STOCK_APP))
    logo = stock.fb()
    assert sum(bin(b).count("1") for b in logo) > 300
    dn = Dongle(image)
    dn.d.upload_scene(sc.compile_scene({"elements": [{"type": "text", "x": 8, "y": 0, "text": "MAIN"}], "states": [sc.STATE_TEMPLATES["boot"]]}))
    dn.d.save()
    e = _run_lcd_setup(image, dn.store())
    assert e.fb() == model_frame(sc.compile_scene({"elements": sc.STATE_TEMPLATES["boot"]["elements"]}), [0] * sc.NVARS, 0)[0]
    sent = b"".join(e.spi)
    for page in range(8):
        chunk = logo[page * 128:(page + 1) * 128]
        if any(chunk):
            assert chunk not in sent, f"logo page {page} went to the display"


def test_stock_layout_scene_is_the_stock_screen():
    """scenes/stock-layout.json (work/stock_layout_scene.py) draws exactly what the stock redraw (0x0E03BA48, in Unicorn) draws for the same status, over
    random states within what a mouse sends (DPI up to 30000, battery 0..100); the shipped copies are what the generator makes."""
    import json
    sys.path[:0] = [os.path.join(ROOT, "work")]
    import stock_layout_scene as g
    import rx_layout_patch as rl
    scene = g.build(STOCK_APP)
    for p in g.OUT:
        if os.path.exists(p):
            assert json.load(open(p)) == scene, f"{p} is out of date: work/stock_layout_scene.py ... --write"
    code, img, rng = sc.compile_scene(scene), rl.load(STOCK_APP), random.Random(5)
    for _ in range(200):
        st = dict(ce=rng.randrange(2), speed=rng.randrange(4), lock=rng.randrange(2), flag=rng.randrange(2), profile=rng.randrange(1, 5),
                  quality=rng.choice([0, 1, 25, 26, 50, 51, 75, 76, 100, 101, rng.randrange(256)]), battery=rng.choice([0, 1, 9, 10, 15, 99, 100, rng.randrange(101)]),
                  number=rng.randrange(16), polling=rng.choice([0, 125, 250, 500, 1000, 2000, 4000, 8000]), dpi=rng.choice([0, 50, 800, 1600, 26000, rng.randrange(30001)]))
        want = rl.Screen(img).full(rl.pack_state(**st))
        v = [0] * sc.NVARS
        v[0], v[1], v[2], v[3], v[12] = st["battery"], st["dpi"], st["polling"], st["quality"], st["flag"]
        v[48], v[49], v[50], v[51] = st["ce"], st["lock"], st["speed"], st["number"]
        fb = model_frame(code, v, 0)[0]
        assert [[(fb[(y >> 3) * 128 + x] >> (y & 7)) & 1 for x in range(128)] for y in range(64)] == want, st


def test_install_scene_option_boots_into_the_scene(tmp_path, monkeypatch):
    """`ko1 install --scene` (ko1.build_scene_variant): the display image + the scene in store slot A; that hex, booted through the real lcd_app setup in
    Unicorn, shows the scene's first frame (no host), slot B's header is blank, and a scene the engine would refuse stops the build."""
    import json
    import ko1
    import ko1_flash
    monkeypatch.chdir(tmp_path)
    app = str(tmp_path / "app_DISPLAY.hex")
    assert not dp.build(STOCK_APP, app, "display")
    scene = {"elements": [{"type": "text", "x": 8, "y": 0, "text": "BAKED"}, {"type": "rect", "x": 40, "y": 20, "w": 30, "h": 10}]}
    path = tmp_path / "s.json"
    path.write_text(json.dumps(scene))
    out, n = ko1.build_scene_variant(app, str(path))
    base, img = ko1_flash.load_hex(out)
    code = sc.compile_scene(scene)
    assert n == len(code) and base == dp.BASE
    _b, before = ko1_flash.load_hex(app)
    assert img[:len(before)] == before, "the firmware itself is unchanged"
    head, body = sc.store_slot(code)
    assert img[sc.STORE_A - base:sc.STORE_A - base + 32] == head
    assert img[sc.STORE_HDR_B - base:sc.STORE_HDR_B - base + 32] == b"\xFF" * 32, "header B invalid"
    assert img[sc.STORE_BODY_A - base:] == body, "the scene in body A, nothing after it"
    e = _run_lcd_setup(img)
    assert e.fb() == model_frame(code, [0] * sc.NVARS, 0)[0], "power-up: the baked scene, before any host"
    path.write_text(json.dumps({"elements": [{"type": "nope"}]}))
    with pytest.raises(SystemExit):
        ko1.build_scene_variant(app, str(path))


def test_no_random_values_before_the_first_status(image):
    """After power-up the status block holds leftover RAM until the radio core's first write: the engine must show no mouse values then (not
    junk), and the real ones once a status has been taken by the stock unpack (user report 2026-11-15: random values for a while after boot)."""
    junk = bytes([0x00, 0xD7, 0xE3, 0x9B, 0x41, 0x77, 0xF2, 0x5C, 0xC5, 0xAA, 0x33, 0x91])
    dn = Dongle(image, status=False)
    dn.p.r.uc.mem_write(0x2F0BFC00, junk)
    dn.p.a.poke(0x2F0BFC00, junk)
    dn.d.upload_scene(sc.compile_scene({"elements": [{"type": "number", "var": "battery", "x": 8, "y": 0}]}))
    assert dn.frame()
    v = dn.vars()
    assert v[0:8] == [0] * 8 and v[15] == 0 and v[48:53] == [0] * 5, f"no status yet, but the engine shows {v[0:16]} {v[48:55]}"
    dn.deliver(STATUS)
    assert dn.frame()
    v = dn.vars()
    assert (v[0], v[1], v[15]) == (81, 1600, 1), "the real status, once the stock unpack has taken it"
