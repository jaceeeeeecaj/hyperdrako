#!/usr/bin/env python3
"""led_lock.py -- the frame lock frame by frame, from the LED_P tap (sl.led_edges) and the chip-select falls: during a short servo burst,
CAPS captures (~45 ms each). Per frame: its LED edge's phase against the read grid (mod read / 3); the frame intervals (the sensor's own
jitter); the lock's P writes (three transfers between reads) and the phase before / after each.
    python3 work/led_lock.py [--caps 6] [--settle 2] [--still] [--json F]"""
import argparse, json, os, statistics as st, subprocess, sys, time, math
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "out")]
import sensor_lab as sl, quick_cmp as q


BW, HL = 2.0, 60.0                                         # (template bins, us; its length after a fall)


def split(E):
    ncs = sorted(t for t, g in E if g == 0)
    best = max(range(0, 2500, 2), key=lambda p: sum(1 for t in ncs if min((t - p / 10) % 250.0, 250 - (t - p / 10) % 250.0) < 1.5))
    g = best / 10
    rd = [t for t in ncs if min((t - g) % 250.0, 250 - (t - g) % 250.0) < 1.5]
    return g, rd, [t for t in ncs if t not in set(rd)]


def template(caps):
    """the SPI traffic's own signature on the tap: the mean level after a read's fall and after any other fall (bins of BW us, HL long),
    from captures whose frames drift against the reads (so the frames average out)"""
    import bisect
    acc = {"r": [0.0] * int(HL / BW), "o": [0.0] * int(HL / BW)}; n = {"r": [0] * int(HL / BW), "o": [0] * int(HL / BW)}
    for R, E in caps:
        g, rd, ot = split(E); base = st.median(x for _, x in R)
        for kind, falls in (("r", rd), ("o", ot)):
            for t, x in R:
                i = bisect.bisect_right(falls, t) - 1
                if i >= 0 and t - falls[i] < HL:
                    b = int((t - falls[i]) / BW); acc[kind][b] += x - base; n[kind][b] += 1
    return {k: [acc[k][i] / n[k][i] if n[k][i] else 0.0 for i in range(len(acc[k]))] for k in acc}


def clean(R, E, h):
    import bisect
    g, rd, ot = split(E)
    out = []
    for t, x in R:
        y = x
        for kind, falls in (("r", rd), ("o", ot)):
            i = bisect.bisect_right(falls, t) - 1
            while i >= 0 and t - falls[i] < HL:
                y -= h[kind][int((t - falls[i]) / BW)]; i -= 1
        out.append((t, y))
    return out


def analyse(R, E, h=None):
    ncs = sorted(t for t, g in E if g == 0)
    # the reads: the falls on the 250 us grid (the most common phase mod 250); the rest are writes / other transfers
    best = max(range(0, 2500, 2), key=lambda p: sum(1 for t in ncs if min((t - p / 10) % 250.0, 250 - (t - p / 10) % 250.0) < 1.5))
    g = best / 10
    reads = [t for t in ncs if min((t - g) % 250.0, 250 - (t - g) % 250.0) < 1.5]
    other = [t for t in ncs if t not in reads]
    ev = sl.led_edges(R)
    import bisect
    def quiet(e):                                          # (no chip-select fall from 35 us before to 5 us after the edge: SPI humps excluded)
        i = bisect.bisect_right(ncs, e + 5.0) - 1
        return i < 0 or e - ncs[i] > 35.0 or e - ncs[i] < -5.0
    fr = [e for e in ev if quiet(e)]
    F = 250.0 / 3
    ph = [((f - g) % F) for f in fr]                          # (the edge's phase in the read's thirds)
    iv = [b - a for a, b in zip(fr, fr[1:]) if 70 < b - a < 96]   # (consecutive kept frames only)
    # the lock's writes: other falls grouped (three within ~60 us) -> one write each, its time
    wr, i = [], 0
    while i < len(other):
        j = i
        while j + 1 < len(other) and other[j + 1] - other[i] < 60: j += 1
        if j - i >= 1: wr.append(other[i])
        i = j + 1
    return dict(grid=g, frames=fr, phase=ph, intervals=iv, writes=wr, reads=len(reads))


def chain(ev, lo=70.0, hi=96.0, nominal=83.3):
    """the frames among the events: SPI traffic (reads, P writes) adds humps on the same supply. From the start, the next frame is the event
    in [prev + lo, prev + hi] nearest prev + the running interval; a gap (none there) restarts the chain at the next event"""
    out, p, T = [], None, nominal
    i = 0
    while i < len(ev):
        if p is None: out.append(ev[i]); p = ev[i]; i += 1; continue
        cand = [e for e in ev[i:i + 8] if lo <= e - p <= hi]
        if not cand:
            nxt = [k for k in range(i, len(ev)) if ev[k] - p > hi]
            if not nxt: break
            i = nxt[0]; p = None; continue
        e = min(cand, key=lambda e: abs(e - p - T)); out.append(e)
        if len(out) > 1 and lo <= out[-1] - out[-2] <= hi: T = 0.9 * T + 0.1 * (out[-1] - out[-2])
        i = ev.index(e) + 1; p = e
    return out


def circ(xs, F):
    if not xs: return None, None
    a = [2 * math.pi * x / F for x in xs]; c = sum(map(math.cos, a)) / len(a); s = sum(map(math.sin, a)) / len(a)
    R = math.hypot(c, s); m = (math.atan2(s, c) % (2 * math.pi)) * F / (2 * math.pi)
    sd = math.sqrt(-2 * math.log(max(R, 1e-9))) * F / (2 * math.pi)
    return m, sd


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--caps", type=int, default=6); ap.add_argument("--settle", type=float, default=2)
    ap.add_argument("--still", action="store_true"); ap.add_argument("--json"); a = ap.parse_args()
    L = sl.Light(); caps = []
    qq = None
    h = None
    try:
        if not a.still:
            qq = subprocess.Popen([sys.executable, os.path.join(HERE, "input_quiet.py"), "60"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            q.servo("loop 30 150 300 0"); time.sleep(a.settle)
        for _ in range(a.caps): caps.append(L.capture(8000, edges=True))
    finally:
        if not a.still: q.servo(None)
        if qq: qq.terminate()
    F = 250.0 / 3; rows = []
    for k, (R, E) in enumerate(caps):
        r = analyse(R, E, h); m, sd = circ(r["phase"], F)
        iv = r["intervals"]
        rows.append(dict(k=k, frames=len(r["frames"]), reads=r["reads"], writes=len(r["writes"]),
                         phase_mean=round(m, 2) if m is not None else None, phase_sd=round(sd, 2) if sd is not None else None,
                         interval_mean=round(st.mean(iv), 3) if iv else None, interval_sd=round(st.pstdev(iv), 2) if iv else None,
                         series=[round(x, 2) for x in r["phase"]], write_t=[round(w, 1) for w in r["writes"]], frame_t=[round(f, 1) for f in r["frames"]]))
        x = rows[-1]
        print(f"cap {k}: {x['frames']} frames, {x['reads']} reads, {x['writes']} P writes; edge phase {x['phase_mean']} us +- {x['phase_sd']} (sd); "
              f"frame interval {x['interval_mean']} +- {x['interval_sd']} us", flush=True)
    if a.json: json.dump(rows, open(a.json, "w"))


if __name__ == "__main__":
    main()
