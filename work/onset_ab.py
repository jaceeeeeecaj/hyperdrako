#!/usr/bin/env python3
"""onset_ab.py LABEL -- plan/76: onset_shape.py's --elf run (arms on / off) side by side: the wait from the first MOTION edge to the read that
takes it (age_t[0]), the data's age at read 1, reads 2-6, 7-40, and the host's first-report timing (t10 per move). Prints a table."""
import json, os, statistics as st, sys
RIG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "out", "rig")


def q(v, f): v = sorted(v); return v[min(len(v) - 1, int(f * len(v)))]


def fmt(v): return f"n {len(v):3d}  mean {st.mean(v):6.1f}  p50 {q(v, .5):6.1f}  p90 {q(v, .9):6.1f}  p99 {q(v, .99):6.1f}" if v else "n 0"


def main():
    T = json.load(open(os.path.join(RIG, f"onset_{sys.argv[1]}.json")))
    for arm in ("on", "off"):
        g = [t for t in T if t.get("arm") == arm]
        print(f"[{arm}] trials {len(g)}, with sensor ages {sum(1 for t in g if t['ages'])}")
        print("  edge -> read 1 wait  ", fmt([t["age_t"][0] for t in g if t.get("age_t")]))
        print("  age read 1           ", fmt([t["ages"][0] for t in g if t["ages"]]))
        print("  wait + age read 1    ", fmt([t["age_t"][0] + t["ages"][0] for t in g if t.get("age_t")]))
        print("  age reads 2-6        ", fmt([x for t in g for x in t["ages"][1:6]]))
        print("  age reads 7-40       ", fmt([x for t in g for x in t["ages"][6:40]]))
        for m in ("fast sweep", "medium sweep", "slow sweep", "step"):
            v = [t["t10"] for t in g if t["move"] == m and t.get("t10") is not None]
            print(f"  host t10 {m:12s} ", fmt(v))


if __name__ == "__main__":
    main()
