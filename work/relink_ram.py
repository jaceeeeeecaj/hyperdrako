"""relink_ram.py -- the images with all their RAM objects moved (by 1 MB, so a missed address shows): same frames and reports, and no access to the old place."""
import sys
sys.path[:0] = ["out", "work", "."]
import chain2, relink, collections
def run(m, d, us=120000):
    s = chain2.Sim2(m, d, seed=3, loss=.02, ack_loss=.02); s.run(us); r = s.result(0)
    return [x[1] for x in s.host], [x[3] for x in s.trace], r["sensed"] == r["delivered"], r["reports"], s
ref = run(None, None)
for c in (0, 1):
    M, D = (relink.Moved(d, 0, None, relink.c_replacements(d) if c else None, 0x100000) for d in ("mouse", "dongle"))
    a = run(M, D); print("C" if c else "stock", "moved RAM: frames equal", a[1] == ref[1], "reports", a[3], ref[3], "conserved", a[2], "stray accesses", [collections.Counter(x.stray).most_common(6) for x in (a[4].m, a[4].d)])
