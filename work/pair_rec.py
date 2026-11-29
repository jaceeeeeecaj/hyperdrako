#!/usr/bin/env python3
"""pair_rec.py -- the KO-ONE against a reference mouse moved together with it (taped / banded side by side, the same orientation): what the
firmware does to the motion, measured, not felt (plan/31, 2026-11-29: "feels like acceleration when starting / slowing", "inconsistent").

    sudo python3 work/pair_rec.py rec OUT.json [--seconds 20] [--ref endgame]   # move both as one: starts, stops, slow and fast strokes

Slide the pair along a straight edge (a ruler or a book held down), back and forth, with full stops between strokes: side by side, any
rotation moves the two sensors by different amounts (they are at different points), most of all in slow, fine motion (2026-11-29: free
hand motion read a 12..14 deg angle between them and per-stroke ratios of 0.82..1.54, so a "19 % more at slow speed" was not the firmware).
    python3 work/pair_rec.py show OUT.json [OUT2.json ...]

Both mice from evdev in one loop (the kernel's timestamps, one clock). `show`:
  * the map: the reference's counts onto ours (a 2x2 fit over 2 ms velocities: the CPI ratio and the angle between the two);
  * delay: ours against the reference in 100 ms windows (the lag that best aligns the velocities, 0.125 ms steps): median = our extra
    latency, its spread = how consistent it is;
  * linearity: our counts / the reference's mapped counts per 4 ms window (after the median delay), by the reference's speed, and at starts
    (the first 20 ms after >= 50 ms still) and stops (the last 20 ms before): 1.00 everywhere = no acceleration; above / below = gain / loss;
  * starts: our first counts after a pause minus the reference's, per start.
"""
import argparse
import json
import os
import struct
import sys
import time


def nodes(names):
    out, cur = {}, None
    for line in open("/proc/bus/input/devices"):
        if line.startswith("N: Name="):
            cur = line.split("=", 1)[1].strip().strip('"')
        elif line.startswith("H: Handlers=") and "mouse" in line:
            ev = [h for h in line.split("=", 1)[1].split() if h.startswith("event")]
            for k, n in names.items():
                if ev and k not in out and n.lower() in (cur or "").lower():
                    out[k] = ("/dev/input/" + ev[0], cur)
    return out


def rec(out, seconds, ref):
    import select
    nd = nodes({"ours": "KO-ONE 8K RECEIVER", "ref": ref})
    if len(nd) < 2:
        raise SystemExit(f"need both mice: found {nd} (the names: grep '^N:' /proc/bus/input/devices; --ref PART picks the reference)")
    fds = {k: os.open(p, os.O_RDONLY | os.O_NONBLOCK) for k, (p, _) in nd.items()}
    acc = {k: [0, 0] for k in fds}; rows = {k: [] for k in fds}; dropped = {k: 0 for k in fds}
    print(f"recording {nd['ours'][1]} and {nd['ref'][1]} for {seconds:.0f} s: move both together (starts, stops, slow, fast)")
    end = time.time() + seconds
    inv = {v: k for k, v in fds.items()}
    while time.time() < end:
        r = select.select(list(fds.values()), [], [], 0.05)[0]
        for fd in r:
            k = inv[fd]
            try:
                buf = os.read(fd, 24 * 4096)
            except BlockingIOError:
                continue
            for o in range(0, len(buf) - 23, 24):
                sec, usec, typ, code, val = struct.unpack_from("llHHi", buf, o)
                if typ == 2 and code in (0, 1):
                    acc[k][code] += val
                elif typ == 0 and code == 3:
                    dropped[k] += 1
                elif typ == 0 and code == 0 and (acc[k][0] or acc[k][1]):
                    rows[k].append((sec * 1e6 + usec, acc[k][0], acc[k][1])); acc[k] = [0, 0]
    for fd in fds.values():
        os.close(fd)
    json.dump({"names": {k: v[1] for k, v in nd.items()}, "rows": rows, "dropped": dropped}, open(out, "w"))
    print(f"ours {len(rows['ours'])} reports, reference {len(rows['ref'])} -> {out}" + (f"  WARNING SYN_DROPPED {dropped}" if any(dropped.values()) else ""))


def q(xs, unit=""):
    import numpy as np
    xs = np.asarray(xs, float)
    if not len(xs): return "n 0"
    p = lambda f: np.quantile(xs, f)
    return f"n {len(xs):5d}  p1 {p(.01):7.2f}  p10 {p(.1):7.2f}  med {p(.5):7.2f}  p90 {p(.9):7.2f}  p99 {p(.99):7.2f}{unit}"


def show(path):
    import numpy as np
    d = json.load(open(path)); R = {k: np.array(v, float) for k, v in d["rows"].items()}
    t0 = min(R["ours"][0, 0], R["ref"][0, 0]); t1 = max(R["ours"][-1, 0], R["ref"][-1, 0])
    dt = 125.0                                             # us: the grid
    n = int((t1 - t0) / dt) + 2
    def grid(a):                                           # counts per grid cell (x, y)
        g = np.zeros((n, 2)); i = ((a[:, 0] - t0) / dt).astype(int); np.add.at(g, i, a[:, 1:3]); return g
    O, F = grid(R["ours"]), grid(R["ref"])
    bins = lambda g, k: g[: len(g) // k * k].reshape(-1, k, 2).sum(1)
    o2, f2 = bins(O, 16), bins(F, 16)                       # 2 ms velocities
    A, *_ = np.linalg.lstsq(f2, o2, rcond=None)            # ours ~= ref @ A
    Fm = F @ A
    ratio = np.sqrt(abs(np.linalg.det(A)))
    ang = np.degrees(np.arctan2(A[0, 1] - A[1, 0], A[0, 0] + A[1, 1]))
    print(f"== {path}: ours {len(R['ours'])} reports, reference {len(R['ref'])} ({d['names']['ref']}), {(t1 - t0) / 1e6:.1f} s")
    print(f"   map: our counts = {ratio:.3f} x the reference's (CPI ratio), angle {ang:+.1f} deg")
    # delay. Information about it is only where the motion changes (starts, stops, turns): (1) one delay over the whole recording, (2) its
    # spread over 250 ms windows, (3) at each start and stop the time to cover the first / last 1, 3, 10, 30 counts (ours' scale)
    k = np.ones(32) / 32                                   # (4 ms)
    sm = lambda g: np.stack([np.convolve(g[:, c], k, "same") for c in (0, 1)], 1)
    Os, Fsm = sm(O), sm(Fm)
    LMAX = 80
    def best_lag(a0, a1):
        ow = Os[a0:a1]
        errs = np.array([((ow - Fsm[a0 - L:a1 - L]) ** 2).sum() for L in range(-LMAX, LMAX + 1)])
        L = int(np.argmin(errs)) - LMAX
        if not 0 < L + LMAX < 2 * LMAX: return None
        a, b, c = errs[L + LMAX - 1], errs[L + LMAX], errs[L + LMAX + 1]
        return (L + (0.5 * (a - c) / (a - 2 * b + c) if a - 2 * b + c > 0 else 0.0)) * dt / 1000
    med = best_lag(LMAX, len(Os) - LMAX) or 0.0
    lags = []
    for s0 in range(LMAX, len(Os) - 2000 - LMAX, 1000):
        if np.abs(O[s0:s0 + 2000]).sum() < 500: continue
        x = best_lag(s0, s0 + 2000)
        if x is not None: lags.append(x)
    lags = np.array(lags)
    print(f"   delay, ours after the reference: {med:.3f} ms over the whole recording")
    print(f"     in 250 ms windows  {q(lags)}  (spread p90 - p10 {np.quantile(lags, .9) - np.quantile(lags, .1):.3f} ms)" if len(lags) > 2 else "     (too few moving windows)")
    # linearity after the median delay: 4 ms windows
    sh = int(round(med * 1000 / dt))
    Fs = np.roll(Fm, sh, axis=0)                            # (the reference delayed by ours: aligned)
    o4, f4 = bins(O, 32), bins(Fs, 32)
    so, sf = np.hypot(*o4.T), np.hypot(*f4.T)
    moving = sf > 2
    # still periods on the reference: >= 50 ms (400 cells) without counts -> starts / stops
    act = np.abs(F).sum(1) > 0; idx = np.flatnonzero(act)
    starts, stops = [], []
    for a, b in zip(idx, idx[1:]):
        if b - a >= 400: stops.append(a); starts.append(b)
    if len(idx): starts = [idx[0]] + starts
    def win_ratio(cells):                                  # our counts / reference's over the given 125 us cells (after the delay)
        so_ = np.hypot(*O[cells].sum(0)); sf_ = np.hypot(*Fs[cells].sum(0)); return so_ / sf_ if sf_ > 3 else None
    st = [r for r in (win_ratio(np.arange(s, min(n, s + 160))) for s in starts) if r]
    sp = [r for r in (win_ratio(np.arange(max(0, s - 160), s + 1)) for s in stops) if r]
    print("   linearity: our counts / the reference's (mapped, after the delay), 4 ms windows by the reference's speed:")
    if moving.any():
        sp_ = sf[moving] / 4                                # counts per ms (ours' scale)
        r_ = so[moving] / sf[moving]
        edges = np.quantile(sp_, [0, .2, .4, .6, .8, 1])
        for lo, hi in zip(edges, edges[1:]):
            m = (sp_ >= lo) & (sp_ <= hi)
            print(f"     {lo:7.1f} .. {hi:7.1f} counts/ms   ratio {so[moving][m].sum() / sf[moving][m].sum():.3f}  (windows {m.sum()}, median {np.median(r_[m]):.3f})")
    print(f"     starts (first 20 ms after >= 50 ms still) ratio  {q(st)}")
    print(f"     stops (last 20 ms before still)            ratio  {q(sp)}")
    # starts: first counts
    ost = np.flatnonzero(np.abs(O).sum(1) > 0)
    dd = []
    for s in starts:
        j = ost[np.searchsorted(ost, s - 8):]              # (from 1 ms before the reference's start: stray rounding counts earlier are not a start)
        if len(j) and j[0] - s < 400: dd.append((j[0] - s) * dt / 1000)
    print(f"   starts: our first counts after the reference's, ms  {q(dd)}")
    # per stroke (still >= 30 ms on both between strokes): our whole displacement / the reference's mapped, by the stroke's peak speed. No
    # delay in it; with straight-edge strokes it is the linearity check that hand rotation cannot fake
    act2 = (np.abs(F).sum(1) > 0) | (np.abs(O).sum(1) > 0); ix = np.flatnonzero(act2)
    if len(ix):
        cs = [ix[0]] + [c for a_, c in zip(ix, ix[1:]) if c - a_ >= 240]; ce = [a_ for a_, c in zip(ix, ix[1:]) if c - a_ >= 240] + [ix[-1]]
        rw = []
        for s_, e_ in zip(cs, ce):
            df = Fm[s_:e_ + 1].sum(0); L = np.hypot(*df)
            if L < 20 or e_ - s_ < 64: continue
            pk = np.max(np.hypot(*bins(Fm[s_:e_ + 1], 32).T)) / 4
            rw.append((pk, np.hypot(*O[s_:e_ + 1].sum(0)) / L))
        rw = np.array(rw)
        print(f"   per stroke (from still to still): our displacement / the reference's, by peak speed ({len(rw)} strokes; flat = linear):")
        if len(rw) >= 4:
            for part in np.array_split(np.argsort(rw[:, 0]), 4):
                r = rw[part]; print(f"     peak {r[:, 0].min():6.1f} .. {r[:, 0].max():6.1f} counts/ms   ratio med {np.median(r[:, 1]):.3f}  (p10 {np.quantile(r[:, 1], .1):.3f}, p90 {np.quantile(r[:, 1], .9):.3f}, strokes {len(r)})")
    Po, Pf = np.cumsum(O, 0), np.cumsum(Fm, 0)             # (positions, ours' scale, no delay applied)
    def progress(P, a, u): return (P - P[a]) @ u           # (along the direction u, from cell a)
    def first(p, a, v, lim=3200):                          # the first cell at or after a where p reaches v
        w = np.flatnonzero(p[a:a + lim] >= v); return a + w[0] if len(w) else None
    print("   at starts, ours later than the reference by (ms) to move the first N counts along the stroke (the same at every N: no acceleration;")
    print("   larger at the first counts: held back at the start, then caught up; smaller: sent early):")
    res = {v: [] for v in (1, 3, 10, 30)}
    for s_ in starts:
        a = max(0, s_ - 8)
        j = first(np.hypot(*(Pf - Pf[a]).T), a, 30)
        if j is None: continue
        u = (Pf[j] - Pf[a]) / np.hypot(*(Pf[j] - Pf[a]))
        pf_, po_ = progress(Pf, a, u), progress(Po, a, u)
        for v in res:
            jf, jo = first(pf_, a, v), first(po_, a, v)
            if jf is not None and jo is not None: res[v].append((jo - jf) * dt / 1000)
    for v, x in res.items():
        print(f"     {v:3d} counts  {q(x)}")
    print("   at stops, ours later than the reference by (ms) with N counts still to go (along the stroke's last 30 counts):")
    res = {v: [] for v in (30, 10, 3, 1)}
    for b in stops:
        e = min(n - 1, b + 800)                            # (still: both at their final positions here)
        j = None
        for jj in range(b, max(0, b - 3200), -1):          # (where the reference was 30 counts before its final position)
            if np.hypot(*(Pf[e] - Pf[jj])) >= 30: j = jj; break
        if j is None: continue
        u = (Pf[e] - Pf[j]) / np.hypot(*(Pf[e] - Pf[j]))
        rf, ro = (Pf[e] - Pf) @ u, (Po[e] - Po) @ u          # (still to go, along u)
        for v in res:
            jf = first(-rf, j, -v); jo = first(-ro, j, -v)
            if jf is not None and jo is not None: res[v].append((jo - jf) * dt / 1000)
    for v, x in res.items():
        print(f"     {v:3d} counts  {q(x)}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("rec"); r.add_argument("out"); r.add_argument("--seconds", type=float, default=20); r.add_argument("--ref", default="endgame")
    s = sub.add_parser("show"); s.add_argument("files", nargs="+")
    a = ap.parse_args(argv)
    if a.cmd == "rec":
        rec(a.out, a.seconds, a.ref)
    else:
        for f in a.files: show(f)
    return 0


if __name__ == "__main__":
    sys.exit(main())
