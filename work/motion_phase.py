#!/usr/bin/env python3
"""motion_phase.py -- the analyser for the `motion-edge` detector (plan/17 WP6, question Q12).

Input: the snapshots `ko1 cfg motionphase` read from the mouse (each the 80-byte block of out/rlock_patch.py ME_*: mode, entries, the read count at
the first entry, and per entry the TIMER021 count at the MOTION edge | reads since the entry before), plus the read period R and the half-lead T
the read was placed with (rlockstat). Output: the sensor's frame period against the radio grid (ppm), the beat period of the frame phase against the
read (the time a fixed-size latency step takes to come round), the edge's delay after the read fire (offset, spread) and how many reads have an edge.

Model (what the code does, out/modbuild.py motion-edge): a read fires at TIMER021 count R - T, re-arms the edge after its own SPI transfer and decode
(arm delay a), and the edge is the end of the first frame with motion after that. So the edge times, in grid microseconds, are frame ends: t = phi +
k F' for whole k, with F' the frame period in grid time. Edge time of an entry: read index * R + ((count - (R - T)) mod R). An edge that lands after
the next read fired but is credited to the read before is off by exactly R, which is a whole number of nominal frames at every rate and frame rate
used here (R = 125 or 250, F = 62.5 or 125 us) and moves the phase by R mod F' only; for other frame rates (13.3k: F = 75) such edges show as a
second cluster and are counted, not fitted.

    motion_phase.py FILE.json [--fps 16k]      # analyse a saved run (`ko1 cfg motionphase --raw FILE.json`)
    motion_phase.py --selftest                 # recover a known period error, offset and jitter from synthetic edges
"""
import argparse
import cmath
import json
import math
import random
import struct
import sys

ME_DM, ME_N, ME_GAP, ME_NLK, ME_RIDX, ME_FIRST, ME_ENT, ME_NMAX, ME_END = 0, 1, 2, 3, 4, 8, 12, 34, 80     # = out/rlock_patch.py (tests/test_motion_phase.py checks)
GAP_UNKNOWN = 63


def decode(b):
    """80 bytes -> {dm, n, gap, nlk, ridx, first, entries: [(reads since the entry before, count)]}."""
    b = bytes(b)
    n = min(b[ME_N], ME_NMAX)
    ent = [struct.unpack_from("<H", b, ME_ENT + 2 * k)[0] for k in range(n)]
    return {"dm": b[ME_DM], "n": n, "gap": b[ME_GAP], "nlk": b[ME_NLK], "ridx": struct.unpack_from("<I", b, ME_RIDX)[0],
            "first": struct.unpack_from("<I", b, ME_FIRST)[0], "entries": [(v >> 10, v & 0x3FF) for v in ent]}


def encode(first, entries, dm=2, ridx=None, nlk=0, gap=0):
    """The inverse of decode (for tests and the synthetic run)."""
    b = bytearray(ME_END)
    b[ME_DM], b[ME_N], b[ME_GAP], b[ME_NLK] = dm, len(entries), gap, nlk
    struct.pack_into("<II", b, ME_RIDX, (first if ridx is None else ridx) & 0xFFFFFFFF, first & 0xFFFFFFFF)
    for k, (g, c) in enumerate(entries):
        struct.pack_into("<H", b, ME_ENT + 2 * k, min(g, GAP_UNKNOWN) << 10 | min(c, 0x3FF))
    return bytes(b)


def edge_times(snaps, R, T):
    """-> [(t, read index, delay after the read fire)] in grid us, from snapshots (decoded). Entries after a saturated gap in a snapshot have no known
    read index and are dropped; read indexes wrap at 2^32 (unwrapped against the first snapshot)."""
    out, base = [], None
    for s in snaps:
        first = s["first"]
        if base is None:
            base = first
        idx = base + ((first - base) & 0xFFFFFFFF if ((first - base) & 0xFFFFFFFF) < 1 << 31 else -((base - first) & 0xFFFFFFFF))
        for k, (g, c) in enumerate(s["entries"]):
            if k and g >= GAP_UNKNOWN:
                break
            if k:
                idx += g
            d = (c - (R - T)) % R
            out.append((idx * R + d, idx, d))
    return out


ME_SBITS = 8 * (ME_END - ME_ENT)                       # strobe mode (out/rlock_patch.py): one MOTION level bit per read


def decode_strobe(b):
    """80 bytes of a strobe snapshot -> {first: read count at bit 0, bits: [MOTION level at each read, 1 = high]}. Mode 4 = full."""
    b = bytes(b)
    n = ME_SBITS if b[ME_DM] == 4 else min(struct.unpack_from("<H", b, ME_GAP)[0], ME_SBITS)
    return {"first": struct.unpack_from("<I", b, ME_FIRST)[0], "bits": [b[ME_ENT + k // 8] >> (k % 8) & 1 for k in range(n)], "dm": b[ME_DM]}


def encode_strobe(first, bits):
    b = bytearray(ME_END)
    b[ME_DM] = 4 if len(bits) == ME_SBITS else 3
    struct.pack_into("<H", b, ME_GAP, len(bits))
    struct.pack_into("<I", b, ME_FIRST, first & 0xFFFFFFFF)
    for k, v in enumerate(bits):
        b[ME_ENT + k // 8] |= (v & 1) << (k % 8)
    return bytes(b)


def analyse_strobe(snaps, R, fps, window_s=1.0):
    """Strobe snapshots -> the frame period in grid time (ppm against nominal), the beat, the window (us: the share of low samples x F) and the low share
    per snapshot over time. A low sample at read i means a frame with motion ended in the window just before the sample (read i's fire + a constant),
    so the low samples' times, modulo the true frame period, gather in one arc of that window's width: the same period fit as for edges."""
    F0 = 1e6 / fps
    base = snaps[0]["first"] if snaps else 0
    ts, n, series = [], 0, []
    allt, lowf = [], []
    for s in snaps:
        i0 = base + ((s["first"] - base) & 0xFFFFFFFF)
        lows = [i0 + k for k, v in enumerate(s["bits"]) if not v]
        ts += [i * R for i in lows]
        allt += [(i0 + k) * R for k in range(len(s["bits"]))]
        lowf += [1 - v for v in s["bits"]]
        n += len(s["bits"])
        if s["bits"]:
            series.append(((i0 - base) * R / 1e6, len(lows) / len(s["bits"])))
    res = {"samples": n, "low": len(ts), "snapshots": len(snaps), "R": R, "F0": F0, "series": series}
    if len(ts) < 50 or n - len(ts) < 50:
        res["error"] = ("the MOTION level never changed between reads: move the mouse steadily" if n else "no samples") if n else "no samples"
        return res
    duty = len(ts) / n
    F, r, ph = fit_period(allt, F0, w=[x - duty for x in lowf])          # (the contrast: at R = a whole number of frames every sample has one phase)
    m = next((k for k in range(1, 9) if abs(k * R / F0 - round(k * R / F0)) < 0.02), 1)
    drift = (m * R - round(m * R / F) * F) / m
    res.update(F=F, ppm=(F / F0 - 1) * 1e6, concentration=r, phase=ph, window_us=duty * F, duty=duty, pattern_reads=m, drift_per_read_us=drift,
               sign_known=abs(R / F0 - round(R / F0)) > 0.02,
               beat_s=(F / abs(drift) * R / 1e6) if abs(drift) > 1e-9 else float("inf"))
    return res


def strobe_scan(snaps, R, fps=None, df=4.0, top=6):
    """Where the frame rate really is, without assuming it: the strobe samples at the read rate fs = 1e6 / R only see the frame rate folded into
    0..fs/2 (f, n fs + f and n fs - f look alike). The power spectrum of the MOTION bits, averaged over snapshots (each one continuous), over that band;
    its peaks, the frame rates each could be (near the nominal one if given), the bits' autocorrelation at short lags and the low share's spread
    over snapshots (a slow beat shows as a low share that swings from snapshot to snapshot)."""
    fs = 1e6 / R
    nf = int(fs / 2 / df) + 1
    P = [0.0] * nf
    used = [s for s in snaps if len(s["bits"]) >= 64]
    for s in used:
        x = s["bits"]
        m = sum(x) / len(x)
        y = [v - m for v in x]
        for j in range(nf):
            w = cmath.exp(-2j * math.pi * (j * df) / fs)
            z, ph = 0j, 1 + 0j
            for v in y:
                z += v * ph
                ph *= w
            P[j] += abs(z) ** 2 / len(y)
    P = [p / max(len(used), 1) for p in P]
    floor = sorted(P)[len(P) // 2] or 1e-12
    peaks = sorted((j for j in range(1, nf - 1) if P[j] >= P[j - 1] and P[j] >= P[j + 1]), key=lambda j: -P[j])[:top]
    out = {"fs": fs, "floor": floor, "peaks": []}
    for j in peaks:
        fa = j * df
        cands = sorted({n * fs + sgn * fa for n in range(0, 9) for sgn in (1, -1) if n * fs + sgn * fa > 0})
        near = min(cands, key=lambda f: abs(f - fps)) if fps else None
        out["peaks"].append({"folded_hz": fa, "power_over_floor": P[j] / floor, "near_nominal_hz": near,
                             "candidates_hz": [round(f) for f in cands if 3000 <= f <= 30000]})
    allb = [v for s in used for v in s["bits"]]
    m = sum(allb) / len(allb) if allb else 0
    var = sum((v - m) ** 2 for v in allb) / len(allb) if allb else 1
    ac = []
    for lag in range(1, 13):
        num, cnt = 0.0, 0
        for s in used:
            x = s["bits"]
            num += sum((x[k] - m) * (x[k + lag] - m) for k in range(len(x) - lag))
            cnt += len(x) - lag
        ac.append(num / cnt / var if cnt and var else 0.0)
    out["autocorr"] = ac
    shares = [1 - sum(s["bits"]) / len(s["bits"]) for s in used]
    if shares:
        mu = sum(shares) / len(shares)
        out["low_share"] = {"mean": mu, "min": min(shares), "max": max(shares),
                            "sd": math.sqrt(sum((v - mu) ** 2 for v in shares) / len(shares)),
                            "binomial_sd": math.sqrt(mu * (1 - mu) / (sum(len(s["bits"]) for s in used) / len(used)))}
    return out


def strobe_track(snaps, R, F, per=8, span=0.004):
    """The frame period in windows of `per` consecutive snapshots (each fit near F, coherent across the window's gaps): [(time s, F us, contrast)]."""
    out = []
    for k in range(0, len(snaps) - per + 1, per):
        w = snaps[k:k + per]
        r = analyse_strobe_near(w, R, F, span)
        if r:
            out.append((r[0], r[1], r[2]))
    return out


def analyse_strobe_near(snaps, R, F0, span):
    base = snaps[0]["first"]
    allt, lowf = [], []
    for s in snaps:
        i0 = base + ((s["first"] - base) & 0xFFFFFFFF)
        allt += [(i0 + k) * R for k in range(len(s["bits"]))]
        lowf += [1 - v for v in s["bits"]]
    if not allt:
        return None
    duty = sum(lowf) / len(lowf)
    F, r, _ = fit_period(allt, F0, span=span, w=[x - duty for x in lowf])
    return allt[0] / 1e6, F, r


def scan_text(sc, fps=None):
    L = [f"strobe scan: the read rate {sc['fs']:.0f} Hz folds every frame rate into 0..{sc['fs'] / 2:.0f} Hz; peaks of the MOTION bits' spectrum (power / median):"]
    for p in sc["peaks"]:
        L.append(f"  {p['folded_hz']:7.1f} Hz  x{p['power_over_floor']:6.1f}   frame rate could be {', '.join(str(c) for c in p['candidates_hz'][:8])} Hz"
                 + (f"   (nearest to the nominal {fps:.0f}: {p['near_nominal_hz']:.0f} Hz, {1e6 / p['near_nominal_hz']:.2f} us)" if fps else ""))
    if fps:
        fa = fps % sc["fs"]
        fa = min(fa, sc["fs"] - fa)
        L.append(f"  the nominal {fps:.0f} fps would fold to {fa:.1f} Hz")
    L.append("  autocorrelation of the bits at lags 1..12 reads: " + " ".join(f"{v:+.2f}" for v in sc["autocorr"]))
    if "low_share" in sc:
        ls = sc["low_share"]
        L.append(f"  low share per snapshot: mean {ls['mean'] * 100:.1f} %, min {ls['min'] * 100:.1f}, max {ls['max'] * 100:.1f}, sd {ls['sd'] * 100:.1f} "
                 f"(chance alone: {ls['binomial_sd'] * 100:.1f}; much more = it swings with a slow beat or with speed)")
    return L


def strobe_text(r, fps):
    if "error" in r:
        return [f"motion phase (strobe): {r['samples']} samples in {r['snapshots']} snapshots: {r['error']}"]
    L = [f"motion phase (strobe): {r['samples']} reads sampled in {r['snapshots']} snapshots; MOTION low just after the read's transfer in {r['duty'] * 100:.1f} % "
         f"(a window of about {r['window_us']:.0f} us before the sample)",
         (f"  frame period {r['F']:.4f} us in grid time against {r['F0']:.4f} nominal ({fps:g} fps): {r['ppm']:+.0f} ppm" if r["sign_known"] else
          f"  frame period off nominal ({r['F0']:.4f} us, {fps:g} fps) by {abs(r['ppm']):.0f} ppm (sign unknown: the read period is a whole number of frames, so a fast "
          "and a slow frame clock look alike)") + f"; contrast {r['concentration']:.2f}",
         f"  the frame phase moves {r['drift_per_read_us']:+.3f} us per read against the read"
         + (f" (beyond the {r['pattern_reads']}-read pattern of this frame rate)" if r["pattern_reads"] > 1 else "") + f": a full frame comes round every {r['beat_s']:.2f} s"]
    if r["concentration"] < 0.2:
        L.append("  low contrast: the low samples do not sit on one frame grid (wrong --fps, or the frame period wanders within the run)")
    return L


def synth_strobe(fps=1e6 / 75, ppm=30.0, R=250, w=26.0, reads=60000, flip=0.01, seed=1, snap_gap=(40, 160)):
    """Strobe snapshots from the model: sample i at grid time i * R + c is low when a frame end fell in (sample - w, sample]; flip: misread share."""
    rng = random.Random(seed)
    F = 1e6 / fps * (1 + ppm * 1e-6)
    phi = rng.uniform(0, F)
    snaps, i, first0 = [], 0, rng.getrandbits(32)
    while i < reads:
        bits = []
        for k in range(ME_SBITS):
            t = (i + k) * R + 31.0
            low = ((t - phi) % F) < w
            bits.append(int(not low) ^ (rng.random() < flip))
        snaps.append(decode_strobe(encode_strobe(first0 + i, bits)))
        i += ME_SBITS + rng.randint(*snap_gap)
    return snaps, F


def resultant(ts, F, w=None):
    """|mean of exp(2 pi i t / F)| and its phase (us); with weights w: sum(w e^...) / sum(|w|) (a contrast: low samples against all of them)."""
    if not ts:
        return 0.0, 0.0
    if w is None:
        z = sum(cmath.exp(2j * math.pi * (t % F) / F) for t in ts) / len(ts)
    else:
        z = sum(x * cmath.exp(2j * math.pi * (t % F) / F) for t, x in zip(ts, w)) / (sum(abs(x) for x in w) or 1)
    return abs(z), (cmath.phase(z) / (2 * math.pi) * F) % F


def thin(n, k):
    """k of range(n), chosen at random (fixed seed): a stride would itself be a sampling period and make alias peaks with the reads' pattern."""
    if n <= k:
        return list(range(n))
    return sorted(random.Random(n).sample(range(n), k))


def fit_period(ts, F0, span=0.03, first_us=2e5, max_pts=3000, w=None):
    """The frame period in grid us that concentrates the times best (-> F, resultant length, phase). Coarse to fine: a scan of F0 * (1 +- span) on
    the first `first_us` of data, where the peak is wide (about F^2 / length), then on 4x the length around the best value, until all of the run is
    used, then a golden-section refinement. (One scan over the whole run would need steps under a ppm to land on the peak.)"""
    if len(ts) < 8:
        return F0, 0.0, 0.0
    pairs = sorted(zip(ts, w if w is not None else [1.0] * len(ts)))
    ts, w = [p[0] for p in pairs], ([p[1] for p in pairs] if w is not None else None)
    t0, T = ts[0], ts[-1] - ts[0]
    lo, hi = F0 * (1 - span), F0 * (1 + span)
    L = min(T, first_us)
    while True:
        k_end = next((k for k, t in enumerate(ts) if t - t0 > L), len(ts))
        idx = thin(k_end, max_pts)
        sub = [ts[k] - t0 for k in idx]
        sw = [w[k] for k in idx] if w is not None else None
        width = F0 * F0 / max(L, F0)
        step = width / 4
        n = min(4000, int((hi - lo) / step) + 1)
        grid = [lo + (hi - lo) * k / max(n - 1, 1) for k in range(n)]
        best = max(grid, key=lambda F: resultant(sub, F, sw)[0])
        if L >= T:
            break
        lo, hi = best - 3 * width, best + 3 * width
        L = min(T, 4 * L)
    idx = thin(len(ts), 4 * max_pts)
    rel, rw = [ts[k] - t0 for k in idx], ([w[k] for k in idx] if w is not None else None)
    lo, hi = best - step, best + step
    g = (math.sqrt(5) - 1) / 2
    for _ in range(50):
        a, b = hi - g * (hi - lo), lo + g * (hi - lo)
        if resultant(rel, a, rw)[0] > resultant(rel, b, rw)[0]:
            hi = b
        else:
            lo = a
    F = (lo + hi) / 2
    r, ph = resultant([t - t0 for t in ts], F, w)
    return F, r, (ph + t0) % F


def circ_spread(ts, F, phase):
    """Robust spread (us) of the edges about the fitted phase: the median absolute deviation, scaled to a normal sigma; and the share within 3 sigma."""
    dev = sorted(abs(((t - phase + F / 2) % F) - F / 2) for t in ts)
    if not dev:
        return 0.0, 0.0
    mad = dev[len(dev) // 2] * 1.4826
    inl = sum(1 for d in dev if d <= max(3 * mad, 1.0)) / len(dev)
    return mad, inl


def quantile(v, q):
    v = sorted(v)
    return v[min(len(v) - 1, max(0, int(round(q * (len(v) - 1)))))] if v else None


def analyse(snaps, R, T, fps, window_s=1.0):
    """-> dict: frame period (grid us) and its error (ppm) against the nominal 1e6 / fps, the beat period of the frame phase against the read, the
    edge-delay distribution after the read fire, the spread about the fitted phase, the edge availability, and the phase track per window (how fast the
    period moves: the slope of the track in ppm)."""
    F0 = 1e6 / fps
    ev = edge_times(snaps, R, T)
    ts = [t for t, _, _ in ev]
    reads = sum(max(1, s["entries"] and (sum(g for g, _ in s["entries"][1:]) + 1) or 0) for s in snaps if s["entries"])
    res = {"edges": len(ev), "reads_spanned": reads, "snapshots": len(snaps), "not_locked": sum(s["nlk"] for s in snaps), "R": R, "T": T, "F0": F0}
    if len(ts) < 8:
        res["error"] = "fewer than 8 edges: move the mouse steadily during the run"
        return res
    F, r, ph = fit_period(ts, F0)
    sd, inl = circ_spread(ts, F, ph)
    d = [x for _, _, x in ev]
    m = next((k for k in range(1, 9) if abs(k * R / F0 - round(k * R / F0)) < 0.02), 1)   # reads per repeat of the read-to-frame pattern (13.3k at 4 kHz: 3)
    drift = (m * R - round(m * R / F) * F) / m             # how far the frame phase moves against the read per read, us (beyond the pattern)
    res.update(F=F, ppm=(F / F0 - 1) * 1e6, concentration=r, phase=ph, spread_us=sd, inliers=inl,
               delay_min=quantile(d, 0), delay_med=quantile(d, 0.5), delay_p99=quantile(d, 0.99), delay_max=quantile(d, 1),
               availability=len(ev) / reads if reads else 0.0, drift_per_read_us=drift, pattern_reads=m,
               beat_s=(F / abs(drift) * R / 1e6) if abs(drift) > 1e-9 else float("inf"))
    track, win = [], window_s * 1e6
    t_lo = ts[0]
    cur = []
    for t in ts:
        if t - t_lo >= win and len(cur) >= 8:
            track.append(((t_lo - ts[0]) / 1e6, resultant(cur, F)[1], len(cur)))
            cur, t_lo = [], t
        cur.append(t)
    if len(cur) >= 8:
        track.append(((t_lo - ts[0]) / 1e6, resultant(cur, F)[1], len(cur)))
    res["track"] = track
    if len(track) >= 3:                                    # unwrap the phase track and fit its slope: the period's residual drift, ppm
        u, prev = [], None
        for _, p, _ in track:
            if prev is not None:
                p += round((prev - p) / F) * F
            u.append(p)
            prev = p
        x = [s for s, _, _ in track]
        mx, mu = sum(x) / len(x), sum(u) / len(u)
        sxx = sum((a - mx) ** 2 for a in x)
        slope = sum((a - mx) * (b - mu) for a, b in zip(x, u)) / sxx if sxx else 0.0
        res["track_slope_ppm"] = slope                    # us of phase per s = ppm of the period
        res["track_resid_us"] = math.sqrt(sum((b - (mu + slope * (a - mx))) ** 2 for a, b in zip(x, u)) / len(u))
    return res


def text(r, fps):
    if "error" in r:
        return [f"motion phase: {r['edges']} edges in {r['snapshots']} snapshots: {r['error']}"]
    L = [f"motion phase: {r['edges']} edges over {r['reads_spanned']} reads ({r['availability'] * 100:.0f} % of reads had an edge), {r['snapshots']} snapshots"
         + (f"; {r['not_locked']} edges while rlock was not locked (not used)" if r["not_locked"] else ""),
         f"  frame period {r['F']:.4f} us in grid time against {r['F0']:.4f} nominal ({fps:g} fps): {r['ppm']:+.0f} ppm",
         f"  edge after the read fire: min {r['delay_min']} us, median {r['delay_med']}, p99 {r['delay_p99']}, max {r['delay_max']} "
         f"(the read's own SPI and decode come first; then the first frame end with motion)",
         f"  spread about the fitted phase {r['spread_us']:.1f} us (robust sigma; {r['inliers'] * 100:.0f} % within 3 sigma); concentration {r['concentration']:.2f}",
         f"  the frame phase moves {r['drift_per_read_us']:+.3f} us per read against the read"
         + (f" (beyond the {r['pattern_reads']}-read pattern of this frame rate)" if r["pattern_reads"] > 1 else "") + f": a full frame comes round every {r['beat_s']:.2f} s"]
    if "track_slope_ppm" in r:
        L.append(f"  phase track over {len(r['track'])} windows: residual drift {r['track_slope_ppm']:+.1f} ppm, scatter {r['track_resid_us']:.1f} us "
                 "(a drift that changes = the sensor's RC or the grid moving)")
    if r["concentration"] < 0.5:
        L.append("  low concentration: the edges do not sit on one frame grid (frame rate not the one given with --fps, or the edge times are dominated by "
                 "interrupt latency). Do not build a loop on this (WP6 gate)")
    elif r["spread_us"] > r["F"] / 4:
        L.append("  spread over a quarter frame: report it; the WP6 gate stops a loop at half a frame")
    return L


def synth(fps=16000, ppm=300.0, R=250, T=40, jitter=1.5, arm=28.0, reads=40000, p_edge=0.97, late=0.0, seed=1, snap_gap=(20, 60)):
    """Synthetic snapshots from the code's model: reads at grid times i * R + (R - T); arming `arm` us later; the edge at the first frame end after
    arming (frames every F0 * (1 + ppm)), plus jitter; edges missing with 1 - p_edge; `late`: share of edges with 5..40 us more interrupt latency.
    The host's restarts leave gaps of snap_gap reads between snapshots."""
    rng = random.Random(seed)
    F = 1e6 / fps * (1 + ppm * 1e-6)
    phi = rng.uniform(0, F)
    snaps, i, ridx0 = [], 0, rng.getrandbits(32)
    while i < reads:
        ent, first, last = [], None, None
        while len(ent) < ME_NMAX and i < reads:
            fire = i * R + (R - T)
            if rng.random() < p_edge:
                a = fire + arm
                k = math.ceil((a - phi) / F)
                t = phi + k * F + abs(rng.gauss(0, jitter)) + (rng.uniform(5, 40) if rng.random() < late else 0)
                if t < fire + R:                           # credited to this read only when it lands before the next read fires
                    c = int(round(t)) % R
                    if first is None:
                        first, g = i, 0
                    else:
                        g = min(i - last, GAP_UNKNOWN)
                    ent.append((g, c))
                    last = i
            i += 1
        if ent:
            snaps.append(decode(encode((ridx0 + first) & 0xFFFFFFFF, ent)))
        i += rng.randint(*snap_gap)
    return snaps, F


def selftest(out=print):
    ok = True
    for fps, ppm, R, w in ((1e6 / 75, 30.0, 250, 26.0), (1e6 / 75, -15.0, 125, 20.0), (16000, 200.0, 250, 18.0)):
        snaps, F = synth_strobe(fps, ppm, R, w, seed=int(abs(ppm)) + R)
        r = analyse_strobe(snaps, R, fps)
        good = "error" not in r and abs((r["ppm"] if r["sign_known"] else abs(r["ppm"])) - (ppm if r["sign_known"] else abs(ppm))) < 10 and abs(r["window_us"] - w) < 3
        ok &= good
        out(f"{'ok ' if good else 'BAD'} strobe fps {fps:.0f} R {R}: ppm {r.get('ppm', 0):+.1f} (true {ppm:+.0f}), window {r.get('window_us', 0):.1f} us (true {w}), "
            f"beat {r.get('beat_s', 0):.2f} s")
    for fps, ppm, R, T, jit in ((16000, 300.0, 250, 40, 1.5), (16000, -800.0, 125, 40, 1.0), (8000, 150.0, 125, 36, 2.0), (8000, -1500.0, 250, 46, 1.0),
                                (1e6 / 75, 40.0, 250, 40, 1.5), (1e6 / 75, -20.0, 125, 40, 1.0)):
        snaps, F = synth(fps, ppm, R, T, jit, seed=int(abs(ppm)))
        r = analyse(snaps, R, T, fps)
        good = abs(r["ppm"] - ppm) < 20 and r["spread_us"] < 3 * jit + 1 and r["concentration"] > 0.8
        ok &= good
        out(f"{'ok ' if good else 'BAD'} fps {fps} R {R}: ppm {r['ppm']:+.1f} (true {ppm:+.0f}), spread {r['spread_us']:.2f} us (jitter {jit}), "
            f"beat {r['beat_s']:.2f} s (pattern {r['pattern_reads']} reads), availability {r['availability']:.2f}")
    return ok


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("file", nargs="?")
    ap.add_argument("--fps", default=None, help="the sensor's frame rate (16k, 8k, 13.3k or a number), or `auto` (strobe runs: from the folded spectrum); default: the run file's")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--scan", action="store_true", help="strobe runs: search the whole folded band for the frame rate (no nominal assumed)")
    a = ap.parse_args(argv)
    if a.selftest:
        return 0 if selftest() else 1
    run = json.load(open(a.file))
    fps = parse_fps(a.fps or run.get("fps") or "16k") if a.fps != "auto" else None
    if run.get("mode") == "strobe":
        sn = [decode_strobe(bytes.fromhex(h)) for h in run["snapshots"]]
        nominal = parse_fps(run.get("fps") or "16k")
        if a.fps == "auto":                                # the frame rate from the folded spectrum: the alias nearest the build's nominal
            sc = strobe_scan(sn, run["R"], nominal)
            fps = sc["peaks"][0]["near_nominal_hz"]
            print(f"auto: the strongest folded peak {sc['peaks'][0]['folded_hz']:.0f} Hz -> {fps:.0f} fps ({1e6 / fps:.3f} us), "
                  f"{(nominal / fps - 1) * 1e6:+.0f} ppm of frame period against the nominal {1e6 / nominal:.3f} us")
        r = analyse_strobe(sn, run["R"], fps)
        for line in strobe_text(r, fps):
            print(line)
        if "F" in r and len(sn) >= 16:
            tr = strobe_track(sn, run["R"], r["F"])
            if tr:
                ppm = [(F / r["F"] - 1) * 1e6 for _, F, _ in tr]
                print(f"  period per window of 8 snapshots ({len(tr)} windows): {' '.join(f'{p:+.0f}' for p in ppm)} ppm against the whole-run fit; "
                      f"contrast {' '.join(f'{c:.2f}' for _, _, c in tr)}")
                print(f"  wander: range {max(ppm) - min(ppm):.0f} ppm (a window's own resolution: about {1e6 * r['F'] / (8 * ME_SBITS * run['R']):.0f} ppm)")
        if a.scan:
            for line in scan_text(strobe_scan(sn, run["R"], fps), fps):
                print(line)
        return 0
    snaps = [decode(bytes.fromhex(h)) for h in run["snapshots"]]
    for line in text(analyse(snaps, run["R"], run["T"], fps), fps):
        print(line)
    return 0


FPS_PRESET = {"13.3k": 1e6 / 75, "13k": 1e6 / 77.5, "6.7k": 1e6 / 150}    # fps-fixed presets whose name rounds the rate (README_debounce.md)


def parse_fps(v):
    """'16k', '13.3k-b' (an fps-fixed preset: the -b form has the same frame), '8000' -> frames per second."""
    v = str(v).lower().strip()
    v = v[:-3] if v.endswith("fps") else v
    v = v.split("-")[0] if not v.startswith("-") else v
    if v in FPS_PRESET:
        return FPS_PRESET[v]
    return float(v[:-1]) * 1000 if v.endswith("k") else float(v)


if __name__ == "__main__":
    sys.exit(main())
