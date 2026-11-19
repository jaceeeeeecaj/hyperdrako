"""plan/21 M0: resources are declared, conflicts derived. Every refused pair of modules must be explained by a declared resource or by two
modules editing the same bytes, so the hand-written refusals can only carry semantics (needs, behaviour), never hide an undeclared clash."""
import itertools
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "out"), ROOT]
STOCK = os.path.join(ROOT, "official-firmware", "54H_mouse_Cpurad_App_v01.09.02.05.hex")
NEED = {"eager-wake": ["path"], "click-irq": ["click-core"], "anti-slam": ["click-core"], "clicklog": ["click-core", "click-irq"],
        "eager-busy": ["path", "live-delta"], "pin-poll": ["path", "live-delta"],
        "btn-resync": ["click-core"], "spaceprobe": ["probe"]}
SEMANTIC = {("rlock", "eager-wake"), ("plock", "eager-wake")}     # refused only until a mode is given (request): a choice, not a clash


@pytest.fixture(scope="module")
def mb():
    import modbuild
    return modbuild


@pytest.fixture(scope="module")
def stock(mb):
    if not os.path.exists(STOCK):
        pytest.skip("stock image not present")
    return mb.sp.load_image(STOCK)


def _sel(*mods):
    on = sorted({x for m in mods for x in NEED.get(m, []) + [m]})
    o = {}
    if "rlock" in on and "eager-wake" in on:
        o["eager-wake.mode"] = "request"
    if "crashlog" in on:
        o["crashlog.hang"] = "3000"
    return on, o


def test_daily_selection_has_no_resource_conflict(mb, stock):
    on = ["fix-a", "fix-b", "lod", "sds", "ce-static", "debounce-fixed", "fps-fixed", "xtal", "path", "eager-wake", "live-delta", "click-core",
          "anti-slam", "click-irq", "crashlog"]
    assert mb.derived_conflicts(stock, on, {"eager-wake.mode": "request", "crashlog.hang": "3000", "fps-fixed": "20k"}) == []


def test_every_refused_pair_is_explained(mb, stock):
    alone = {}

    def edits(m):
        if m not in alone:
            on, o = _sel(m)
            _, se, _ = mb.compose(stock, on, o)
            base = set()
            if NEED.get(m):
                _, b, _ = mb.compose(stock, *_sel(*NEED[m])[:1], _sel(*NEED[m])[1])
                base = {e["address"] for e in b}
            alone[m] = {(int(e["address"], 16), len(bytes.fromhex(e["new_bytes"]))) for e in se
                        if e["address"] not in base and not e.get("fn", "").startswith(("CAVE", "RETIRE"))}
        return alone[m]

    unexplained = []
    for a, b in itertools.combinations([m for m in mb.ORDER if m not in mb.RETIRED], 2):
        on, o = _sel(a, b)
        try:
            mb.compose(stock, on, o)
            continue
        except ValueError as x:
            msg = str(x)
        if (a, b) in SEMANTIC or (b, a) in SEMANTIC or "needs" in msg.split(":")[0] or mb.derived_conflicts(stock, on, o):
            continue
        mods = on                                          # (the clash can be between their needs: abs against eager-busy's live-delta)
        if any(x0 < y0 + yn and y0 < x0 + xn for p_, q_ in itertools.combinations(mods, 2) for x0, xn in edits(p_) for y0, yn in edits(q_)):
            continue
        unexplained.append((a, b, msg[:100]))
    assert unexplained == []


def test_ram_map_is_printed(mb, stock):
    r = mb.resources(stock, ["rlock", "path", "crashlog"], {"crashlog.hang": "0"})
    assert any(m == "rlock" for _, _, m in r["ram"]) and r["hw"]["TIMER021"] == ["rlock"]
