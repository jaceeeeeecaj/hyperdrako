"""chain2_queuestat.py -- the queuestat build in the simulator: the same counters `ko1 cfg queuestat` reads.   chain2_queuestat.py HEX [period ...]"""
import sys
sys.path[:0] = ["out", ".", "work"]
from concurrent.futures import ProcessPoolExecutor
import chain2, modbuild as mb


def one(a):
    h, period, seed = a
    s = chain2.Sim2(chain2.load("mouse", h), period=period, seed=seed, speed=6, f0=19.0, hdrift=17.5, drift=18.7, loss=.0005, ack_loss=.0003)
    s.quiet = 1e18; s.run(100000); b = mb.sp.STATS + mb.QS_OFF
    A = bytes(s.m.uc.mem_read(b, 22)); s.run(1000000); B = bytes(s.m.uc.mem_read(b, 22))
    return a[1:], A, B, s.result()["stages"]["age"]


if __name__ == "__main__":
    with ProcessPoolExecutor() as ex:
        for r in ex.map(one, [(sys.argv[1], p, k) for p in (map(int, sys.argv[2:]) if sys.argv[2:] else (250, 125)) for k in range(1, 5)]):
            w = lambda x: [int.from_bytes(x[i:i + 2], "little") for i in range(0, 22, 2)]
            d = [(q - p) & 0xFFFF for p, q in zip(w(r[1]), w(r[2]))]; print(r[0], d, r[3])
