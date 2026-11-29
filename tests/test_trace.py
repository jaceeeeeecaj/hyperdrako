"""The hot-path trace (plan/27): the points record their events and change nothing else; the command arms, reports and pages; the reader's analysis."""
import os, struct, sys
import pytest
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, d) for d in ("src", "out", "work")] + [ROOT]
BASE, ON = 0x2302A000, 0x54520001


@pytest.mark.parametrize("motion", ["ours", "stock"])
def test_trace_points_record_and_change_nothing(motion):
    import trace_check
    assert trace_check.check(15, True, motion=None if motion == "ours" else False) == []


def test_trace_command():
    import mouse_build as sb, selections, native_check as nc
    on, opts = selections.SELECTIONS["a"]
    N = sb.moved(on, opts, irq_level=4, clock=128, motion={n for g in sb.MOTION_GROUPS.values() for n in g} - {"motion_cb"}, trace=True)
    m = nc.M(N, N.A); e = N.cf[0x0E06EE3C]
    def run(op, a=0, b=0, mem=()):
        pk = bytes([0, 0, 0, 11, 1, 0x96, 1, 0x54, op, a, b]) + bytes(53)
        X = m.run(e, 0, [], [(0x23009CE4, pk)] + list(mem)); return X, X["ram"][0x9CE4:0x9CE4 + 24]
    X, r = run(1)
    assert not X["fault"] and r[3] == 16 and r[6] == 0x54 and r[7] == 1 and r[8] == 1 and r[9] == 8 and r[10] == 0 and r[15] == 16 and r[16] == 3
    ch = r[17] - 1                                                                 # (the onset probe: a channel from stock's allocator, armed on P0.09's falling edge)
    G = 0x5F934000; w = {x[1]: x[3] for x in X["log"] if x[0] == "w"}
    assert 0 <= ch < 8 and w.get(G + 0x510 + 4 * ch) == 0x00020091 and w.get(G + 0x100 + 4 * ch) == 0 and w.get(G + 0x354) == 1 << ch
    assert struct.unpack_from("<II", X["ram"], BASE - 0x23000000) == (ON, 8)          # (armed, with the 8 calibration points)
    assert [X["ram"][BASE - 0x23000000 + 16 + 8 * k + 4] for k in range(8)] == [13] * 8
    assert any(x[:2] == ("w", 0x5302A000) for x in X["log"])                     # (TIMER022 started)
    ring = bytes(range(256)) * 4
    X, r = run(2, 3, 0, [(BASE, struct.pack("<II", 0x54520002, 40) + bytes(8) + ring)])
    assert r[6] == 0x54 and r[7] == 0x83 and bytes(r[8:22]) == ring[42:56]
    X, r = run(0, mem=[(BASE, struct.pack("<II", 0x12345678, 999))])
    assert r[8] == 0 and r[9] == r[10] == 0                                       # (uninitialised RAM: off)


def test_reader_analysis():
    import mouse_trace as mt
    ev, t = [], 0
    for k in range(50):                                    # (synthetic: a read every 125 us, the slot 30 us after it, at 32 MHz)
        for d, i, a in ((0, 1, 0), (64, 2, 6), (480, 3, 0), (520, 4, 0xB7), (560, 5, 0x80), (600, 7, 0x12), (900, 6, 0), (960, 9, 0), (1000, 8, 0x12), (1040, 10, 1)):
            ev.append((t + d, i, a))
        t += 4000
    r = mt.analyse(ev, 32.0)["stages"]
    med = lambda k: sorted(r[k])[len(r[k]) // 2]
    assert abs(med("read period") - 125) < .01 and abs(med("burst->spi_end") - 13) < .01 and abs(med("q_put->q_get (motion queue wait)") - 12.5) < .01


def test_onset_probe_records_the_edge_and_hands_on():
    """vector 105 (on_gpiote, fw/motion/onset.c): our channel's event -> TR_ONSET, the event cleared, stock's handler called; another channel's event: only the call."""
    import mouse_build as sb, selections, native_check as nc, relink_boot
    on, opts = selections.SELECTIONS["a"]
    N = sb.moved(on, opts, irq_level=4, clock=128, motion={n for g in sb.MOTION_GROUPS.values() for n in g} - {"motion_cb"}, trace=True)
    y = relink_boot.sym(N); m = nc.M(N, N.A); G = 0x5F934000
    D = N.ramdelta                                         # (the harness takes stock's RAM addresses and moves them itself: ours given back by D)
    ch_at = y["on_ch"] - D; e = y["on_gpiote"] & ~1; orig = y["orig_0e078c58"] & ~1
    from unicorn import UC_HOOK_CODE
    called = []
    m.uc.hook_add(UC_HOOK_CODE, lambda uc, a, z, _: called.append(a), begin=orig, end=orig)
    for ours in (True, False):
        called.clear()
        X = m.run(e, 0, [], [(y["tr_mask"] - D, bytes(5)), (ch_at, bytes([4])), (G + 0x100 + 4 * 3, struct.pack("<I", 1 if ours else 0)), (G + 0x100 + 4 * 5, struct.pack("<I", 1)),
                            (BASE, struct.pack("<II", ON, 0) + bytes(8))])
        h = struct.unpack_from("<I", X["ram"], BASE - 0x23000000 + 4)[0]
        assert not X["fault"] and called and h == (1 if ours else 0)
        if ours:
            assert X["ram"][BASE - 0x23000000 + 16 + 4] == 19 and ("w", G + 0x10C, 4, 0) in X["log"]
        assert ("w", G + 0x114, 4, 0) not in X["log"]                              # (stock's channel 5 is stock's)


def test_onset_trigger():
    """trace v3: arm with [9] = 1 waits (state 3); the first edge after 3 ms without one marks itself (arg bit 7) and sets the stop half a ring on."""
    import mouse_build as sb, selections, native_check as nc, relink_boot
    on, opts = selections.SELECTIONS["a"]
    N = sb.moved(on, opts, irq_level=4, clock=128, motion={n for g in sb.MOTION_GROUPS.values() for n in g} - {"motion_cb"}, trace=True)
    y = relink_boot.sym(N); m = nc.M(N, N.A); e = N.cf[0x0E06EE3C]; G = 0x5F934000
    pk = bytes([0, 0, 0, 11, 1, 0x96, 1, 0x54, 1, 1, 0]) + bytes(53)
    X = m.run(e, 0, [], [(0x23009CE4, pk)]); r = X["ram"][0x9CE4:0x9CE4 + 24]
    assert not X["fault"] and r[8] == 3 and struct.unpack_from("<I", X["ram"], BASE - 0x23000000)[0] == 0x54520003
    for last, trig in ((0, True), (None, False)):      # (the timer reads 0 in the harness: tr_last 0 -> no gap; far back -> the trigger)
        tl = (-200000) & 0xFFFFFFFF if trig else 0
        D = N.ramdelta
        X = m.run(y["on_gpiote"] & ~1, 0, [], [(y["tr_mask"] - D, bytes(5)), (y["on_ch"] - D, bytes([4])), (G + 0x100 + 4 * 3, struct.pack("<I", 1)), (BASE, struct.pack("<IIII", 0x54520003, 5, 0, tl))])
        st, h, stop = struct.unpack_from("<III", X["ram"], BASE - 0x23000000)
        arg = X["ram"][BASE - 0x23000000 + 16 + 8 * 5 + 5]
        assert not X["fault"] and h == 6 and (stop == 6 + 512 if trig else stop == 0) and bool(arg & 0x80) == trig


def test_reader_onsets():
    import mouse_trace as mt
    mhz, ev = 32.0, []
    for k in range(3):                                     # (three flicks 5 ms apart: an edge, then the read 40 us later, its motion queued and sent)
        t = 200_000 + k * 5000 * 32
        for d, i, a in ((0, 19, 0), (40 * 32, 1, 0), (70 * 32, 3, 0), (80 * 32, 7, 0x12), (100 * 32, 8, 0x12), (130 * 32, 11, 0), (125 * 32 + 40 * 32, 19, 0)):
            ev.append((t + d, i, a))
    ev = [(0, 13, 0)] + sorted(ev)
    r = mt.analyse(ev, mhz)["stages"]
    assert r["onset -> read"] == [40.0] * 3 and r["onset -> q_put (motion)"] == [80.0] * 3 and r["onset -> radio after it"] == [130.0] * 3


def test_interleaving_explorer_sees_a_planted_race_and_none_in_motion_cb():
    """plan/27 step 2: motion_cb (stock's vs ours) with the slot interrupt at every cut; a q_put that publishes before it writes must be seen."""
    import interleave as il
    assert sum(1 for x in il.main(8, True, mutant=il.RACE) if x[3]) >= 1
    assert not any(x[3] for x in il.main(8, True))


@pytest.mark.parametrize("trace", [False, True])
def test_phase_lock_is_in_the_image(trace):
    """--phase-lock with or without --trace: the lock's state is linked in (it was once dropped by the trace's defines)."""
    import mouse_build as sb, selections, relink_boot
    on, opts = selections.SELECTIONS["a"]
    y = relink_boot.sym(sb.moved(on, opts, irq_level=4, clock=128, motion=True, to_ram=sb.HOT_RAM, trace=trace, phase_lock=45))
    assert "pl_nom" in y and "pl_set" in y


def test_register_read_command():
    """ko1 cfg peek PAGE:REG (2026-11-28): SET 8 length 5 posts {read, page, reg} to the sensor thread (1 << 24 | page << 16 | reg << 8) and clears
    the result; GET 0x96 length 10 'P' returns it ([7] done, [8] value, [9] page, [10] reg)."""
    import mouse_build as sb, selections, native_check as nc, relink_boot
    from unicorn import UC_HOOK_CODE
    on, opts = selections.SELECTIONS["a"]
    N = sb.moved(on, opts, irq_level=4, clock=128, motion={n for g in sb.MOTION_GROUPS.values() for n in g} - {"motion_cb"})
    y = relink_boot.sym(N); m = nc.M(N, N.A); e = N.cf[0x0E06EE3C]; D = N.ramdelta; pk_at = y["paw_peek"] - D
    posted = []
    m.uc.hook_add(UC_HOOK_CODE, lambda uc, a, z, _: posted.append(m.reg("r0")), begin=N.A(0x0E07C8D4), end=N.A(0x0E07C8D4))
    base = lambda pk: [(0x23009CE4, pk), (0x2300BD2D, b"\1"), (0x23009D24, b"\3"), (pk_at, bytes([1, 0x33, 1, 2]))]     # (the driver up; sensor 3, the PAW3950)
    X = m.run(e, 0, [], base(bytes([0, 0, 0, 5, 1, 8, 1, 0x0C, 0x4D]) + bytes(55)))
    assert not X["fault"] and 0x010C4D00 in posted and X["ram"][y["paw_peek"] - D - 0x23000000] == 0
    X = m.run(e, 0, [], base(bytes([0, 0, 0, 10, 1, 0x96, 1, 0x50]) + bytes(56)))
    r = X["ram"][0x9CE4:0x9CE4 + 12]
    assert not X["fault"] and r[6] == 0x50 and tuple(r[7:11]) == (1, 0x33, 1, 2)


def test_sampler_records_windows_in_the_chain():
    """The long-term sampler (fw/motion/trace_rec.c, TR_SAMP) on the mouse in the whole chain: a record per 64 reads, the reads counted, motion entries
    and their queue waits within the queue's bounds, every report still delivered."""
    import struct, sys, os
    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    sys.path[:0] = [os.path.join(ROOT, d) for d in ("src", "out", "work")] + [ROOT]
    import mouse_build as sb, selections, chain2
    on, opts = selections.SELECTIONS["a"]
    M = sb.moved(on, dict(opts, **{"motion-queue": "2"}), irq_level=4, clock=128, motion=True, to_ram=sb.HOT_RAM, ramdelta=0x100000, trace=True)
    TRB = 0x2302A000
    def tw(s):
        raw = s.m.uc._uc if hasattr(s.m.uc, "_uc") else s.m.uc
        try: raw.mem_map(0x5302A000, 0x1000)
        except Exception: pass  # noqa: BLE001
        s.m.timers[0x5302A000] = chain2.Timer(s.m, 0x5302A000, 8, 1 / 32)
        raw.mem_write(TRB, struct.pack("<IIII", 0x54520004, 0, 0, 0)); raw.mem_write(TRB + 16 + 8 * 1024, bytes(96))
    s = chain2.Sim2(M, None, period=125, seed=2, tweak=tw); s.run(50000); r = s.result()
    raw = s.m.uc._uc if hasattr(s.m.uc, "_uc") else s.m.uc
    st, head = struct.unpack("<II", bytes(raw.mem_read(TRB, 8)))
    recs = [struct.unpack_from("<8H", bytes(raw.mem_read(TRB + 16, head * 8)), 16 * k) for k in range(head // 2)]
    assert st == 0x54520004 and len(recs) >= 5 and r["sensed"] == r["delivered"]
    mv = [x for x in recs if x[1] >= 8]
    assert mv and all(x[0] & 0x8000 for x in recs) and all(0 < x[2] / 4 < 600 and x[3] >= x[2] for x in mv)
    assert all((x[0] & 0x7FFF) / 4 < 60 for x in recs)    # (the read interval's range per window: the simulated read timer is steady)
