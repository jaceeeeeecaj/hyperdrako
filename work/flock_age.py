#!/usr/bin/env python3
"""flock_age.py ELF [--via auto] [--snaps 10] [--gap 2] -- plan/61 s11: the frame lock's timing benefit, measured: how old the sensor's data is
when the read takes it. The lock's edge log (fl_log: every MOTION edge, its time after the read; the data ready) peeked --snaps times; a
frame's data is ready at the edge, the next read takes the newest frame, so the age at the read = the frame - (the edge's time mod the frame).
Locked: near the frame - the target (~18 us at 12k); no steering (mode 7, or no frame lock): uniform over the frame (mean ~42 us at 12k).
Needs motion (the rig): MOTION edges come only with it."""
import argparse, statistics as st, sys, time
sys.path[:0] = ['work', '.', 'out']


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__); ap.add_argument("elf"); ap.add_argument("--via", default="auto")
    ap.add_argument("--snaps", type=int, default=10); ap.add_argument("--gap", type=float, default=2.0)
    a = ap.parse_args(argv)
    import mouse_trace as mt, ko1_dbg as kd, sensor_sample as ss
    S = ss.syms(a.elf); link, tg = mt.link_for(a.via)
    def pk(addr, n):
        out = []
        while len(out) < n:
            k = min(16, n - len(out))
            for _ in range(8):
                try: out += kd.peek(link, tg, addr + 4 * len(out), k); break
                except SystemExit: time.sleep(0.1)
            else: raise SystemExit("no answer")
        return out
    b = lambda n: pk(S[n] & ~3, 1)[0] >> (8 * (S[n] & 3)) & 0xFF
    rd = pk(S["fl_rdc"], 1)[0]; nf = b("fl_nfc") or 3; ft = rd / nf / 16
    ages, seen = [], set()
    for _ in range(a.snaps):
        li = pk(S["fl_li"], 1)[0]; log = pk(S["fl_log"], 256)
        for k in range(256):
            j = li - 256 + k
            if j < 0 or j in seen: continue
            seen.add(j); v = log[j & 255]
            ages.append(ft - ((v & 0xFFFF) / 16) % ft)
        time.sleep(a.gap)
    ages.sort(); n = len(ages)
    if not n: raise SystemExit("no edges (no motion?)")
    print(f"frame {ft:.1f} us; {n} edges: data age at the read: mean {st.mean(ages):.1f}  median {ages[n//2]:.1f}  p90 {ages[9*n//10]:.1f}  "
          f"p99 {ages[99*n//100]:.1f}  max {ages[-1]:.1f} us")
    return 0


if __name__ == "__main__":
    sys.exit(main())
