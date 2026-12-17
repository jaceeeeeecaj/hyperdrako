#!/usr/bin/env python3
"""relock.py -- plan/71 s3: the frame lock's re-lock after a pause. Per trial: the servo sweeps 1.5 s (the lock settles), stops, the pause,
then the Teensy logs NCS / MOTION falls (`ncsl`, continuous) and the servo starts again; the first MOTION fall is the onset. Each read after
it: the data's age (the read's start - the newest MOTION fall, mod the frame: work/teensy_edges.py's rule). Pauses interleaved at random,
the input grabbed throughout (quick_cmp.grab_node), the servo's port held open (its stop / start timed to the ms).

    python3 work/relock.py [--pauses 0.1,0.5,2,10] [--reps 8] [--n 20] [--json out/rig/relock.json] [--arms on,off --elf ELF]
--arms (plan/73): the acquisition's jump on / off (fl_joff, poked over SWD in the pause before each trial), interleaved with the pauses"""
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


def read_starts(ncs):
    """plan/76: NCS falls -> read starts. A read is one fall; the frame lock's write (0x7F, 0x42, 0x7F) is three falls 10..25 us apart within
    ~70 us after a read. The old rule (falls within 100 us of the last one = one read) also swallowed an onset read landing just after the
    lock's writes; here exactly a following triple is taken as writes, anything else is a read."""
    out, i = [], 0
    while i < len(ncs):
        out.append(ncs[i])
        w = ncs[i + 1:i + 4]
        if len(w) == 3 and w[2] - ncs[i] < 75 and all(5 < b - a < 26 for a, b in zip(w, w[1:])):
            i += 4
        else:
            i += 1
    return out


def ages_after_onset(ev, n, ft=None, split=False):
    """the first n reads after the first MOTION fall that carry new motion -- a MOTION fall since the read before (2026-12-17, plan/73: MOTION
    falls once per read, at the first frame end with motion; a read with none since the last carries no new data, and its "age" from an older
    fall was an artefact: at the servo's start the falls come 7..20 reads apart, and the old rule (every read, the newest fall, mod a frame) gave
    a constant age there -- plan/72 s4's slow first reads were partly that). (read start - onset in us, age in us: read start - that fall, mod
    a frame; with several falls in one interval, the newest)"""
    ncs = [t for t, g in ev if g == 0]; mot = [t for t, g in ev if g == 1]
    if not mot: return None
    starts = []
    for t in ncs:
        if not starts or t - starts[-1][1] > 100: starts.append([t, t])
        else: starts[-1][1] = t
    starts = [s for s, _ in starts]
    if split: starts = read_starts(ncs)
    on = mot[0]; out = []; j = -1; prev = None
    for s in starts:
        if s <= on: prev = s; continue
        k = j
        while k + 1 < len(mot) and mot[k + 1] < s: k += 1
        if k > j and (prev is None or mot[k] > prev):
            out.append((round(s - on, 1), round((s - mot[k]) % (ft or FT), 1), round(s - mot[k], 1)))   # (plan/75: ft -- an unlocked build's frame; the raw gap kept)
        j = k; prev = s
        if len(out) >= n: break
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__); ap.add_argument("--pauses", default="0.1,0.5,2,10"); ap.add_argument("--reps", type=int, default=8)
    ap.add_argument("--n", type=int, default=20); ap.add_argument("--json", default=os.path.join(ROOT, "out", "rig", "relock.json"))
    ap.add_argument("--arms", default=""); ap.add_argument("--elf", default=""); ap.add_argument("--log-ms", type=int, default=800)
    a = ap.parse_args()
    import quick_cmp as qc, serial, termios
    from spilog import find_port
    sv = serial.Serial(find_port("2341"), 115200, timeout=0.3)
    at = termios.tcgetattr(sv.fd); at[2] &= ~termios.HUPCL; termios.tcsetattr(sv.fd, termios.TCSANOW, at)
    time.sleep(0.2); sv.read(4096); sv.write(b"x\r"); time.sleep(0.3); sv.read(4096)
    def servo(c):                                          # (plan/75: x first, as pause_curve.py: a bare loop after off did not always start)
        sv.reset_input_buffer()                            # (plan/75: its per-move lines read away -- unread, the host's buffer filled, the
                                                           # Arduino blocked on its serial writes and the servo stopped: the "no onset" trials)
        sv.write(b"x\r"); sv.flush(); time.sleep(0.05); sv.write((c + "\r").encode()); sv.flush()
    ts = serial.Serial(find_port("16c0"), 115200, timeout=0.3); ts.write(b"\r"); time.sleep(0.2); ts.read(65536)
    ps = [float(x) for x in a.pauses.split(",")]
    # (plan/75: an arm is "name:var=val,var=val" (fl_ prefix implied), arms ';'-separated; "on,off" still means fl_joff 0 / 1. Every knob any arm
    # names is set each trial: the arm's value, else 0 (zero-init = the build's default))
    if a.arms and ":" not in a.arms: spec = {m: ({"joff": 1} if m == "off" else {"joff": 0}) for m in a.arms.split(",")}
    else: spec = {x.split(":")[0]: {k: int(v, 0) for k, v in (kv.split("=") for kv in x.split(":")[1].split(",") if kv)} for x in a.arms.split(";")} if a.arms else {"": {}}
    arms = list(spec); knobs = sorted({k for d in spec.values() for k in d} | ({"joff", "jold", "jbias", "jsh", "jln", "phold"} if a.elf else set()))
    # (plan/75: every lab knob reset unless the arm sets it -- a knob one run's arm left set (fl_jold 3) silently ran a whole later run)
    trials = [(p, m) for p in ps for m in arms] * a.reps; random.shuffle(trials)
    res = {(p, m): [] for p in ps for m in arms}
    joff = None
    if a.elf:
        import flock_diag as fdg
        fdg.VARS = tuple(["fl_jl", "fl_jx", "fl_jli"] + ["fl_" + k for k in knobs]); Y = fdg.syms(a.elf); joff = 1
    def set_arm(m):                                        # (each knob: read-modify-write of its word through the Teensy's poke, in the pause)
        if joff is None: return
        import re
        for k in knobs:
            ad, sz = Y["fl_" + k]; v = spec[m].get(k, 0)
            ts.reset_input_buffer(); ts.write(f"dump {ad & ~3:08X} 1\r".encode()); r = b""; end = time.time() + 10
            while time.time() < end and b"DUMP END" not in r: r += ts.read(4096)
            w = int(re.search(r"^[0-9A-F]{8}: ([0-9A-F]{8})", r.decode(errors="replace").replace("\r", ""), re.M).group(1), 16); sh = 8 * (ad & 3)
            mk = (1 << (8 * sz)) - 1; w = (w & ~(mk << sh)) | ((v & mk) << sh)
            ts.write(f"poke {ad & ~3:08X} {w:08X}\r".encode()); time.sleep(0.15); ts.read(65536)
    def dump(addr, n):
        import re
        ts.reset_input_buffer(); ts.write(f"dump {addr:08X} {n}\r".encode()); r = b""; end = time.time() + 10
        while time.time() < end and b"DUMP END" not in r: r += ts.read(4096)
        w = []
        for m in re.finditer(r"^[0-9A-F]{8}:((?: [0-9A-F]{8})+)", r.decode(errors="replace").replace("\r", ""), re.M): w += [int(x, 16) for x in m.group(1).split()]
        return w[:n]
    jseen = [None]; jout = []
    def jumps():                                           # (plan/75: each new jump: its d, e and the first clean edge's error after it (fl_jx))
        if joff is None: return []
        li = dump(Y["fl_jli"][0], 1)[0]; jl = dump(Y["fl_jl"][0], 16); jx = dump(Y["fl_jx"][0], 16); out = []
        lo = li if jseen[0] is None else max(jseen[0], li - 16); jseen[0] = li
        for i in range(lo, li):
            v = jl[i & 15]; x = jx[i & 15]; d = (v >> 12) & 0xFF; d -= 256 if d > 127 else 0; e = v & 0xFFF; e -= 4096 if e > 2047 else 0
            r = x & 0xFFFF; r -= 65536 if r > 32767 else 0
            out.append(dict(d=d, e_us=e / 16, res_us=None if x == 0xFFFF0000 or x == 0 else r / 16, reads=x >> 16))
        return out
    jumps()
    fd = qc.grab_node()
    try:
        for i, (p, m) in enumerate(trials):
            set_arm(m); jumps()                            # (plan/75: the arm before the warm-up move too; its jumps not this trial's)
            servo("loop 30 150 300 0"); time.sleep(1.5); qc.drain(fd); jumps()   # (the warm-up's jumps read while it still moves: the pause stays short)
            servo("off"); t_off = time.time(); time.sleep(max(0.0, p - (time.time() - t_off))); qc.drain(fd)
            ts.reset_input_buffer(); ts.write(f"ncsl {a.log_ms}\r".encode()); time.sleep(0.005)   # (the log runs; the servo starts inside it)
            for tr in range(2):                            # (plan/75: one retry when the servo did not start inside the log)
                if tr:
                    servo("off"); time.sleep(max(0.3, p)); qc.drain(fd)
                    ts.reset_input_buffer(); ts.write(f"ncsl {a.log_ms}\r".encode()); time.sleep(0.005)
                servo("loop 30 150 300 0")
                out = b""; end = time.time() + 12
                while time.time() < end:
                    out += ts.read(65536)
                    if b"NCSL done" in out: break
                ev = []
                for line in out.decode(errors="replace").splitlines():
                    if line.startswith("E "):
                        q = line.split()[1:]; ev += [(int(q[k]) / 600.0, int(q[k + 1])) for k in range(0, len(q) - 1, 2)]
                r = [x[:2] for x in ages_after_onset(sorted(ev), a.n) or []] or None
                if r: break
            time.sleep(0.3); js = jumps(); jout.append(dict(pause=p, arm=m, jumps=js))
            if js: print("   jumps: " + "; ".join(f"d {j['d']} e {j['e_us']:.1f} -> {j['res_us']} us @{j['reads']}" for j in js), flush=True)
            res[(p, m)].append(r)
            print(f"trial {i + 1}/{len(trials)} pause {p:5} s {m}: " + (" ".join(f"{x[1]:.0f}@{x[0] / 1000:.1f}" for x in r[:12]) if r else
                  f"no onset ({sum(1 for _, g in ev if g == 0)} NCS / {sum(1 for _, g in ev if g == 1)} MOTION falls logged; {'NCSL done' in out.decode(errors='replace')})"), flush=True)
    finally:
        if a.elf: spec["_defaults"] = {}; set_arm("_defaults")
        servo("off"); time.sleep(0.3); qc.drain(fd); os.close(fd); sv.close(); ts.close()
    print(f"\nthe data's age (us) of the k-th motion-carrying read after motion resumes: median over trials [p90]")
    print("pause arm   " + " ".join(f"{k:>7d}" for k in range(1, a.n + 1, 5)) + "   ms to the 5th motion read within 19+-6 us")
    for (p, m), rr in res.items():
        rows = [r for r in rr if r]
        cols = []
        for k in range(0, a.n, 5):
            v = sorted(r[k][1] for r in rows if len(r) > k)
            cols.append(f"{st.median(v):4.0f}[{v[9 * len(v) // 10]:2.0f}]" if v else "      -")
        lk = []
        for r in rows:                                     # (the onset to the 5th motion-carrying read in a row within 19 +- 6 us, ms)
            run = 0; hit = None
            for tt, ag in r:
                run = run + 1 if 13 <= ag <= 25 else 0
                if run >= 5: hit = tt / 1000; break
            lk.append(hit)
        got = sorted(x for x in lk if x is not None)
        lks = f"{st.median(got):.1f} ms median ({len(got)}/{len(lk)} locked in the log)" if got else f"none locked ({len(lk)})"
        print(f"{p:5} {m:4}  " + " ".join(f"{c:>7s}" for c in cols) + "   " + lks)
    json.dump({**{f"{p}|{m}": v for (p, m), v in res.items()}, "_jumps": jout}, open(a.json, "w"))


if __name__ == "__main__":
    main()
