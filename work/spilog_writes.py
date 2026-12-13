#!/usr/bin/env python3
"""spilog_writes.py CAPTURE.json [...] -- plan/61 s11: where in the sensor's frame the lock's P writes land, around a freeze (a capture made
with `spilog.py capture --flags 3`: every write with its time after the read, every MOTION edge with its). A write's frame position = its time
after the read minus the last MOTION edge's, modulo the frame (83.33 us at 12k: --ft-us). Prints the position histogram of the writes before the
onset and the last N writes with their positions (SHORTEN: the new P below the old)."""
import argparse, collections, json, statistics as st


def one(path, ft_us, last):
    d = json.load(open(path)); h = d["header"]; rows = d["rows"]
    t0 = h["onset_us"] & ~1; rel = lambda r: (((r["us"] - t0 + 2**31) & 0xFFFFFFFF) - 2**31) / 1e3
    ft = ft_us * 16; edge = None; w = []
    for r in rows:
        if r["kind"] == "E": edge = r["ticks"]
        if r["kind"] == "P" and r.get("tus") and edge is not None:
            w.append((rel(r), r["old"], r["new"], r["tus"], ((r["tus"] * 16 - edge) % ft) / 16))
    pre = [x for x in w if x[0] < 0]
    E = [rel(r) for r in rows if r["kind"] == "E"]
    print(f"== {path}: ring {rel(rows[0]):+.0f} .. {rel(rows[-1]):+.0f} ms; {len(pre)} writes before the onset; last edge {max((e for e in E if e < 0), default=0):+.2f} ms, "
          f"edges after the onset {sum(1 for e in E if e >= 0)}")
    if not pre: return None
    hist = collections.Counter(int(x[4] // 5) * 5 for x in pre)
    print("  frame position of the writes before (5 us bins):", dict(sorted(hist.items())))
    for x in pre[-last:]:
        print("   %+8.2f ms  %3d -> %3d  %4d us after the read  pos %5.1f us%s" % (x[0], x[1], x[2], x[3], x[4], "  SHORTEN" if x[2] < x[1] else ""))
    s = [x for x in pre if x[2] < x[1]]
    return s[-1] if s else None


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__); ap.add_argument("caps", nargs="+"); ap.add_argument("--ft-us", type=float, default=250 / 3)
    ap.add_argument("--last", type=int, default=8); a = ap.parse_args()
    lasts = [one(p, a.ft_us, a.last) for p in a.caps]
    print("the last SHORTEN write before each onset (ms, old -> new, pos us):", [(round(x[0], 2), x[1], x[2], round(x[4], 1)) for x in lasts if x])
