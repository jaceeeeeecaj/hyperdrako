"""work/e2e_age.py (plan/37): the join of the mouse's and the receiver's traces on the host's microframe numbers, on made-up traces whose ages are
known: two timers at different rates and offsets, late SOF stamps (an interrupt, a thread), the 14-bit microframe number wrapping in the middle."""
import os, random, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "work"), ROOT]
import e2e_age as ea  # noqa: E402


def traces(seed=1, u_start=16300, n_uf=400, mhz_m=32.0, mhz_d=32.001, off_m=123456, off_d=987654321, frame_us=50.0, arm_us=3.0, poll_us=10.2):
    r = random.Random(seed)
    tm = lambda uf: int(off_m + uf * 125.0 * mhz_m) & 0xFFFFFFFF                 # (host microframes -> each side's timer)
    td = lambda uf: int(off_d + uf * 125.0 * mhz_d) & 0xFFFFFFFF
    mev, dev, want = [], [], []
    for k in range(n_uf):
        u = u_start + k
        if u % 8 == 0: mev.append((tm(k + r.uniform(0, 2) / 125), 22, u & 0x3FFF))   # (the mouse: once a frame, 0..2 us late)
        dev.append((td(k + r.uniform(0, 40) / 125), 8, u & 0x3FFF))                   # (the receiver: every SOF, a thread 0..40 us late)
    for p, k in enumerate(range(20, n_uf - 20, 31)):
        read = k + r.uniform(0, 1)                                                  # (a read anywhere in its microframe)
        mev += [(tm(read), 1, 0), (tm(read + 2 / 125), 4, 0), (tm(read + 3 / 125), 23, p)]
        f = read + frame_us / 125; a = f + arm_us / 125
        dev += [(td(f), 3, 0x12), (td(a), 11, 0)]
        take = (int(a) if (a - int(a)) * 125 < poll_us else int(a) + 1) + poll_us / 125
        want.append((take - read) * 125)
    return sorted(mev), sorted(dev), want


def test_join_recovers_the_ages():
    mev, dev, want = traces()
    rows, info = ea.join(mev, dev, 32.0, 32.001, 10.2)
    assert len(rows) == len(want), (len(rows), len(want), info)
    for row, w in zip(rows, want):
        assert abs(row["read_to_frame"] - 50.0) < 1.0 and abs(row["frame_to_armed"] - 3.0) < 1.0, row
        assert abs(row["age"] - w) < 1.5, (row, w)
    assert abs(info["dongle_ppm"] - 31) < 40                # (the receiver's timer 32.001 against 32.000: +31 ppm)


def test_no_grid_no_rows():
    mev, dev, _ = traces()
    rows, info = ea.join([e for e in mev if e[1] != 22], dev, 32.0, 32.001, 10.2)
    assert rows == [] and "mouse" in info["why"]
