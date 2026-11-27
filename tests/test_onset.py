"""plan/29: the onset read (fw/motion/onset.c) in the chain simulator: flicks after pauses, reads at 1 kHz on the 125 us radio grid, one channel.
The first count reaches the host as fast as at 8 kHz; nothing sensed is lost; without it the first count waits for the read tick."""
import bisect, os, struct, sys
import pytest
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, d) for d in ("src", "out", "work")] + [ROOT]
F, P = 2000.0, 7234.5                                      # (2 ms of motion, then a pause; not a multiple of the reads: onsets at every phase)


def run(onset, per=1000, radio=250, us=150000):
    import mouse_build as sb, selections, dongle, chain2
    on, opts = selections.SELECTIONS["a"]
    M = sb.moved(on, dict(opts, **{"motion-queue": "1"}), irq_level=4, clock=128, motion=True, to_ram=sb.HOT_RAM, ramdelta=0x100000, phase_lock=45, onset=onset)
    D = dongle.moved(dongle.YOURS, channels=(78,))
    hand = lambda t: ((int(t // (F + P)) * F + min(t % (F + P), F)) * 0.02, 0.0)
    s = chain2.Sim2(M, chain2.load("dongle", D) if isinstance(D, str) else D, period=per, radio=radio, motion=hand, seed=1, hops=[78] * 5)
    s.run(us); r = s.result()
    ht = [t for t, rep in s.host if struct.unpack_from("<h", rep, 2)[0]]
    lat = [ht[bisect.bisect_right(ht, k * (F + P))] - k * (F + P) for k in range(1, int((us - 20000) // (F + P)))]
    return r, lat


@pytest.mark.parametrize("onset", [False, True])
def test_onset_read_first_count(onset):
    r, lat = run(onset)
    assert r["sensed"] == r["delivered"] and lat
    mean = sum(lat) / len(lat)
    assert (mean < 400 and max(lat) < 500) if onset else mean > 500
