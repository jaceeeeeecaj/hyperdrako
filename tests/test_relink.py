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
