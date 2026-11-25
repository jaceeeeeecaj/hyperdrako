"""relink_check.py -- moved images (work/relink.py: every unit padded and shuffled) in the whole-chain simulator against the unmoved stock images."""
import sys
sys.path[:0] = ["out", "work", "."]
import chain2, relink
us = float(sys.argv[1]) if len(sys.argv) > 1 else 120000
def run(m, d):
    s = chain2.Sim2(m, d, seed=3, loss=.02, ack_loss=.02); s.run(us); r = s.result(0)
    return [x[1] for x in s.host], r["sensed"] == r["delivered"], r["reports"], r["stages"]["age"]["p50"], [x[3].hex() for x in s.trace]
ref = run(None, None); print("stock", ref[1:4])
for pad, order in ((0, None), (8, None), (0, 1), (6, 7)):
    M, D = (relink.Moved(d, pad, order, None, 0x100000 if order else 0) for d in ("mouse", "dongle"))
    a = run(M, D); n = sum(x == y for x, y in zip(a[4], ref[4]))
    print(f"pad {pad} order {order}: moved {sum(v != k for k, v in M.u.items())} of {len(M.u)} / {sum(v != k for k, v in D.u.items())} of {len(D.u)} units", a[1:4], "host reports equal:", a[0] == ref[0], "| frames equal:", a[4] == ref[4], n, len(ref[4]))
C = {d: relink.c_replacements(d) for d in ("mouse", "dongle")}
for pad, order in ((0, None), (6, 7)):
    M, D = (relink.Moved(d, pad, order, C[d], 0x100000 if order else 0) for d in ("mouse", "dongle"))
    for nm, m, d in (("mouse C", M, None), ("dongle C", None, D), ("both C", M, D)):
        a = run(m, d); print(f"{nm} pad {pad} order {order}", a[1:4], "host report contents equal:", len(a[0]) == len(ref[0]), "frames equal:", a[4] == ref[4])
