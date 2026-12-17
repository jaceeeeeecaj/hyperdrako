#!/usr/bin/env python3
"""onset_shape.py LABEL [--reps 6 --pauses 0,1,3] -- the shape of the response to motion starting from rest, any build (no tracing).

Per trial the servo rests (its own 300 ms before a sweep, plus PAUSE s), then starts sharply: `sweep A B MS` (constant speed) or `a DEG` (a
full-speed step). Recorded through the onset:
  * the host's reports (evdev, KO-ONE nodes grabbed): (t, dx, dy) -- the response's shape, time from the first report;
  * the Teensy's sensor edges (ncsl: NCS + MOTION): the data's age at each motion-carrying read after the onset (relock.py's rule).
Per trial: the velocity profile (counts per 0.25 ms bin, 0..60 ms), the cumulative step response, t10 / t50 / t90 of the move, the lag at
20 ms against an ideal constant-speed start at the first report (sweeps), the first report's counts / a steady report's, the largest
report gap in the first 10 ms, the count jitter in the first 5 ms vs steady, and the ages of the first 40 motion reads.
Writes out/rig/onset_<LABEL>.json (every trial, raw) and prints a summary.  (the mouse in link mode; 6400 DPI recommended)"""
import argparse, json, os, random, select, statistics as st, struct, sys, threading, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "out")]
os.environ.setdefault("QC_NODE", "receiver")
MOVES = [   # (name, from, to, servo command template, leg ms or None for a step)
    ("fast sweep", 60, 120, "sweep {a} {b} 150", 150),
    ("medium sweep", 60, 120, "sweep {a} {b} 500", 500),
    ("slow sweep", 60, 120, "sweep {a} {b} 2000", 2000),
    ("step", 70, 110, "a {b}", None),
]
BIN = 0.25   # ms


def capture_host(fd, stop, out):
    rows = []; dx = dy = 0
    while not stop.is_set():
        if not select.select([fd], [], [], 0.05)[0]: continue
        try: b = os.read(fd, 24 * 512)
        except BlockingIOError: continue
        for k in range(0, len(b), 24):
            sec, us, ty, code, val = struct.unpack("llHHi", b[k:k + 24])
            if ty == 2 and code == 0: dx += val
            elif ty == 2 and code == 1: dy += val
            elif ty == 0 and code == 0 and (dx or dy): rows.append((sec + us / 1e6, dx, dy)); dx = dy = 0
    out["rows"] = rows


def shape(rows, leg_ms):
    """rows: (t s, dx, dy) of one move. Time from the first report, ms; counts = |dx| + |dy| (the servo moves along one axis mostly)."""
    if len(rows) < 12: return None
    # (the onset: the first report from which 10 more arrive within 20 ms -- sustained motion; the SG90 often gives a lone count first, up
    # to ~0.3 s before it really moves: kept as pre-onset)
    k0 = next((k for k in range(len(rows) - 10) if rows[k + 10][0] - rows[k][0] <= 0.020), None)
    if k0 is None: return None
    pre = rows[:k0]; pre_c = sum(abs(r[1]) + abs(r[2]) for r in pre); pre_lead = round((rows[k0][0] - rows[0][0]) * 1e3, 2) if pre else 0.0
    rows = rows[k0:]
    t0 = rows[0][0]; T = [(r[0] - t0) * 1e3 for r in rows]; C = [abs(r[1]) + abs(r[2]) for r in rows]
    total = sum(C); cum = []; s = 0
    for c in C: s += c; cum.append(s)
    def t_at(f):
        for t, c in zip(T, cum):
            if c >= f * total: return round(t, 3)
    nb = int(60 / BIN); vel = [0] * nb
    for t, c in zip(T, C):
        i = int(t / BIN)
        if i < nb: vel[i] += c
    # the steady speed: counts / ms over the middle of a sweep (40..80 % of the move's duration from the first report)
    dur = T[-1]
    mid = [(t, c) for t, c in zip(T, C) if 0.4 * dur <= t <= 0.8 * dur]
    v_ss = sum(c for _, c in mid) / (0.4 * dur) if mid and dur > 5 else None     # counts / ms
    steady_c = st.median([c for _, c in mid]) if mid else None
    lag20 = None
    if leg_ms and v_ss:
        c20 = sum(c for t, c in zip(T, C) if t <= 20.0)
        lag20 = round(20.0 - c20 / v_ss, 3)                # ms behind an ideal start at the first report
    iv = [b - a for a, b in zip(T, T[1:])]
    gap10 = round(max([d for a, d in zip(T, iv) if a < 10] or [0]), 3)
    def jit(seg):
        j = [abs(b - a) / ((a + b) / 2) for a, b in zip(seg, seg[1:]) if a + b >= 4]
        return round(st.mean(j), 3) if j else None
    early = [c for t, c in zip(T, C) if t < 5]
    return dict(pre_reports=len(pre), pre_counts=pre_c, pre_lead_ms=pre_lead, total=total, dur_ms=round(dur, 2), v_ss=round(v_ss, 3) if v_ss else None, steady_c=steady_c, first_c=C[0],
                first_ratio=round(C[0] / steady_c, 3) if steady_c else None, t10=t_at(0.1), t50=t_at(0.5), t90=t_at(0.9), lag20=lag20,
                gap10=gap10, jit_early=jit(early), jit_mid=jit([c for _, c in mid]), vel=vel,
                cum=[round(c / total, 4) for c in cum[:400]], tcum=[round(t, 3) for t in T[:400]])


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__); ap.add_argument("label"); ap.add_argument("--reps", type=int, default=6)
    ap.add_argument("--pauses", default="0,1,3"); ap.add_argument("--log-ms", type=int, default=1200); ap.add_argument("--ft", type=float, default=None, help="the build's frame period, us (default the lock's 83.33: give it for an unlocked build)")
    ap.add_argument("--arms", default="on,off"); ap.add_argument("--moves", default="")
    ap.add_argument("--raw", action="store_true", help="plan/76: keep the Teensy's edges from 1 ms before to 4 ms after the first MOTION fall")
    ap.add_argument("--var", default="on_off", help="the byte the arms poke: on_off (the onset read) or on_nogrid (2026-12-17: its regrid); arm on = 0, off = 1")
    ap.add_argument("--elf", default="", help="plan/76: an onset-read build's ELF -- every trial runs twice-shuffled arms, on_off 0 (onset read on) / 1 (off), poked over SWD in the rest")
    a = ap.parse_args(argv)
    import serial, termios, quick_cmp as qc, relock as rl
    from spilog import find_port
    ts = serial.Serial(find_port("16c0"), 115200, timeout=0.3); ts.write(b"\r"); time.sleep(0.2); ts.read(65536)
    sv = serial.Serial(find_port("2341"), 115200, timeout=0.3); at = termios.tcgetattr(sv.fd); at[2] &= ~termios.HUPCL; termios.tcsetattr(sv.fd, termios.TCSANOW, at)
    time.sleep(0.2); sv.read(4096)
    def servo(c):
        sv.reset_input_buffer(); sv.write(b"x\r"); sv.flush(); time.sleep(0.05); sv.write((c + "\r").encode()); sv.flush()
    pauses = [float(x) for x in a.pauses.split(",")]
    arms = a.arms.split(",") if a.elf else [None]
    mv = [i for i, m in enumerate(MOVES) if not a.moves or m[0].split()[0] in a.moves.split(",")]
    trials = [(m, p, k) for m in mv for p in pauses for k in arms] * a.reps; random.shuffle(trials)
    Y = {}
    if a.elf:
        import flock_diag as fdg
        fdg.VARS = (a.var, "on_xn", "on_why", "on_lg", "on_li"); Y = fdg.syms(a.elf)
    def dump(addr, n):
        import re
        ts.reset_input_buffer(); ts.write(f"dump {addr:08X} {n}\r".encode()); r = b""; end = time.time() + 10
        while time.time() < end and b"DUMP END" not in r: r += ts.read(4096)
        w = []
        for m_ in re.finditer(r"^[0-9A-F]{8}:((?: [0-9A-F]{8})+)", r.decode(errors="replace").replace("\r", ""), re.M): w += [int(x, 16) for x in m_.group(1).split()]
        return w[:n]
    def set_off(v):                                        # (on_off, a byte: read-modify-write of its word)
        ad = Y[a.var][0]; w = dump(ad & ~3, 1)[0]; sh = 8 * (ad & 3); w = (w & ~(0xFF << sh)) | ((v & 0xFF) << sh)
        ts.write(f"poke {ad & ~3:08X} {w:08X}\r".encode()); time.sleep(0.15); ts.read(65536)
        if (dump(ad & ~3, 1)[0] >> sh) & 0xFF != v: raise SystemExit(f"{a.var} did not take")
    def counters(): return dict(xn=dump(Y["on_xn"][0], 1)[0], why=dump(Y["on_why"][0], 5)) if Y else {}
    c0 = counters(); print("counters before", c0, flush=True)
    li_prev = [dump(Y["on_li"][0], 1)[0] if "on_li" in Y else 0]
    fd = qc.grab_node(); out = []; pos = {}
    try:
        for i, (mi, p, arm) in enumerate(trials):
            name, A, B, tmpl, leg = MOVES[mi]
            fwd = pos.get(mi, 0) % 2 == 0; pos[mi] = pos.get(mi, 0) + 1
            fr, to = (A, B) if fwd else (B, A)
            servo(f"a {fr}")
            if arm: set_off(0 if arm == "on" else 1)       # (in the move to the start: armed or not from the next idle reads)
            time.sleep(0.6 + p); qc.drain(fd)              # (at the start, at rest: 0.6 s + the pause)
            stop = threading.Event(); host = {}; th = threading.Thread(target=capture_host, args=(fd, stop, host)); th.start()
            ts.reset_input_buffer(); ts.write(f"ncsl {a.log_ms}\r".encode()); time.sleep(0.005)
            servo(tmpl.format(a=fr, b=to)); t_cmd = time.time()
            raw = b""; end = time.time() + 12
            while time.time() < end:
                raw += ts.read(65536)
                if b"NCSL done" in raw: break
            time.sleep(max(0.0, (leg or 300) / 1000 + 0.35 - (time.time() - t_cmd)))
            stop.set(); th.join()
            ev = []
            for line in raw.decode(errors="replace").splitlines():
                if line.startswith("E "):
                    q = line.split()[1:]; ev += [(int(q[k]) / 600.0, int(q[k + 1])) for k in range(0, len(q) - 1, 2)]
            ages = rl.ages_after_onset(sorted(ev), 40, a.ft, split=True) or []   # (plan/76: an onset read just after the lock's writes is its own read)
            rows = [r for r in host.get("rows", []) if r[0] >= t_cmd]
            sh = shape(rows, leg)
            lg = None
            if "on_lg" in Y:                               # (plan/76 diagnosis: this trial's first-edge records, the firmware's view of the onset)
                li = dump(Y["on_li"][0], 1)[0]; L = dump(Y["on_lg"][0], 48); lg = [L[3 * (j & 15):3 * (j & 15) + 3] for j in range(max(li_prev[0], li - 16), li)]; li_prev[0] = li
            if a.raw:
                m0 = next((t for t, g in sorted(ev) if g == 1), None)
                raw_ev = [(round(t - m0, 2), g) for t, g in sorted(ev) if m0 is not None and m0 - 1000 <= t <= m0 + 4000]
            rec = dict(move=name, pause=p, arm=arm, onlg=lg, **({"raw": raw_ev} if a.raw else {}), dir="+" if fwd else "-", ages=[x[1] for x in ages], age_t=[x[0] for x in ages], gap_raw=[x[2] for x in ages], ft=a.ft or 250 / 3, **(sh or {}))
            out.append(rec)
            print(f"{i + 1}/{len(trials)} {name:12s} pause {p}{' ' + arm if arm else ''}: " + (f"first {sh['first_c']} ({sh['first_ratio']}x), t10/50/90 {sh['t10']}/{sh['t50']}/{sh['t90']} ms, "
                  f"lag20 {sh['lag20']} ms, gap10 {sh['gap10']} ms; ages " if sh else "no host motion; ages ") + " ".join(f"{x:.0f}" for x in rec["ages"][:8]), flush=True)
    finally:
        servo("off"); time.sleep(0.3); qc.drain(fd); os.close(fd)
        if Y:
            try: c1 = counters(); print("counters after", c1, flush=True); set_off(0)
            except Exception as ex: print("counters:", ex)
        sv.close(); ts.close()
    json.dump(out, open(os.path.join(os.path.dirname(HERE), "out", "rig", f"onset_{a.label}.json"), "w"))
    print(f"\n{a.label}: per move (median over trials)")
    for name, arm in [(n_[0], k) for n_ in MOVES for k in arms]:
        g = [r for r in out if r["move"] == name and r.get("arm") == arm and r.get("t10") is not None]
        name = name + (f" [{arm}]" if arm else "")
        if not g: continue
        md = lambda k: (lambda v: round(st.median(v), 3) if v else None)([r[k] for r in g if r.get(k) is not None])
        a1 = [r["ages"][0] for r in g if r["ages"]]; a5 = [x for r in g for x in r["ages"][1:6]]
        print(f"  {name:12s} n {len(g)}: first report {md('first_ratio')}x steady, t10/50/90 {md('t10')}/{md('t50')}/{md('t90')} ms, lag20 {md('lag20')} ms, "
              f"gap10 {md('gap10')} ms, jitter early/mid {md('jit_early')}/{md('jit_mid')}; age read 1 {round(st.median(a1), 1) if a1 else None}, reads 2-6 "
              f"{round(st.median(a5), 1) if a5 else None} us")
    return 0


if __name__ == "__main__":
    sys.exit(main())
