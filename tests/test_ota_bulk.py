"""plan/47 step 2, bulk mode, on both real firmwares in the calibrated chain simulator (work/bulk_sim.py): the link runs, the mouse is armed
(ota op 9), the receiver started (group 6 cmd 0x7F); a small image in 48-byte packets with lost packets and lost ACKs, VERIFY, INSTALL:
every packet acknowledged once, the staged bytes and then PRI equal to the image, the mouse's CRC right, SYSRESETREQ at the end."""
import os, sys
import pytest
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path[:0] = [os.path.join(ROOT, d) for d in ("out", "src", "work")]
pytestmark = pytest.mark.skipif(not os.path.exists(os.path.join(ROOT, "official-firmware")), reason="no stock firmware")


@pytest.fixture(scope="module")
def imgs():
    import bulk_sim
    return bulk_sim.images()


@pytest.mark.parametrize("loss,size,seed,install", [(0.05, 1024, 3, True), (0.3, 1024, 5, False)], ids=str)
def test_bulk_mode(imgs, loss, size, seed, install):
    import bulk_sim
    r = bulk_sim.run(loss, size, seed, *imgs, log=print, install=install)
    assert r["acked"] == r["n"] and r["status"] == 0 and r["state"] == 2 and r["info"] == r["crc"] and r["staged_ok"]
    if install:
        assert r["inst"]["aircr"] == 0x05FA0004 and r["inst"]["pri_ok"]
