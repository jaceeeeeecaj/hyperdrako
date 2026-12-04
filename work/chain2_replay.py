"""chain2_replay.py -- the simulator (out/chain2.py) on the user's own hand: a `ko1 e2e trace` smoothed to a path, replayed through sensor, radio, dongle, host, in segments;
then the trace's measures for both: missed ticks by speed, the 696 Hz merging, gap sizes, the dongle's stages.   chain2_replay.py TRACE.json [cap=8|2] [mouse=HEX] [dongle=HEX] [noise=0.0] [seg=15] [sec=1.0]"""
import collections, json, os, sys
sys.path[:0] = ["out", ".", "work"]
from concurrent.futures import ProcessPoolExecutor
import numpy as np
import chain2, merge_spectrum as ms, chain2_cal as cal

BINS = [0, .4, .8, 1.0, 1.2, 1.5, 1.8, 2.2, 3, 5, 99]


def path(R, sigma=12):
    t = np.array([r[0] for r in R], float); x = np.cumsum(np.array([r[1:3] for r in R], float), 0)
    n = int(t[-1] // 125) + 1; g = np.stack([np.interp(np.arange(n) * 125.0, t, x[:, i]) for i in (0, 1)], 1)
    k = np.exp(-.5 * (np.arange(-4 * sigma, 4 * sigma + 1) / sigma) ** 2); k /= k.sum()
    p = np.pad(g, ((len(k) // 2,) * 2, (0, 0)), "edge")
    return np.stack([np.convolve(p[:, i], k, "valid") for i in (0, 1)], 1)           # position every 125 us


def one(a):
    kw, P, t0, sec = a; kw = dict(kw); nz = kw.pop("noise", 0.0); rng = np.random.default_rng(kw["seed"]); st = {"e": np.zeros(2)}
    warm = 150000
    def motion(t):
        u = max(0.0, (t0 * 1e6 + t - warm) / 125.0); i = min(int(u), len(P) - 2); f = u - i
        return P[i] * (1 - f) + P[i + 1] * f + rng.normal(0, nz, 2)                  # (noise: of the position, not a walk)
    s = chain2.Sim2(chain2.load("mouse", kw.pop("mouse", None)), chain2.load("dongle", kw.pop("dongle", None)), motion=motion, **kw)
    for x, a in ((s.m, 0x2300B3A0), (s.d, 0x230083C6)): x.w(a, bytes([78] * 5)); x.w32(chain2.RAD + 0x708, 78)      # (the user's setting: every channel 2478)
    s.d.w(0x23008423, bytes([78])); s.quiet = 1e18
    QS = 0x2300B7A8 + 8                                                               # (the patched builds' queuestat counters: STATS + QS_OFF; zero on a source build)
    qs = lambda: [int.from_bytes(s.m.uc.mem_read(QS + 2 * i, 2), "little") for i in range(11)]
    try: s.run(warm); s.q0 = qs(); s.run(warm + sec * 1e6)
    except RuntimeError as e: s.stat[str(e)] += 1
    return dict(qs=[(b - a) & 0xFFFF for a, b in zip(s.q0, qs())], host=[(t - warm + t0 * 1e6, *np.frombuffer(r[2:6], "<i2").tolist()) for t, r in s.host if t > warm], stage=[x for x in s.stage if x[3] > warm], stat=dict(s.stat), ages=[(o[2] - o[0][1]) for o in s.ages()[0] if o[0][0] > warm],
                spread=[(o[0][0] - o[0][1], o[0][4] - o[0][0], o[1][0] - o[0][4], o[1][1] - o[1][0], o[1][2] - o[1][1], o[1][3] - o[1][2]) for o in s.ages()[0] if o[0][0] > warm])


def misses(R, P):
    """(per speed bin: ticks, missed), gap sizes. Speed: the path's, counts a tick, half a millisecond around."""
    t = np.array([r[0] for r in R]); g = np.diff(t); V = np.hypot(*np.gradient(P, axis=0).T)
    v = V[np.clip((t[:-1] / 125).astype(int), 0, len(V) - 1)]
    k = np.maximum(np.round(g / 125), 1); ok = g < 5000
    b = np.digitize(v, BINS) - 1; n, m = np.zeros(len(BINS) - 1), np.zeros(len(BINS) - 1)
    for j in range(len(n)): q = (b == j) & ok; n[j] = k[q].sum(); m[j] = (k[q] - 1).sum()
    return n, m, collections.Counter(k[ok & (k > 1)].astype(int).tolist())


def spectrum(Rs):
    acc, w = 0, 0
    for R in Rs:
        f, a, m = ms.spec(*ms.series([list(r) for r in R])[:2])
        if m: acc = acc + a * m; w += m
    if not w: return None
    a = acc / w; noise = np.median(a[(f > 200) & (f < 3900)])
    return {h: round(float(a[(f > h - 12) & (f < h + 12)].max() / noise), 1) for h in (640, 695.7, 760, 1391)}


def main():
    f = sys.argv[1]; kw = {}
    for a in sys.argv[2:]: k, v = a.split("="); kw[k] = v if k in ("mouse", "dongle") else float(v)
    R = json.load(open(f))["reports"]; P = path(R) * kw.pop("scale", 1.0)      # (scale: a slower hand; the hardware columns are then only the trace's own)
    n, sec = int(kw.pop("seg", 15)), kw.pop("sec", 1.0)
    for k in ("cap", "read_level", "period"):
        if k in kw: kw[k] = int(kw[k])
    f0 = kw.pop("f0", None); base = dict(hdrift=17.5, drift=18.7, loss=.0005, ack_loss=.0003, **kw)
    jobs = [(dict(base, seed=i + 1, f0=float([14, 15, 16, 17, 18, 19, 20, 21][i % 8] if f0 is None else f0)), P, i * (len(P) * 125e-6 - sec - .1) / max(1, n - 1) if n > 1 else 0, sec) for i in range(n)]
    with ProcessPoolExecutor(min(n, os.cpu_count())) as ex: out = list(ex.map(one, jobs))
    N, M, G = np.zeros(len(BINS) - 1), np.zeros(len(BINS) - 1), collections.Counter()
    for o in out: a, b, c = misses(o["host"], P); N += a; M += b; G += c
    hn, hm, hg = misses(R, P)
    print("speed (counts a tick)   hardware: ticks  missed %   | simulator: ticks  missed %")
    for j in range(len(N)):
        if hn[j] or N[j]: print(f"  {BINS[j]:4} .. {BINS[j + 1]:4}  {int(hn[j]):7} {100 * hm[j] / max(1, hn[j]):7.2f}   | {int(N[j]):7} {100 * M[j] / max(1, N[j]):7.2f}")
    print(f"  all: {100 * hm.sum() / hn.sum():.2f} % | {100 * M.sum() / N.sum():.2f} %;  gap sizes (ticks): hardware {dict(sorted(hg.items())[:5])}, simulator {dict(sorted(G.items())[:5])} (x{hn.sum() / N.sum():.1f} for the trace's length)")
    print("merging, power over noise: hardware", spectrum([R]), "simulator", spectrum([o["host"] for o in out]))
    S = [x for o in out for x in o["stage"]]
    print("dongle: frame -> USB", round(np.mean([x[1] - x[4] for x in S]), 1), "-> armed", round(np.mean([x[2] - x[1] for x in S]), 1), "-> collected", round(np.mean([x[3] - x[2] for x in S]), 1), "frame -> host", round(np.mean([x[3] - x[4] for x in S]), 1), "waiting 56 us or more", round(100 * float(np.mean([x[1] - x[4] >= 56 for x in S])), 1), "% (hardware 62..90, 17..19, 61..77, 141..185, 84 %)")
    q = lambda v: f"p50 {np.median(v):.0f} p99 {np.percentile(v, 99):.0f}"
    A = [x for o in out for x in o["ages"]]; print("age (sensor frame to host):", q(A) if A else "-", "| stages:", {k: q([x[i] for o in out for x in o["spread"]]) for i, k in enumerate(("frame to read", "SPI", "SPI end to dongle", "dongle to USB", "USB to armed", "armed to host"))} if A else "")
    if "queuestat" in str(kw.get("mouse")):
        w = np.sum([o["qs"] for o in out], 0); print("queuestat: waiting 0..8:", [round(100 * x / w[:9].sum(), 2) for x in w[:9]], "mean", round(sum(i * x for i, x in enumerate(w[:9])) / w[:9].sum(), 2), "refused %", round(100 * w[9] / w[10], 2), "reads with motion %", round(100 * w[10] / w[:9].sum(), 1))
    st = collections.Counter()
    for o in out: st.update(o["stat"])
    print({k: v for k, v in st.items() if "START in" not in k})


if __name__ == "__main__": main()
