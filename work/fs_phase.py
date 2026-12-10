#!/usr/bin/env python3
"""fs_phase.py -- where in the sensor's frame a register changes (plan/57): the Teensy's `frx` (pin 14 light under the lens, pin 18 NCS)
records while the mouse's fast sampler (fw/sensor/paw_main.c code 2 << 24) reads one register N times. The sampler's own stamps (read
timer, 1/16 us) give the reads' relative times; the NCS falls on the Teensy's trace anchor them to the light. Each change of the value is
bounded by two reads -> a window in frame phase (since the flash start); windows from all changes and runs intersect to the offset.

    python3 work/fs_phase.py ELF [--reg 01:53] [--n 64] [--runs 3]
"""
import argparse, os, select, sys, termios, time, threading
import numpy as np
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path[:0] = [ROOT, HERE, os.path.join(ROOT, "out")]
import frx, sensor_sample as ss


def teensy_frx(n, out, t_sent):
    fd = os.open(os.environ.get("TEENSY_TTY", "/dev/ttyACM0"), os.O_RDWR | os.O_NOCTTY)
    a = termios.tcgetattr(fd); a[3] &= ~(termios.ICANON | termios.ECHO); a[0] = 0; a[1] = 0; termios.tcsetattr(fd, termios.TCSANOW, a)
    os.write(fd, b"\r"); end = time.time() + 0.2
    while time.time() < end:
        if select.select([fd], [], [], 0.05)[0]: os.read(fd, 65536)
    os.write(fd, f"frxe {n}\r".encode()); t_sent.append(time.time())
    buf, last = b"", time.time()
    while time.time() - last < 1.5:
        if select.select([fd], [], [], 0.2)[0]: buf += os.read(fd, 65536); last = time.time()
    os.close(fd); out.append(buf.decode(errors="replace"))


def parse_frxe(txt):
    hz = float(__import__("re").search(r"cycles at (\d+) Hz", txt).group(1))
    R = np.array([int(x) for l in txt.splitlines() if l.startswith("R ") for x in l.split()[1:]], dtype=np.int64).reshape(-1, 2)
    E = np.array([int(x) for l in txt.splitlines() if l.startswith("E ") for x in l.split()[1:]], dtype=np.int64).reshape(-1, 2)
    tl = R[:, 0] / hz * 1e6; v = R[:, 1] * 3.3 / 4095
    falls = np.sort(E[E[:, 1] == 0, 0]) / hz * 1e6 if len(E) else np.array([])
    return tl, v, falls


def light_f0(t, v):
    x = v - v.mean(); t = t * 1e-6
    fs = np.arange(12000, 21000, 1.0); f0 = fs[int(np.argmax(np.abs(np.exp(-2j * np.pi * np.outer(fs, t)) @ x)))]
    fs2 = np.arange(f0 - 2, f0 + 2, 0.05); return fs2[int(np.argmax(np.abs(np.exp(-2j * np.pi * np.outer(fs2, t)) @ x)))]


def one_run(a, S, link, target, kc, peek):
    out, t_sent = [], []
    th = threading.Thread(target=teensy_frx, args=(8000, out, t_sent)); th.start()
    while not t_sent: time.sleep(0.001)
    time.sleep(a.delay)
    link.xfer(kc.pkt(target, 6, 1, 8, 1, a.pg, a.rg, a.n), strict=False)
    th.join()
    for _ in range(100):
        time.sleep(0.02)
        w = peek(S["paw_fs_n"] & ~3, 1)[0]
        if w is not None and (w >> 8 * (S["paw_fs_n"] & 3) & 0xFF) == a.n: break
    else:
        return None, "no sampler result"
    base = S["paw_fs_v"] & ~3; off = S["paw_fs_v"] - base
    raw = b"".join(w.to_bytes(4, "little") for w in peek(base, (a.n + off + 3) // 4))
    v = np.array(list(raw[off:off + a.n]))
    t = peek(S["paw_fs_t"], a.n)
    cnt = [x & 0xFFFF for x in t]; per = [x >> 16 for x in t]
    st = np.concatenate([[0.0], np.cumsum([((cnt[k + 1] - cnt[k]) % (per[k] or 1)) / 16.0 for k in range(a.n - 1)])])   # us, read 0 = 0
    txt = out[0]
    try:
        tl, light, falls = parse_frxe(txt)
    except Exception as e:
        return None, f"frxe parse: {e}"
    if len(falls) < 2: return None, "no NCS edges"
    f0 = light_f0(tl, light); T = 1e6 / f0
    dt_us = float(np.median(np.diff(tl)))
    ph = (tl / T) % 1.0; nb = max(10, int(T / dt_us))
    prof = np.array([light[(ph >= k / nb) & (ph < (k + 1) / nb)].mean() for k in range(nb)])
    onset = (int(np.argmax(np.roll(prof, -1) - prof)) + 0.5) / nb
    r = dict(contrast_mV=1000 * (prof.max() - prof.min()))
    # the anchor: offset o with falls ~ o + st[k] (edge interrupt: a fixed ~0.1-0.3 us after the true fall)
    best = (0, 0.0)
    for f in falls:
        for s_ in st:
            o = f - s_; d = falls[:, None] - (o + st[None, :])
            sc = int(np.sum(np.any(np.abs(d) < 1.0, axis=1)))
            if sc > best[0]: best = (sc, o)
    sc, o = best
    d = falls[:, None] - (o + st[None, :]); hit = np.abs(d) < 1.0
    resid = d[hit]; o = o + float(np.median(resid))
    if sc < a.n // 2: return None, f"anchor weak: {sc} of {a.n} reads matched NCS falls ({len(falls)} falls)"
    rt = o + st
    p = ((rt / T) - onset) % 1.0 * T                                   # each read's phase since its frame's flash start, us
    fr = np.floor(rt / T - onset)
    prof = np.roll(prof, -int(onset * nb))
    return dict(resid=float(np.ptp(resid)), prof=prof, v=v, p=p, fr=fr, T=T, f0=f0, matched=sc, falls=len(falls), spacing=float(np.median(np.diff(st))), contrast=r["contrast_mV"]), None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("elf"); ap.add_argument("--reg", default="01:53"); ap.add_argument("--n", type=int, default=64)
    ap.add_argument("--runs", type=int, default=3); ap.add_argument("--delay", type=float, default=0.012)
    a = ap.parse_args(argv)
    a.pg, a.rg = (int(x, 16) for x in a.reg.split(":"))
    import ko1_cfg as kc, ko1_dbg as kd, mouse_trace as mt
    S = ss.syms(a.elf); link, target = mt.link_for("wired")
    def peek(addr, n):
        for _ in range(5):
            try: return kd.peek(link, target, addr, n)
            except SystemExit: time.sleep(0.05)
        raise SystemExit("the debug peek does not answer")
    T = None; nb = 200; inside = np.zeros(nb); outside = np.zeros(nb); nch = 0; same_frame = [0, 0]; per_run = []
    for k in range(a.runs):
        r, err = one_run(a, S, link, target, kc, peek)
        if err: print(f"run {k}: {err}"); continue
        T = r["T"]; v, p, fr = r["v"], r["p"], r["fr"]
        ch = [i for i in range(1, a.n) if v[i] != v[i - 1]]
        run_in = np.zeros(nb); run_n = 0
        import collections
        per_fr = collections.Counter(int(fr[i]) for i in ch); frames = range(int(fr[0]) + 1, int(fr[-1]))
        hist = collections.Counter(per_fr.get(f, 0) for f in frames)
        prof = r["prof"]; hi = prof > (prof.min() + 0.5 * (prof.max() - prof.min()))
        print(f"   changes per light frame (inner frames): {dict(sorted(hist.items()))}; flash above half height {hi.mean() * T:.1f} us of {T:.1f}")
        print(f"   change phases (window mid, us): {sorted(round(float((p[i-1] + (p[i]-p[i-1]) % T / 2) % T), 1) for i in ch)}")
        print(f"run {k}: {r['f0']:.1f} Hz (T {T:.2f} us), light contrast {r['contrast']:.0f} mV, reads {a.n} spaced {r['spacing']:.1f} us, "
              f"{r['matched']} matched to {r['falls']} NCS falls (residual spread {r['resid']:.2f} us); changes {len(ch)}")
        for i in range(1, a.n):
            lo, hi = p[i - 1], p[i]; span = (fr[i] - fr[i - 1])
            changed = bool(v[i] != v[i - 1])
            same_frame[int(changed)] += int(span == 0)
            bins = (np.arange(nb) + 0.5) / nb * T
            if span >= 1 and not changed: continue                    # (a frame edge between, no change: says nothing about one phase)
            if span > 1: continue                                     # (two frame edges between: ambiguous)
            m = ((bins > lo) & (bins <= hi)) if hi >= lo else ((bins > lo) | (bins <= hi))
            if changed: inside += m; nch += 1; run_in += m; run_n += 1
            else: outside += m
        if run_n:
            top = run_in.max(); sel = np.where(run_in == top)[0]; bb = (np.arange(nb) + 0.5) / nb * T
            per_run.append(f"{bb[sel].min():.1f}..{bb[sel].max():.1f} us {int(top)}/{run_n}")
        if k == a.runs - 1 or True:
            pass
    if T is None or not nch: print("no windows"); return
    print("per run (best phase, windows covering it):", "; ".join(per_run))
    bins = (np.arange(nb) + 0.5) / nb * T
    full = np.where(inside == nch)[0]
    print(f"\n{nch} change windows, {int(outside.sum() > 0)} no-change constraints; changes with both reads in one light frame: {same_frame[1]}, "
          f"no-change pairs straddling nothing: {same_frame[0]}")
    if len(full):
        good = full[outside[full] == 0]
        sel = good if len(good) else full
        print(f"phase (us since the flash start) inside every change window: {bins[sel].min():.1f} .. {bins[sel].max():.1f}"
              + ("" if len(good) else "  (but some no-change pairs also cover it)"))
    else:
        top = inside.max(); sel = np.where(inside == top)[0]
        print(f"no phase is inside every window; best {int(top)} of {nch}: {bins[sel].min():.1f} .. {bins[sel].max():.1f} us")
    # coarse histogram: fraction of change windows covering each 5 us slice
    for s in range(0, int(T), 5):
        m = (bins >= s) & (bins < s + 5)
        print(f"  {s:3d}-{s+5:3d} us  {'#' * int(round(40 * inside[m].mean() / nch))}  {inside[m].mean() / nch:.2f}   veto {outside[m].mean():.0f}")


if __name__ == "__main__":
    main()
