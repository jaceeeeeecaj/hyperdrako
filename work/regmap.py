#!/usr/bin/env python3
"""regmap.py -- strategy 2 step 1: read every sensor register (banks LO..HI, 0x00..0x7E) through the lab's 'Z' 3, read only.
    python3 work/regmap.py OUT.json [--lo 0 --hi 0x1F] [--passes 2]   (passes: back to back, to see what changes on its own)"""
import argparse, json, os, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "out")]
import sensor_lab as sl


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("out"); ap.add_argument("--lo", type=lambda x: int(x, 0), default=0)
    ap.add_argument("--hi", type=lambda x: int(x, 0), default=0x1F); ap.add_argument("--passes", type=int, default=2); a = ap.parse_args()
    import mouse_trace as mt
    link, target = mt.link_for("wired")
    res = {}; t0 = time.time()
    for p in range(a.passes):
        for b in range(a.lo, a.hi + 1):
            for r in range(0x7F):
                v = sl.z(link, target, 3, b, r)
                res.setdefault(f"{b:02X}:{r:02X}", []).append(v["value"] if v["ok"] else None)
            print(f"pass {p} bank {b:02X} done ({time.time() - t0:.0f} s)", flush=True)
    json.dump(res, open(a.out, "w"))
    ch = {k: v for k, v in res.items() if len(set(v)) > 1}
    print(f"{len(res)} registers, {len(ch)} differ between passes")


if __name__ == "__main__":
    main()
