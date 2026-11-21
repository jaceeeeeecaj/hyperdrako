"""plan/23: the button service in every composition it can run in: each one composed and fully checked (its own end-to-end scenarios run
through the linked sites of THAT image: the read tick's burst call, the GPIOTE interrupt chain, the report function), so a selection that
breaks the button path fails here whatever the other modules' checks say."""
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

BASE = ["fix-a", "fix-b", "lod", "sds", "ce-static", "debounce-fixed", "fps-fixed", "xtal", "path"]
C = {"eager-wake.impl": "c", "path.impl": "c", "xtal.impl": "c"}
MATRIX = [
    (["buttons"], {}),
    (BASE + ["buttons"], {"fps-fixed": "20k", "debounce-fixed.pre": "1"}),
    (BASE + ["eager-wake", "buttons"], dict(C, **{"eager-wake.mode": "retime"})),
    (BASE + ["eager-wake", "buttons"], dict(C, **{"eager-wake.mode": "request", "eager-wake.stats": "on"})),
    (BASE + ["eager-wake", "live-delta", "buttons"], dict(C, **{"eager-wake.mode": "request"})),
    (BASE + ["eager-wake", "buttons", "crashlog"], dict(C, **{"eager-wake.mode": "request", "eager-wake.stats": "on", "crashlog.hang": "1000"})),
    (["fix-a", "fix-b", "lod", "sds", "plock", "path", "eager-wake", "buttons"], {"eager-wake.mode": "request"}),
    (BASE + ["eager-wake", "buttons", "anti-slam"], dict(C, **{"eager-wake.mode": "request", "eager-wake.stats": "on", "anti-slam.window": "20",
                                                              "anti-slam.impl": "c"})),
    (BASE + ["buttons", "anti-slam"], {"anti-slam.minlift": "3", "anti-slam.impl": "c"}),
    (BASE + ["buttons", "anti-slam"], {"buttons.left": "fast", "buttons.right": "fast", "anti-slam.window": "40", "anti-slam.impl": "c"}),
    (BASE + ["eager-wake", "buttons", "anti-slam"], dict(C, **{"eager-wake.mode": "retime", "eager-wake.idle-ms": "4", "buttons.left": "fast",
                                                              "buttons.right": "fast", "buttons.fast-us": "100", "anti-slam.window": "40",
                                                              "anti-slam.impl": "c"})),
    (BASE + ["live-delta", "eager-wake", "buttons", "anti-slam"],                 # (split fast-us: left 150, right 600)
     dict(C, **{"eager-wake.mode": "request", "buttons.left": "fast", "buttons.right": "fast", "buttons.fast-us": "300",
                "buttons.fast-us.left": "150", "buttons.fast-us.right": "600", "anti-slam.window": "40"})),
    (BASE + ["buttons", "anti-slam"], {"buttons.left": "fast", "buttons.right": "fast", "buttons.fast-us": "0", "anti-slam.window": "40",
                                       "buttons.fast-release-ms": "3"}),
    (BASE + ["buttons", "anti-slam", "crashlog"], dict({"path.impl": "c", "xtal.impl": "c"}, **{"buttons.left": "fast", "buttons.right": "fast", "buttons.fast-us": "100",
                                                            "anti-slam.window": "40", "buttons.stats": "on"})),
    (["fix-a", "fix-b", "lod", "sds", "rlock", "path", "live-delta", "eager-wake", "buttons", "anti-slam"],
     {"eager-wake.mode": "request", "buttons.left": "fast"}),
    (BASE + ["eager-wake", "buttons"], dict(C, **{"eager-wake.mode": "retime", "buttons.left": "fast", "buttons.fast-us": "700"})),
]


@pytest.fixture(scope="module")
def mb():
    import modbuild
    return modbuild


@pytest.fixture(scope="module")
def stock(mb):
    return mb.sp.load_image(STOCK)


@pytest.mark.parametrize("i", range(len(MATRIX)))
def test_composition_passes_every_check(mb, stock, i):
    on, o = MATRIX[i]
    img, _, a = mb.compose(stock, on, o)
    fails = []
    mb.check(stock, img, on, o, fails.append, addrs=a, verbose=False)
    assert fails == []


def test_the_old_click_modules_are_refused_next_to_it(mb, stock):
    for other in ("click-core", "click-irq"):
        with pytest.raises(ValueError, match="buttons replaces"):
            mb.compose(stock, ["buttons", other] + (["click-core"] if other == "click-irq" else []), {})
    for k in ("anti-slam.pair", "anti-slam.lifted"):                                 # (click-core's; the service's slam window is mode-free)
        with pytest.raises(ValueError, match="click-core's"):
            mb.compose(stock, ["buttons", "anti-slam"], {k: "5" if k.endswith("pair") else "on"})


def test_every_mutation_is_caught_in_the_daily_selection(mb, stock):
    on, o = MATRIX[-1]
    for (m, mut), (st, msg) in mb.run_mutations(stock, on, o, modules=["buttons", "anti-slam"]):
        assert st in ("caught", "n/a"), (mut, st, msg)
