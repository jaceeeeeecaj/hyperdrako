"""The motion-edge detector (out/modbuild.py MotionEdge, plan/17 WP6): the module on the real code, its mutations, the analyser (work/motion_phase.py)
on synthetic edges, and the host loop (ko1_cfg.do_motionphase) against a fake mouse that follows the reference models."""
import os
import struct
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "out"), os.path.join(ROOT, "work"), os.path.join(ROOT, "tests")]
STOCK = os.path.join(ROOT, "official-firmware", "54H_mouse_Cpurad_App_v01.09.02.05.hex")
SEL = ("rlock", "path", "eager-wake", "motion-edge")


@pytest.fixture(scope="module")
def mb():
    import modbuild
    return modbuild


@pytest.fixture(scope="module")
def stock(mb):
    return mb.sp.load_image(STOCK)


def test_layout_is_one_definition():
    import motion_phase as mp
    import rlock_patch as rl
    assert (mp.ME_DM, mp.ME_N, mp.ME_GAP, mp.ME_NLK, mp.ME_RIDX, mp.ME_FIRST, mp.ME_ENT, mp.ME_NMAX, mp.ME_END) == \
           (rl.ME_DM, rl.ME_N, rl.ME_GAP, rl.ME_NLK, rl.ME_RIDX, rl.ME_FIRST, rl.ME_ENT, rl.ME_NMAX, rl.ME_END)
    assert rl.ME_ENT + 2 * rl.ME_NMAX <= rl.ME_END <= 80                       # inside plock's diagnostic block (rlock excludes plock)


@pytest.mark.skip(reason="motion-edge is retired (modbuild.RETIRED)")
def test_module_check_and_every_mutation(mb, stock):
    img, _, addrs = mb.compose(stock, SEL)
    assert addrs["WMEV"] >= mb.sp.EXT                                            # diagnostic code goes to the extension, not the caves
    c = mb.Ctx(stock, SEL, {})
    c.addrs = addrs
    fails = []
    assert mb.me_check(c, img, fails.append) > 500
    assert not fails, fails[:2]
    for mut in mb.MotionEdge.mutations:
        img, _, addrs = mb.compose(stock, SEL, broken=("motion-edge", mut))
        c.addrs = addrs
        fails = []
        mb.me_check(c, img, fails.append)
        assert fails, f"mutation {mut} not caught"


@pytest.mark.skip(reason="motion-edge is retired (modbuild.RETIRED)")
def test_needs(mb, stock):
    for on in (("rlock", "path", "motion-edge"), ("path", "eager-wake", "motion-edge")):
        with pytest.raises(ValueError, match="motion-edge needs"):
            mb.compose(stock, on)


@pytest.mark.skip(reason="motion-edge is retired (modbuild.RETIRED)")
def test_off_build_is_unchanged(mb, stock):
    """Without the module, eager-wake's and rlock's code carry none of it (the module adds nothing to a production build)."""
    c = mb.Ctx(stock, ("rlock", "path", "eager-wake"), {"eager-wake.mode": "direct"})
    assert mb._me_vec(c, {}) == [] and mb._me_read(c, {}) == []
    import rlock_patch as rl
    assert dict(rl.functions({}, None))["WRGT"] == dict(rl.functions({}, None, me=None))["WRGT"]
    assert not any("0xd8" in x for x in dict(rl.functions({}, None))["WRGT"])
    _, _, addrs = mb.compose(stock, ("rlock", "path", "eager-wake"), {"eager-wake.mode": "direct"})   # (rlock + eager-wake needs mode direct)
    assert "WMEV" not in addrs


def test_analyser_selftest():
    import motion_phase as mp
    assert mp.selftest(out=lambda *_: None)


def test_analyser_rejects_noise():
    import random
    import motion_phase as mp
    rng = random.Random(5)
    snaps = [mp.decode(mp.encode(1000 + 40 * k, [(0 if j == 0 else 1, rng.randrange(250)) for j in range(34)])) for k in range(200)]
    r = mp.analyse(snaps, 250, 40, 16000)
    assert r["concentration"] < 0.3
    assert any("low concentration" in line for line in mp.text(r, 16000))


def test_edge_times_breaks_on_unknown_gap():
    import motion_phase as mp
    s = mp.decode(mp.encode(10, [(0, 5), (2, 7), (63, 9), (1, 11)]))
    ev = mp.edge_times([s], 250, 40)
    assert [i for _, i, _ in ev] == [10, 12]
    assert ev[0][2] == (5 - 210) % 250


def test_parse_fps():
    import motion_phase as mp
    assert mp.parse_fps("16k") == 16000
    assert abs(mp.parse_fps("13.3k-b") - 1e6 / 75) < 1e-9
    assert mp.parse_fps("8000") == 8000


class FakeMouse:
    """The mouse side of the protocol, from the module's reference models: a synthetic edge stream fills snapshots between polls."""

    def __init__(self, mb, snaps):
        self.mb, self.src, self.st, self.sent = mb, list(snaps), None, []
        self.st = {"dm": 0, "n": 0, "gap": 0, "nlk": 0, "ridx": 0, "first": 0, "ent": [0] * 34}

    def rlock_status(self):
        return {"locked": 1, "period": 250, "build_at": 40, "slot": 125}

    def motion_edge(self, code):
        self.sent.append(code)
        if code == 0xD0 and self.st["dm"] == 1 and self.src:       # the next snapshot has filled since the start
            s = self.src.pop(0)
            ent = [(g << 10) | c for g, c in s["entries"]] + [0] * (34 - len(s["entries"]))
            self.st.update(dm=2, n=len(s["entries"]), first=s["first"], ridx=s["first"] + 40, ent=ent)
        st, rep, _ = self.mb.me_model_cmd(self.st, code)
        self.st = st
        return rep

    def motion_block(self):
        return b"".join(self.motion_edge(0xD0 + k) for k in range(5))


def test_host_loop_against_the_model(mb):
    import ko1_cfg
    import motion_phase as mp
    snaps, F = mp.synth(16000, 250.0, 250, 40, 1.0, reads=20000, seed=3)
    m = FakeMouse(mb, snaps)
    t = [0.0]
    lines = []

    def clock():
        t[0] += 0.001
        return t[0]
    run = ko1_cfg.do_motionphase(m, 10, "16k", out=lines.append, sleep=lambda s: None, clock=clock, strobe=False)
    assert len(run["snapshots"]) == len(snaps)
    assert m.sent[-5:] == [0xD9, 0xD1, 0xD2, 0xD3, 0xD4] and m.st["dm"] == 0          # stopped, then the last block read
    r = mp.analyse([mp.decode(bytes.fromhex(h)) for h in run["snapshots"]], 250, 40, 16000)
    assert abs(r["ppm"] - 250) < 20
    assert any("ppm" in line for line in lines)


def test_host_refuses_a_build_without_the_module():
    import ko1_cfg

    class Old(FakeMouse):
        def motion_block(self):
            raise ko1_cfg.CfgError("not a motion-edge build")
    with pytest.raises(ko1_cfg.CfgError):
        ko1_cfg.do_motionphase(Old.__new__(Old), 1, "16k", out=lambda *_: None, strobe=False)


def test_host_explains_an_empty_run(mb, tmp_path):
    import json
    import ko1_cfg

    class Counting(FakeMouse):                             # reads are counted, no edge ever arrives
        def motion_edge(self, code):
            if self.st["dm"] == 1:
                self.st["ridx"] += 400
            return super().motion_edge(code)
    m = Counting(mb, [])
    t, lines = [0.0], []

    def clock():
        t[0] += 0.01
        return t[0]
    run = ko1_cfg.do_motionphase(m, 1, "13.3k-b", out=lines.append, sleep=lambda s: None, clock=clock, strobe=False)
    assert run["snapshots"] == [] and len(bytes.fromhex(run["last_block"])) == 80
    assert any("no MOTION edge interrupt arrived" in x for x in lines), lines
    ko1_cfg.save_json(str(tmp_path / "r.json"), run)
    assert json.load(open(tmp_path / "r.json"))["fps"] == "13.3k-b"


def test_eager_wake_config_is_the_stock_driver_layout(mb, stock):
    """GPIOTE CONFIG as the stock nrfx driver composes it (0x0E07881A): pin field = abs pin << 4 masked 0x1FF0, polarity << 16, mode bit 0 = event.
    P0.09 falling edge = 0x00020091 (the 0x00020901 shipped before 2026-11-14 is P4.16)."""
    a = mb.EW_CFG_SITE - mb.IMAGE_BASE
    ins = [(i[2]) for i in mb.sp._dis(bytes(stock[a:a + 16]), mb.EW_CFG_SITE)]
    assert ins[0] == "movw r0, #0x1ff0" and ins[2].startswith("and.w r0, r0, r6, lsl #4") and ins[3].endswith("lsl #16"), ins
    pin, port, pol, mode = 9, 0, 2, 1
    assert mb.EW_CONFIG == ((port * 32 + pin) << 4 & 0x1FF0) | pol << 16 | mode
    assert (mb.EW_CONFIG >> 4) & 0x1F == 9 and (mb.EW_CONFIG >> 9) & 0xF == 0


def _diag(**k):
    d = {"gpiote_irqs": 0, "pin_low_reads": 0, "pin_high_reads": 0, "ch": 3, "idle": 0, "pin": 1, "ver": 0x92, "intenset": 0, "config": 0x00020091, "event": 0}
    d.update(k)
    return d


def test_diag_text_reads_the_registers():
    import ko1_cfg
    t = "\n".join(ko1_cfg.motion_diag_text(_diag(), _diag(config=0x00020091, gpiote_irqs=5, pin_low_reads=100, pin_high_reads=40)))
    assert "P0.09" in t and "falling" in t and "not set to P0.09" not in t
    t = "\n".join(ko1_cfg.motion_diag_text(_diag(), _diag(config=0x00020901)))
    assert "P4.16" in t and "not set to P0.09" in t
    t = "\n".join(ko1_cfg.motion_diag_text(_diag(), _diag(ch=0xFF)))
    assert "no free GPIOTE channel" in t
    t = "\n".join(ko1_cfg.motion_diag_text(_diag(), _diag(pin_low_reads=500)))
    assert "low at every read" in t and "no GPIOTE interrupt at all" in t
    assert "no detector diagnostics" in ko1_cfg.motion_diag_text(None, None)[0]


@pytest.mark.skip(reason="motion-edge is retired (modbuild.RETIRED)")
def test_device_diag_reply_matches_the_host_decoder(mb, stock):
    """0xD5 / 0xD7 from the real code, decoded by Mouse.motion_diag's layout."""
    import unicorn.arm_const as C
    import plock_patch as pp
    import rlock_patch as rl
    img, _, addrs = mb.compose(stock, SEL)
    e = pp.Emu(img)
    B, G, PKT = mb.sp.STATS, mb.EW_GPIOTE, 0x23020000
    e.uc.mem_write(B + rl.ME_NV, struct.pack("<HHH", 7, 300, 20))
    e.uc.mem_write(B + mb.EW_IDLE, bytes([5, 3]))
    e.uc.mem_write(G + mb.EW_INTENSET, struct.pack("<I", 0x4))
    e.uc.mem_write(G + mb.EW_CFG + 8, struct.pack("<I", mb.EW_CONFIG))
    e.uc.mem_write(G + mb.EW_EVT + 8, struct.pack("<I", 1))
    e.uc.mem_write(mb.ME_P0IN, struct.pack("<I", 0x200))
    e.uc.mem_write(0xE000E100 + 36, struct.pack("<I", 1 << 20))         # ISER9: IRQ 308 enabled
    e.uc.mem_write(0xE000E200 + 36, struct.pack("<I", 0x5 << 19))       # ISPR9: 307 and 309 pending, 308 not
    e.uc.mem_write(G + mb.EW_INTENSET + 8, struct.pack("<I", 0x4))
    e.uc.mem_write(0xE000E400 + 308, bytes([0x80, 0xE0, 0xE0, 0xE0]))
    out = {}
    for code in (0xD5, 0xD6, 0xD7):
        e.uc.mem_write(PKT, bytes([0, 0, 0, 2, 0, 0, 0, code]) + bytes(24))
        e.run(addrs["WRGT"], {"r4": PKT})
        assert e.uc.reg_read(C.UC_ARM_REG_R3) == 16
        out[code] = bytes(e.uc.mem_read(PKT + 6, 16))
    assert struct.unpack_from("<HHH", out[0xD5]) == (7, 300, 20)
    r = out[0xD7]
    assert (r[0], r[1], r[2], r[3]) == (3, 5, 1, rl.ME_VER) and struct.unpack_from("<III", r, 4) == (0x4, mb.EW_CONFIG, 1)
    iser, ispr, pend, ipr = struct.unpack_from("<IIII", out[0xD6])
    assert (iser >> 20 & 1, ispr >> 20 & 1, pend, ipr & 0xFF) == (1, 0, 0x4, 0x80)


class StrobeMouse(FakeMouse):
    """Strobe mode from the models: each poll while filling, the next synthetic snapshot is complete."""

    def motion_edge(self, code):
        if code == 0xD0 and self.st["dm"] == 3 and self.src:
            import motion_phase as mp
            b = mp.encode_strobe(self.src[0]["first"], self.src.pop(0)["bits"])
            self.st.update(dm=4, gap=b[2], nlk=b[3], first=struct.unpack_from("<I", b, 8)[0],
                           ent=[struct.unpack_from("<H", b, 12 + 2 * k)[0] for k in range(34)])
        self.sent.append(code)
        st, rep, _ = self.mb.me_model_cmd(self.st, code)
        self.st = st
        return rep


def test_host_strobe_loop(mb):
    import ko1_cfg
    import motion_phase as mp
    snaps, F = mp.synth_strobe(1e6 / 75, 25.0, 250, 24.0, reads=40000, seed=9)
    m = StrobeMouse(mb, snaps)
    t, lines = [0.0], []

    def clock():
        t[0] += 0.001
        return t[0]
    run = ko1_cfg.do_motionphase(m, 10, "13.3k-b", out=lines.append, sleep=lambda s: None, clock=clock)
    assert run["mode"] == "strobe" and len(run["snapshots"]) == len(snaps)
    assert 0xDA in m.sent and 0xD8 not in m.sent and m.sent[-5] == 0xD9
    r = mp.analyse_strobe([mp.decode_strobe(bytes.fromhex(h)) for h in run["snapshots"]], 250, 1e6 / 75)
    assert abs(r["ppm"] - 25) < 10 and abs(r["window_us"] - 24) < 3
    assert any("strobe" in x and "ppm" not in x for x in lines) and any("ppm" in x for x in lines)


def test_strobe_layout_matches_device_model(mb):
    """The analyser's bit order is the device model's: bit k of the stream = entry k // 16, bit k % 16."""
    import motion_phase as mp
    import rlock_patch as rl
    st = {"dm": 3, "n": 0, "gap": 0, "nlk": 0, "ridx": 99, "first": 0, "ent": [0] * 34}
    pins = [(k * 7 + 3) % 5 < 2 for k in range(rl.ME_SBITS)]
    for p in pins:
        st, _ = mb.me_model_read(st, int(p))
    assert st["dm"] == 4 and st["first"] == 100
    d = mp.decode_strobe(mb.me_pack(st))
    assert d["bits"] == [int(p) for p in pins] and d["first"] == 100


def test_strobe_scan_finds_a_frame_rate_other_than_the_nominal():
    import motion_phase as mp
    snaps, F = mp.synth_strobe(12000, 40.0, 250, 26.0, reads=20000, seed=3)
    sc = mp.strobe_scan(snaps, 250, 1e6 / 75)
    best = sc["peaks"][0]
    assert best["folded_hz"] <= 8 and abs(best["near_nominal_hz"] - 12000) < 10        # 12 kHz folds to ~0 at a 4 kHz read rate
    snaps, F = mp.synth_strobe(1e6 / 75, 30.0, 250, 26.0, reads=20000, seed=4)
    best = mp.strobe_scan(snaps, 250, 1e6 / 75)["peaks"][0]
    assert abs(best["folded_hz"] - 1333.3) < 6
