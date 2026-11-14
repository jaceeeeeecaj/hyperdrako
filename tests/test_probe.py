"""The probe module (out/modbuild.py Probe) and the chain-sync ground-truth script (ko1_probe.py, plan/16 section 8)."""
import os
import struct
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "out"), os.path.join(ROOT, "work"), os.path.join(ROOT, "tests")]
STOCK = os.path.join(ROOT, "official-firmware", "54H_mouse_Cpurad_App_v01.09.02.05.hex")


@pytest.fixture(scope="module")
def mb():
    import modbuild
    return modbuild


@pytest.fixture(scope="module")
def stock(mb):
    return mb.sp.load_image(STOCK)


def test_module_passes_alone_and_every_mutation_is_caught(mb, stock):
    img, _, addrs = mb.compose(stock, ("probe",))
    fails = []
    mb.check(stock, img, ("probe",), {}, fails.append, verbose=False)
    assert not fails, fails[:3]
    assert set(addrs["_caves"]) == {mb.sp.TAIL}                                  # all of it behind the image: no sensor script is retired
    changed = [k for k in range(len(stock)) if img[k] != stock[k]]
    ent = mb.PRB_SWISR + 8 * mb.PRB_IRQ - mb.IMAGE_BASE
    assert set(changed) <= set(range(mb.pp.GET_SITE - mb.IMAGE_BASE, mb.pp.GET_SITE - mb.IMAGE_BASE + 6)) | set(range(ent, ent + 8))
    for mut in mb.MODULES["probe"].mutations:
        sel = ("probe", "spaceprobe") if mut == "nothumb" else ("probe",)      # (op 6 exists only with spaceprobe)
        mi, _, ma = mb.compose(stock, sel, {}, ("probe", mut))
        f = []
        mb.check(stock, mi, sel, {}, f.append, addrs=ma, verbose=False)
        assert f, mut


def test_spaceprobe_markers_and_the_call(mb, stock):
    sel = ("probe", "spaceprobe")
    img, _, addrs = mb.compose(stock, sel)
    fails = []
    mb.check(stock, img, sel, {}, fails.append, verbose=False)
    assert not fails, fails[:3]
    assert {int(a["address"], 16) for a in addrs["_appended"]} >= set(mb.SPC_MARKS)
    assert mb.IMAGE_BASE + len(img) <= mb.IMAGE_BASE + 2 * len(stock)              # under the flasher's twice-the-stock-size check
    for mut in mb.MODULES["spaceprobe"].mutations:
        mi, _, ma = mb.compose(stock, sel, {}, ("spaceprobe", mut))
        f = []
        mb.check(stock, mi, sel, {}, f.append, addrs=ma, verbose=False)
        assert f, mut
    with pytest.raises(ValueError):
        mb.compose(stock, ("spaceprobe",))


def test_space_script_reads_the_markers():
    import ko1_probe as kp
    vals = {a: kp.spc_value(a) for a in kp.SPC_MARKS}
    res = kp.run_space(lambda op, a, v: vals[a])
    assert [st for _, st, _ in res] == ["ok"] * 4 and "0x0e09f020" in kp.space_text(res)[-1]

    def lost_at_third(op, a, v):
        if a == kp.SPC_MARKS[2]:
            raise kp.ProbeLost("x")
        return vals[a]
    res = kp.run_space(lost_at_third)
    assert [st for _, st, _ in res] == ["ok", "ok", "lost"] and "0x0e08d020" in kp.space_text(res)[-1]


def test_with_plock_the_lock_commands_still_answer(mb, stock):
    on = ("fix-a", "fix-b", "lod", "sds", "plock", "path", "probe")
    img, _, addrs = mb.compose(stock, on)
    c = mb.Ctx(stock, on, {})
    c.addrs = addrs
    fails = []
    assert mb.prb_check(c, img, fails.append) > 400 and not fails, fails[:3]
    assert mb.pp.check_get(img, addrs, fails.append) and not fails, fails[:3]     # WGET itself is unchanged; the probe's handler hands it every other length
    site = mb.pp.GET_SITE - mb.IMAGE_BASE
    assert bytes(img[site:site + 6]) == mb.sp.assemble([f"bl #{addrs['WPRB']:#x}", f"b #{mb.pp.REPLY_DONE:#x}"], mb.pp.GET_SITE)


def test_model_refuses_ram_and_flash(mb):
    for addr in (0x23001000, 0x0E067000, 0, 0x60000000, 0xE000D000, 0xE000F000):
        for op in (0, 1, 2, 3, 5):
            assert mb.prb_model(op, addr, 0x53029040, lambda a, n: 0, 0)[0] == mb.PRB_BAD
    assert mb.prb_model(3, 0x53029040, 0x23000000, lambda a, n: 0, 0)[0] == mb.PRB_BAD
    assert mb.prb_model(5, 0xE000E100, 0x53029040, lambda a, n: 0, 0)[0] == mb.PRB_BAD
    assert mb.prb_model(1, 0xE000E104, 0x200, lambda a, n: 0, 0) == (1, 0x200, [(0xE000E104, 0x200, 4)])


class Chip:
    """A small model of what the script touches: TIMER020 as the grid (period `per`, 16 bit), TIMER021 (optional, on the same clock or `ppm` off),
    DPPIC020 with the COMPARE[6] -> CAPTURE[3] route, the NVIC enable for IRQ 41, and the blocks that are only read. `refuse` = address ranges that reset."""

    def __init__(self, t021=True, ppm=0, per=250, dppic133=False, refuse=()):
        import ko1_probe as kp
        self.kp, self.t021, self.ppm, self.per, self.dppic133, self.refuse = kp, t021, ppm, per, dppic133, refuse
        self.now, self.reg, self.irqs, self.t0, self.running, self.irq_t = 0.0, {}, 0, 0.0, False, None

    def sleep(self, s):
        self.now += s

    def _c21(self, raw=False):
        if not (self.t021 and self.running):
            return 0
        v = int((self.now - self.t0) * 1e6 * (1 + self.ppm * 1e-6))
        return v if raw or not self.reg.get(self.kp.T021 + self.kp.SHORTS) else v % self.kp.WRAP

    def _c20(self):
        return int(self.now * 1e6) % self.per

    def _task(self, a):
        kp = self.kp
        if a == kp.T021 + kp.START:
            self.running = True
        elif a == kp.T021 + kp.STOP:
            self.running = False
        elif a == kp.T021 + kp.CLEAR:
            self.t0 = self.now
        elif kp.T021 + kp.CAPTURE <= a < kp.T021 + kp.CAPTURE + 32:
            self.reg[a + 0x500] = self._c21()
        elif kp.T020 + kp.CAPTURE <= a < kp.T020 + kp.CAPTURE + 32:
            self.reg[a + 0x500] = self._c20()

    def probe(self, op, addr, val):
        kp = self.kp
        self.now += 0.025                                                        # one radio round trip
        if any(lo <= addr < hi for lo, hi in self.refuse):
            raise kp.ProbeLost("reset")
        if op == kp.IRQS:
            if self.irq_t is not None:
                self.irqs += int((self.now - self.irq_t) * 1e6 / kp.WRAP)
                self.irq_t = self.now
            return self.irqs
        if op in (kp.PAIR, kp.CAP2):
            self._task(addr)
            self._task(val)
            return 0 if op == kp.PAIR else (self.reg.get(addr + 0x500, 0) & 0xFFFF) | (self.reg.get(val + 0x500, 0) & 0xFFFF) << 16
        if op in (kp.W32, kp.W8):
            off = addr & 0xFFF
            if addr >> 12 == kp.T021 >> 12 and not self.t021:
                return 0
            if addr >> 12 in (kp.T021 >> 12, kp.T020 >> 12) and off < 0x80:
                if val:
                    self._task(addr)
                return 0
            if addr == kp.T021 + kp.INTENSET:
                self.reg["inten"] = True
            elif addr == kp.T021 + kp.INTENCLR:
                if self.irq_t is not None:
                    self.irqs += int((self.now - self.irq_t) * 1e6 / kp.WRAP)
                self.reg["inten"], self.irq_t = False, None
            elif addr == kp.NVIC_ISER1 and self.reg.get("inten") and self.running:
                self.irq_t = self.now
            elif addr == kp.NVIC_ICER1:
                if self.irq_t is not None:
                    self.irqs += int((self.now - self.irq_t) * 1e6 / kp.WRAP)
                self.irq_t = None
            elif addr == kp.DPPI020 + kp.CHENSET:
                self.reg[kp.DPPI020 + kp.CHEN] = self.reg.get(kp.DPPI020 + kp.CHEN, 0x1F) | val
            elif addr == kp.DPPI020 + kp.CHENCLR:
                self.reg[kp.DPPI020 + kp.CHEN] = self.reg.get(kp.DPPI020 + kp.CHEN, 0x1F) & ~val
            elif addr in (kp.DPPI133 + kp.CHENSET, kp.DPPI133 + kp.CHENCLR):
                if self.dppic133:
                    self.reg[kp.DPPI133 + kp.CHEN] = val if addr == kp.DPPI133 + kp.CHENSET else 0
            elif addr >> 12 == kp.T130 >> 12 and not self.dppic133:
                return 0
            else:
                self.reg[addr] = val
            return self.reg.get(addr, 0) if addr in self.reg else 0
        if addr == kp.T020 + kp.CC + 12:
            return self.per
        if addr == kp.T021 + kp.CC + 12:                                          # the DPPI capture of the grid's COMPARE[6] (10 us before each boundary)
            routed = self.reg.get(kp.T020 + kp.PUB_COMPARE + 24) == self.reg.get(kp.T021 + kp.SUB_CAPTURE + 12) == 0x80000000 | kp.CH
            if routed and self.reg.get(kp.DPPI020 + kp.CHEN, 0) >> kp.CH & 1 and self.running:
                t = (int(self.now * 1e6) // self.per) * self.per - 10
                return int((t / 1e6 - self.t0) * 1e6 * (1 + self.ppm * 1e-6)) % kp.WRAP
            return 0
        return self.reg.get(addr, 0)


def _run(chip, **kw):
    import ko1_probe as kp
    lines = []
    return kp.run(chip.probe, sleep=chip.sleep, out=lines.append, **kw), lines


def _patch_clock(monkeypatch, chip):
    import ko1_probe as kp
    monkeypatch.setattr(kp.time, "monotonic", lambda: chip.now)


def test_script_on_a_chip_that_allows_the_radio_timers(monkeypatch):
    chip = Chip()
    _patch_clock(monkeypatch, chip)
    res, lines = _run(chip)
    assert [k for k, v in res.items() if v.get("ok")] == ["timer021-registers", "timer021-runs", "same-clock", "irq41", "local-dppi", "bridges"]
    assert res["dppic133"]["ok"] is False and "DPPIC133 ignores this core" in res["dppic133"]["text"]
    assert res["same-clock"]["data"]["spread"] <= 1 and res["local-dppi"]["data"]["spread"] <= 1
    assert not chip.running and chip.irq_t is None and not chip.reg.get(chip.kp.DPPI020 + chip.kp.CHEN, 0) >> chip.kp.CH & 1     # put back
    assert chip.reg.get(chip.kp.T020 + chip.kp.PUB_COMPARE + 24, 0) == 0


def test_script_tells_a_different_clock_and_a_dead_timer(monkeypatch):
    chip = Chip(ppm=2000)                                                        # (an FLL16M-like timer: the offset walks)
    _patch_clock(monkeypatch, chip)
    res, _ = _run(chip)
    assert res["timer021-runs"]["ok"] and not res["same-clock"]["ok"] and res["same-clock"]["data"]["spread"] > 3
    chip = Chip(t021=False)
    _patch_clock(monkeypatch, chip)
    res, lines = _run(chip)
    assert not res["timer021-registers"]["ok"] and "same-clock" not in res and any("[skip] same-clock" in x for x in lines)
    assert "dppic133" in res                                                     # the steps that do not need the timer still run


def test_script_reports_a_reset_as_the_answer(monkeypatch):
    chip = Chip(refuse=((0x5F9A1000, 0x5F9A2000),))
    _patch_clock(monkeypatch, chip)
    res, lines = _run(chip)
    assert res["dppic133"] == {"lost": True} and any("[LOST] dppic133" in x for x in lines)
    res, _ = _run(Chip(dppic133=True), only=["dppic133"])
    assert res["dppic133"]["ok"]


def test_cfg_probe_over_the_simulated_link():
    import ko1_cfg
    import ko1_probe as kp

    class L:
        stale = 1

        def xfer(self, p, **kw):
            n = bytearray(64)
            n[4], n[5] = p[4], p[5]
            assert p[3] == 11 and p[5] == 0x96
            op, (addr, val) = p[7], struct.unpack("<II", bytes(p[8:16]))
            n[3], n[6], n[7] = 7, 0x50, 0xEE if addr >> 28 != 5 else op
            n[8:12] = struct.pack("<I", addr ^ val)
            n[12] = p[16] if not self.stale else p[16] ^ 0xFF                     # the first reply belongs to another request
            self.stale = 0
            return n
    m = ko1_cfg.Mouse(L(), 0, 1)
    assert m.probe(1, 0x53029540, 0x1234) == 0x53029540 ^ 0x1234
    with pytest.raises(kp.Refused):
        m.probe(0, 0x23000000)

    class Dead:
        def xfer(self, p, **kw):
            raise ko1_cfg.CfgError("no valid reply")
    m.l = Dead()
    with pytest.raises(kp.ProbeLost):
        m.probe(0, 0x53029540)


def test_feature_resolves_to_a_modular_build():
    import ko1_features as kf
    on, _ = kf.resolve("mouse", "fix-a,fix-b,lod,sds,probe")
    assert kf.mouse_plan(on, ROOT)["generate"]["modular"]
