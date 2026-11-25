"""chain2_grid.py -- off-grid reports at 4 kHz in the simulator (ko1 e2e's measure: an interval off a multiple of 250 us by more than 0.35 period) by the frames' phase against
the host's microframe: one drift cycle (17.5 ppm = 7.1 s for 125 us) in 16 slices.   chain2_grid.py [mouse=HEX] [dongle=HEX] [servo=0|1]"""
import os, sys
sys.path[:0] = ["out", ".", "work"]
from concurrent.futures import ProcessPoolExecutor
import numpy as np
import chain2


def one(a):
    kw, f0 = a; kw = dict(kw); servo = kw.pop("servo", 0)
    s = chain2.Sim2(chain2.load("mouse", kw.pop("mouse", None)), chain2.load("dongle", kw.pop("dongle", None)), period=250, hdrift=17.5, f0=f0, speed=6, loss=.0005, ack_loss=.0003, seed=int(f0) + 1,
                    tweak=None if servo else (lambda s: (s.d.w(0x230083C2, b"\0"), s.d.w(0x230083C5, b"\0"))), **kw)
    s.quiet = 1e18
    try: s.run(1050000)
    except RuntimeError as e: return f0, None, str(e), 0
    t = np.array([x[0] for x in s.host if x[0] > 50000]); g = np.diff(t) / 250; e = np.abs(g - np.round(g)) > .35
    st = [x for x in s.stage if x[0] > 50000]
    return f0, 100 * e.mean(), round(float(np.mean([x[3] - x[0] for x in st]))), len(t)


if __name__ == "__main__":
    kw = {}
    for a in sys.argv[1:]: k, v = a.split("="); kw[k] = v if k in ("mouse", "dongle") else int(v)
    with ProcessPoolExecutor(16) as ex: R = list(ex.map(one, [(kw, k * 125 / 16) for k in range(16)]))
    for r in R: print(f"start phase {r[0]:6.1f}: off-grid {r[1] if r[1] is None else round(r[1], 2)} %  frame -> host {r[2]} us  ({r[3]} reports)")
    ok = [r[1] for r in R if r[1] is not None]
    print(f"over the cycle: {np.mean(ok):.2f} %, worst slice {max(ok):.1f} %, slices over 1 %: {sum(x > 1 for x in ok)} of {len(ok)}")
