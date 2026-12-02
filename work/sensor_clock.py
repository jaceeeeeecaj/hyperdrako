#!/usr/bin/env python3
"""sensor_clock.py -- the sensor's frame clock from the MOTION pin's edges (plan/38 step 3), in a mouse trace capture (work/mouse_trace.py --json).

The trace build records every MOTION edge (fw/motion/onset.c: TR_ONSET, the channel on while the trace records). With real motion the sensor raises
MOTION at the end of the first frame with motion after each read cleared it, so the edges sit on its frame grid: folding their times at the right period
lines them up. Per capture: the frame period (us, and ppm against the nominal), the edges' phase against the reads (the delay after each read, its
spread) and how fast the frame phase walks against the read (the beat). Synthetic motion does not reach the sensor: move the mouse by hand.

    python3 work/mouse_trace.py --via wired --captures 20 --json run.json      (moving the mouse steadily the whole time)
    python3 work/sensor_clock.py run.json [--nominal 75.0]
"""
import argparse, cmath, json, math, statistics

TR_READ, TR_ONSET = 1, 19
MIN_EDGES = 30                                             # (fewer: the fold finds a period that lines a handful up by chance)


def fold(ts, T):
    """the edges' coherence at period T: |mean of exp(2 pi i t / T)| (1 = every edge on one grid)"""
    z = sum(cmath.exp(2j * math.pi * t / T) for t in ts) / len(ts)
    return abs(z), cmath.phase(z)


def period(ts, nominal, span=0.03):
    """the period (us) that lines the edges up best, searched within +-span of nominal, then refined"""
    best = (0, nominal)
    for k in range(-600, 601):
        T = nominal * (1 + span * k / 600)
        c = fold(ts, T)[0]
        if c > best[0]: best = (c, T)
    lo, hi = best[1] * (1 - span / 300), best[1] * (1 + span / 300)
    for _ in range(40):                                    # (golden section on the peak)
        a, b = lo + (hi - lo) * 0.382, lo + (hi - lo) * 0.618
        if fold(ts, a)[0] > fold(ts, b)[0]: hi = b
        else: lo = a
    T = (lo + hi) / 2
    return T, fold(ts, T)[0]


def analyse(ev, mhz, nominal):
    reads = [t / mhz for t, i, _ in ev if i == TR_READ]
    edges = [t / mhz for t, i, _ in ev if i == TR_ONSET]
    if len(edges) < 8:
        return None
    t0 = edges[0]; e = [t - t0 for t in edges]
    T, coh = period(e, nominal)
    delay = []
    for t in edges:                                        # (each edge: after which read)
        r = max((x for x in reads if x <= t), default=None)
        if r is not None: delay.append(t - r)
    ph = [((r - t0) % T) / T for r in reads]               # (the read's position in the frame, 0..1)
    walk = [((b - a + 0.5) % 1) - 0.5 for a, b in zip(ph, ph[1:])]
    return dict(edges=len(edges), reads=len(reads), T=T, coh=coh, ppm=(T / nominal - 1) * 1e6, delay=delay,
                walk=statistics.median(walk) if walk else 0.0, span=(edges[-1] - edges[0]))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("json"); ap.add_argument("--nominal", type=float, default=75.0, help="the nominal frame period in us (13.3k fps: 75)")
    a = ap.parse_args()
    d = json.load(open(a.json))
    if "captures" not in d or "mhz" not in d:
        print(f"{a.json} is not an event capture of work/mouse_trace.py --json (a sampler run, or an older file?): capture again"); return 2
    mhz = d["mhz"]
    rows = [r for r in (analyse(ev, mhz, a.nominal) for ev in d["captures"]) if r]
    if not rows:
        print("no capture with 8 or more MOTION edges: was the mouse moving? (synthetic motion does not reach the sensor)"); return 1
    for k, r in enumerate(rows):
        dl = sorted(r["delay"])
        print(f"capture {k:2}: {r['edges']:3} edges over {r['span'] / 1000:5.1f} ms  frame {r['T']:8.3f} us ({r['ppm']:+8.0f} ppm)  coherence {r['coh']:.2f}"
              f"  edge after read: med {statistics.median(dl):6.1f} us, range {dl[0]:6.1f}..{dl[-1]:6.1f}  phase walk {r['walk'] * 100:+.2f} % of a frame per read")
    good = [r for r in rows if r["coh"] > 0.8 and r["edges"] >= MIN_EDGES]
    if not good:
        print(f"\nno verdict: a period needs {MIN_EDGES}+ edges in a capture lined up (a still mouse gives a few noise edges; move it steadily the whole time)")
    if good:
        Ts = [r["T"] for r in good]
        w = statistics.median(r["walk"] for r in good)
        print(f"\n{len(good)} coherent captures: frame {statistics.median(Ts):.3f} us (spread {max(Ts) - min(Ts):.3f}), {statistics.median(r['ppm'] for r in good):+.0f} ppm against "
              f"{a.nominal} us; the frame phase walks {w * 100:+.2f} % of a frame per read: a full frame every {abs(1 / w) if w else float('inf'):.0f} reads")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
