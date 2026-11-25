"""out/modbuild.py: the mouse firmware as independent modules."""
import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "out"), os.path.join(ROOT, "work")]
STOCK = os.path.join(ROOT, "official-firmware", "54H_mouse_Cpurad_App_v01.09.02.05.hex")


@pytest.fixture(scope="module")
def mb():
    import modbuild
    return modbuild


@pytest.fixture(scope="module")
def stock(mb):
    return mb.sp.load_image(STOCK)


def test_composer_reproduces_the_shipped_builds(mb, stock):
    import ko1_flash
    for on, hexf in ((("fix-a", "fix-b", "lod", "sds"), "patched_ABLODSDS.hex"), (("fix-a", "fix-b", "lod", "sds", "plock", "path"), "patched_ABLODSDSPLOCKPATH.hex"),
                     (("fix-a", "fix-b", "lod", "sds", "plock"), "patched_ABLODSDSPLOCK.hex")):
        assert mb.compose(stock, on)[0] == bytes(ko1_flash.load_hex(os.path.join(ROOT, hexf))[1]), hexf


@pytest.mark.parametrize("on,opts", [(("debounce-fixed",), {}), (("debounce-fixed",), {"debounce-fixed.pre": "stock", "debounce-fixed.post": "12", "debounce-fixed.plock": "3"}),
                                     (("motion-queue",), {}), (("path", "queuestat"), {}), (("path", "queuestat", "motion-queue", "click-core"), {"click-core.impl": "asm", "motion-queue": "8"}), (("fps-fixed", "xtal", "path", "motion-queue"), {"motion-queue": "3", "motion-queue.read": "125"}),
                                     (("fps-fixed",), {"fps-fixed": "13.3k-b"}), (("sds",), {}), (("path",), {}), (("plock",), {}),
                                     (("lod", "debounce-fixed", "fps-fixed", "path"), {"fps-fixed": "8k", "debounce-fixed.post": "6"}),
                                     (("click-core",), {"click-core.right": "fast"}), (("fix-a", "fix-b", "lod", "sds", "plock", "path", "click-core"), {}),
                                     (("abs",), {}), (("fix-a", "fix-b", "lod", "sds", "xtal"), {}), (("fix-a", "fix-b", "lod", "sds", "ce-static", "fps-fixed"), {"fps-fixed": "13.3k-b"}), (("fix-a", "fix-b", "lod", "sds", "plock", "xtal", "path"), {"plock.lead": "104"}), (("fix-a", "fix-b", "lod", "sds", "plock", "path", "abs", "click-core"), {}),
                                     (("anti-slam",), {"anti-slam.window": "40"}), (("click-core", "anti-slam"), {}),
                                     (("click-core", "anti-slam"), {"anti-slam.window": "60", "click-core.left": "fast"}),
                                     (("click-core", "anti-slam"), {"anti-slam.minlift": "0", "click-core.right": "fast"}),
                                     (("click-core", "anti-slam"), {"anti-slam.pair": "0", "anti-slam.lifted": "on"}),
                                     (("click-core", "anti-slam"), {"click-core.left": "fast", "click-core.right": "fast", "anti-slam.pair": "12"}),
                                     (("click-core", "anti-slam"), {"click-core.right": "stock"}),
                                     (("path", "eager-wake"), {}), (("path", "eager-wake"), {"eager-wake.idle": "3"}),
                                     (("path", "eager-wake"), {"eager-wake.mode": "request", "eager-wake.idle-ms": "10"}),
                                     (("path", "eager-wake", "live-delta"), {"eager-wake.mode": "request"}),
                                     (("rlock", "path", "eager-wake", "live-delta"), {"eager-wake.mode": "request"}),
                                     (("click-core", "click-irq", "clicklog", "crashlog"), {"crashlog.hang": "3000"}), (("rlock", "path", "crashlog"), {"crashlog.hang": "0"}),
                                     (("fix-a", "fix-b", "lod", "sds", "plock", "path", "eager-wake", "click-core"), {"eager-wake.mode": "request"}),
                                     (("fix-a", "fix-b", "lod", "sds", "debounce-fixed", "fps-fixed", "plock", "path", "abs", "click-core", "anti-slam"), {"anti-slam.window": "35", "anti-slam.minlift": "12"}),
                                     (("click-core", "click-irq"), {}), (("click-core", "click-irq"), {"click-core.left": "fast", "click-irq.fast-us": "250"}),
                                     (("click-core", "anti-slam", "click-irq"), {"click-core.left": "fast", "click-core.right": "fast", "click-core.fastguard": "on", "click-core.relfbf": "4", "click-irq.fast-us": "0"}),
                                     (("click-core", "anti-slam", "click-irq"), {"click-core.left": "fast", "click-core.right": "fast"}),
                                     (("fix-a", "fix-b", "lod", "sds", "path", "rlock", "click-core", "anti-slam", "click-irq"), {"click-core.left": "fast", "click-core.right": "fast", "click-core.fastguard": "on", "click-irq.fast-us": "650"}),
                                     (("btn-resync",), {}), (("click-core", "btn-resync"), {"click-core.relfb": "5"}),
                                     (("click-core", "anti-slam", "click-irq", "btn-resync"), {"click-core.left": "fast", "click-core.relfb": "4"}),
                                     (("click-core",), {"click-core.left": "fast", "click-core.fastguard": "on"}),
                                     (("click-core", "click-irq", "crashlog"), {"click-core.left": "fast", "crashlog.hang": "500"}),
                                     (("click-core", "anti-slam", "click-irq"), {"click-core.left": "fast", "click-core.right": "fast", "click-core.fastguard": "on", "click-core.relfbf": "4", "click-irq.fast-us.left": "400", "click-irq.fast-us.right": "900"}),
                                     (("click-core", "anti-slam", "click-irq", "btn-resync"), {"click-core.left": "fast", "click-core.relfbf": "5", "click-core.fastguard": "on", "click-core.relfb": "5"})])
def test_each_module_and_mixes_pass_and_catch_their_mutations(mb, stock, on, opts, tmp_path):
    img, _, addrs = mb.compose(stock, on, opts)
    fails = []
    mb.check(stock, img, on, opts, fails.append, verbose=False)
    assert not fails, fails[:4]
    for (m, mut), (status, msg) in mb.run_mutations(stock, on, opts):      # (first failure only, own module first, in parallel: the same verdict)
        assert status in ("caught", "n/a"), (m, mut, status, msg)
    s = mb.spec(stock, on, opts)
    sj, hx = tmp_path / "s.json", tmp_path / "p.hex"
    json.dump(s, open(sj, "w"))
    r = subprocess.run([sys.executable, "out/apply_patch.py", STOCK, str(sj), str(hx)], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    r = subprocess.run([sys.executable, "out/verify_patch.py", STOCK, str(hx), str(sj)], cwd=ROOT, capture_output=True, text=True, timeout=600)
    assert "RESULT: PASS" in r.stdout, r.stdout[-600:]


def test_fixed_modules_cost_nothing(mb, stock, tmp_path):
    import hotpath_ledger as hl
    import ko1_flash
    p = str(tmp_path / "p.hex")
    ko1_flash.write_hex(p, mb.IMAGE_BASE, mb.compose(stock, ("fix-a", "fix-b", "lod", "sds", "debounce-fixed", "fps-fixed"), {"fps-fixed": "13.3k"})[0])
    a, b = hl.mouse_rows(p), hl.mouse_rows(STOCK)
    assert all((a[k]["total"], a[k]["periph"]) == (b[k]["total"], b[k]["periph"]) for k in b)


def test_anti_slam_is_the_stock_window_alone_and_a_hold_with_click_core(mb, stock):
    """Alone at the default it changes nothing; the window is one immediate at the landing lockout; with click-core it adds a landing hook, a lift hook and the hold
    test (lifted or window open), and with the window closed and the mouse down the core is indistinguishable from the selection without it (the check counts the
    instructions). minlift, pair and lifted are click-core options: refused without it; pair also needs both buttons in fast / safe mode, and turns itself off
    by default when one is stock."""
    assert mb.compose(stock, ("anti-slam",))[0] == bytes(stock)
    img, edits, _ = mb.compose(stock, ("anti-slam",), {"anti-slam.window": "40"})
    assert [(e["address"], e["new_bytes"]) for e in edits] == [("0x0E068A5A", "28")]
    assert img[mb.AS_SITE - mb.IMAGE_BASE:mb.AS_SITE - mb.IMAGE_BASE + 2] == bytes([40, 0x21])
    with_as, _, addrs = mb.compose(stock, ("click-core", "anti-slam"))
    without, _, _ = mb.compose(stock, ("click-core",))
    assert "WLND" in addrs and "WLFT" in addrs and with_as != without
    assert mb.compose(stock, ("click-core", "anti-slam"), {"anti-slam.window": "28"})[0] == with_as          # the default is the stock 28 ms
    for bad in ("0", "256", "abc", "-3"):
        with pytest.raises(ValueError):
            mb.compose(stock, ("anti-slam",), {"anti-slam.window": bad})
    with pytest.raises(ValueError):
        mb.compose(stock, ("click-core",), {"anti-slam.window": "40"})                 # an option for a module that is not selected
    assert mb.compose(stock, ("click-core", "anti-slam"), {"anti-slam.minlift": str(mb.AS_MINLIFT)})[0] == with_as
    assert mb.compose(stock, ("click-core", "anti-slam"), {"anti-slam.minlift": "0"})[0] != with_as
    for bad in ("-1", "256", "x"):
        with pytest.raises(ValueError):
            mb.compose(stock, ("click-core", "anti-slam"), {"anti-slam.minlift": bad})
    with pytest.raises(ValueError):
        mb.compose(stock, ("anti-slam",), {"anti-slam.minlift": "5"})                  # without click-core the stock lockout runs on every landing
    assert mb.compose(stock, ("click-core", "anti-slam"), {"anti-slam.pair": str(mb.AS_PAIR), "anti-slam.lifted": "off"})[0] == with_as   # the defaults
    assert mb.compose(stock, ("click-core", "anti-slam"), {"anti-slam.pair": "0"})[0] != with_as
    for k, bad in (("anti-slam.pair", "32"), ("anti-slam.pair", "-1"), ("anti-slam.lifted", "yes")):
        with pytest.raises(ValueError):
            mb.compose(stock, ("click-core", "anti-slam"), {k: bad})
    for k, v in (("anti-slam.pair", "5"), ("anti-slam.lifted", "on")):
        with pytest.raises(ValueError):
            mb.compose(stock, ("anti-slam",), {k: v})
    with pytest.raises(ValueError):
        mb.compose(stock, ("click-core", "anti-slam"), {"click-core.right": "stock", "anti-slam.pair": "5"})    # a stock button is not read by the core
    assert mb.AntiSlam().pair(mb.Ctx(stock, ("click-core", "anti-slam"), {"click-core.right": "stock"})) == 0


def test_eager_wake_needs_path_and_its_window(mb, stock):
    with pytest.raises(ValueError):
        mb.compose(stock, ("eager-wake",))                                        # the arming runs in the direct path
    for bad in ("0", "201", "x"):
        with pytest.raises(ValueError):
            mb.compose(stock, ("path", "eager-wake"), {"eager-wake.idle": bad})
    img, _, addrs = mb.compose(stock, ("path", "eager-wake"))
    assert mb.compose(stock, ("path", "eager-wake"), {"eager-wake.idle-ms": str(mb.EW_IDLE_MS_DEFAULT)})[0] == img   # idle-ms 50 is the default
    import click_irq_patch as cip                                   # (since 2026-11-18 the wrapper sits in software ISR entry 105, GPIOTE130's live line)
    e105 = cip.SWISR + 8 * cip.IRQ_G - mb.IMAGE_BASE
    assert img[e105:e105 + 4] == (addrs["WEWV"] | 1).to_bytes(4, "little")
    assert all(addrs[f] >= mb.sp.TAIL for f in ("WEWV", "WEWA", "WEWI"))
    assert mb.compose(stock, ("path",))[0] != img and mb.compose(stock, ("path",))[0][e105:e105 + 4] == (cip.SHIM | 1).to_bytes(4, "little")


def test_bad_options_and_clashes_are_refused(mb, stock):
    with pytest.raises(ValueError):
        mb.compose(stock, ("debounce-fixed",), {"debounce-fixed.post": "500"})
    with pytest.raises(ValueError):
        mb.compose(stock, ("debounce-fixed",), {"debounce-fixed.pre": "panel"})
    with pytest.raises(ValueError):
        mb.compose(stock, ("fps-fixed",), {"fps-fixed": "99k"})
    with pytest.raises(ValueError):
        mb.compose(stock, ("sds",), {"fps-fixed": "8k"})            # an option for a module that is not selected
    with pytest.raises(ValueError):
        mb.compose(stock, ("click-core",), {"click-core.left": "stock", "click-core.right": "stock"})
    with pytest.raises(ValueError):
        mb.compose(stock, ("click-core",), {"click-core.left": "turbo"})


def test_features_plan_and_options():
    import ko1_features as kf
    on, _ = kf.resolve("mouse", "lod,debounce-fixed,fps-fixed")
    p = kf.mouse_plan(on, ROOT, {"fps-fixed": "13.3k"})
    assert p["profile"] is None and p["generate"]["modular"] and p["name"].startswith("LODDBFFPSF_")
    assert kf.mouse_plan(*kf.resolve("mouse", "fix-a,fix-b,lod,sds")[:1], ROOT)["profile"] == "ABLODSDS"
    with pytest.raises(kf.FeatureError):
        kf.mouse_plan(on, ROOT, {"fps-fixed": "99k"})
    with pytest.raises(kf.FeatureError):
        kf.resolve("mouse", "debounce-fixed,db")
    with pytest.raises(kf.FeatureError):
        kf.mouse_plan(kf.resolve("mouse", "lock,db")[0], ROOT, {"fps-fixed": "8k"})
    assert kf.options_from({}, "debounce-fixed.post=8,fps-fixed=8k") == {"debounce-fixed.post": "8", "fps-fixed": "8k"}
    # abs: the module combines with the others and needs an abs dongle; the rejected standalone is `abslite` now
    on, _ = kf.resolve("mouse", "fix-a,fix-b,lod,sds,plock,path,abs")
    assert kf.mouse_plan(on, ROOT)["generate"]["modular"]
    assert kf.mouse_plan(kf.resolve("mouse", "abslite")[0], ROOT)["profile"] == "ABSLITE"
    with pytest.raises(kf.FeatureError):
        kf.resolve("mouse", "abs,abslite")
    assert any("abs" in m for lvl, m in kf.warnings(on, frozenset({"layout", "sof", "servo"})) if lvl == "warning")
    assert not [m for lvl, m in kf.warnings(on, frozenset({"layout", "abs", "sof", "servo"})) if lvl == "warning"]
    assert kf.options_from({"mouse": {"features": "fps-fixed", "options": {"fps-fixed": "8k"}}}, None) == {"fps-fixed": "8k"}
    on, _ = kf.resolve("mouse", "fix-a,fix-b,sds,click-core,anti-slam")
    assert kf.mouse_plan(on, ROOT, {"anti-slam.window": "40"})["generate"]["modular"]
    with pytest.raises(kf.FeatureError):
        kf.resolve("mouse", "anti-slam,lock")                                           # the module and the legacy bundle clash, like the other modules


def test_click_irq_options_and_conflicts(mb, stock):
    """click-irq needs click-core; fast-us is checked; with a fast button TIMER021 users are refused, with safe buttons they are not."""
    with pytest.raises(ValueError):
        mb.compose(stock, ("click-irq",))
    for bad in ("-1", "2001", "x"):
        with pytest.raises(ValueError):
            mb.compose(stock, ("click-core", "click-irq"), {"click-core.left": "fast", "click-irq.fast-us": bad})
    import struct
    for others, irq in (((), 41), (("probe",), 42)):                  # next to a TIMER021 owner the fast-press timer moves to TIMER022 / software ISR entry 42
        img, _, addrs = mb.compose(stock, ("click-core", "click-irq") + others, {"click-core.left": "fast"})
        e = mb.cip.SWISR + 8 * irq - mb.sp.IMAGE_BASE
        assert struct.unpack("<II", bytes(img[e:e + 8])) == (mb.cip.TIMERS[irq], addrs["WCTQ"] | 1)
    img, _, addrs = mb.compose(stock, ("click-core", "click-irq", "probe"))           # safe buttons: no timer, so the probe may stay
    assert "WCTQ" not in addrs and addrs["WCIQ"] >= mb.sp.EXT
    assert mb.compose(stock, ("click-core", "click-irq"), {"click-irq.fast-us": "300"})[0] == mb.compose(stock, ("click-core", "click-irq"))[0]
    assert mb.filter_ticks(32, 0) == (1, 9) and mb.filter_ticks(32, None) == (9, 9) and mb.filter_ticks(32, 800) == (27, 9)   # 0 = no filter, None = no click-irq


def test_relfb_option(mb, stock):
    """click-core.relfb: 0 (the default) is the build without it; 1..20 ms; refused without a safe button."""
    assert mb.compose(stock, ("click-core",), {"click-core.relfb": "0"})[0] == mb.compose(stock, ("click-core",))[0]
    assert mb.compose(stock, ("click-core",), {"click-core.relfb": "5"})[0] != mb.compose(stock, ("click-core",))[0]
    for bad in ("21", "x"):
        with pytest.raises(ValueError):
            mb.compose(stock, ("click-core",), {"click-core.relfb": bad})
    with pytest.raises(ValueError):
        mb.compose(stock, ("click-core",), {"click-core.left": "fast", "click-core.right": "fast", "click-core.relfb": "5"})


def test_fast_guard_options(mb, stock):
    """relfbf 0..7 and fastguard on|off need a fast button; off / 0 are the build without them."""
    base = mb.compose(stock, ("click-core",), {"click-core.left": "fast"})[0]
    assert mb.compose(stock, ("click-core",), {"click-core.left": "fast", "click-core.relfbf": "0", "click-core.fastguard": "off"})[0] == base
    for k, bad in (("click-core.relfbf", "8"), ("click-core.relfbf", "x"), ("click-core.fastguard", "yes")):
        with pytest.raises(ValueError):
            mb.compose(stock, ("click-core",), {"click-core.left": "fast", k: bad})
    for k, v in (("click-core.relfbf", "5"), ("click-core.fastguard", "on")):
        with pytest.raises(ValueError):
            mb.compose(stock, ("click-core",), {k: v})               # both buttons safe


def test_clicklog_tuner_finds_the_touch_threshold():
    """Synthetic recording: real clicks (NC bounce, travel 0.4..2 ms), light touches (NC lifts <= 450 us, never NO), lifts with slams that reach NO
    (safe presses too: not counted against fast). The tuner must call fast-us >= 450 clean, < 450 not, and recommend a clean value with a margin."""
    import random
    import ko1_clicklog as kcl
    rng = random.Random(3)
    lv = lambda l, r: l[0] | l[1] << 1 | r[0] << 2 | r[1] << 3
    def phase(label, events):
        st, tl = [[0, 1], [0, 1]], [(0, 0b1010)]
        for t, b, nc, no in sorted(events):
            st[b] = [nc, no]
            tl.append((t, lv(*st)))
        return {"label": label, "timeline": tl}
    clicks, t = [], 1000
    for k in range(20):
        b, travel, hold = k % 2, rng.choice((400, 700, 1200, 2000)), rng.randint(20000, 80000)
        clicks += [(t, b, 1, 1), (t + 15, b, 0, 1), (t + 30, b, 1, 1), (t + travel, b, 1, 0), (t + travel + hold, b, 1, 1), (t + 2 * travel + hold, b, 0, 1)]
        t += 2 * travel + hold + 60000
    touch, t = [], 1000
    for k in range(30):
        w = rng.randint(50, 450)
        touch += [(t, k % 2, 1, 1), (t + w, k % 2, 0, 1)]
        t += 30000
    lift = [(1000, 0, 1, 1), (1300, 0, 1, 0), (3000, 0, 1, 1), (3400, 0, 0, 1)]
    rec = {"rate": 4000, "phases": [phase("click", clicks), phase("touch", touch), phase("lift", lift)]}
    import click_log_patch as clg
    rows, best = clg.tune(rec)
    by = {r["T"]: r for r in rows}
    assert all(by[T]["ghosts_fast"] == 0 for T in range(450, 1501, 50))
    assert by[400]["ghosts_fast"] > 0 and by[100]["ghosts_fast"] > by[400]["ghosts_fast"]
    assert all(by[T]["missed_fast"] == 0 and by[T]["extra_fast"] == 0 for T in range(100, 1501, 50))
    assert best is not None and best >= 450 + 100 and by[best]["gain_us"] > 0


def test_clicklog_cuts_a_contact_that_never_closes():
    """A top contact seen opening but never closing before the log ends (a change lost to a full ring) is unknown: no ghost at any fast-us."""
    import click_log_patch as clg
    tl = [(0, 0b1010), (1000, 0b1011), (1200, 0b1010), (5000, 0b1110)]          # left: a 200 us lift; right: opens at 5 ms, never closes
    rec = {"rate": 4000, "phases": [{"label": "lift", "timeline": tl}, {"label": "click", "timeline": [(0, 0b1010)]}]}
    rows, _ = clg.tune(rec)
    assert all(r["ghosts_fast"] == 0 for r in rows if r["T"] != "safe" and r["T"] >= 250)
    assert clg.cut_open_tail(tl, 1) == tl[:3] and clg.cut_open_tail(tl, 0) == tl


def test_queuestat_host_side():
    import ko1_cfg as kc
    raw = [100, 65530, 3, 0, 0, 0, 0, 0, 9, 4, 50]

    class L:
        def xfer(self, p):
            assert p[3] == 15 and p[5] == 0x96
            b = b"".join(bytes([v & 255, v >> 8]) for v in raw) + bytes([8, 0])
            n = bytearray(64)
            n[3], n[6], n[7] = 16, 0x51, p[7]
            n[8:20] = b[12 * p[7]:12 * p[7] + 12]
            return n

    class M:
        l, t, profile, _xtag = L(), 0, 0, 0
    a = kc.queuestat_read(M)
    assert a == {"fill": raw[:9], "refused": 4, "motion": 50, "cap": 8}
    raw[1], raw[8], raw[9], raw[10] = 10, 100, 10, 150     # (one counter wrapped)
    d = kc.queuestat_diff(a, kc.queuestat_read(M))
    assert d["fill"] == [0, 16, 0, 0, 0, 0, 0, 0, 91] and (d["refused"], d["motion"]) == (6, 100)
    t = "\n".join(kc.queuestat_text(kc.queuestat_sum([d, d]), 1.0))
    assert "mean 6.95 waiting = 869 us" in t and "6.00 %" in t, t

    class Old(M):
        class l:
            xfer = staticmethod(lambda p: bytes([0, 0, 0, 1] + [0] * 60))
    assert kc.queuestat_read(Old) is None
