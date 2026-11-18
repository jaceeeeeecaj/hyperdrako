#!/usr/bin/env python3
"""motion_rec.py -- record the mouse's motion reports from evdev and look for periodic patterns in them.

    sudo python3 work/motion_rec.py rec  OUT.csv [--seconds 15] [--wired] [--name endgame]   # move the mouse in steady circles while it records
    python3 work/motion_rec.py show FILE.csv [FILE2.csv ...]               # also reads MousePlotter Windows CSVs

What `show` prints, per file:
  * report rate and the interval histogram (us);
  * timing against an ideal grid: drift (ppm), and windows where reports slip a USB microframe (121 / 379 us pairs) -- the wired jag;
  * counts: the strongest lines in the per-report count residual and what they fold back to (sensor frames against reports, read against slot);
  * the share of reports far from the local mean (a report with a read too many or too few: the wireless jag).
"""
import argparse
import os
import struct
import sys
import time


def find_node(wired, match=None):
    """The KO-ONE's evdev node (receiver, or the cable with wired), or with match the first mouse whose name contains it (case-insensitive)."""
    name = "CRDRAKO CRDRAKO KO-ONE" if wired else "CRDRAKO CRDRAKO KO-ONE 8K RECEIVER"
    cur = None
    for line in open("/proc/bus/input/devices"):
        if line.startswith("N: Name="):
            cur = line.split("=", 1)[1].strip().strip('"')
        elif line.startswith("H: Handlers=") and (cur == name if match is None else match.lower() in (cur or "").lower()) and "mouse" in line:
            ev = [h for h in line.split("=", 1)[1].split() if h.startswith("event")]
            if ev:
                return "/dev/input/" + ev[0]
    raise SystemExit(f"no input device {match or name!r} with a mouse handler (the names: grep '^N:' /proc/bus/input/devices)")


def rec(out, seconds, wired, match=None):
    import select
    path = find_node(wired, match)
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    rows, dx, dy, dropped, t0 = [], 0, 0, 0, None
    print(f"recording {path} for {seconds} s: move the mouse now (steady circles for the timing analysis; normal aiming with stops and starts for `gaps`)")
    end = time.time() + seconds
    while time.time() < end:
        if not select.select([fd], [], [], 0.05)[0]:
            continue
        try:
            buf = os.read(fd, 24 * 4096)
        except BlockingIOError:
            continue
        for k in range(0, len(buf) - 23, 24):
            sec, usec, typ, code, val = struct.unpack_from("llHHi", buf, k)
            if typ == 2 and code == 0:
                dx += val
            elif typ == 2 and code == 1:
                dy += val
            elif typ == 0 and code == 3:
                dropped += 1
            elif typ == 0 and code == 0 and (dx or dy):
                t = sec * 1e3 + usec / 1e3
                t0 = t if t0 is None else t0
                rows.append((dx, dy, t - t0))
                dx = dy = 0
    os.close(fd)
    with open(out, "w") as f:
        f.write(f"{os.path.basename(path)} (motion_rec, evdev)\n0\nxCount,yCount,eventTime (ms),userTime (ms),timestampSource\n")
        for x, y, t in rows:
            f.write(f"{x},{y},{t:.4f},{t:.4f},interrupt\n")
    if not rows:
        raise SystemExit(f"0 reports from {path}: wrong mouse moved? (--name PART picks another mouse, e.g. --name endgame)")
    print(f"{len(rows)} reports -> {out}" + (f"  WARNING: {dropped} SYN_DROPPED (kernel buffer overflow; timing gaps are not the mouse)" if dropped else ""))


def load(p):
    L = [ln.split(",") for ln in open(p).read().splitlines()[3:] if ln]
    L = [r for r in L if len(r) >= 5 and r[4] == "interrupt"]
    return [int(r[0]) for r in L], [int(r[1]) for r in L], [float(r[2]) for r in L]


def show(p, fps=13.3):
    import numpy as np
    x, y, t = (np.array(v, float) for v in load(p))
    t = t * 1000                                                     # us
    iv = np.diff(t)
    P = float(np.median(iv))
    P = min((125.0, 250.0, 500.0, 1000.0), key=lambda q: abs(q - P))
    fs = 1e6 / P
    print(f"== {os.path.basename(p)}: {len(t)} reports over {t[-1] / 1e6:.1f} s, report period {P:.0f} us ({fs:.0f} Hz)")
    h = np.round(iv).astype(int)
    vals, cnt = np.unique(h, return_counts=True)
    print("   intervals (us: count, >= 0.2 %): " + " ".join(f"{v}:{c}" for v, c in zip(vals, cnt) if c >= 0.002 * len(iv)))
    # timing against the grid: allow for missing reports (a still mouse sends nothing)
    # report slots: one per report (an early / late pair of a microframe slip is still two reports), plus the slots of real gaps (a still mouse)
    n = np.concatenate([[0], np.cumsum(np.where(iv > 1.75 * P, np.round(iv / P), 1))])
    off = t - n * P
    a, b = np.polyfit(n, off, 1)
    r = off - (a * n + b)
    slip = np.abs(iv - P * np.round(iv / P)) > 0.35 * 125
    print(f"   report clock vs PC: {a / P * 1e6:+.0f} ppm; offset from the grid {r.min():+.0f}..{r.max():+.0f} us; microframe slips {slip.sum()} ({slip.mean() * 100:.1f} %)")
    if slip.sum():
        win = 0.25e6
        k = (t // win).astype(int)
        bad = sorted({int(k[i]) for i in np.nonzero(slip)[0]})
        zones, z0, zp = [], None, None
        for w in bad:
            if z0 is None or w != zp + 1:
                if z0 is not None:
                    zones.append((z0, zp))
                z0 = w
            zp = w
        zones.append((z0, zp))
        print("   slip zones (s): " + ", ".join(f"{a0 * win / 1e6:.2f}-{(a1 + 1) * win / 1e6:.2f}" for a0, a1 in zones[:12])
              + (f"; spacing ~{np.median(np.diff([z[0] for z in zones])) * win / 1e6:.2f} s" if len(zones) > 1 else ""))
    # counts
    full = np.round(iv / P) == 1
    sp = np.hypot(x, y)
    kk = max(8, int(round(8000 / P)))
    sm = np.convolve(sp, np.ones(kk) / kk, mode="same")
    rel = sp / np.maximum(sm, 0.5) - 1
    seg = rel[kk:-kk]
    s = seg - seg.mean()
    F = np.abs(np.fft.rfft(s * np.hanning(len(s)))) ** 2
    f = np.fft.rfftfreq(len(s), 1 / fs)
    m = f > 20
    med = np.median(F[m])
    top, used = [], []
    for j in np.argsort(F[m])[::-1]:
        fj = f[m][j]
        if all(abs(fj - u) > 15 for u in used):
            used.append(fj)
            top.append((fj, F[m][j] / med, F[m][j] / F[m].sum()))
        if len(top) == 5:
            break
    print(f"   counts: {sp.mean():.1f} per report; residual {seg.std() * 100:.0f} % rms; strongest lines: "
          + ", ".join(f"{fj:.0f} Hz (x{pw:.0f}, {sh * 100:.0f} %)" for fj, pw, sh in top))
    if not top or top[0][2] < 0.02:                                  # a beat line holds a visible share of the residual's power; below 2 % it is rounding noise
        print("     no count line stands out (each under 2 % of the residual): the residual is rounding noise, not a frame / report beat")
        top = []
    for fj, _, _ in top[:2]:                                         # the line folds back from k * fs +- f: take the fold nearest the nominal frame rate (--fps)
        fr = min((k * fs + sgn * fj for k in range(1, 40) for sgn in (1, -1)), key=lambda v: abs(v - fps * 1000))
        if abs(fr - fps * 1000) < 0.06 * fps * 1000:
            print(f"     {fj:.0f} Hz = sensor frames at {fr / 1000:.3f} kHz against {fs:.0f} reports/s: {fr / fs:.3f} frames per report, "
                  f"so reports carry {int(fr // fs)} or {int(fr // fs) + 1}")
    q = (sp / np.maximum(sm, 0.5))[kk:-kk][full[kk - 1:len(full) - kk + 1][:len(seg)]] if len(full) > 2 * kk else np.array([1.0])
    lo, hi = (q < 0.35).mean(), (q > 1.75).mean()
    print(f"   reports far below / above the local mean (< 0.35x / > 1.75x): {lo * 100:.2f} % / {hi * 100:.2f} %  (a read too few / too many in a report)")


def idle_report(p):
    """The eager-wake.idle question: the gaps in the report stream (a gap = a run of empty reads: the mouse sends nothing without motion). Gaps inside
    movements (slow passes, direction changes) are short; pauses between movements are long. Prints the histogram and the valley between them, and the
    idle value (empty reads) that fires on pauses but not inside movements, at this capture's report rate."""
    import numpy as np
    x, y, t = (np.array(v, float) for v in load(p))
    t = t * 1000
    iv = np.diff(t)
    P = min((125.0, 250.0, 500.0, 1000.0), key=lambda q: abs(q - float(np.median(iv))))
    gaps_ms = (iv[iv >= 1.9 * P] - P) / 1000                # the empty stretch: at least one whole missing report (a 379 us USB slip is not one)
    edges = [0.25, 0.5, 1, 2, 3, 5, 7.5, 10, 15, 20, 30, 50, 75, 100, 200, 500, 1e9]
    h, _ = np.histogram(gaps_ms, bins=edges)
    print(f"== gaps in {os.path.basename(p)}: {len(t)} reports at {1e6 / P:.0f} Hz, {len(gaps_ms)} gaps (empty-read runs)")
    for lo, hi, c in zip(edges[:-1], edges[1:], h):
        lab = f"{lo:g}-{hi:g} ms" if hi < 1e9 else f">{lo:g} ms"
        print(f"   {lab:>12s} {c:6d} {'#' * min(60, int(60 * c / max(1, h.max())))}")
    # the valley: the emptiest bin between the two humps, searched from 1 ms to 100 ms
    cand = [(c, i) for i, (lo, c) in enumerate(zip(edges[:-1], h)) if 1 <= lo < 100
            and h[:i].sum() > 0 and h[i + 1:].sum() > 0]          # a valley needs gaps on both sides of it
    if cand and len(gaps_ms) >= 30:
        c, i = min(cand, key=lambda z: (z[0], -z[1]))
        thr = edges[i + 1]                                   # above the valley bin: shorter gaps are inside movements
        inside = (gaps_ms < thr).sum()
        print(f"   valley at {edges[i]:g}-{edges[i + 1]:g} ms -> gaps under {thr:g} ms look like gaps inside movements ({inside} of {len(gaps_ms)})")
        n_ = int(np.ceil(thr * 1000 / P))
        print(f"   suggested eager-wake.idle = {min(n_, 200)} empty reads ({thr:g} ms at {1e6 / P:.0f} Hz; 1..200)"
              + ("  (capped: the valley is beyond 200 reads at this rate)" if n_ > 200 else ""))
    else:
        print("   too few gaps to suggest a value: record longer normal use (stops and starts)")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("rec")
    r.add_argument("out")
    r.add_argument("--seconds", type=float, default=15)
    r.add_argument("--wired", action="store_true")
    r.add_argument("--name", help="record another mouse: part of its name in /proc/bus/input/devices (e.g. endgame)")
    s = sub.add_parser("show")
    s.add_argument("files", nargs="+")
    s.add_argument("--fps", type=float, default=13.3, help="nominal sensor frame rate, kHz (to pick the right fold of a count line)")
    g = sub.add_parser("gaps", help="the gap histogram and a suggested eager-wake.idle")
    g.add_argument("files", nargs="+")
    a = ap.parse_args(argv)
    if a.cmd == "rec":
        rec(a.out, a.seconds, a.wired, a.name)
        show(a.out)
    elif a.cmd == "gaps":
        for p in a.files:
            idle_report(p)
    else:
        for p in a.files:
            show(p, a.fps)


if __name__ == "__main__":
    sys.exit(main())
