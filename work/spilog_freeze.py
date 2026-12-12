#!/usr/bin/env python3
"""spilog_freeze.py CAPTURE.json [...] -- plan/61 s9: one capture of work/spilog.py (v2+ trigger: the motion's return after a long stop) summarised:
the stop (onset .. return), the burst statuses / observation bytes before, during and after, the lock's P writes (corrections by value,
the dither counted), stock's transfers (the sensor re-init: 0x3A = 0x5A) and their times from the onset."""
import collections, json, sys


def one(path):
    d = json.load(open(path)); h = d["header"]; rows = d["rows"]
    t0 = h["onset_us"] & ~1; te = (h["end_us"] or 0) & ~1
    rel = lambda r: (((r["us"] - t0 + 2**31) & 0xFFFFFFFF) - 2**31) / 1e3
    stop = ((te - t0) & 0xFFFFFFFF) / 1e3
    print(f"== {path}: stop {stop:.0f} ms (onset .. motion back); ring {rel(rows[0]):+.0f} .. {rel(rows[-1]):+.0f} ms")
    for name, lo, hi in (("before", -1e9, 0), ("during", 0, stop), ("after", stop, 1e9)):
        rs = [r for r in rows if lo <= rel(r) < hi]
        B = [r for r in rs if r["kind"] == "B"]
        so = collections.Counter((hex(r["status"]), hex(r.get("obs", r.get("squal", 0)))) for r in B)
        P = collections.Counter(r["new"] for r in rs if r["kind"] == "P")
        Z = sum(r["n"] for r in rs if r["kind"] == "Z"); D = sum(r["n"] for r in rs if r["kind"] == "D")
        print(f"  {name:6s}: bursts logged {len(B)} (motion {sum(1 for r in B if r['dx'] or r['dy'])}), flat counted {Z}, dither {D}; "
              f"(status, obs) {dict(so.most_common(6))}; P corrections to {dict(P.most_common(8))}; stock transfers {sum(1 for r in rs if r['kind'] == 'X')}")
    ch, prev = [], None
    for r in rows:
        if r["kind"] != "B": continue
        o = r.get("obs")
        if o != prev: ch.append((round(rel(r), 2), hex(r["status"]), None if o is None else hex(o))); prev = o
    print("  observation byte changes (ms from onset, status, obs):", ch[:16], "..." if len(ch) > 16 else "")
    X = [r for r in rows if r["kind"] == "X" and rel(r) >= 0]
    if X: print(f"  first stock transfer after the onset at {rel(X[0]):+.1f} ms: tx {X[0]['tx0']:#04x} {X[0]['tx1']:#04x}")
    last = [r for r in rows if rel(r) < 0][-12:]
    print("  the last entries before the onset:", [(round(rel(r), 2), r["kind"], r.get("status") and hex(r["status"]), r.get("obs") is not None and hex(r["obs"]) or None, r.get("new"), r.get("n")) for r in last])


if __name__ == "__main__":
    for p in sys.argv[1:]: one(p)
