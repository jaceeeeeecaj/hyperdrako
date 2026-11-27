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
    assert not X["fault"] and r[3] == 16 and r[6] == 0x54 and r[7] == 1 and r[8] == 1 and r[9] == 8 and r[10] == 0 and r[15] == 16 and r[16] == 1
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
