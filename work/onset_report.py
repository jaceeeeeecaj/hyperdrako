#!/usr/bin/env python3
"""onset_report.py LABEL... -- onset_shape.py's trials summarised for the page: per build and move the shape metrics (median, p90), the
velocity profile (mean over trials, as a fraction of the steady speed), and the re-lock curve (the data's age of the k-th motion read after
the onset: mean / p50 / p90). The steady speed: the move's 10..90 % rise, counts / ms (robust to stray counts long after the move).
Writes JSON to stdout."""
import json, os, statistics as st, sys
HERE = os.path.dirname(os.path.abspath(__file__)); RIG = os.path.join(os.path.dirname(HERE), "out", "rig")
MOVES = ["fast sweep", "medium sweep", "slow sweep", "step"]
BIN = 0.25


def q(v, f): v = sorted(v); return v[min(len(v) - 1, int(f * len(v)))] if v else None


def summ(v, d=2):
    v = [x for x in v if x is not None]
    return dict(n=len(v), mean=round(st.mean(v), d), p50=round(q(v, .5), d), p90=round(q(v, .9), d), p99=round(q(v, .99), d)) if v else None


def main():
    out = {"builds": sys.argv[1:], "moves": MOVES, "data": {}}
    for b in sys.argv[1:]:
        T = json.load(open(os.path.join(RIG, f"onset_{b}.json")))
        d = {"moves": {}, "relock": [], "age1_hist": [0] * 43, "age26_hist": [0] * 43}
        for m in MOVES:
            g = [t for t in T if t["move"] == m and t.get("t10") is not None]
            vels, lags = [], []
            for t in g:
                rise = (t["t90"] - t["t10"]) if t["t90"] and t["t10"] is not None else None
                v_ss = 0.8 * t["total"] / rise if rise and rise > 1 else None     # counts / ms
                if v_ss:
                    if m != "step": lags.append(20.0 - sum(t["vel"][:80]) / v_ss)
                    vels.append([x / (v_ss * BIN) for x in t["vel"]])
            prof = [round(st.mean(c), 4) for c in zip(*vels)] if vels else []
            d["moves"][m] = dict(n=len(g), profile=prof,
                                 pre_lead=summ([t["pre_lead_ms"] for t in g]), first_ratio=summ([t["first_ratio"] for t in g]),
                                 t10=summ([t["t10"] for t in g]), t50=summ([t["t50"] for t in g]), t90=summ([t["t90"] for t in g]),
                                 lag20=summ(lags) if lags else None, gap10=summ([t["gap10"] for t in g]),
                                 jit_early=summ([t["jit_early"] for t in g], 3), jit_mid=summ([t["jit_mid"] for t in g], 3),
                                 age1=summ([t["ages"][0] for t in g if t["ages"]], 1), age2_6=summ([x for t in g for x in t["ages"][1:6]], 1))
        for k in range(40):
            v = [t["ages"][k] for t in T if len(t["ages"]) > k]
            d["relock"].append(summ(v, 1))
        for t in T:
            if t["ages"]:
                d["age1_hist"][min(42, int(t["ages"][0] / 2))] += 1
                for x in t["ages"][1:6]: d["age26_hist"][min(42, int(x / 2))] += 1
        n1 = sum(d["age1_hist"]) or 1; n2 = sum(d["age26_hist"]) or 1
        d["age1_hist"] = [round(x / n1, 4) for x in d["age1_hist"]]; d["age26_hist"] = [round(x / n2, 4) for x in d["age26_hist"]]
        w = [t["age_t"][0] for t in T if t.get("age_t")]         # (plan/76: the first MOTION edge -> the read that takes it)
        d["wait_all"] = summ(w, 1); d["wait_hist"] = [0] * 52
        for x in w: d["wait_hist"][min(51, int(x / 5))] += 1
        d["wait_hist"] = [round(x / (len(w) or 1), 4) for x in d["wait_hist"]]
        d["wait_cdf"] = [round(sum(1 for x in w if x <= c) / (len(w) or 1), 4) for c in range(0, 261, 5)]
        for m in MOVES: d["moves"][m]["wait"] = summ([t["age_t"][0] for t in T if t["move"] == m and t.get("age_t")], 1)
        d["trials"] = len(T); d["with_ages"] = sum(1 for t in T if t["ages"])
        d["age1_all"] = summ([t["ages"][0] for t in T if t["ages"]], 1)
        d["age2_6_all"] = summ([x for t in T for x in t["ages"][1:6]], 1)
        d["age7_40_all"] = summ([x for t in T for x in t["ages"][6:40]], 1)
        out["data"][b] = d
    json.dump(out, sys.stdout, separators=(",", ":"))


if __name__ == "__main__":
    main()
