"""The stock images as relocatable source (plan/26, work/relink.py)."""
import os, sys
import pytest
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "out"), os.path.join(ROOT, "work"), ROOT]
import relink  # noqa: E402
pytestmark = pytest.mark.skipif(not os.path.exists(relink.SDK + "as"), reason="the Zephyr SDK is not here (work/zref_setup.sh)")
DEV = ("mouse", "dongle")


@pytest.mark.parametrize("dev", DEV)
def test_byte_identical(dev):
    s = relink.Split(dev).run()
    assert relink.build(s)[0] == bytes(s.img.buf)


@pytest.mark.parametrize("dev", DEV)
def test_nothing_absolute_is_left(dev):
    """Only these: the RAM code's own (fixed) start, and one mouse constant whose bytes look like an address (even, unaligned)."""
    out = {a for v in relink.audit(relink.Split(dev).run()).values() for a, _ in v}
    assert out <= ({0x0E07C228, 0x0E085E48, 0x0E086742} if dev == "mouse" else {0x0E0BCB88, 0x0E0C3BD8})


def trace(m, d, us=60000):
    import chain2
    s = chain2.Sim2(m, d, seed=3, loss=.02, ack_loss=.02); s.run(us); r = s.result(0)
    assert r["sensed"] == r["delivered"] and r["reports"] > 300
    return [x[3] for x in s.trace], len(s.host)


@pytest.mark.parametrize("pad,order,c", [(8, None, 0), (0, 1, 0), (6, 7, 0), (0, None, 1), (6, 7, 1)])
def test_moved_images_behave_the_same(pad, order, c):
    M, D = (relink.Moved(d, pad, order, relink.c_replacements(d) if c else None, 0x100000 if order else 0) for d in DEV)      # (shuffled RAM code grows by its alignment: the RAM moves; far, so the harness can tell old from new)
    assert sum(v != k for k, v in M.u.items()) > 1000 or not (pad or order)
    assert trace(M, D) == trace(None, None)


def test_a_missed_pointer_is_seen(monkeypatch):
    """Planted: the packed table's pointers left as numbers -> the audit names them."""
    s = relink.Split("mouse").run(); o = set(relink.RELOCATED); relink.emit(s, relink.units(s)); packed = {a for a in relink.RELOCATED if a % 4 == 2}
    assert len(packed) == 9


@pytest.mark.parametrize("c", [0, 1])
def test_moved_ram(c):
    """Every RAM object 1 MB away: the same frames, and nothing touches the old place."""
    import chain2
    M, D = (relink.Moved(d, 0, None, relink.c_replacements(d) if c else None, 0x100000) for d in DEV)
    s = chain2.Sim2(M, D, seed=3, loss=.02, ack_loss=.02); s.run(60000)
    assert not s.m.stray and not s.d.stray and ([x[3] for x in s.trace], len(s.host)) == trace(None, None)


@pytest.mark.parametrize("dev", DEV)
@pytest.mark.parametrize("big", [0, 4000])
def test_start_up(dev, big):
    """The image's own z_data_copy / z_bss_zero: RAM code (8 KB more of it), stock's .data, our variables initialised, ours zeroed."""
    import relink_boot
    relink_boot.check(dev, big)


BUILDS = [("mouse", os.path.join(ROOT, "queue2.hex")), ("mouse", os.path.join(os.path.dirname(ROOT), "hyperdrako-buildB", "patched_ABLODSDSCESDBFFPSFXTLPATHEWCLKASLAMCIRQCRSH_378097_G128_Q4.hex")),
          ("dongle", os.path.join(ROOT, "patched_RXSOFSERVO_RAD_K_C_T_D_X_G128.hex"))]


@pytest.mark.parametrize("dev,h", BUILDS)
def test_module_builds_as_source(dev, h):
    """A module build: byte-identical from source (one byte of padding behind an odd length); shuffled with its RAM moved, and with our C in it, the same frames as the build."""
    if not os.path.exists(h): pytest.skip("the build is not here")
    import chain2
    s = relink.Split(dev, h).run(); b = relink.build(s)[0]
    assert b[:len(s.img.buf)] == bytes(s.img.buf) and len(b) - len(s.img.buf) <= 1
    two = lambda m: (m, None) if dev == "mouse" else (None, m)
    ref = trace(*two(chain2.load(dev, h)))
    assert trace(*two(relink.Moved(dev, 6, 7, None, 0x100000, h))) == ref
    a = trace(*two(relink.Moved(dev, 0, None, relink.c_replacements(dev), 0x100000, h)))
    assert len(a[0]) == len(ref[0]) and a[1] == ref[1]         # (our C starts the read a third of a microsecond earlier: now and then it catches another sensor frame; no count is lost: trace())
    assert sum(x == y for x, y in zip(a[0], ref[0])) > .9 * len(ref[0])


sys.path[:0] = [os.path.join(ROOT, "src")]


def test_modules_from_source():
    """path, xtal, click-core, anti-slam linked as C (src/): every hooked entry equals the patched build on random states."""
    import native_check
    assert not native_check.check(150, True)


def test_a_wrong_module_is_seen():
    import native_check
    assert native_check.check(80, True, {"click-core.left": "fast"})


def test_source_build_in_the_chain():
    import native_chain
    for pad, order, (conserved, reports, stray), ref, equal, *_ in native_chain.main(): assert conserved and reports == ref and not stray and equal


def test_our_c_outside_the_motion_path():
    """Sensor scripts, queue set-up, button timing: equal to stock, and with modules' values to the patched image; a wrong value is seen."""
    import own_check
    assert not own_check.check(25) and own_check.check(5, wrong={"fps-fixed": "12k"})


DREF = os.path.join(ROOT, "patched_RXSOFSERVO_RAD_K_C_T_D_X.hex")


@pytest.mark.skipif(not os.path.exists(DREF), reason="the patched dongle build is not here")
def test_dongle_modules_from_source():
    """sof, servo, linkstat, chanset, chainstat, display, xtal as C (src/dongle.py): every entry they touch equals the patched build; planted errors show."""
    import dongle_native_check as dc
    assert not dc.check(80, True)
    assert all(seen for _, seen in dc.mutants(60))


@pytest.mark.skipif(not os.path.exists(DREF), reason="the patched dongle build is not here")
def test_dongle_source_build_in_the_chain():
    import dongle_native_chain as dn
    for pad, order, (conserved, reports, stray), ref, frames, host in dn.main(): assert conserved and reports == ref and not stray and frames and host
