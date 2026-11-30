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


def test_synthetic_motion_command_and_decode(img):
    """'Y' arms it (amplitude, reads / 64); the decode then writes the octagon's counts and the motion flag into the sample, counts down,
    and stops by itself; amplitude 0 stops it at once."""
    import relink_boot
    N, m = img
    y = relink_boot.sym(N); D = N.ramdelta
    left, amp = y["syn_left"] - D, y["syn_amp"] - D
    pk = bytes([0, 0, 0, 13, 1, 0x96, 1, 0x59, 3, 2, 0]) + bytes(53)
    X = m.run(N.cf[0x0E06EE3C], 0, [], [(0x23009CE4, pk), (left, bytes(4)), (amp, bytes(1))])
    r = X["ram"][0x9CE4:0x9CE4 + 24]
    assert not X["fault"] and r[6] == 0x59 and struct.unpack_from("<I", r, 7)[0] == 128
    assert struct.unpack_from("<I", X["ram"], left - 0x23000000)[0] == 128 and X["ram"][amp - 0x23000000] == 3
    dec = y["paw_decode"] & ~1
    burst = bytes([0x00, 0x00, 0, 0, 0, 0])                # (the sensor: no motion)
    X = m.run(dec, 0, [0x2301F000, 6], [(0x2301F000, burst), (left, struct.pack("<I", 5)), (amp, bytes([3])), (0x2300BD2D, b"\1")])
    assert not X["fault"]
    smp = X["ram"][0xA966:0xA966 + 6]
    assert smp[0] == 1 and struct.unpack_from("<hh", smp, 2) == (3, 0) and struct.unpack_from("<I", X["ram"], left - 0x23000000)[0] == 4
    X = m.run(dec, 0, [0x2301F000, 6], [(0x2301F000, burst), (left, bytes(4)), (amp, bytes([3])), (0x2300BD2D, b"\1")])
    smp = X["ram"][0xA966:0xA966 + 6]
    assert smp[0] == 0 and struct.unpack_from("<hh", smp, 2) == (0, 0)   # (off: the sensor's own counts)
    pk = bytes([0, 0, 0, 13, 1, 0x96, 1, 0x59, 0, 2, 0]) + bytes(53)
    X = m.run(N.cf[0x0E06EE3C], 0, [], [(0x23009CE4, pk), (left, struct.pack("<I", 999)), (amp, bytes([3]))])
    assert struct.unpack_from("<I", X["ram"], left - 0x23000000)[0] == 0


def test_link_mode_forces_usb_absent(img):
    """fw/mouse/linkmode.c: with the request set, the wrapper on 0x0E06E4C0 passes 'USB absent' (0) on; without it the real value;
    'L' sets the request and posts at once."""
    import relink_boot
    from unicorn import UC_HOOK_CODE
    N, m = img
    y = relink_boot.sym(N)
    o = y["orig_0e06e4c0"] & ~1; seen = []
    def at(uc, a, z, _):
        seen.append(uc.reg_read(m.C.UC_ARM_REG_R0)); uc.reg_write(m.C.UC_ARM_REG_PC, uc.reg_read(m.C.UC_ARM_REG_LR) | 1)
    h = m.uc.hook_add(UC_HOOK_CODE, at, begin=o, end=o)
    on = [(0x2302FF00, struct.pack("<2I", 0x4C4D4F44, 1))]
    X = m.run(y["lm_post2"] & ~1, 0, [1, 0, 0, 0], on); assert not X["fault"] and seen[-1] == 0
    X = m.run(y["lm_post2"] & ~1, 0, [1, 0, 0, 0], [(0x2302FF00, struct.pack("<2I", 0x4C4D4F44, 0))]); assert seen[-1] == 1
    X = m.run(y["lm_post2"] & ~1, 0, [1, 0, 0, 0], [(0x2302FF00, struct.pack("<2I", 0x12345678, 1))]); assert seen[-1] == 1   # (no magic: off)
    pk = bytes([0, 0, 0, 13, 1, 0x96, 1, 0x4C, 1]) + bytes(55)
    X = m.run(N.cf[0x0E06EE3C], 0, [], [(0x23009CE4, pk), (0x2302FF00, struct.pack("<3I", 0, 0, 1))])
    r = X["ram"][0x9CE4:0x9CE4 + 24]
    assert not X["fault"] and r[6] == 0x4C and r[7] == 1 and r[8] == 1 and seen[-1] == 0
    assert struct.unpack("<2I", bytes(m.uc.mem_read(0x2302FF00, 8))) == (0x4C4D4F44, 1)   # (fixed RAM: read where it is, the harness's view moves RAM)
    m.uc.hook_del(h)
