#!/usr/bin/env python3
"""teensy_edges.py -- plan/61 s12: the sensor's NCS (pin 13 -> Teensy 18) and MOTION (pin 9 -> Teensy 16) on the Teensy's clock (`frxe`,
600 MHz cycle stamps, ~0.1 us + the IRQ entry), independent of every firmware timestamp. K captures of ~45 ms pooled.

    python3 work/teensy_edges.py [--k 20] [--out F.json]      prints the ground-truth summary; --out keeps the edges per capture

Reads: NCS falls grouped (a fall more than GROUP_US after the previous one starts a read); a read's first fall = its burst; a group of 4 =
the burst + the frame lock's three writes (0x7F = 7, 0x42 = P, 0x7F = 0): its third fall is the 0x42 write. Data age = the next read's
start - a MOTION fall is NOT the age (MOTION falls at the first frame with motion and stays low; the read takes the newest frame): the
age = the frame - (the edge's time after its read mod the frame), as the lock computes it (2026-12-13)."""
import math
FT = 250 / 3
import argparse, json, os, statistics as st, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE]
GROUP_US = 150.0


def capture(t, n=8000):
    t.reset_input_buffer(); t.write(f"frxe {n}\r".encode()); out = b""; end = time.time() + 15
    while time.time() < end:
        out += t.read(65536)
        if b"FRXE done" in out: break
    ev = []
    for line in out.decode(errors="replace").splitlines():
        if line.startswith("E "):
            p = line.split()[1:]
            ev += [(int(p[i]) / 600.0, int(p[i + 1])) for i in range(0, len(p) - 1, 2)]
    return sorted(ev)


def frame_period(caps, lo=55.0, hi=110.0):
    """the sensor's frame period from the MOTION falls (they land on frame ends): the period whose phase grid they fit best (circular
    coherence, 0.01 us steps), per capture (a period over the whole set would need one clock across captures), the coherence-weighted median"""
    best = []
    for ev in caps:
        mot = [t for t, g in ev if g == 1]
        if len(mot) < 20: continue
        b = (0, None)
        for k in range(int(lo * 100), int(hi * 100) + 1, 2):
            T = k / 100; c = sum(math.cos(2 * math.pi * x / T) for x in mot); s = sum(math.sin(2 * math.pi * x / T) for x in mot)
            R = math.hypot(c, s) / len(mot)
            if R > b[0]: b = (R, T)
        best.append(b)
    if not best: return FT
    best.sort(key=lambda x: x[1]); return best[len(best) // 2][1]


def analyse(caps, ft=None, split=False):
    """-> (ages, groups, writes_pos): the age of the newest frame at each read after a MOTION fall = (that read - the fall) mod the frame
    period (measured: frame_period; 2026-12-13, the 13.3k build's 75 us frames are not the lock's 83.3)"""
    ft = ft or frame_period(caps)
    ages, groups, writes_pos = [], {}, []
    for ev in caps:
        ncs = [t for t, g in ev if g == 0]; mot = [t for t, g in ev if g == 1]
        reads = []
        for t in ncs:
            if not reads or t - reads[-1][-1] > GROUP_US: reads.append([t])
            else: reads[-1].append(t)
        for r in reads: groups[len(r)] = groups.get(len(r), 0) + 1
        starts = [r[0] for r in reads]
        if split:                                          # (plan/76: an onset read just after the lock's writes is its own read)
            import relock
            starts = relock.read_starts(ncs)
        j = 0
        for m in mot:
            while j < len(starts) and starts[j] <= m: j += 1
            if j < len(starts): ages.append((starts[j] - m) % ft)
        for r in reads:
            if len(r) == 4: writes_pos.append(r[2] - r[0])
    return ages, groups, writes_pos


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--k", type=int, default=20); ap.add_argument("--out"); ap.add_argument("--label", default="")
    a = ap.parse_args(argv)
    import serial
    from spilog import find_port
    t = serial.Serial(find_port("16c0"), 115200, timeout=0.3); t.write(b"\r"); time.sleep(0.2); t.read(65536)
    caps = [capture(t) for _ in range(a.k)]
    if a.out: json.dump(caps, open(a.out, "w"))
    ages, groups, wp = analyse(caps)
    ages.sort(); n = len(ages)
    s = f"{a.label}: {a.k} captures, reads by NCS falls {dict(sorted(groups.items()))}"
    if n: s += f"; {n} MOTION edges: data age mean {st.mean(ages):.1f} median {ages[n//2]:.1f} p90 {ages[9*n//10]:.1f} p99 {ages[min(n-1, 99*n//100)]:.1f} us"
    if wp: s += f"; the 0x42 write {st.median(wp):.1f} us after the read's start (median)"
    print(s)
    return 0


if __name__ == "__main__":
    sys.exit(main())
