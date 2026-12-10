"""The store (fw/common/store.c, plan/54) built natively and cut off at every MRAM word it writes.

Each scenario: a persisted state (a batch of sets / deletes written whole), then a second batch with the power cut at write k, for every k
the batch takes; RAM is lost, MRAM kept, the store loaded again. Properties (plan/53 R8):
  * nothing lost, nothing invented: every key holds its value from the persisted state or one set in the cut batch (deleted: absent
    either way), never anything else;
  * an independent reader of the format (below, in Python) finds the same contents as the C engine;
  * after the reload the store keeps working: the batch set again and written whole reads back exactly.
Scenarios are seeded and small areas force compactions (and the erase of the old area) inside the cut batches."""
import ctypes, os, random, shutil, struct, subprocess, tempfile, zlib
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ZIG = os.path.join(ROOT, ".tools", "ziglang", "ziglang", "zig")
AREA, KEYS, VMAX = 1024, 24, 32
pytestmark = pytest.mark.skipif(not os.path.exists(ZIG), reason="no zig (the native build of the store)")
HOOK = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint8))


@pytest.fixture(scope="module")
def lib():
    d = tempfile.mkdtemp(prefix="store_")
    so = os.path.join(d, "libstore.so")
    subprocess.run([ZIG, "cc", "-shared", "-fPIC", "-O1", "-DST_HOST", f"-DST_AREA={AREA}", f"-DST_KEYS={KEYS}", "-Wall", "-Werror",
                    os.path.join(ROOT, "fw", "common", "store.c"), "-o", so], check=True, capture_output=True)
    L = ctypes.CDLL(so)
    L.st_get.argtypes = [ctypes.c_uint16, ctypes.c_void_p, ctypes.c_uint32]
    L.st_set.argtypes = [ctypes.c_uint16, ctypes.c_char_p, ctypes.c_uint32]
    L.st_del.argtypes = [ctypes.c_uint16]
    yield L
    shutil.rmtree(d, ignore_errors=True)


class Store:
    def __init__(self, L, region):
        self.L, self.region = L, region
        self.buf = (ctypes.c_uint8 * len(region)).from_buffer(region)
        ctypes.c_void_p.in_dll(L, "st_region").value = ctypes.addressof(self.buf)
        self.cut, self.n, self.dead = None, 0, False
        self._hook = HOOK(self.hook)
        ctypes.c_void_p.in_dll(L, "st_hook").value = ctypes.cast(self._hook, ctypes.c_void_p).value

    def hook(self, off, w):
        if self.cut is not None and self.n >= self.cut:
            self.dead = True
            return 1                                       # (the power is gone: this word not written)
        self.n += 1
        return 0

    def boot(self):
        self.dead = False
        self.L.st_reset_ram(); self.L.st_load()

    def drain(self, limit=200000):
        for _ in range(limit):
            if not self.L.st_work() or self.dead:
                return
        raise AssertionError("the writer never went idle")

    def get(self, k):
        b = (ctypes.c_uint8 * VMAX)()
        n = self.L.st_get(k, b, VMAX)
        return None if n < 0 else bytes(b[:n])

    def apply(self, ops, steps=None):
        """the ops; `steps` (one per op): writer steps run after each op (the writer interleaved with the sets, as a thread is)"""
        for i, op in enumerate(ops):
            if op[0] == "set":
                assert self.L.st_set(op[1], op[2], len(op[2])) == 0
            else:
                self.L.st_del(op[1])
            for _ in range(steps[i] if steps else 0):
                if self.dead or not self.L.st_work():
                    break

    def stats(self):
        o = (ctypes.c_uint32 * 11)(); self.L.st_stats(o); return list(o)


def reader(region):
    """the format read independently of the C: the valid area with the higher generation, its records in order"""
    def hdr(a):
        o = a * AREA
        if region[o:o + 4] != b"KST1": return None
        if zlib.crc32(bytes(region[o:o + 8])) != struct.unpack_from("<I", region, o + 8)[0]: return None
        return struct.unpack_from("<I", region, o + 4)[0]
    g = [hdr(0), hdr(1)]
    if g[0] is None and g[1] is None: return {}
    act = 0 if g[1] is None or (g[0] is not None and g[0] > g[1]) else 1
    out, off, end = {}, act * AREA + 16, act * AREA + AREA
    while off < end:
        b = bytes(region[off:off + 48])
        if b[0] != 0xA5 or b[3] > VMAX: break
        ln = b[3]; n = 1 if ln <= 4 else 1 + (ln - 4 + 15) // 16
        if off + 16 * n > end: break
        rec = bytes(region[off:off + 16 * n])
        val = rec[12:12 + min(ln, 4)] + rec[16:16 + max(0, ln - 4)]
        if zlib.crc32(rec[:8] + val) != struct.unpack_from("<I", rec, 8)[0]: break
        k = rec[1] | rec[2] << 8
        if ln == 0: out.pop(k, None)
        else: out[k] = val
        off += 16 * n
    return out


def scenario(seed, nops=40):
    r = random.Random(seed)
    keys = [r.randrange(1, 60000) for _ in range(12)]
    def ops():
        o = []
        for _ in range(nops):
            k = r.choice(keys)
            if r.random() < 0.15: o.append(("del", k))
            else: o.append(("set", k, r.randbytes(r.choice([1, 2, 4, 5, 8, 16, 20, 21, 32]))))
        return o
    return ops(), ops()


def model(ops, start):
    s = dict(start)
    hist = {k: {v} for k, v in s.items()}
    for op in ops:
        if op[0] == "set": s[op[1]] = op[2]; hist.setdefault(op[1], set()).add(op[2])
        else: s.pop(op[1], None); hist.setdefault(op[1], set()).add(None)
    return s, hist


@pytest.mark.parametrize("seed", range(25))
def test_power_cut_at_every_word(lib, seed):
    first, second = scenario(seed)
    region = bytearray(b"\xFF" * (2 * AREA))
    st = Store(lib, region); st.boot()
    st.apply(first); st.drain()
    persisted = model(first, {})[0]
    assert {k: st.get(k) for k in persisted} == persisted
    base = bytes(region)
    steps = [random.Random(seed * 7 + i).choice([0, 1, 3, 8, 40]) for i in range(len(second))]
    st.cut = None; st.n = 0
    st.boot(); st.apply(second, steps); st.drain()
    total = st.n
    assert total > 0
    final, hist = model(second, persisted)
    compactions = 0
    for cut in range(total + 1):
        region[:] = base
        st.boot()                                          # (the persisted state loaded, then the batch)
        st.cut, st.n = cut, 0
        st.apply(second, steps); st.drain()
        compactions = max(compactions, st.stats()[2])
        st.cut = None
        st.boot()                                          # (power back: RAM gone)
        ind = reader(region)
        for k in set(persisted) | set(final) | set(hist):
            got = st.get(k)
            ok = {persisted.get(k)} | hist.get(k, set())
            assert got in ok, f"seed {seed} cut {cut}/{total}: key {k} = {got!r}, allowed {ok!r}"
            assert ind.get(k) == got, f"seed {seed} cut {cut}: the C reads {got!r}, the independent reader {ind.get(k)!r}"
        st.apply(second); st.drain()                       # (it keeps working: the batch again, written whole)
        st.boot()
        assert {k: st.get(k) for k in final} == final and all(st.get(k) is None for k in hist if k not in final), f"seed {seed} cut {cut}"
    assert compactions >= 1, "the scenario never compacted: not testing compaction"


def test_fresh_and_foreign_regions(lib):
    region = bytearray(b"\xFF" * (2 * AREA))                # (erased: formatted, then it keeps values)
    st = Store(lib, region); st.boot()
    assert st.get(1) is None
    st.L.st_set(1, b"abc", 3); st.drain(); st.boot()
    assert st.get(1) == b"abc"
    foreign = random.Random(3).randbytes(2 * AREA)          # (someone else's data, no store header: never written over)
    region = bytearray(foreign)
    st = Store(lib, region); st.boot()
    assert st.stats()[9] == 1
    st.L.st_set(1, b"abc", 3)
    assert st.get(1) == b"abc"                              # (works from RAM)
    st.drain()
    assert bytes(region) == foreign                         # (not one byte written)


def test_set_is_ram_first_and_coalesces(lib):
    region = bytearray(b"\xFF" * (2 * AREA))
    st = Store(lib, region); st.boot(); st.drain()
    n0 = st.n
    for i in range(100):
        st.L.st_set(7, bytes([i]), 1)
        assert st.get(7) == bytes([i])                     # (seen at once, before anything is written)
    assert st.n == n0                                      # (nothing written by the sets themselves)
    st.drain()
    assert st.n - n0 == 1                                  # (100 sets of one key: one record)
    st.L.st_set(7, bytes([99]), 1); st.drain()
    assert st.n - n0 == 1                                  # (an unchanged value: nothing)


def test_half_erased_area_is_not_resurrected(lib):
    """the power cut while the old area is being erased after a compaction, then enough writes to compact into that half-erased area: no
    record from its earlier life may come back (the destination is erased before the copy, its header first). One-word records, so every
    word left from the earlier life starts a record that parses"""
    r = random.Random(11)
    keys = list(range(100, 112))
    for cutfrac in (0.05, 0.3, 0.6, 0.9):
        region = bytearray(b"\xFF" * (2 * AREA))
        st = Store(lib, region); st.boot()
        truth = {}
        for i in range(60):                                # (old values: many records, compactions)
            k = r.choice(keys); v = r.randbytes(r.choice([1, 2, 4])); st.L.st_set(k, v, len(v)); truth[k] = v
            for _ in range(5): st.L.st_work()
        st.drain()
        while True:                                        # (fill up to a compaction, then cut inside the old area's erase)
            k = r.choice(keys); v = r.randbytes(4); st.L.st_set(k, v, len(v)); truth[k] = v
            n0, hit = st.stats()[2], False
            for _ in range(400):                           # (one step at a time: stop at the switch, before the old area's erase)
                if not st.L.st_work(): break
                if st.stats()[2] > n0: hit = True; break
            if hit: break
        n_before = st.n
        st.cut, st.n = int((AREA // 16) * cutfrac), 0       # (some of the old area's 64 words erased)
        st.drain()
        st.cut = None; st.boot()
        for k, v in truth.items():
            assert st.get(k) in (v,), (cutfrac, k)
        for i in range(80):                                # (new values: compactions into the half-erased area)
            k = r.choice(keys); v = r.randbytes(r.choice([1, 2, 4])); st.L.st_set(k, v, len(v)); truth[k] = v
            for _ in range(5): st.L.st_work()
        st.drain(); st.boot()
        assert {k: st.get(k) for k in truth} == truth, cutfrac
        assert reader(region) == truth
