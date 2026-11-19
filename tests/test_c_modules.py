"""plan/22: the modules converted to C (`<module>.impl=c`) against their assembly: the module checks and the cost rule (C no costlier than the
assembly on every ledger row), and the differential test (out/difftest.py) on every converted function. Skipped without the C toolchain."""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "out"), ROOT]
STOCK = os.path.join(ROOT, "official-firmware", "54H_mouse_Cpurad_App_v01.09.02.05.hex")
import cbuild  # noqa: E402

try:
    cbuild.zig()
    HAVE = True
except cbuild.CBuildError:
    HAVE = False
pytestmark = pytest.mark.skipif(not HAVE or not os.path.exists(STOCK), reason="no C toolchain or stock image")

ON = ["fix-a", "fix-b", "lod", "sds", "ce-static", "debounce-fixed", "fps-fixed", "xtal", "path", "eager-wake", "click-core", "anti-slam", "click-irq"]
OPTS = {"eager-wake.mode": "retime", "eager-wake.idle-ms": "4", "fps-fixed": "20k", "anti-slam.window": "20", "click-core.left": "fast",
        "click-core.right": "fast", "click-core.fastguard": "off", "click-core.relfbf": "2", "click-irq.fast-us": "500", "debounce-fixed.post": "2",
        "debounce-fixed.plock": "0", "debounce-fixed.relock": "10"}
C_MODS = ["eager-wake", "path", "xtal", "anti-slam", "click-core", "click-irq"]
VARIANTS = [{}, {"click-core.left": "safe", "click-core.relfb": "3", "click-core.fastguard": "on", "anti-slam.pair": "12", "anti-slam.lifted": "on",
                 "click-irq.fast-us.left": "0", "eager-wake.mode": "request"}]


@pytest.fixture(scope="module")
def mb():
    import modbuild
    return modbuild


@pytest.fixture(scope="module")
def stock(mb):
    return mb.sp.load_image(STOCK)


@pytest.mark.parametrize("var", range(len(VARIANTS)))
def test_c_build_passes_the_checks_and_the_cost_rule(mb, stock, var):
    o = dict(OPTS, **VARIANTS[var], **{f"{m}.impl": "c" for m in C_MODS})
    img, _, a = mb.compose(stock, ON, o)
    fails = []
    mb.check(stock, img, ON, o, fails.append, addrs=a, verbose=False)
    assert fails == []


@pytest.mark.parametrize("var", range(len(VARIANTS)))
def test_c_functions_equal_the_assembly(mb, stock, var):
    import random
    import difftest as dt
    import click_irq_patch as cip
    base = dict(OPTS, **VARIANTS[var])
    imgs = {}
    for impl in ("asm", "c"):
        o = dict(base, **({f"{m}.impl": "c" for m in C_MODS} if impl == "c" else {}))
        img, _, a = mb.compose(stock, ON, o)
        imgs[impl] = (img, {k: v for k, v in a.items() if isinstance(v, int)})
    S, G, T, RT = mb.sp.STATS, cip.GPIOTE, cip.T021, mb.sp.REPORT_TIMER
    rb = lambda n: (lambda r: bytes(r.getrandbits(8) for _ in range(n)))
    ch = lambda *v: (lambda r: r.choice(v))
    cfgs = lambda r: b"".join(r.choice((cip.cfg_no(0), cip.cfg_no(1), cip.nc_key(0), cip.nc_key(1) | 0x20000, 0, r.getrandbits(32))).to_bytes(4, "little")
                              for _ in range(8))
    words01 = lambda n: (lambda r: b"".join(r.choice((0, 1)).to_bytes(4, "little") for _ in range(n)))
    inp = [(S, 256, rb(256)), (S + 86, 4, lambda r: bytes(r.choice((0, 1, 2, 3, 8, 9, 0xFF)) for _ in range(4))), (S + 90, 1, ch(0, 1, 3, 0x13, 0x33)),
           (S + 93, 2, lambda r: bytes(r.choice((0, 1, 0x80, 0x81, 0x40, 0xC0)) for _ in range(2))),
           (S + 96, 11, lambda r: bytes([r.choice((0, 1)), r.choice((0, 1, 2)), r.choice((0, 1, 2)), r.choice((0, 1, 5)), r.choice((0, 1, 5)),
                                         r.choice((0, 1, 2, 3)), 0, 0, r.choice((0, 1)), r.choice((0, 1)), r.choice((0, 3, 8))])),
           (0x5F93800C, 4, lambda r: r.getrandbits(32)), (0x5F93840C, 4, lambda r: r.getrandbits(32)), (mb.sp.AACB_TPMS, 1, ch(1, 2, 4, 8)),
           (0x2300AE77, 1, ch(0, 1, 2)), (0x2300AA21, 0x60, rb(0x60)), (mb.AS_LIFTED, 4, ch(0, 1)), (G + 0x510, 32, cfgs), (G + 0x100, 32, words01(8)),
           (G + 0x354, 4, lambda r: r.getrandbits(8)), (T + 0x140, 8, words01(2)), (T + 0x548, 4, lambda r: r.getrandbits(16)),
           (S + mb.EW_IDLE, 1, ch(0, 15, 16, 17, 255)), (S + mb.EW_CH, 1, ch(0, 1, 3, 9, 0xFF)), (mb.sp.LAT_SAMPLE + 2, 4, ch(0, 0, 7)),
           (RT + 0x540, 4, ch(115, 250, 1000)), (RT + 0x140, 4, ch(0, 1)), (mb.EW_API, 4, ch(0, 0x23021200)), (0x23021240, 4, lambda r: 0x0E07CC85),
           (mb.sp.LAT_CBPTR, 4, ch(0, 0x0E070601))]
    caps = lambda r: (lambda c: (c, c + r.choice((0, 8, 9, 30))))(r.choice((0, 20, 21, 229, 231, r.randrange(1000))))
    diffs = []
    for n in ("WCKR", "WPIN", "WLND", "WLFT", "WCIQ", "WCIA", "WCTQ", "WPTH", "WXCO", "WXON", "WXOF", "WEWI", "WEWA", "WEWV", "WERT"):
        if n not in imgs["asm"][1] or n not in imgs["c"][1]:
            continue
        regs = {"r4": S, "r5": G} if n == "WCIA" else {"r0": T} if n == "WCTQ" else {"r0": random.Random(n).choice((0, 1, 2))} if n == "WXCO" else None
        diffs += dt.run(imgs["asm"][0], imgs["asm"][1], imgs["c"][0], imgs["c"][1], n, inp, trials=200, ram=[(S, 256)],
                        call_rets=(0, 0x0BAD0000, 0x0BAD0001, 1, 0xFFFFFFF5), caps=caps, regs=regs)
    assert diffs == []


@pytest.mark.parametrize("mode", ["request", "retime"])
def test_eager_stats_build_passes_the_checks(mb, stock, mode):
    """eager-wake.stats=on (plan/22 section 6 step 1): the counters' checks, the reader through S-CMD, the stats gate, every other gate."""
    o = dict(OPTS, **{"eager-wake.mode": mode, "eager-wake.stats": "on"}, **{f"{m}.impl": "c" for m in C_MODS})
    img, _, a = mb.compose(stock, ON, o)
    assert "SCMD" in a                                     # (the C reader: S-CMD owns the GET 0x96 site with it alone)
    fails = []
    mb.check(stock, img, ON, o, fails.append, addrs=a, verbose=False)
    assert fails == []


def test_eager_wake_is_c_only(mb, stock):
    """eager-wake's assembly is retired (2026-11-19): without .impl it builds C (stats included), and its retired modes are refused."""
    _, _, a = mb.compose(stock, ON, dict(OPTS, **{"eager-wake.stats": "on"}))
    assert "WERT" in a and "SCMD" in a
    with pytest.raises(ValueError, match="retired"):
        mb.compose(stock, ON, dict(OPTS, **{"eager-wake.mode": "direct"}))


def test_eager_stats_host_decode():
    import ko1_cfg as k
    d0 = k.eagerstat_decode(bytes([3, 2, 10, 0, 8, 0, 6, 0, 5, 0, 5, 0]), bytes([2, 0, 100, 0, 1, 0, 0, 1, 0, 0, 0, 0]))
    d1 = k.eagerstat_decode(bytes([3, 2, 20, 0, 18, 0, 15, 0, 9, 0, 9, 0]), bytes([4, 0, 200, 0, 3, 0, 0, 1, 0, 0, 0, 0]))
    assert (d1["run"], d1["bursts"], d1["merged"]) == (15, 9, 3)
    text = "\n".join(k.eagerstat_text(d1, d0, 5))
    assert "loss run -> bursts (5)" in text
