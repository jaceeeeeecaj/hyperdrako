#!/usr/bin/env python3
"""wake.py -- the first motion after a stop (plan/57): the Teensy's `wake K GAP` (pins 16 MOTION, 18 NCS, cycle-stamped): per motion start after
>= GAP ms without a MOTION fall, how long the reads had been silent (since the last read's start) and the delay from MOTION falling to the
next 3 reads' starts. Reads running at 4 kHz: the first read 0..250 us after MOTION. Reads stopped (the link asleep): the wake's own delay.

    python3 work/wake.py [--k 8] [--gap 300]       (move, stop for varied lengths, move again ...)
"""
import argparse, os, subprocess, sys
HERE = os.path.dirname(os.path.abspath(__file__))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--k", type=int, default=8); ap.add_argument("--gap", type=int, default=300); ap.add_argument("--timeout", type=int, default=120)
    a = ap.parse_args(argv)
    p = subprocess.Popen([sys.executable, os.path.join(HERE, "teensy.py"), "wake", str(a.k), str(a.gap)], stdout=subprocess.PIPE, text=True)
    rows = []
    try:
        for line in p.stdout:
            if line.startswith("W "):
                f = [float(x) for x in line.split()[1:]]
                q, before, nxt = f[0], f[1], f[2:]
                rows.append((q, before, nxt))
                state = "reads running" if before < 300 else f"reads silent {before / 1000:.1f} ms"
                print(f"start {len(rows)}: quiet {q / 1000:.1f} s, {state}; MOTION -> next reads " + ", ".join(f"{x:.0f}" for x in nxt) + " us", flush=True)
            if "WAKE done" in line: break
            if line.startswith("W ") and len(rows[-1][2]) == 0: print("   (no read start within 5 s of MOTION)", flush=True)
            if line.startswith("X "): print("   " + line.strip(), flush=True)
    finally:
        p.kill()
    if rows:
        first = sorted(r[2][0] for r in rows if r[2])
        if not first: print(f"{len(rows)} starts: no read followed MOTION within 1 s"); return
        print(f"{len(rows)} starts: MOTION -> first read: min {first[0]:.0f}  median {first[len(first)//2]:.0f}  max {first[-1]:.0f} us")


if __name__ == "__main__":
    main()
