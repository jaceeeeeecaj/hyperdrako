#!/usr/bin/env python3
"""relock.py -- plan/71 s3: the frame lock's re-lock after a pause. Per trial: the servo sweeps 1.5 s (the lock settles), stops, the pause,
then the Teensy logs NCS / MOTION falls (`ncsl`, continuous) and the servo starts again; the first MOTION fall is the onset. Each read after
it: the data's age (the read's start - the newest MOTION fall, mod the frame: work/teensy_edges.py's rule). Pauses interleaved at random,
the input grabbed throughout (quick_cmp.grab_node), the servo's port held open (its stop / start timed to the ms).

    python3 work/relock.py [--pauses 0.1,0.5,2,10] [--reps 8] [--n 20] [--json out/rig/relock.json]"""
import argparse, json, os, random, statistics as st, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE); sys.path[:0] = [HERE, ROOT, os.path.join(ROOT, "out")]
os.environ.setdefault("QC_NODE", "receiver")
FT = 1e6 / 12000                                           # (the 12k lock's frame, us)


def ncsl(ts, ms):
    ts.reset_input_buffer(); ts.write(f"ncsl {ms}\r".encode()); out = b""; end = time.time() + ms / 1000 + 10
    while time.time() < end:
        out += ts.read(65536)
        if b"NCSL done" in out: break
    ev = []
    for line in out.decode(errors="replace").splitlines():
        if line.startswith("E "):
            p = line.split()[1:]; ev += [(int(p[i]) / 600.0, int(p[i + 1])) for i in range(0, len(p) - 1, 2)]
    return sorted(ev)


def ages_after_onset(ev, n):
    """the first n reads after the first MOTION fall: (read start - onset in us, age in us)"""
    ncs = [t for t, g in ev if g == 0]; mot = [t for t, g in ev if g == 1]
    if not mot: return None
    starts = []
    for t in ncs:
        if not starts or t - starts[-1][1] > 100: starts.append([t, t])
        else: starts[-1][1] = t
    starts = [s for s, _ in starts]
    on = mot[0]; out = []; j = 0
    for s in starts:
        if s <= on: continue
        while j + 1 < len(mot) and mot[j + 1] < s: j += 1
        out.append((round(s - on, 1), round((s - mot[j]) % FT, 1)))
        if len(out) >= n: break
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__); ap.add_argument("--pauses", default="0.1,0.5,2,10"); ap.add_argument("--reps", type=int, default=8)
    ap.add_argument("--n", type=int, default=20); ap.add_argument("--json", default=os.path.join(ROOT, "out", "rig", "relock.json"))
    a = ap.parse_args()
    import quick_cmp as qc, serial, termios
    from spilog import find_port
    sv = serial.Serial(find_port("2341"), 115200, timeout=0.3)
    at = termios.tcgetattr(sv.fd); at[2] &= ~termios.HUPCL; termios.tcsetattr(sv.fd, termios.TCSANOW, at)
    time.sleep(0.2); sv.read(4096); sv.write(b"x\r"); time.sleep(0.3); sv.read(4096)
    servo = lambda c: (sv.write((c + "\r").encode()), sv.flush())
    ts = serial.Serial(find_port("16c0"), 115200, timeout=0.3); ts.write(b"\r"); time.sleep(0.2); ts.read(65536)
    ps = [float(x) for x in a.pauses.split(",")]; trials = ps * a.reps; random.shuffle(trials)
    res = {p: [] for p in ps}
    fd = qc.grab_node()
    try:
        for i, p in enumerate(trials):
            servo("loop 30 150 300 0"); time.sleep(1.5); qc.drain(fd)
            servo("off"); time.sleep(p); qc.drain(fd)
            ts.reset_input_buffer(); ts.write(b"ncsl 350\r"); time.sleep(0.005)   # (the log runs; the servo starts inside it)
            servo("loop 30 150 300 0")
            out = b""; end = time.time() + 12
            while time.time() < end:
                out += ts.read(65536)
                if b"NCSL done" in out: break
            ev = []
            for line in out.decode(errors="replace").splitlines():
                if line.startswith("E "):
                    q = line.split()[1:]; ev += [(int(q[k]) / 600.0, int(q[k + 1])) for k in range(0, len(q) - 1, 2)]
            r = ages_after_onset(sorted(ev), a.n)
            res[p].append(r)
            print(f"trial {i + 1}/{len(trials)} pause {p:5} s: " + (" ".join(f"{x[1]:.0f}" for x in r) if r else "no onset"), flush=True)
    finally:
        servo("off"); time.sleep(0.3); qc.drain(fd); os.close(fd); sv.close(); ts.close()
    print(f"\nthe data's age (us) of the k-th read after motion resumes: median over trials [p90]")
    print("pause  " + " ".join(f"{k:>7d}" for k in range(1, a.n + 1, 5)))
    for p in ps:
        rows = [r for r in res[p] if r]
        cols = []
        for k in range(0, a.n, 5):
            v = sorted(r[k][1] for r in rows if len(r) > k)
            cols.append(f"{st.median(v):4.0f}[{v[9 * len(v) // 10]:2.0f}]" if v else "      -")
        print(f"{p:5}  " + " ".join(f"{c:>7s}" for c in cols))
    json.dump({str(p): v for p, v in res.items()}, open(a.json, "w"))


if __name__ == "__main__":
    main()
