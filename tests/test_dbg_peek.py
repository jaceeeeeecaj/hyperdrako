"""The debug peek (plan/34, fw/mouse/settings_cmd.c): GET 0x96 length 13 'D' reads up to three words, refuses the secure firmware's
MRAM, echoes the address; nothing else in the image changes."""
import os, struct, sys
import pytest
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, d) for d in ("src", "out", "work")] + [ROOT]


@pytest.fixture(scope="module")
def img():
    import mouse_build as sb, selections, native_check as nc
    on, opts = selections.SELECTIONS["a"]
    N = sb.moved(on, opts, irq_level=4, clock=128, motion={n for g in sb.MOTION_GROUPS.values() for n in g} - {"motion_cb"})
    m = nc.M(N, N.A)
    from unicorn import UC_HOOK_MEM_READ
    m.uc.hook_add(UC_HOOK_MEM_READ, lambda uc, acc, a, size, v, _: uc.mem_write(0xE000ED28, bytes(4)), begin=0xE000ED28, end=0xE000ED2B)
    return N, m                                            # (CFSR is write-1-to-clear: a read after the clear sees no bus error)


def run(N, m, addr, n=3, mem=()):
    pk = bytes([0, 0, 0, 13, 1, 0x96, 1, 0x44, n]) + struct.pack("<I", addr) + bytes(51)
    cfsr = [(0xE000ED28, bytes(4)), (0xE000ED14, bytes(4))]       # (the harness does not model the fault status: zero, as after the clear)
    X = m.run(N.cf[0x0E06EE3C], 0, [], [(0x23009CE4, pk)] + cfsr + list(mem))
    return X, X["ram"][0x9CE4:0x9CE4 + 24]


def test_peek_reads_ram(img):
    N, m = img
    X, r = run(N, m, 0x2302B000, 3, [(0x2302B000, struct.pack("<3I", 0x11223344, 0xA5A5A5A5, 0xDEADBEEF))])
    assert not X["fault"], X["fault"]
    assert r[3] == 16 and r[6] == 0x44 and r[7] == 0
    assert struct.unpack_from("<3I", r, 8) == (0x11223344, 0xA5A5A5A5, 0xDEADBEEF)
    assert r[20] | r[21] << 8 == 0xB000


def test_peek_count_and_alignment(img):
    N, m = img
    X, r = run(N, m, 0x2302B002, 1, [(0x2302B000, struct.pack("<2I", 0x01020304, 0x05060708))])
    assert not X["fault"] and r[7] == 0 and struct.unpack_from("<3I", r, 8) == (0x01020304, 0, 0)


def test_peek_refuses_the_secure_firmware(img):
    N, m = img
    X, r = run(N, m, 0x0E010000, 2)
    assert not X["fault"] and r[7] & 0x80 and struct.unpack_from("<2I", r, 8) == (0, 0)
    writes = [x for x in X["log"] if x[0] == "w" and not (0xE000E000 <= x[1] < 0xE000F000) and not (0x23000000 <= x[1] < 0x23040000)]
    assert writes == []                                    # (nothing but the reply and the fault-probe registers written)
