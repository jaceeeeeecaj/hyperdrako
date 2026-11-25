"""The motion path in C on a module build (plan/25 0.6): the functions a module edits stay the module's, the others equal the build's own."""
import os, sys
import pytest
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "out"), os.path.join(ROOT, "work"), ROOT]
import ko1_flash, modbuild as mb, motion_patch as mp, queue_build as qb  # noqa: E402


@pytest.fixture(scope="module")
def builds(tmp_path_factory):
    d = tmp_path_factory.mktemp("b")
    on, opts = qb.YOURS
    m = str(d / "mouse.hex"); ko1_flash.write_hex(m, mb.IMAGE_BASE, bytes(mb.compose(mb.sp.load_image(mb.STOCK_PATH), on + ["motion-queue"], opts)[0]))
    import rx_servo_patch
    r = str(d / "dongle.hex"); assert not rx_servo_patch.main(["build", mp.stock_hex("dongle"), "--base", "sofonly", "-o", r])
    return dict(mouse=m, dongle=r)


STAY = {"mouse": {"paw_decode", "paw_tick"}, "dongle": {"hid_sof", "radio_irq"}}


@pytest.mark.parametrize("dev", STAY)
def test_c_on_the_build(dev, builds):
    new, place, tramp, refs, sec, avail = mp.build(dev, path=builds[dev])
    assert not refs and STAY[dev] <= new.skip and len(new.skip) <= len(STAY[dev]) + 4
    img = mp.Img(dev, builds[dev]); new.codebytes = {new.run(new.base + k) for k in range(len(img.buf)) if new.buf[k] != img.buf[k]}
    assert not mp.check(dev, new, 120)


def test_wrong_c_on_the_build_is_seen(builds):
    new, *_ = mp.build("mouse", path=builds["mouse"], mut=("out[0] = 7;", "out[0] = 6;"))
    img = mp.Img("mouse", builds["mouse"]); new.codebytes = {new.run(new.base + k) for k in range(len(img.buf)) if new.buf[k] != img.buf[k]}
    assert mp.check("mouse", new, 120, only=["frame_build"])
