"""out/pin_poll_patch.py: sensor-paced reads started from a TIMER021 poll of the MOTION pin (modbuild module pin-poll; plan/18 section 3)."""
import os
import struct
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "out"), os.path.join(ROOT, "work")]
STOCK = os.path.join(ROOT, "official-firmware", "54H_mouse_Cpurad_App_v01.09.02.05.hex")
ON = ["fix-a", "fix-b", "lod", "sds", "debounce-fixed", "click-core", "anti-slam", "path", "fps-fixed", "xtal", "live-delta", "ce-static", "pin-poll"]
DAILY_OPTS = {"debounce-fixed.post": "2", "debounce-fixed.plock": "0", "debounce-fixed.relock": "10", "anti-slam.window": "40", "fps-fixed": "13.3k-b"}


@pytest.fixture(scope="module")
def mb():
    import modbuild
    return modbuild


@pytest.fixture(scope="module")
def stock(mb):
    return mb.sp.load_image(STOCK)


def _check(mb, stock, broken=None, opts=None):
    img, _, addrs = mb.compose(stock, ON, opts or {}, broken=("pin-poll", broken) if broken else None)
    c = mb.Ctx(stock, ON, opts or {})
    c.addrs = addrs
    F = []
    mb.MODULES["pin-poll"].check(c, img, F.append)
    return F


def test_module_checks_pass_on_the_real_code(mb, stock):
    assert not _check(mb, stock)
    assert not _check(mb, stock, opts={"pin-poll.period": "8"})
    assert not _check(mb, stock, opts=dict(DAILY_OPTS, **{"pin-poll.period": "40"}))


@pytest.mark.parametrize("mut", ["notransport", "nobudget", "noarm", "nobusy", "nostate", "nostop", "noclear", "norefill", "nostart", "noprio",
                                 "noguard", "noskip1", "guardall"])
def test_every_mutation_is_caught(mb, stock, mut):
    assert _check(mb, stock, mut), f"mutation {mut} not caught"


def test_mutation_list_is_complete():
    import pin_poll_patch as ppl
    assert set(ppl.BROKEN) == {"notransport", "nobudget", "noarm", "nobusy", "nostate", "nostop", "noclear", "norefill", "nostart", "noprio",
                               "noguard", "noskip1", "guardall"}


def test_stock_facts_the_design_relies_on(stock):
    """Vector 41 and the tick op's table word are stock; WPPI's prologue is the stock read interrupt's and its exit is that interrupt's own (ISR_DIRECT_PM,
    the reschedule test, the pop); the tick op's refusal path (a refused spi_burst leaves A8F8 set, the second in a row calls spi_abort) and
    spi_burst's refusal while a transfer runs, which WPPG keeps the timed read out of."""
    import pin_poll_patch as ppl
    import stats_patch as sp
    at = lambda a, n: bytes(stock[a - sp.IMAGE_BASE:a - sp.IMAGE_BASE + n])
    assert at(ppl.VECTOR, 4) == struct.pack("<I", ppl.VECTOR_OLD)
    assert at(ppl.TICK_WORD, 4) == struct.pack("<I", ppl.TICK_OP | 1) and ppl.TICK_WORD == 0x0E086454 + 0x40
    assert at(0x0E06C0A8, 10) == sp.assemble(["mov r0, sp", "bic r1, r0, #7", "mov sp, r1", "push {r0, r3, r4, lr}"], 0x0E06C0A8)
    assert at(ppl.ISR_EXIT, 16) == sp.assemble(["bl #0x0e073844", "bl #0x0e073384", "pop.w {r0, r3, r4, lr}", "mov sp, r0", "bx lr"], ppl.ISR_EXIT)
    assert at(0x0E073848, 4) == bytes.fromhex("044b5a69")                   # ISR_DIRECT_PM: ldr r3, =_kernel; ldr r2, [r3, #0x14] (_kernel.idle)
    assert at(0x0E07CCE6, 16) == bytes.fromhex("0121154806f030fb06211620eff723f9")   # read branch: atomic_set(A8F8, 1); spi_burst(0x16, 6)
    assert at(0x0E07CCF8, 4) == bytes.fromhex("044680b9")                   # mov r4, r0; cbnz r0 (a refused start falls through: BD1F count, then spi_abort)
    assert at(0x0E07CD04, 2) == bytes.fromhex("01d8")                       # bhi: the second refusal in a row
    assert struct.unpack("<I", at(0x0E07CD48, 4))[0] == 0x2300A864          # the recovery pointer it calls (spi_abort)
    assert struct.unpack("<I", at(0x0E06BFE4, 4))[0] == ppl.SPI_BUSY         # spi_burst's in-flight flag literal ...
    assert at(0x0E06BF54, 12) == bytes.fromhex("99f8003003f0ff07002bf4d1")  # ... and `ldrb r3, [sb]; and r7, r3, #0xff; cmp r3, #0; bne refuse`


def test_compose_rules(mb, stock):
    with pytest.raises(ValueError):
        mb.compose(stock, ["path", "pin-poll"])                                 # needs live-delta
    with pytest.raises(ValueError):
        mb.compose(stock, ["live-delta", "pin-poll"])                           # needs path
    for other in ("rlock", "probe", "eager-wake", "eager-busy"):
        with pytest.raises(ValueError):
            mb.compose(stock, ["path", "live-delta", "pin-poll", other])
    for bad in ("0", "7", "65", "x"):
        with pytest.raises(ValueError):
            mb.compose(stock, ["path", "live-delta", "pin-poll"], {"pin-poll.period": bad})


def test_ram_bytes_are_free():
    import pin_poll_patch as ppl
    import live_delta_patch as ld
    import modbuild as mb
    taken = {mb.EW_IDLE, mb.EW_CH} | set(range(mb.PRB_CNT, mb.PRB_CNT + 4)) | set(range(ld.BASE_OFF, ld.BASE_OFF + 4)) | set(range(148, 184))
    assert not {ppl.FLAGS, ppl.BUDGET} & taken


def test_daily_selection_passes_the_ledger_gate(mb, stock):
    img = mb.compose(stock, ON, DAILY_OPTS)[0]
    F = []
    mb.check(stock, img, ON, DAILY_OPTS, F.append, verbose=False)
    assert not F, F[:5]
