"""chain2_cal.py -- the simulator's dongle stages against the user's chainstat run (chain-8k.jsonl).   chain2_cal.py [key=value ...]  (Sim2 arguments and T entries)"""
import json, os, sys
sys.path[:0] = ["out", "."]
from concurrent.futures import ProcessPoolExecutor
import numpy as np, chain2
SKIP = 100000
BK = dict(rx_to_sub=7, sub_to_arm=7, arm_to_col=9, rx_to_col=10)      # chainstat's buckets: 2^shift ticks of 1/16 us


def one(kw):
    kw = dict(kw); us = kw.pop("us", 400000); t = {k: kw.pop(k) for k in list(kw) if k in chain2.T}
    chain2.T.update(t); settle = kw.pop('settle', 0)
    s = chain2.Sim2(chain2.load("mouse", kw.pop("mouse", None)), chain2.load("dongle", kw.pop("dongle", None)), **kw)
    t0 = 0
    try:
        if settle: t0 = s.settle()
        s.run(t0 + us)
    except RuntimeError as e: s.stat[str(e)] += 1
    return dict(stage=[x for x in s.stage if x[3] > t0 + SKIP], rx=[t for t, f in s.rxlog if t > t0 + SKIP and f[2] == 2], stat=dict(s.stat), r=s.result(), host=[(t, r) for t, r in s.host if t > t0 + SKIP], aa=[x[1] for x in s.trace if x[0] == "ack" and x[3][2] == 0xAA and x[1] > t0 + SKIP], t0=t0)


def hist(v, sh): return [int(x) for x in np.bincount(np.minimum((np.array(v) * 16).astype(int) >> sh, 7).clip(0), minlength=8)]


def hw():
    out = {}
    for l in open("chain-8k.jsonl"):
        w = json.loads(l).get("window")
        if w and w["stats"][0]["n"] > 8000:
            for x in w["stats"]: out.setdefault(x["name"], []).append((x["sum"] / x["n"] / 16, np.array(x["hist"]) / sum(x["hist"]), x["min"] / 16))
    return out


if __name__ == "__main__":
    kw = {}
    for a in sys.argv[1:]: k, v = a.split("="); kw[k] = float(v) if v.replace(".", "").replace("-", "").isdigit() and k not in ("seed", "period", "read_level", "cap") else int(v) if v.isdigit() else v  # (f0s=a,b,c: one start phase per run)
    f0s = [float(x) for x in str(kw.pop('f0s', '')).split(',') if x]; n = int(kw.pop("n", 6))
    with ProcessPoolExecutor(min(n, os.cpu_count())) as ex: R = list(ex.map(one, [dict(kw, seed=k + 1, **({"f0": float(f0s[k % len(f0s)])} if f0s else {})) for k in range(n)]))
    S = [x for r in R for x in r["stage"]]; H = hw()
    cols = dict(rx_to_sub=[s[1] - s[4] for s in S], sub_to_arm=[s[2] - s[1] for s in S], arm_to_col=[s[3] - s[2] for s in S], rx_to_col=[s[3] - s[4] for s in S])      # (chainstat's RX is the newest frame at the submit)
    for k, v in cols.items():
        h = H[k]; m = [x[0] for x in h]
        print(f"{k:11} sim mean {np.mean(v):6.1f} min {min(v):5.1f} p50 {np.median(v):6.1f} p99 {np.percentile(v, 99):6.1f} {np.round(100 * np.array(hist(v, BK[k])) / len(v), 1).tolist()}\n{'':11} hw  mean {np.mean(m):6.1f} ({min(m):.1f} .. {max(m):.1f}) min {min(x[2] for x in h):5.1f} {np.round(100 * np.mean([x[1] for x in h], 0), 1).tolist()}")
    g = [b[0] - a[0] for r in R for a, b in zip(r["host"], r["host"][1:])]
    print("missed ticks %:", round(100 * sum(round(x / 125) - 1 for x in g) / max(1, sum(round(x / 125) for x in g)), 3), "0xAA corrections:", sum(len(r["aa"]) for r in R), "| run 1:", R[0]["r"]["aged"], R[0]["r"]["sensed"] == R[0]["r"]["delivered"], R[0]["r"]["stages"]["age"])
    print("own frame: rx to col", round(np.mean([s[3] - s[0] for s in S]), 1), "standing share", round(float(np.mean([s[1] - s[0] > 56 for s in S])), 3), "two or more", round(float(np.mean([s[1] - s[0] > 150 for s in S])), 4))
    st = {}
    for r in R:
        for k, v in r["stat"].items(): st[k] = st.get(k, 0) + v
    print(st)
