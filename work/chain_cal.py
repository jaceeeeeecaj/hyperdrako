"""chain_cal.py -- the closed loop's dongle stages against the hardware's (chain-8k.jsonl, 2026-11-25)."""
import json, sys
sys.path[:0] = ["out", "."]
import numpy as np, chain
for slow in (0, .002, .01):
    for seed in (3, 5):
        s = chain.Sim(read=115, speed=3, jitter=30, loss=.0005, ack_loss=.0005, drift=-18, seed=seed, slow=slow); s.run(1000000)
        a = np.array([x for x in s.stage if x[0] > 2e5])
        print(f"slow {slow} seed {seed}: waiting {100*np.mean(a[:,1]-a[:,0]>56):.0f} % rx_to_sub {np.mean(a[:,1]-a[:,0]):.1f}  sub_to_arm {np.mean(a[:,2]-a[:,1]):.1f}  arm_to_col {np.mean(a[:,3]-a[:,2]):.1f}  rx_to_col {np.mean(a[:,3]-a[:,0]):.1f} (p1 {np.percentile(a[:,3]-a[:,0],1):.0f} p99 {np.percentile(a[:,3]-a[:,0],99):.0f})  missing {100*(1-len(a)/((1e6-2e5)/125)):.2f} %  aa {s.result()['aa']}")
t = {}
for l in open("chain-8k.jsonl"):
    w = json.loads(l).get("window")
    if w and w["stats"][0]["n"] > 8000:
        for x in w["stats"]: t.setdefault(x["name"], []).append(x["sum"] / x["n"] / 16)
print("hardware:", {k: (round(min(v), 1), round(float(np.mean(v)), 1), round(max(v), 1)) for k, v in t.items() if k in ("rx_to_sub", "sub_to_arm", "arm_to_col", "rx_to_col")}, "(min, mean, max of the 1.2 s windows)")
