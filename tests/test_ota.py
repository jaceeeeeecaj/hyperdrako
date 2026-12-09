"""plan/47: the update over the air (fw/mouse/ota.c) in the emulator, through the settings command (GET 0x96 'O'): BEGIN / DATA into the
bootloader's second slot only, CRC, VERIFY (CRC and vector table), INSTALL refused until verified, and the RAM copier: SEC -> PRI exactly
the staged bytes, the watchdog's NMI off, the MPU off, then SYSRESETREQ; nothing past the image written."""
import os, random, struct, sys, zlib
import pytest
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, d) for d in ("src", "out", "work")] + [ROOT]
PRI, SEC = 0x0E067000, 0x0E106000


@pytest.fixture(scope="module")
def img():
    import mouse_build as sb, selections, native_check as nc
    on, opts = selections.SELECTIONS["a"]
    N = sb.moved(on, opts, irq_level=4, clock=128, motion={n for g in sb.MOTION_GROUPS.values() for n in g} - {"motion_cb"}, ota=True)
    return N, nc


def fresh(img):
    N, nc = img
    return N, nc.M(N, N.A)


def req(op, body=b"", length=13):
    pk = bytes([0, 0, 0, length, 1, 0x96, 1, 0x4F, op]) + body
    return pk + bytes(64 - len(pk))


def run(N, m, pk, mem=(), steps=None):
    X = m.run(N.cf[0x0E06EE3C], 0, [], [(0x23009CE4, pk)] + list(mem))
    return X, X["ram"][0x9CE4:0x9CE4 + 24]


def image(n=64, seed=1):
    r = random.Random(seed)
    b = bytearray(r.randbytes(n))
    struct.pack_into("<II", b, 0, 0x23019840, PRI + 0x7BFD)    # (a plausible vector table: the stack in RAM, the reset vector in PRI, Thumb)
    return bytes(b)


def test_status_and_begin_rules(img):
    N, m = fresh(img)
    X, r = run(N, m, req(0))
    assert not X["fault"], X["fault"]
    assert r[3] == 16 and r[6] == 0x4F and r[7] == 0 and r[8] == 0 and r[9] == 0 and r[18] == 1
    for bad in (0, 33, 0x9F000 + 32):
        X, r = run(N, m, req(1, struct.pack("<II", bad, 0)))
        assert not X["fault"] and r[7] == 1, bad
    X, r = run(N, m, req(2, struct.pack("<I", 0) + bytes(32), 40))
    assert not X["fault"] and r[7] == 1                    # (DATA before BEGIN: refused)
    X, r = run(N, m, req(5, struct.pack("<I", 0)))
    assert not X["fault"] and r[7] in (1, 6)               # (INSTALL with nothing begun: refused)


class Seq:
    """Runs requests one after another, carrying our C's RAM (ota_size / ota_crc / ota_state) and the MRAM from run to run."""
    def __init__(self, N, m):
        import relink_boot
        self.N, self.m = N, m
        y = relink_boot.sym(N)
        self.vars = [(y[k], 4) for k in ("ota_size", "ota_crc", "ota_state")]
        self.state = {a: bytes(4) for a, _ in self.vars}

    def __call__(self, pk):
        mem = [(a, v) for a, v in self.state.items()]
        X = self.m.run(self.N.cf[0x0E06EE3C], 0, [], [(0x23009CE4, pk)] + mem)
        raw = bytes(self.m.uc.mem_read(0x23000000, 0x40000))
        for a, n in self.vars:
            self.state[a] = raw[a - 0x23000000:a - 0x23000000 + n]
        return X, X["ram"][0x9CE4:0x9CE4 + 24]

    def mram(self, a, n):
        return bytes(self.m.uc.mem_read(a, n))


def test_stage_verify_install(img):
    N, m = fresh(img)
    s = Seq(N, m)
    data = image(96)
    crc = zlib.crc32(data)
    old_pri = s.mram(PRI, 256)
    m.uc.mem_write(SEC, b"\xFF" * 256)
    X, r = s(req(1, struct.pack("<II", len(data), crc)))
    assert not X["fault"] and r[7] == 0
    for off in range(0, len(data), 32):
        X, r = s(req(2, struct.pack("<I", off) + data[off:off + 32], 40))
        assert not X["fault"], X["fault"]
        assert r[7] == 0 and struct.unpack_from("<I", r, 9)[0] == off and r[13] == 1
    assert s.mram(SEC, len(data)) == data and s.mram(SEC + len(data), 32) == b"\xFF" * 32
    assert s.mram(PRI, 256) == old_pri                     # (staging never touches the running image)
    X, r = s(req(2, struct.pack("<I", 32) + data[32:64], 40))
    assert r[7] == 0 and r[13] == 0                        # (the same bytes again: nothing written)
    X, r = s(req(2, struct.pack("<I", 96) + bytes(32), 40))
    assert r[7] == 2                                       # (past the size: refused)
    X, r = s(req(3, bytes([0]) + struct.pack("<II", 0, len(data))))
    assert r[7] == 0 and struct.unpack_from("<I", r, 9)[0] == crc
    X, r = s(req(5, struct.pack("<I", crc)))
    assert r[7] == 1                                       # (INSTALL before VERIFY: refused)
    X, r = s(req(4))
    assert not X["fault"] and r[7] == 0 and struct.unpack_from("<I", r, 9)[0] == crc
    X, r = s(req(5, struct.pack("<I", crc ^ 1)))
    assert r[7] == 6                                       # (a CRC that is not the one begun: refused)
    assert s.mram(PRI, 256) == old_pri
    # INSTALL: the copier runs from RAM and resets; the emulator ends in its last loop (no return)
    X, r = s(req(5, struct.pack("<I", crc)))
    w = [x for x in X["log"] if x[0] == "w"]
    assert s.mram(PRI, len(data)) == data                  # (the staged bytes, exactly)
    assert s.mram(PRI + len(data), 256 - len(data)) == old_pri[len(data):]    # (nothing past the image)
    assert any(x[1] == 0x53013328 for x in w)              # (the watchdog's NMI off)
    scb = lambda a: struct.unpack("<I", bytes(m.uc.mem_read(a, 4)))[0]   # (the core's own registers: memory to the emulator, not logged)
    assert scb(0xE000ED94) == 0                            # (the MPU off: the copier runs from SRAM)
    assert scb(0xE000ED0C) == 0x05FA0004                   # (SYSRESETREQ)
    assert X["fault"] == "no return"                       # (it stays in its last loop until the reset)


def test_verify_rejects_bad_crc_and_vectors(img):
    N, m = fresh(img)
    s = Seq(N, m)
    data = bytearray(image(64, 2))
    X, r = s(req(1, struct.pack("<II", 64, zlib.crc32(bytes(data)) ^ 0x10)))
    for off in (0, 32):
        s(req(2, struct.pack("<I", off) + bytes(data[off:off + 32]), 40))
    X, r = s(req(4))
    assert r[7] == 4
    struct.pack_into("<I", data, 0, 0x12345678)            # (a stack outside the core's RAM)
    s(req(1, struct.pack("<II", 64, zlib.crc32(bytes(data)))))
    s(req(2, struct.pack("<I", 0) + bytes(data[:32]), 40))
    X, r = s(req(4))
    assert r[7] == 5
    X, r = s(req(5, struct.pack("<I", zlib.crc32(bytes(data)))))
    assert r[7] == 1


def test_copier_alone_large_copy_feeds_the_watchdog(img):
    """The copier by itself on 40 KB (the emulator's MRAM ends at 0x0E110000): every byte copied, the watchdog's eight reload requests every
    1 KB, SYSRESETREQ at the end; the copy runs from a RAM address unlike its own (position independent)."""
    import relink_boot
    from unicorn import UC_HOOK_MEM_WRITE, arm_const as C
    N, m = fresh(img)
    y = relink_boot.sym(N)
    lo, hi = y["ota_cp"] & ~1, y["ota_cp_end"] & ~1
    blob = bytes(N.buf[lo - N.base:hi - N.base])
    uc, at, n = m.uc, 0x2301C100, 0x9C00                    # (SEC .. 0x0E10FC00, inside the emulator's MRAM)
    src = random.Random(5).randbytes(n)
    uc.mem_write(SEC, src)
    uc.mem_write(at, blob)
    rr = []
    uc.hook_add(UC_HOOK_MEM_WRITE, lambda u, acc, a, size, v, _: rr.append((a, v)), begin=0x53013600, end=0x5301361F)
    for r_, v in ((C.UC_ARM_REG_R0, PRI), (C.UC_ARM_REG_R1, SEC), (C.UC_ARM_REG_R2, n)):
        uc.reg_write(r_, v)
    import collections
    m.done, m.entry, m.steps, m.seen, m.log, m.cnt, m.seed = False, at, 0, set(), [], collections.Counter(), 0   # (the harness's code hook's state)
    try:
        uc.emu_start(at | 1, 0, count=20 * n)
    except Exception as e:  # noqa: BLE001
        pytest.fail(f"copier fault: {e} at {uc.reg_read(C.UC_ARM_REG_PC):#x}")
    assert bytes(uc.mem_read(PRI, n)) == src
    assert len(rr) == 8 * (n // 1024) and {a for a, _ in rr} == set(range(0x53013600, 0x53013620, 4)) and {v for _, v in rr} == {0x6E524635}
    assert struct.unpack("<I", bytes(uc.mem_read(0xE000ED0C, 4)))[0] == 0x05FA0004
    assert at <= uc.reg_read(C.UC_ARM_REG_PC) < at + len(blob)    # (in its last loop)
