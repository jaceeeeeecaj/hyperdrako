"""out/eager_busy_patch.py: sensor-paced reads, the idle loop spinning on MOTION while the mouse moves (modbuild module eager-busy)."""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "out"), os.path.join(ROOT, "work")]
STOCK = os.path.join(ROOT, "official-firmware", "54H_mouse_Cpurad_App_v01.09.02.05.hex")
ON = ["fix-a", "fix-b", "lod", "sds", "debounce-fixed", "click-core", "anti-slam", "rlock", "path", "fps-fixed", "xtal", "live-delta", "eager-busy"]


@pytest.fixture(scope="module")
def mb():
    import modbuild
    return modbuild


@pytest.fixture(scope="module")
def stock(mb):
    return mb.sp.load_image(STOCK)


def _check(mb, stock, broken=None, opts=None):
    img, _, addrs = mb.compose(stock, ON, opts or {}, broken=("eager-busy", broken) if broken else None)
    c = mb.Ctx(stock, ON, opts or {})
    c.addrs = addrs
    F = []
    mb.MODULES["eager-busy"].check(c, img, F.append)
    return F


def test_module_checks_pass_on_the_real_code(mb, stock):
    assert not _check(mb, stock)
    assert not _check(mb, stock, opts={"eager-busy.window": "3"})


@pytest.mark.parametrize("mut", ["nomask", "nobusy", "nogate", "notransport", "noset", "nodown", "noedge", "nostate"])
def test_every_mutation_is_caught(mb, stock, mut):
    assert _check(mb, stock, mut), f"mutation {mut} not caught"


def test_stock_facts_the_design_relies_on(stock):
    """The idle loop's call, arch_cpu_idle's shape, the msr encoding copied from it, and the tick op's read branch (no scheduler call: an atomic store and spi_burst)."""
    import eager_busy_patch as eb
    import stats_patch as sp
    at = lambda a, n: bytes(stock[a - sp.IMAGE_BASE:a - sp.IMAGE_BASE + n])
    assert at(eb.IDLE_SITE, 4) == eb.IDLE_OLD and sp.assemble([f"bl #{eb.IDLE_FN:#x}"], eb.IDLE_SITE) == eb.IDLE_OLD
    assert at(eb.IDLE_FN, 4) == bytes.fromhex("72b60023")                     # cpsid i; movs r3, #0
    assert at(0x0E07E774, 4) == bytes([0x83, 0xF3, 0x11, 0x88])               # msr basepri, r3: what MSR_BASEPRI_R3 emits
    assert at(0x0E07CCE6, 16) == bytes.fromhex("0121154806f030fb062116 20eff723f9".replace(" ", ""))   # movs r1,#1; ldr r0; bl atomic_set; movs r1,#6; movs r0,#0x16; bl spi_burst
    assert at(0x0E08334E, 12) == bytes.fromhex("d0e8ef3fc0e8e21f002af9d1")     # atomic_set: ldaex / stlex loop


def test_compose_rules(mb, stock):
    with pytest.raises(ValueError):
        mb.compose(stock, ["path", "eager-busy"])                              # needs live-delta
    with pytest.raises(ValueError):
        mb.compose(stock, ["live-delta", "eager-busy"])                        # needs path
    with pytest.raises(ValueError):
        mb.compose(stock, ["path", "live-delta", "eager-busy", "eager-wake"])
    with pytest.raises(ValueError):
        mb.compose(stock, ["path", "live-delta", "eager-busy"], {"eager-busy.window": "0"})


def test_move_byte_is_free():
    import eager_busy_patch as eb
    import live_delta_patch as ld
    import modbuild as mb
    taken = {mb.EW_IDLE, mb.EW_CH} | set(range(mb.PRB_CNT, mb.PRB_CNT + 4)) | set(range(ld.BASE_OFF, ld.BASE_OFF + 4)) | set(range(148, 184))
    assert eb.EB_MOVE not in taken


def test_full_selection_passes_the_ledger_gate(mb, stock):
    img = mb.compose(stock, ON)[0]
    F = []
    mb.check(stock, img, ON, {}, F, verbose=False)
    assert not F, F[:5]
