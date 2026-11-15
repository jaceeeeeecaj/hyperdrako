#!/usr/bin/env python3
"""e2e_blocks.py -- the latency blocks in a raw report timeline (`ko1 e2e raw`, plan/17: the user's "fixed-size latency blocks").

A report's arrival at the host, against the ideal report grid (t0 + n * P, n by rounding, so a missed report does not shift the rest), after a robust
fit of the slow drift between the host's clock and the mouse's grid, leaves an offset. On a USB high-speed host that offset is quantized: a report
lands in one microframe or the next, 125 us apart. A block is a run of reports that sit one (or more) quantum off the run's usual level, then come
back. Output: how many blocks, their height, how long each lasts, how far apart they start (the period, if there is one), and the share of reports
inside blocks.

    e2e_blocks.py RAW.json          # a `ko1 e2e raw` result
    e2e_blocks.py --selftest        # recover known blocks from a synthetic timeline (drift, jitter, missed reports)
"""
import argparse
import json
import math
import random
import statistics
import sys

Q = 125.0                                                 # USB high-speed microframe, us


def levels(t_us, P, q=Q):
    """-> (level per report in quanta, residual per report in us, drift in ppm). Followed interval by interval: an interval d spans k = max(1,
    floor((d + 0.4 q) / P)) report slots (500 us at 4 kHz: a missed report, no step) and steps the level by round((d - k P) / q) (375: one slot,
    one microframe later; 125: one slot, one earlier). An offset alone cannot tell +q from -q when P = 2 q (4 kHz on a high-speed host); the
    interval can. The residual left after the step is the jitter; its running sum is the slow drift."""
    lv, res, L, acc, slots = [0], [0.0], 0, 0.0, 0
    for a, b in zip(t_us, t_us[1:]):
        d = b - a
        k = max(1, int((d + 0.4 * q) // P))
        step = round((d - k * P) / q)
        L += step
        r = d - k * P - step * q
        acc += r
        slots += k
        lv.append(L)
        res.append(acc)
    base = statistics.mode(lv)
    span = slots * P or 1.0
    return [x - base for x in lv], res, acc / span * 1e6


def odd_intervals(t_us, P, q=Q, tol=None):
    """Times (s) of the intervals that are off the report grid by about a microframe (d mod P near q; d = 125 or 375 us at 4 kHz). A missed report
    (d = 2 P) is on the grid and is not one of them."""
    tol = tol if tol is not None else q / 2.5
    out = []
    for a, b in zip(t_us, t_us[1:]):
        d = b - a
        r = d % P
        if min(r, P - r) > tol:
            out.append(b / 1e6)
    return out


def kinds(t_us, P, q=Q):
    """Each run of consecutive off-grid intervals, by what it does to the delivery: a report `lag` microframes late, then the next ones catching up
    one microframe apart (the sum of the run is a whole number of report periods: a radio resend, the reports queued behind it), or a net step of
    the delivery by a microframe (the sum is not: the grid moved against the poll). -> {"delay": {lag: count}, "step": count, "boundary": count},
    where boundary = a single report off by one microframe and straight back (375, 125 or 125, 375: the hopping at a poll boundary)."""
    out = {"delay": {}, "step": 0, "boundary": 0}
    odd = lambda d: min(d % P, P - d % P) > q / 2.5
    d = [b - a for a, b in zip(t_us, t_us[1:])]
    i = 0
    while i < len(d):
        if not odd(d[i]):
            i += 1
            continue
        j = i
        while j < len(d) and odd(d[j]):
            j += 1
        run = [round(x / q) for x in d[i:j]]
        prev = round(d[i - 1] / q) if i else 2
        total = sum(run)
        if total % 2:
            out["step"] += 1
        elif run in ([3, 1], [1, 3]) and prev == 2:
            out["boundary"] += 1
        else:
            seq = ([prev] if prev > 2 and prev % 2 == 0 else []) + run      # (a 500 just before: the report it should have been was the late one)
            off, lag = 0, 0
            for x in seq:
                off += x - 2
                lag = max(lag, off)
            lag = max(lag, 1)
            out["delay"][lag] = out["delay"].get(lag, 0) + 1
        i = j
    return out


def delay_starts(t_us, P, q=Q):
    """Arrival times (us) of the first report of each resend-like delay run (see kinds)."""
    d = [b - a for a, b in zip(t_us, t_us[1:])]
    odd = lambda x: min(x % P, P - x % P) > q / 2.5
    out, i = [], 0
    while i < len(d):
        if not odd(d[i]):
            i += 1
            continue
        j = i
        while j < len(d) and odd(d[j]):
            j += 1
        if sum(round(x / q) for x in d[i:j]) % 2 == 0:
            out.append(t_us[i])
        i = j
    return out


def rhythm(t_us, P, q=Q, cycle=8):
    """Where the resend-like delays fall. grid: the share of them in the two busiest report slots of `cycle` (2 ms at 4 kHz; 2/cycle = 25 % when
    they fall anywhere): high = locked to the link's own report grid, a process inside the mouse or the dongle that costs one exchange every
    `cycle` reports, its phase set at link-up. mains: the largest phase coherence of their times at 50 or 60 Hz (+-0.4 %), on the host's clock; chance
    is about 1/sqrt(n): a source outside the link synchronised to the mains or to a display's refresh. -> dict or None (fewer than 20 delays)."""
    s = delay_starts(t_us, P, q)
    if len(s) < 20:
        return None
    n = [0] * cycle
    for x in s:
        n[round((x - t_us[0]) / P) % cycle] += 1
    top = sorted(range(cycle), key=lambda k: -n[k])[:2]

    def coh(T):
        c = sum(math.cos(2 * math.pi * x / T) for x in s)
        si = sum(math.sin(2 * math.pi * x / T) for x in s)
        return math.hypot(c, si) / len(s)
    mains = {}
    for hz in (50, 60):
        T0 = 1e6 / hz
        mains[hz] = max((coh(T0 * (1 + k * 0.0002)), T0 * (1 + k * 0.0002)) for k in range(-20, 21))
    hz = max(mains, key=lambda h: mains[h][0])
    return {"delays": len(s), "slots": n, "grid_slots": top, "grid_share": sum(n[k] for k in top) / len(s), "cycle": cycle,
            "mains_hz": hz, "mains_coherence": mains[hz][0], "mains_period_us": mains[hz][1], "chance": 1 / math.sqrt(len(s))}


def blocks(t_us, P, q=Q, gap_s=0.25, min_episode=8):
    """-> dict. Hopping episodes: clusters (odd intervals under gap_s apart) of at least min_episode odd intervals: the delivery sits at a microframe
    boundary and lands on either side (the user's "blocks"). Isolated glitches: smaller clusters (a report or two late, then caught up). For each
    kind: count, spacing of the starts (with a regularity flag), length; and the share of time inside episodes."""
    odd = odd_intervals(t_us, P, q)
    cl = []
    for e in odd:
        if cl and e - cl[-1][-1] < gap_s:
            cl[-1].append(e)
        else:
            cl.append([e])
    eps = [c for c in cl if len(c) >= min_episode]
    gl = [c for c in cl if len(c) < min_episode]
    secs = (t_us[-1] - t_us[0]) / 1e6 if len(t_us) > 1 else 0.0

    def spacing(starts):
        g = [b - a for a, b in zip(starts, starts[1:])]
        if not g:
            return None
        med = statistics.median(g)
        on = sum(1 for x in g if abs(x - med) < 0.01 * med + 0.002)
        return {"median": med, "min": min(g), "max": max(g), "on_grid": on, "of": len(g)}
    return {"reports": len(t_us), "seconds": secs, "odd": len(odd),
            "episodes": [{"start_s": c[0], "length_s": c[-1] - c[0], "odd": len(c), "hops_per_s": len(c) / max(c[-1] - c[0], 1e-3)} for c in eps],
            "episode_spacing": spacing([c[0] for c in eps]),
            "episode_share": sum(c[-1] - c[0] for c in eps) / secs if secs else 0.0,
            "glitches": len(gl), "glitch_spacing": spacing([c[0] for c in gl]), "glitch_starts": [round(c[0], 4) for c in gl],
            "kinds": kinds(t_us, P, q) if P == 2 * q else None, "rhythm": rhythm(t_us, P, q) if P == 2 * q else None}


def text(r, P):
    if P <= Q:
        return [f"blocks: at {1e6 / P:.0f} Hz the report period is one microframe: a report a microframe late looks like a missed one followed by an "
                "on-time one, so blocks cannot be told from missed reports here. Measure at 4 kHz (or 2 kHz)"]
    L = [f"blocks: {r['reports']} reports over {r['seconds']:.1f} s at {1e6 / P:.0f} Hz; {r['odd']} intervals a microframe off the grid"]
    k = r.get("kinds")
    if k:
        sec = r["seconds"] or 1.0
        nd = sum(k["delay"].values())
        L.append(f"  by kind: boundary hops {k['boundary']} ({k['boundary'] / sec:.1f}/s: one report a microframe off and straight back), "
                 f"resend-like delays {nd} ({nd / sec:.1f}/s: " + ", ".join(f"{n} x {lag * Q:.0f} us" for lag, n in sorted(k["delay"].items())) + "; a report late, "
                 f"the next ones catching up), steps {k['step']} ({k['step'] / sec:.1f}/s: the delivery moved by a microframe and stayed)")
        if nd > 2 * max(k["boundary"], 1):
            L.append("  -> mostly resend-like delays: an exchange lost and resent in the retry slot, not the timing at the poll (the cause: the rhythm line)")
        elif k["boundary"] > 2 * max(nd, 1):
            L.append("  -> mostly boundary hops: the delivery sits at a poll boundary (the servo's position against the host)")
    h = r.get("rhythm")
    if h:
        L.append(f"  delay rhythm: {h['grid_share'] * 100:.0f} % in report slots {'/'.join(map(str, h['grid_slots']))} of {h['cycle']} (25 % if anywhere); "
                 f"{h['mains_hz']} Hz coherence {h['mains_coherence']:.2f} (chance {h['chance']:.2f}, period {h['mains_period_us'] / 1e3:.3f} ms)")
        if h["grid_share"] >= 0.6:
            L.append(f"  -> locked to the link's report grid: something inside the mouse or the dongle costs an exchange every {h['cycle']} reports (not Wi-Fi)")
        if h["mains_coherence"] >= max(0.15, 3 * h["chance"]):
            L.append(f"  -> {h['mains_hz']} Hz rhythm on the host's clock: a source synchronised to the mains or a display refresh")
    eps = r["episodes"]
    if eps:
        ln = [e["length_s"] for e in eps]
        L.append(f"  {len(eps)} hopping episodes (the delivery at a microframe boundary, landing on either side): each {statistics.median(ln):.2f} s "
                 f"(min {min(ln):.2f}, max {max(ln):.2f}), {statistics.median(e['hops_per_s'] for e in eps):.0f} hops/s; {r['episode_share'] * 100:.1f} % of the time")
        sp = r["episode_spacing"]
        if sp:
            L.append(f"  episodes start {sp['median']:.2f} s apart (min {sp['min']:.2f}, max {sp['max']:.2f})"
                     + ("  -> regular: a sawtooth between two clocks (the delivery drifts to the boundary, a correction throws it back)" if sp["max"] < 1.3 * sp["min"] else ""))
        L.append("  starts: " + ", ".join(f"{e['start_s']:.2f}" for e in eps[:10]))
    else:
        L.append("  no hopping episodes: the delivery never sat at a microframe boundary")
    if r["glitches"]:
        g = r["glitch_spacing"]
        L.append(f"  {r['glitches']} isolated glitches (a report or two a microframe late, then caught up)"
                 + (f"; spacing median {g['median']:.4f} s, {g['on_grid']} of {g['of']} on it" + ("  -> periodic: a task on a timer" if g["on_grid"] >= 0.6 * g["of"] else "")
                    if g else ""))
    return L


def synth(P=250.0, seconds=30.0, saw_s=7.0, saw_us=60.0, jitter=6.0, glitch_s=0.0, missed=0.004, seed=1, offset=40.0, every=0, period_us=0.0, p=0.0):
    """The delivery model: report n is ready at n P + phase(t) + jitter and the host takes it at the next microframe boundary. phase(t) is a
    sawtooth of saw_us over saw_s (a servo that lets it drift, then corrects), placed so the ramp crosses a boundary once per tooth. glitch_s:
    every that many seconds one report is a microframe late (a resend). Returns arrival times (us)."""
    rng = random.Random(seed)
    out, n, ph0 = [], 0, rng.uniform(0, saw_s)
    gl_next = glitch_s * 0.5 if glitch_s else None
    while n * P < seconds * 1e6:
        t = n * P
        s_ = t / 1e6
        ph = offset + saw_us * (((s_ + ph0) % saw_s) / saw_s) if saw_s else offset
        ready = t + ph + rng.gauss(0, jitter)
        late = 0.0
        if gl_next is not None and s_ >= gl_next:
            late, gl_next = Q, gl_next + glitch_s
        if every and n % every == 3 and rng.random() < p:
            late = Q
        if period_us and (t % period_us) < 1500.0 and rng.random() < p:      # a burst of ~1.5 ms per cycle (lead64: one 1.4 ms bin of 12)
            late = Q
        arr = math.ceil((ready + late) / Q) * Q
        if rng.random() >= missed:
            out.append(arr)
        n += 1
    return out


def selftest(out=print):
    ok = True
    r = blocks(synth(250.0, 30.0, 7.0, 120.0, 6.0, seed=2, offset=50.0), 250.0)
    sp = r["episode_spacing"]
    good = bool(r["episodes"]) and sp and abs(sp["median"] - 7.0) < 0.2
    ok &= bool(good)
    out(f"{'ok ' if good else 'BAD'} sawtooth 7 s: {len(r['episodes'])} episodes, spacing {sp and sp['median']:.2f} s (true 7.0)")
    r = blocks(synth(250.0, 30.0, 0.0, 0.0, 6.0, glitch_s=2.049, seed=3, offset=60.0), 250.0)
    g = r["glitch_spacing"]
    good = not r["episodes"] and g and abs(g["median"] - 2.049) < 0.01 and g["on_grid"] >= g["of"] - 1
    ok &= bool(good)
    out(f"{'ok ' if good else 'BAD'} fixed phase + a resend every 2.049 s: {len(r['episodes'])} episodes, {r['glitches']} glitches, spacing {g and g['median']:.4f}")
    r = blocks(synth(250.0, 20.0, 0.0, 0.0, 6.0, seed=4, offset=60.0), 250.0)
    good = not r["episodes"] and r["glitches"] == 0
    ok &= good
    out(f"{'ok ' if good else 'BAD'} clean: {len(r['episodes'])} episodes, {r['glitches']} glitches")
    r = blocks(synth(250.0, 20.0, 0.0, 0.0, 6.0, seed=5, offset=60.0, every=8, p=0.1), 250.0)["rhythm"]
    good = r and r["grid_share"] > 0.9 and r["mains_coherence"] < 0.15
    ok &= bool(good)
    out(f"{'ok ' if good else 'BAD'} a lost exchange every 8th report: grid {r and r['grid_share']:.2f}, mains {r and r['mains_coherence']:.2f}")
    r = blocks(synth(250.0, 20.0, 0.0, 0.0, 6.0, seed=6, offset=60.0, period_us=1e6 / 60, p=0.1), 250.0)["rhythm"]
    good = r and r["grid_share"] < 0.45 and r["mains_hz"] == 60 and r["mains_coherence"] > 0.5
    ok &= bool(good)
    out(f"{'ok ' if good else 'BAD'} a 60 Hz source: grid {r and r['grid_share']:.2f}, {r and r['mains_hz']} Hz {r and r['mains_coherence']:.2f}")
    return ok


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("file", nargs="?")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args(argv)
    if a.selftest:
        return 0 if selftest() else 1
    run = json.load(open(a.file))
    P = 1e6 / (run.get("device", {}).get("polling") or 1000)
    for seg in run["segments"]:
        if len(seg) >= 1000:
            for line in text(blocks(seg, P), P):
                print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
