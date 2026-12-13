#!/usr/bin/env python3
"""spilog_kill.py CAPTURE.json [...] -- plan/61 s11: the write that stopped the sensor's frames. Needs a capture with flags 7 (spilog.py
capture --flags 7: every P write with its time after the read, every MOTION edge, the frame register 0x01:53 polled). The frames stop where
0x01:53 stops changing for good (it changes every read while they run); the writes between the last probe that still saw it change and the
first that saw it stuck are the candidates; each one's position in the frame = its time after the read - the last MOTION edge's, modulo the
frame (--ft-us). Also the base rates: the positions of all writes in the capture."""
import argparse, collections, json


def one(path, ft_us):
    d = json.load(open(path)); h = d["header"]; rows = d["rows"]
    t0 = h["onset_us"] & ~1; rel = lambda r: (((r["us"] - t0 + 2**31) & 0xFFFFFFFF) - 2**31) / 1e3
    ft = ft_us * 16
    F = [(i, r) for i, r in enumerate(rows) if r["kind"] == "F"]
    dead = None
    for k in range(len(F) - 10):                            # (the first probe of a run of >= 10 equal values: the frames stopped)
        v = F[k][1]["val"]
        if all(F[j][1]["val"] == v for j in range(k, k + 10)) and F[k - 1][1]["val"] != v if k else False:
            dead = k; break
    if dead is None: print(f"== {path}: no stuck frame register found"); return None
    i_alive, i_dead = F[dead - 1][0], F[dead][0]
    edge, pos_all, cands = None, [], []
    for i, r in enumerate(rows):
        if r["kind"] == "E": edge = r["ticks"]
        if r["kind"] == "P" and r.get("tus"):
            pos = None if edge is None else ((r["tus"] * 16 - edge) % ft) / 16
            if pos is not None and i < i_alive: pos_all.append(pos)
            if i_alive < i < i_dead: cands.append((rel(r), r["old"], r["new"], r["tus"], pos))
    print(f"== {path}: frames alive at {rel(rows[i_alive]):+.3f} ms (0x01:53 = {rows[i_alive]['val']:#04x}), stuck from {rel(rows[i_dead]):+.3f} ms "
          f"(= {rows[i_dead]['val']:#04x}); the writes between:")
    for c in cands:
        print("    %+8.3f ms  P %d -> %d  (%s)  %4d us after the read, %s" % (c[0], c[1], c[2], "longer" if c[2] > c[1] else "shorter", c[3],
              "no edge yet" if c[4] is None else f"{c[4]:.1f} us after the last MOTION edge (mod {ft_us:.1f})"))
    if pos_all:
        h5 = collections.Counter(int(p // 5) * 5 for p in pos_all)
        print("  all writes before, position after the edge (5 us bins):", dict(sorted(h5.items())))
    return cands


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__); ap.add_argument("caps", nargs="+"); ap.add_argument("--ft-us", type=float, default=250 / 3)
    a = ap.parse_args()
    for p in a.caps: one(p, a.ft_us)
