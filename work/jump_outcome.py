"""plan/75: each jump's outcome from relock.py's JSON ("_jumps"): the first clean edge's error vs the error the jump aimed to remove.
shift = e - residual (us; what the jump moved the edge by); per frame step: shift / (d x nf). If the frames at the jump's P are always nf
(3), shift / (d x 3) is the step (~1.22..1.25 us) for every d; if their count varies with the phase (the review's M in {2,3,4}), the ratio
spreads by d x step. python3 work/jump_outcome.py OUT.json [step_us]"""
import json, sys, statistics as st
d = json.load(open(sys.argv[1])); step = float(sys.argv[2]) if len(sys.argv) > 2 else 1.22
by = {}
for t in d["_jumps"]:
    for j in t["jumps"]:
        if j["res_us"] is None: continue
        by.setdefault(t["arm"], []).append(j)
for arm, js in by.items():
    print(f"arm {arm}: {len(js)} jumps with an outcome")
    print("   d   n   e (us)     residual (us) med [min..max]   shift/(3d) (us)   reads to the edge")
    for dd in sorted({j["d"] for j in js}):
        g = [j for j in js if j["d"] == dd]
        r = sorted(j["res_us"] for j in g); sh = sorted((j["e_us"] - j["res_us"]) / (3 * dd) for j in g)
        print(f"{dd:4d} {len(g):3d}   {st.median(j['e_us'] for j in g):6.1f}   {st.median(r):7.1f} [{r[0]:6.1f}..{r[-1]:6.1f}]   {st.median(sh):6.2f} [{sh[0]:5.2f}..{sh[-1]:5.2f}]   {st.median(j['reads'] for j in g):.0f}")
    r = [abs(j["res_us"]) for j in js]
    print(f"   |residual|: median {st.median(r):.1f} us, > 10 us {sum(x > 10 for x in r)}/{len(r)}, > 18 us {sum(x > 18 for x in r)}/{len(r)}")
