"""queue_fix.py -- 8 kHz: the motion queue's depth (stock 8) and the read period (stock 115 us) in the closed loop (out/chain.py).   python3 work/queue_fix.py"""
import struct, sys
from concurrent.futures import ProcessPoolExecutor
sys.path[:0] = ["out", "."]
import numpy as np


def one(a):
    import chain
    rd, cap, loss, speed, per, jit = a
    out = []
    for seed in (3, 4):
        s = chain.Sim(period=per, read=rd, cap=cap, loss=loss, ack_loss=loss, speed=speed, seed=seed, jitter=jit)
        s.run(250000); r = s.result()
        seen = np.array([np.hypot(*struct.unpack_from("<hh", x, 2)) for t, x in s.host if 1e5 < t < 2.4e5])
        want = (2.4e5 - 1e5) / (per if per > 125 else 125)
        med = np.median(seen)
        out.append((r["age_p50"], r["age_p99"], 100 * (1 - len(seen) / want), 100 * np.mean(seen > 1.6 * med), r["sensed"] == r["delivered"], int(r["aged"].split("/")[0]) / int(r["aged"].split("/")[1])))
    return a, out


J = [(rd, cap, loss, 4, 125, jit) for jit in (0, 30) for loss in (0, .002, .02) for rd, cap in ((115, 8), (115, 3), (115, 2), (115, 1), (125, 2), (125, 1))]
if __name__ == "__main__":
    print("jitter loss  read cap | age p50  p99 us | missing ticks %  double-size %  conserved, aged")
    with ProcessPoolExecutor(14) as ex:
        for (rd, cap, loss, sp, per, jit), o in ex.map(one, J):
            m = [np.mean([x[k] for x in o]) for k in range(4)]
            print(f"j{jit:3} {loss:5.3f}  {rd:4} {cap:3} | {m[0]:7.0f} {m[1]:6.0f} | {m[2]:6.2f} {m[3]:13.2f}      {all(x[4] for x in o)} {min(x[5] for x in o):.2f}" + ("   (4 kHz)" if rd == 250 else ""), flush=True)
