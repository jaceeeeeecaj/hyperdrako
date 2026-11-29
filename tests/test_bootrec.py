"""The boot recorder (plan/32, fw/mouse/bootrec.c): the start clears and starts it, the wrappers record and hand on, the first motion opens the window
and the window closes it, the command reports and pages; work/boot_rec.py decodes what it holds."""
import os, struct, sys
import pytest
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, d) for d in ("src", "out", "work")] + [ROOT]
BR, ON, DONE, RING = 0x2302C800, 0x42520001, 0x42520002, 0x2302C800 + 0x280


@pytest.fixture(scope="module")
def img():
    os.environ["KO1_BOOTREC_EMULATOR_ONLY"] = "1"
    import mouse_build as sb, selections, native_check as nc, relink_boot
    on, opts = selections.SELECTIONS["a"]
    N = sb.moved(on, opts, irq_level=4, clock=128, motion={n for g in sb.MOTION_GROUPS.values() for n in g} - {"motion_cb"}, trace=True)
    return N, relink_boot.sym(N), nc.M(N, N.A)


def hdr(X):
    o = BR - 0x23000000; return struct.unpack_from("<4I", X["ram"], o)


def ring(X, n):
    o = RING - 0x23000000; return [struct.unpack_from("<II", X["ram"], o + 8 * k) for k in range(n)]


def live(head=0, t_motion=0, cap=b""):
    return [(BR, struct.pack("<4I4I", ON, head, t_motion, 0, 0, 0, 0, 1) + cap.ljust(64, b"\0"))]


def ret_at(m, a):
    """a hook: the function at `a` returns at once (stock's start-up touches peripherals the harness does not map)"""
    from unicorn import UC_HOOK_CODE
    hit = []
    def f(uc, pc, z, _):
        hit.append(pc); uc.reg_write(m.C.UC_ARM_REG_PC, uc.reg_read(m.C.UC_ARM_REG_LR) | 1)
    return m.uc.hook_add(UC_HOOK_CODE, f, begin=a, end=a), hit


def test_start_clears_starts_and_snapshots(img):
    N, y, m = img
    h, hit = ret_at(m, y["orig_0e073f94"] & ~1)
    X = m.run(y["brw_early"] & ~1, 0, [], [(BR, struct.pack("<4I", DONE, 999, 5, 7)), (0x2302A000, struct.pack("<I", 0x54520001))]); m.uc.hook_del(h)
    assert not X["fault"] and hit                                              # (and stock's hook called)
    st, head, tm, drop = hdr(X)
    assert st == ON and tm == 0 and drop == 0 and head >= 36                    # (BOOT, a snapshot header, the 34 local registers, the set links)
    assert struct.unpack_from("<I", X["ram"], 0x2302A000 - 0x23000000)[0] == 0    # (a stale trace stopped)
    r = ring(X, head); ids = [b & 0xFF for _, b in r]
    assert ids[0] == 0x40 and ids[1] == 0x4C and set(ids[2:]) == {0x4D}
    assert [b >> 8 for _, b in r[2:2 + 34]] == list(range(15)) + list(range(15, 33)) + [51]   # (the first snapshot: every local item once, in order;
                                                                                         #  TIMER130 / 131 (items 33..50) not at reset)
    assert any(x[:2] == ("w", 0x5302A000) for x in X["log"])                   # (TIMER022 started)


def test_wrappers_record_and_hand_on(img):
    N, y, m = img
    from unicorn import UC_HOOK_CODE
    for name, orig, args, kind in (("brw_prio", "orig_0e073814", (40, 0, 1), 0x41), ("brw_en", "orig_0e0737d0", (44,), 0x42), ("brw_dis", "orig_0e0737ec", (418,), 0x43)):
        called = []; o = y[orig] & ~1
        h = m.uc.hook_add(UC_HOOK_CODE, lambda uc, a, z, _: called.append(a), begin=o, end=o)
        X = m.run(y[name] & ~1, 0, list(args), live()); m.uc.hook_del(h)
        assert not X["fault"] and called, name
        st, head, *_ = hdr(X); r = ring(X, head)
        assert head == 2 and r[0][1] & 0xFF == kind and r[1][1] & 0xFF == 0x44, name
        a = r[0][1] >> 8
        assert a & 0x1FF == args[0]
        if kind == 0x41: assert (a >> 9) & 0xFF == 0 and a >> 17 == 1
    X = m.run(y["brw_prio"] & ~1, 0, [40, 0, 1], live(cap=bytes([0] * 33) + bytes([64])))   # (capped: nothing, still handed on)
    assert not X["fault"] and hdr(X)[1] == 0


def test_thread_create_records_entry_priority_delay(img):
    N, y, m = img
    from unicorn import UC_HOOK_CODE
    o = y["orig_0e07b870"] & ~1; seen = {}
    def at(uc, a, z, _):
        sp = uc.reg_read(m.C.UC_ARM_REG_SP); seen["stack"] = struct.unpack("<8I", uc.mem_read(sp, 32)); seen["r3"] = uc.reg_read(m.C.UC_ARM_REG_R3)
        uc.emu_stop()
    h = m.uc.hook_add(UC_HOOK_CODE, at, begin=o, end=o)
    import stockdiff as sd
    stk = struct.pack("<8I", 0x11, 0x22, 0x33, (-14) & 0xFFFFFFFF, 0, 0, 3125, 0)   # p1 p2 p3 prio options (pad) delay
    X = m.run(y["brw_tnew"] & ~1, 0, [0x230074C0, 0x23013D40, 0x400, 0x0E0702C5], live() + [(sd.SP, stk)]); m.uc.hook_del(h)
    assert seen and seen["r3"] == 0x0E0702C5 and seen["stack"] == struct.unpack("<8I", stk)   # (handed on unchanged, stack arguments included)
    st, head, *_ = hdr(X); r = ring(X, head)
    assert [b & 0xFF for _, b in r] == [0x45, 0x46] and r[0][1] >> 8 == 0x0E0702C5 & 0xFFFFFF and r[1][1] >> 8 == (0xF2 | 3125 << 8)


def test_motion_opens_and_closes_the_window(img):
    N, y, m = img
    e = y["br_tr"] & ~1
    X = m.run(e, 0, [21, 0], live())                                           # (counts 0: not motion; recorded, capped)
    assert hdr(X)[1] == 1 and hdr(X)[2] == 0
    X = m.run(e, 0, [21, 7], live())
    st, head, tm, _ = hdr(X); r = ring(X, head)
    assert tm and r[0][1] == 0x4E | 7 << 8 and r[1][1] == 21 | 7 << 8 and r[2][1] & 0xFF == 0x4C and (r[2][1] >> 8) & 0xFF == 3
    X = m.run(e, 0, [2, 0], live(t_motion=1, head=0))                          # (in the window a burst is left out ... unless the window is over:
    st, head, *_ = hdr(X)                                                      #  TIMER022 reads as the harness seeds it, so either way no burst record)
    assert all(b & 0xFF != 2 for _, b in ring(X, head))


def test_command_status_page_and_reader(img):
    N, y, m = img
    e = N.cf[0x0E06EE3C]
    def run(op, a=0, b=0, mem=()):
        pk = bytes([0, 0, 0, 11, 1, 0x96, 1, 0x42, op, a, b]) + bytes(53)
        X = m.run(e, 0, [], [(0x23009CE4, pk)] + list(mem)); return X, X["ram"][0x9CE4:0x9CE4 + 24]
    recs = struct.pack("<8I", 1000, 0x40, 1000 + 32 * 10, 0x41 | (40 | 0 << 9 | 1 << 17) << 8, 0, 0x44 | (0x0E071E61 & 0xFFFFFF) << 8, 1000 + 32 * 50, 0x4E | 9 << 8)
    mem = live(head=4, t_motion=0x123400) + [(RING, recs)]
    X, r = run(0, mem=mem)
    assert not X["fault"] and r[3] == 16 and r[6] == 0x42 and r[7] == 0 and r[8] == 1 and r[9] | r[10] << 8 == 4 and r[15] == 24 and r[16] == 1
    assert (r[17] | r[18] << 8 | r[19] << 16) << 8 == 0x123400
    X, r = run(2, 1, 0, mem)
    assert r[7] == 0x81 and bytes(r[8:22]) == recs[14:28]
    import boot_rec as br
    ev = br.decode([struct.unpack_from("<II", recs, 8 * k) for k in range(4)])
    assert [e["kind"] for e in ev] == ["boot", "prio", "motion"] and ev[1]["t"] == 10.0 and "level 0" in br.label(ev[1]) and ev[1]["from"] == 0x0E071E61 & 0xFFFFFF
