#!/usr/bin/env python3
"""
ko1_e2e.py - fast host-only end-to-end check of the mouse + dongle + PC chain.

  ko1 e2e smoke [--window 6] [--min-windows 2] [--max-windows 5] [--windows N] [--label NAME] [--out DIR]
        read the device state (firmware versions, features, every saved setting), then capture the report
        stream while you move the mouse fast in circles, once and continuously. The capture is cut into
        windows of --window seconds of fast, steady motion, each judged on its own. It stops after
        --min-windows clean windows; if any window is not clean it keeps sampling up to --max-windows to
        tell a one-off from the usual state (--windows N takes exactly N). Slow seconds are left out: a
        tick without motion sends no report, which looks exactly like a lost one. The device is queried
        only before and after, never during. Writes e2e_results/<time>_<label>.json and exits 0 (PASS / WARN)
        or 1 (FAIL). About 15 s when clean.

  ko1 e2e live [--seconds S]
        live feedback until Ctrl+C: speed, rate, late %, p99, worst gap of the last second, "too slow" when you are not
        moving fast enough to be judged. For repositioning the dongle or cables and watching the effect. smoke shows the
        same line while it samples.

  ko1 e2e slow [--seconds 30] [--label NAME] [--out DIR]
        for slow, sporadic motion: small aims, stops and starts, the opposite of smoke. Reports only come when there are counts, so late / missed mean nothing here. The capture is cut
        into bursts of motion and judged on what does not need a report every tick: off-grid reports, hitches (motion held up, then delivered in one lump), jumps, direction flips,
        speed wobble. No pass / fail limits: there is no baseline yet, so read it through `compare`. Measures the sensor as much as the link.

  ko1 e2e raw [--seconds 30] [--label NAME] [--out DIR]
        the report timeline itself (kernel timestamps of every report with motion, split at pauses) for the latency-block analysis: a report
        one USB microframe (125 us) off its usual place for a while, then back (work/e2e_blocks.py). Steady circles, no pauses. At 4 kHz or below
        (at 8 kHz the period is one microframe and a block looks like a missed report).

  ko1 e2e sweep [--vary lock,lock-track,abs,path,set-down-smoothing] [--values lock-lead=92,80,72] [--factorial] [--seconds 4] [--repeat 3] [--label PREFIX]
        (`--vary lock-lead` tries the current lead and five lower ones and says which was the lowest that held: the read-to-frame wait is the biggest software term, system map R1)
        a quick glance at the distribution for each setting variant: the current state, then each listed setting flipped on its own (or every combination with --factorial), one short
        capture each (about 4 s of fast circles; keep circling the whole time), then a one-line-per-variant table with a distribution strip and what got worse than the first row. The settings are
        run-time switches (no reflash) and are put back afterwards, also on Ctrl+C. Dumb and fast, not a proper test: one sample per variant is noisy, repeat what looks different.

  ko1 e2e table A.json B.json ...
        the same table from saved runs (smoke / sweep results), first file = the baseline. For permutations that need a reflash (ko1 install --mouse-features=...): flash, then
        `ko1 e2e smoke --windows 1 --window 4 --label NAME`, repeat, then `ko1 e2e table e2e_results/*NAME*`.

  ko1 e2e compare A.json [A2.json ...] --vs B.json [B2.json ...]
        medians of each side, metric by metric, with the settings / firmware differences; flags the metrics
        that got worse by more than the noise allowance. Each side may be several files; the samples inside a file count too.

What it can see: report timing as the PC receives it (interval percentiles, late / bunched / missed ticks,
stalls) and the device state. What it cannot: absolute latency (no common clock), tracking accuracy (no
repeatable motion). link_stats() / the thresholds are pure and tested offline (tests/test_ko1.py).
"""
import argparse
import json
import math
import os
import re
import statistics
import sys
import time

SCHEMA = 1
MIN_SPEED_CM_S = 25.0          # slower seconds are not judged: empty ticks look like lost reports
MOTION_GAP = 0.02              # an interval longer than this is a pause, not a late report
STALL_MIN, STALL_MAX = 0.02, 0.3
# per-metric: (direction, noise allowance as absolute, as fraction of the baseline). Worse than baseline + max(abs, rel*baseline) is a regression.
HIST_EDGES = (0.5, 0.9, 1.1, 1.5, 2.5, 5.0)            # an interval as a multiple of the polling period: bins <0.5, 0.5-0.9, 0.9-1.1, 1.1-1.5, 1.5-2.5, 2.5-5, >5
HIST_NAMES = ("<0.5", "0.5-0.9", "0.9-1.1", "1.1-1.5", "1.5-2.5", "2.5-5", ">5")
METRICS = {
    "late_pct":   ("lower", 1.0, 0.5),
    "early_pct":  ("lower", 0.5, 0.5),
    "missed_pct": ("lower", 1.0, 0.5),
    "p99_us":     ("lower", 250.0, 0.25),
    "p999_us":    ("lower", 600.0, 0.5),
    "max_us":     ("lower", 2500.0, 1.0),
    "stalls":     ("lower", 0.0, 0.0),
    "rate_hz":    ("higher", 30.0, 0.02),
    # ko1 e2e slow. Allowances are first guesses: no noise data yet
    "offgrid_pct":      ("lower", 2.0, 0.5),
    "grid_err_p99_us":  ("lower", 25.0, 0.5),
    "hitch_per_s":      ("lower", 0.5, 0.5),
    "jump_per_s":       ("lower", 0.5, 0.5),
    "reversal_pct":     ("lower", 1.0, 0.5),
    "speed_wobble_pct": ("lower", 5.0, 0.3),
}
# stand-alone verdict (no baseline): FAIL / WARN limits
FAIL_LATE_PCT, WARN_LATE_PCT = 5.0, 2.0
FAIL_RATE = 0.90               # fraction of the polling rate


def pct(sorted_vals, q):
    return sorted_vals[min(len(sorted_vals) - 1, int(len(sorted_vals) * q))] if sorted_vals else 0.0


def second_speed(chunk):
    """Mean speed of a chunk of (t, dx, dy) reports in counts per second."""
    if len(chunk) < 2:
        return 0.0
    span = chunk[-1][0] - chunk[0][0]
    return sum(math.hypot(dx, dy) for _, dx, dy in chunk[1:]) / span if span > 0 else 0.0


def steady_seconds(events, counts_per_s_min, period):
    """Split events into whole seconds from the first one; keep the seconds that were fast enough and
    delivered at least half the expected reports (a dead stretch is not 'slow motion': it is judged).
    Returns (kept chunks, number of seconds seen)."""
    if not events:
        return [], 0
    t0 = events[0][0]
    buckets = {}
    for e in events:
        buckets.setdefault(int(e[0] - t0), []).append(e)
    last = max(buckets)
    kept = []
    for k in sorted(buckets):
        if k == last and buckets[k][-1][0] - t0 < last + 0.9:
            continue                                  # the final partial second
        chunk = buckets[k]
        if second_speed(chunk) >= counts_per_s_min:
            kept.append(chunk)
    return kept, last


HOLE_LOOKBACK = 0.1            # seconds of motion before a hole used to estimate how far the mouse should have moved during it
HOLE_DELIVERED = 0.5           # the first report after a hole carries at least this fraction of the expected motion: the motion was held up and delivered late


def intervals(chunks):
    """(intervals, stalls, holes) over the chunks, only between two reports that both carry motion. A gap of 20..300 ms is a **stall** when the first report after it carries the
    motion that should have happened during it (the link held it up and delivered it late: with absolute positions on, the lost counts are recovered, so the report is a jump), and a
    **hole** when it does not (the hand paused or turned, or the counts were lost: indistinguishable from the host)."""
    iv, stalls, holes = [], [], []
    for chunk in chunks:
        for k in range(len(chunk) - 1):
            (t0, x0, y0), (t1, x1, y1) = chunk[k], chunk[k + 1]
            d = t1 - t0
            if not ((x0 or y0) and (x1 or y1)):
                continue
            if 0 <= d < MOTION_GAP:
                iv.append(d)
            elif STALL_MIN <= d < STALL_MAX:
                j = k
                while j > 0 and t0 - chunk[j - 1][0] <= HOLE_LOOKBACK:
                    j -= 1
                span = t0 - chunk[j][0]
                before = sum(math.hypot(dx, dy) for _, dx, dy in chunk[j + 1:k + 1]) / span if span > 0 else 0.0
                expected = before * d
                (stalls if expected > 0 and math.hypot(x1, y1) >= HOLE_DELIVERED * expected else holes).append(d)
    return iv, stalls, holes


def hist(iv, period):
    """Percent of intervals per bin of HIST_EDGES (multiples of the polling period)."""
    counts = [0] * (len(HIST_EDGES) + 1)
    for d in iv:
        counts[sum(1 for e in HIST_EDGES if d / period >= e)] += 1
    return [100.0 * c / len(iv) for c in counts]


def metrics(chunks, period):
    iv, stalls, holes = intervals(chunks)
    n = len(iv)
    if not n:
        return {"intervals": 0}
    s = sorted(iv)
    late = sum(1 for d in iv if d / period >= 1.5)
    early = sum(1 for d in iv if d / period < 0.5)
    ticks = sum(iv) / period
    missed = max(0.0, ticks - n)
    return {"intervals": n, "seconds": len(chunks), "rate_hz": n / sum(iv),
            "late_pct": 100.0 * late / n, "early_pct": 100.0 * early / n, "missed_pct": 100.0 * missed / ticks,
            "p50_us": s[n // 2] * 1e6, "p99_us": pct(s, 0.99) * 1e6, "p999_us": pct(s, 0.999) * 1e6,
            "max_us": s[-1] * 1e6, "stalls": len(stalls), "stall_max_ms": max(stalls) * 1e3 if stalls else 0.0,
            "holes": len(holes), "hole_max_ms": max(holes) * 1e3 if holes else 0.0, "hist": hist(iv, period)}


def verdict(m, polling, wanted_seconds):
    """('PASS' | 'WARN' | 'FAIL', [reasons]) from one run alone."""
    if m.get("intervals", 0) < 100 or m.get("seconds", 0) < max(2, wanted_seconds // 2):
        return "FAIL", [f"not enough fast, steady motion to judge ({m.get('seconds', 0)} s of {wanted_seconds} s): "
                        f"move in fast circles; the capture ignores slow seconds"]
    fail, warn = [], []
    if m["rate_hz"] < FAIL_RATE * polling:
        fail.append(f"report rate {m['rate_hz']:.0f} Hz is under {FAIL_RATE:.0%} of {polling} Hz")
    if m["stalls"]:
        fail.append(f"{m['stalls']} stall(s) in steady motion: motion held up for up to {m['stall_max_ms']:.0f} ms and delivered late")
    if m["late_pct"] > FAIL_LATE_PCT:
        fail.append(f"{m['late_pct']:.1f}% of reports late")
    elif m["late_pct"] > WARN_LATE_PCT:
        warn.append(f"{m['late_pct']:.1f}% of reports late")
    return ("FAIL", fail) if fail else ("WARN", warn) if warn else ("PASS", [])


# ------------------------------------------------------------------ slow, sporadic motion
BURST_GAP = 0.03               # a longer silence ends a burst of motion: the hand stopped
BURST_MIN_REPORTS = 8
BURST_MIN_S = 0.02
OFFGRID = 0.35                 # further than this share of a tick from the nearest tick: the report left the polling grid
HITCH_MIN = 0.002              # a hitch is a gap of at least this long,
HITCH_GAP_X, HITCH_LUMP_X = 5.0, 2.0     # this many times the local gap, followed by a report this many times the local size
JUMP_MIN, JUMP_X = 8.0, 6.0    # a jump is one report of at least this many counts and this many times the local size
WOBBLE_BIN = 0.005             # speed bins, seconds
NEAR = 4                       # reports (or bins) on each side that make "local"


def bursts(events, gap=BURST_GAP):
    """Reports that carry motion, split at silences. Short bursts are dropped: they say nothing."""
    out, cur = [], []
    for e in events:
        if not (e[1] or e[2]):
            continue
        if cur and e[0] - cur[-1][0] > gap:
            out.append(cur)
            cur = []
        cur.append(e)
    out.append(cur)
    return [b for b in out if len(b) >= BURST_MIN_REPORTS and b[-1][0] - b[0][0] >= BURST_MIN_S]


def _local(vals, i):
    """Median of the neighbours of vals[i], itself left out."""
    near = vals[max(0, i - NEAR):i] + vals[i + 1:i + 1 + NEAR]
    return statistics.median(near) if near else 0.0


def slow_metrics(chunks, period):
    """Numbers for a list of bursts. Everything is judged against the burst's own local pace, since a slow hand has no expected report rate."""
    ivs, errs, offgrid, bunched, hitches, jumps, flips, signed, wobble = 0, [], 0, 0, 0, 0, 0, 0, []
    firsts = []
    secs = 0.0
    for b in chunks:
        secs += b[-1][0] - b[0][0]
        gaps = [y[0] - x[0] for x, y in zip(b, b[1:])]
        mags = [math.hypot(e[1], e[2]) for e in b]
        firsts.append(gaps[0])
        for g in gaps:
            ticks = g / period
            err = abs(ticks - round(ticks))
            ivs += 1
            errs.append(err)
            offgrid += err > OFFGRID
            bunched += ticks < 0.5
        hit = set()
        for k, g in enumerate(gaps):
            if g >= HITCH_MIN and g >= HITCH_GAP_X * _local(gaps, k) and mags[k + 1] >= max(2.0, HITCH_LUMP_X * _local(mags, k + 1)):
                hitches += 1
                hit.add(k + 1)
        jumps += sum(1 for k, m in enumerate(mags) if k not in hit and m >= max(JUMP_MIN, JUMP_X * _local(mags, k)))
        axis = 1 if sum(abs(e[1]) for e in b) >= sum(abs(e[2]) for e in b) else 2
        signs = [1 if e[axis] > 0 else -1 for e in b if e[axis]]
        signed += max(0, len(signs) - 1)
        flips += sum(1 for x, y in zip(signs, signs[1:]) if x != y)
        n = int((b[-1][0] - b[0][0]) / WOBBLE_BIN)
        if n >= 4:
            bins = [0.0] * (n + 1)
            for e, m in zip(b, mags):
                bins[int((e[0] - b[0][0]) / WOBBLE_BIN)] += m
            for k, v in enumerate(bins[:-1]):
                base = _local(bins[:-1], k)
                if base > 0:
                    wobble.append(abs(v - base) / base)
    if not ivs:
        return {"intervals": 0, "bursts": 0}
    errs.sort()
    wobble.sort()
    firsts.sort()
    return {"intervals": ivs, "bursts": len(chunks), "motion_s": secs, "offgrid_pct": 100.0 * offgrid / ivs, "bunched_pct": 100.0 * bunched / ivs, "grid_err_p99_us": pct(errs, 0.99) * period * 1e6,
            "hitches": hitches, "hitch_per_s": hitches / secs, "jumps": jumps, "jump_per_s": jumps / secs, "reversal_pct": 100.0 * flips / signed if signed else 0.0,
            "speed_wobble_pct": 100.0 * statistics.median(wobble) if wobble else 0.0, "first_gap_p50_us": pct(firsts, 0.5) * 1e6, "first_gap_p99_us": pct(firsts, 0.99) * 1e6}


def run_slow(m, wired, cap, seconds=30, label="", out=print, clock=time.perf_counter):
    state_before = device_state(m, wired, out)
    polling = state_before["polling"] or 1000
    dpi = state_before["dpi_now"] or 800
    del cap.events[:]
    out(f"for {seconds} s: small, slow aims, with stops and starts, the way you would adjust on a target. No big sweeps...")
    end = clock() + seconds
    while clock() < end:
        cap.pump(0.5)
    limit = MIN_SPEED_CM_S / 2.54 * dpi
    every = bursts(list(cap.events))
    slow = [b for b in every if second_speed(b) < limit]
    r = slow_metrics(slow, 1.0 / polling)
    ok = r["bursts"] >= 4 and r.get("motion_s", 0) >= 2.0
    why = [] if ok else [f"not enough slow motion: {r['bursts']} burst(s), {r.get('motion_s', 0):.1f} s; need 4 bursts and 2 s"]
    after = {}
    try:
        after = {"battery_pct": m.battery()[1]}
    except Exception:       # noqa: BLE001 - the link may be busy; the result stands without it
        pass
    return {"schema": SCHEMA, "mode": "slow", "time": time.strftime("%Y-%m-%dT%H:%M:%S"), "label": label, "host": {"platform": sys.platform}, "device": state_before, "after": after,
            "capture": {"seconds": seconds, "windows": r["bursts"], "bursts_seen": len(every), "too_fast": len(every) - len(slow), "max_speed_cm_s": MIN_SPEED_CM_S},
            "metrics": r, "verdict": "INFO" if ok else "FAIL", "reasons": why}


def raw_segments(events, gap=MOTION_GAP, min_reports=1000):
    """Reports that carry motion, as integer us from the first one, split where the hand paused (a gap over `gap` s); short segments dropped."""
    mv = [t for t, dx, dy in events if dx or dy]
    if not mv:
        return []
    t0, segs, cur = mv[0], [], [mv[0]]
    for a, b in zip(mv, mv[1:]):
        if b - a > gap:
            segs.append(cur)
            cur = []
        cur.append(b)
    segs.append(cur)
    return [[int(round((t - t0) * 1e6)) for t in sg] for sg in segs if len(sg) >= min_reports]


def raw_t0(events):
    """The kernel timestamp (CLOCK_MONOTONIC, s: ko1_link sets it with EVIOCSCLOCKID) of the first report with motion: segments are in us from it."""
    return next((t for t, dx, dy in events if dx or dy), None)


def run_raw(m, wired, cap, seconds=30, label="", out=print, clock=time.perf_counter):
    """`ko1 e2e raw`: the report timeline itself (kernel timestamps), for the latency-block analysis (work/e2e_blocks.py). Move in steady circles."""
    state_before = device_state(m, wired, out)
    del cap.events[:]
    out(f"for {seconds} s: steady circles, without pausing (each pause splits the timeline)...")
    end = clock() + seconds
    while clock() < end:
        cap.pump(0.5)
    ev = list(cap.events)
    segs = raw_segments(ev)
    return {"schema": SCHEMA, "mode": "raw", "t0_mono": raw_t0(ev), "time": time.strftime("%Y-%m-%dT%H:%M:%S"), "label": label, "host": {"platform": sys.platform},
            "device": state_before, "capture": {"seconds": seconds, "segments": len(segs), "reports": sum(len(x) for x in segs)},
            "segments": segs, "verdict": "INFO" if segs else "FAIL",
            "reasons": [] if segs else ["no stretch of 1000 or more reports without a pause: move in steady circles"]}


def run_trace(m, wired, cap, seconds=20, label="", out=print, clock=time.perf_counter):
    """`ko1 e2e trace`: every report's (time, dx, dy) and every button press / release, kernel timestamps (work/motion_glitch.py looks for spikes,
    reversals, stalls and gaps, and how close each is to a click). Reproduce the problem while it runs."""
    state_before = device_state(m, wired, out)
    del cap.events[:]
    if hasattr(cap, "keys"):
        del cap.keys[:]
    out(f"for {seconds} s: reproduce it (e.g. flick and click while moving)...")
    end = clock() + seconds
    while clock() < end:
        cap.pump(0.5)
    ev, keys = list(cap.events), list(getattr(cap, "keys", []))
    t0 = ev[0][0] if ev else 0.0
    return {"schema": SCHEMA, "mode": "trace", "t0_mono": t0, "time": time.strftime("%Y-%m-%dT%H:%M:%S"), "label": label, "host": {"platform": sys.platform},
            "device": state_before, "capture": {"seconds": seconds, "reports": len(ev), "keys": len(keys), "dropped": getattr(cap, "dropped", 0)},
            "reports": [[int(round((t - t0) * 1e6)), dx, dy] for t, dx, dy in ev], "keys": [[int(round((t - t0) * 1e6)), c, v] for t, c, v in keys],
            "verdict": "INFO" if ev else "FAIL", "reasons": [] if ev else ["no reports: move the mouse while it runs"]}


def print_trace(r, out=print):
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "work"))
    import motion_glitch as mg
    for line in mg.text(mg.scan(r)):
        out(line)


def print_raw(r, out=print):
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "work"))
    import e2e_blocks as eb
    P = 1e6 / (r["device"].get("polling") or 1000)
    out(f"\n{r['capture']['reports']} reports with motion in {r['capture']['segments']} stretch(es) without a pause")
    for k, seg in enumerate(r["segments"]):
        out(f"stretch {k + 1}:")
        for line in eb.text(eb.blocks(seg, P), P):
            out(line)
    for why in r["reasons"]:
        out(f"  {why}")


def print_slow(r, out=print):
    m, c = r["metrics"], r["capture"]
    out(f"\n{r['device'].get('polling')} Hz, {r['device'].get('dpi_now')} DPI: {m.get('bursts', 0)} slow bursts, {m.get('motion_s', 0):.1f} s of motion ({c['too_fast']} too fast, left out)")
    if m.get("intervals"):
        out(f"  off the polling grid {m['offgrid_pct']:.2f}% | grid error p99 {m['grid_err_p99_us']:.0f} us | bunched {m['bunched_pct']:.2f}%")
        out(f"  hitches {m['hitches']} ({m['hitch_per_s']:.2f}/s) | jumps {m['jumps']} ({m['jump_per_s']:.2f}/s)")
        out(f"  direction flips {m['reversal_pct']:.2f}% | speed wobble {m['speed_wobble_pct']:.0f}% | first gap of a burst p50 {m['first_gap_p50_us']:.0f} us, p99 {m['first_gap_p99_us']:.0f} us")
    out(f"{r['verdict']}" + (": " + "; ".join(r["reasons"]) if r["reasons"] else " (no limits yet: compare runs against each other)"))


# ------------------------------------------------------------------ device state
def device_state(m, wired, out=print):
    """Everything worth comparing between two runs. Each feature is probed once, and only the settings the build has are read
    (a query the firmware does not answer costs seconds over the radio), with a line of progress as it goes."""
    import ko1_cfg
    out("reading the device state...")
    st = {"profile": m.profile}
    for key, fn in (("mouse_fw", m.fw), ("battery_pct", lambda: m.battery()[1]), ("polling", m.polling),
                    ("dpi_now", lambda: m.current_dpi()[1][0]), ("sensor", m.sensor_model)):
        try:
            st[key] = fn()
        except ko1_cfg.CfgError:
            st[key] = None
    if not wired:
        try:
            st["receiver_fw"] = m.fw(0)
        except ko1_cfg.CfgError:
            st["receiver_fw"] = None
    st["features"] = [name for name, probe in (("debounce", lambda: m.click_debounce(tries=1)), ("lock", m.lock_status),
                                               ("click", m.click_mode)) if _ok(probe, ko1_cfg.CfgError)]
    out(f"  firmware {st['mouse_fw']}, features: {', '.join(st['features']) or 'none'}; reading the saved settings...")
    st["settings"] = ko1_cfg.dump_settings(m, set(st["features"]))
    out(f"  {len(st['settings'])} settings read")
    return st


def _ok(fn, exc):
    try:
        fn()
        return True
    except exc:
        return False


# ------------------------------------------------------------------ live feedback
LIVE_WINDOW = 1.0              # seconds of recent reports the live line is computed from


def live_status(events, polling, dpi, now=None):
    """(level, text) for the last LIVE_WINDOW seconds of reports: 'idle' | 'slow' | 'ok' | 'warn' | 'bad'.
    A fast-enough second is judged with the same metrics as a sample; a slow one only reports the speed."""
    if not events:
        return "idle", "no reports yet: move the mouse"
    now = events[-1][0] if now is None else now
    recent = [e for e in events if e[0] >= now - LIVE_WINDOW]
    if len(recent) < 3 or now - events[-1][0] > 0.3:
        return "idle", "no motion: move the mouse"
    speed = second_speed(recent) / dpi * 2.54          # cm/s
    if speed < MIN_SPEED_CM_S:
        return "slow", f"{speed:5.1f} cm/s  too slow to judge (need {MIN_SPEED_CM_S:g}+): move faster"
    m = metrics([recent], 1.0 / polling)
    if not m.get("intervals"):
        return "slow", f"{speed:5.1f} cm/s  not enough reports to judge"
    level = "ok"
    flags = []
    if m["late_pct"] > WARN_LATE_PCT:
        level = "warn"
    if m["stalls"] or m["late_pct"] > FAIL_LATE_PCT or m["rate_hz"] < FAIL_RATE * polling:
        level = "bad"
    if m["stalls"]:
        flags.append(f"STALL {m['stall_max_ms']:.0f} ms")
    return level, (f"{speed:5.1f} cm/s  {m['rate_hz']:5.0f} Hz  late {m['late_pct']:5.1f}%  bunched {m['early_pct']:4.1f}%  "
                   f"p99 {m['p99_us']:5.0f} us  max {m['max_us']:6.0f} us  " + " ".join(flags)).rstrip()


class LivePrinter:
    """One line that rewrites itself on a terminal; one new line a second otherwise (logs, pipes)."""

    def __init__(self, out=print, stream=None, tty=None):
        self.out, self.stream = out, stream or sys.stdout
        self.tty = self.stream.isatty() if tty is None else tty
        self.last = float("-inf")
        self.shown = False

    def show(self, level, text, extra="", now=None):
        tag = {"ok": " ok ", "warn": "WARN", "bad": "BAD!", "slow": "slow", "idle": "idle"}[level]
        line = f"[{tag}] {text}" + (f"   {extra}" if extra else "")
        now = time.monotonic() if now is None else now
        if self.tty:
            self.stream.write("\r" + line.ljust(110)[:110])
            self.stream.flush()
            self.shown = True
        elif now - self.last >= 1.0:
            self.out(line)
            self.last = now

    def done(self):
        if self.tty and self.shown:
            self.stream.write("\n")
            self.stream.flush()
            self.shown = False


# ------------------------------------------------------------------ capture
def aggregate(windows):
    """One metrics dict for a set of windows: medians, except stalls (mean per window) and max_us / p999_us (worst),
    so a single bad window is not averaged away."""
    ms = [w for w in windows if w.get("intervals")]
    if not ms:
        return {"intervals": 0}
    out = {k: statistics.median(m[k] for m in ms) for k in ("rate_hz", "late_pct", "early_pct", "missed_pct", "p50_us", "p99_us")}
    out.update(intervals=sum(m["intervals"] for m in ms), seconds=sum(m["seconds"] for m in ms), windows=len(ms),
               stalls=sum(m["stalls"] for m in ms) / len(ms), stall_max_ms=max(m["stall_max_ms"] for m in ms),
               holes=sum(m.get("holes", 0) for m in ms) / len(ms), hole_max_ms=max(m.get("hole_max_ms", 0.0) for m in ms),
               p999_us=max(m["p999_us"] for m in ms), max_us=max(m["max_us"] for m in ms))
    hs = [m["hist"] for m in ms if "hist" in m]
    if len(hs) == len(ms):
        out["hist"] = [statistics.mean(h[i] for h in hs) for i in range(len(hs[0]))]
    return out


def overall(window_verdicts, agg, polling, window_s):
    """('PASS' | 'WARN' | 'FAIL', [reasons]) for the set: the pooled numbers decide, and a bad window among good ones is reported
    as intermittent (that is the stutter-that-comes-and-goes case)."""
    v, why = verdict(agg, polling, window_s)
    bad = [i for i, (x, _) in enumerate(window_verdicts) if x != "PASS"]
    failed = [i for i, (x, _) in enumerate(window_verdicts) if x == "FAIL"]
    if v == "FAIL" or len(failed) * 2 > len(window_verdicts):
        return "FAIL", why or [f"{len(failed)} of {len(window_verdicts)} windows failed"]
    if bad:
        notes = [f"window {i + 1}: {window_verdicts[i][0]} ({'; '.join(window_verdicts[i][1])})" for i in bad]
        return "WARN", [f"intermittent: {len(bad)} of {len(window_verdicts)} windows not clean"] + notes
    return v, why


def capture_windows(cap, polling, dpi, window_s, min_w, max_w, timeout, fixed=False, out=print, clock=time.perf_counter, live=None):
    """Pump until enough windows exist. Returns (window metrics list, window verdicts, steady seconds seen)."""
    period = 1.0 / polling
    min_counts = MIN_SPEED_CM_S / 2.54 * dpi
    out(f"move the mouse in fast circles now and keep going until it says done "
        f"({MIN_SPEED_CM_S:g} cm/s or faster; {window_s} s per sample)...")
    t_end = clock() + timeout
    mets, verds, seen = [], [], 0
    while clock() < t_end:
        cap.pump(0.5)
        events = list(cap.events)
        kept, seen = steady_seconds(events, min_counts, period)
        if live:
            level, text = live_status(events, polling, dpi)
            live.show(level, text, f"[sample {min(len(mets) + 1, max_w)}: {len(kept) - len(mets) * window_s}/{window_s} s]")
        done = False
        while len(mets) < max_w and len(kept) >= (len(mets) + 1) * window_s:
            m = metrics(kept[len(mets) * window_s:(len(mets) + 1) * window_s], period)
            mets.append(m)
            verds.append(verdict(m, polling, window_s))
            out(f"  sample {len(mets)}: {verds[-1][0]}" + (f" ({'; '.join(verds[-1][1])})" if verds[-1][1] else ""))
            if not fixed and len(mets) >= min_w and all(v == "PASS" for v, _ in verds):
                done = True                     # enough clean samples: stop here
                break
        if done or len(mets) >= max_w:
            break
    if live:
        live.done()
    return mets, verds, seen


def run_live(m, wired, cap, seconds=0, printer=None, out=print, clock=time.perf_counter, tick=0.25):
    """Continuous feedback until Ctrl+C (or `seconds`): for moving the dongle, cables or the mouse and watching the effect.
    No device queries after the first (the link is left alone). Prints a summary of everything judged at the end."""
    import ko1_cfg
    try:
        polling, dpi = m.polling(), m.current_dpi()[1][0]
    except ko1_cfg.CfgError:
        polling, dpi = 1000, 800
    printer = printer or LivePrinter(out)
    out(f"live view at {polling} Hz, {dpi} DPI: move the mouse in fast circles; Ctrl+C stops")
    del cap.events[:]
    end = clock() + seconds if seconds else None
    try:
        while end is None or clock() < end:
            cap.pump(tick)
            printer.show(*live_status(list(cap.events), polling, dpi))
    except KeyboardInterrupt:
        pass
    printer.done()
    kept, seen = steady_seconds(list(cap.events), MIN_SPEED_CM_S / 2.54 * dpi, 1.0 / polling)
    met = metrics(kept, 1.0 / polling)
    if met.get("intervals"):
        out(f"summary of {met['seconds']} fast second(s): {met['rate_hz']:.0f} Hz | late {met['late_pct']:.2f}% | bunched {met['early_pct']:.2f}% | "
            f"p99 {met['p99_us']:.0f} us | max {met['max_us']:.0f} us | stalls {met['stalls']}")
    else:
        out("nothing to summarise: no fast steady motion was seen")
    return met


def run_smoke(m, wired, cap, window_s=6, min_w=2, max_w=5, timeout=40, label="", fixed=False, out=print, live=None):
    state_before = device_state(m, wired, out)
    polling = state_before["polling"] or 1000
    dpi = state_before["dpi_now"] or 800
    del cap.events[:]
    mets, verds, seen = capture_windows(cap, polling, dpi, window_s, min_w, max_w, timeout, fixed, out, live=live)
    agg = aggregate(mets)
    if len(mets) < (max_w if fixed else min_w):
        v, why = "FAIL", [f"only {len(mets)} sample(s) of fast steady motion in {timeout} s; move in fast circles (slow seconds are ignored)"]
    else:
        v, why = overall(verds, agg, polling, window_s)
    after = {}
    try:
        after = {"battery_pct": m.battery()[1]}
    except Exception:       # noqa: BLE001 - the link may be busy; the result stands without it
        pass
    return {"schema": SCHEMA, "time": time.strftime("%Y-%m-%dT%H:%M:%S"), "label": label,
            "host": {"platform": sys.platform}, "device": state_before, "after": after,
            "capture": {"window_s": window_s, "windows": len(mets), "steady_seconds_seen": seen, "min_speed_cm_s": MIN_SPEED_CM_S},
            "windows": mets, "window_verdicts": [v_[0] for v_ in verds],
            "metrics": agg, "verdict": v, "reasons": why}


def print_result(r, out=print):
    m, d = r["metrics"], r["device"]
    out(f"\nmouse fw {d.get('mouse_fw')}, receiver fw {d.get('receiver_fw')}, {d.get('polling')} Hz, {d.get('dpi_now')} DPI, "
        f"battery {d.get('battery_pct')}%, features: {', '.join(d.get('features', [])) or 'none (stock-like)'}")
    for i, w in enumerate(r.get("windows", [])):
        out(f"  sample {i + 1} [{r['window_verdicts'][i]}]: {w['rate_hz']:.0f} Hz | late {w['late_pct']:.2f}% | bunched {w['early_pct']:.2f}% | "
            f"p99 {w['p99_us']:.0f} us | max {w['max_us']:.0f} us | stalls {w['stalls']}" + (f" | pauses {w['holes']} (longest {w['hole_max_ms']:.0f} ms)" if w.get("holes") else ""))
    if m.get("intervals"):
        out(f"all {m['windows']} samples ({m['seconds']} s): {m['rate_hz']:.0f} Hz | late {m['late_pct']:.2f}% | bunched {m['early_pct']:.2f}% | "
            f"missed {m['missed_pct']:.2f}% | p50 {m['p50_us']:.0f} us p99 {m['p99_us']:.0f} us worst p99.9 {m['p999_us']:.0f} us worst max {m['max_us']:.0f} us | "
            f"stalls/sample {m['stalls']:g}" + (f" | pauses/sample {m['holes']:g} (not judged: the hand stopped, or counts were lost)" if m.get("holes") else ""))
    out(f"{r['verdict']}" + (": " + "; ".join(r["reasons"]) if r["reasons"] else ""))


# ------------------------------------------------------------------ the glance table and the sweep
SPARK = " ▁▂▃▄▅▆▇█"
GLANCE_FLAGS = (("late_pct", "late"), ("early_pct", "bunch"), ("missed_pct", "miss"), ("p99_us", "p99"), ("p999_us", "p99.9"), ("max_us", "max"), ("stalls", "stall"), ("rate_hz", "rate"))
SWEEP_DEFAULT = ("lock", "lock-track", "abs", "path", "set-down-smoothing")
SWEEP_VALUES = {"lock": [True, False], "lock-track": [True, False], "abs": [True, False], "path": ["direct", "thread"], "set-down-smoothing": ["reduced", "stock"],
                "click-mode": [{"left": c, "right": c} for c in ("stock", "fast", "safe")]}


def spark(h):
    """The distribution strip: one character per bin, log scale from 0.01 % (blank) to 100 % (full block), so a 1 % tail is visible next to a 97 % middle."""
    if not h:
        return "-" * len(HIST_NAMES)
    return "".join(SPARK[max(0, min(len(SPARK) - 1, round((math.log10(max(v, 0.01)) + 2) / 4 * (len(SPARK) - 1))))] if v > 0 else " " for v in h)


def vs_base(base, m):
    """(worse, better) metric names of m against base, with the same allowances `compare` uses."""
    worse, better = [], []
    for key, name in GLANCE_FLAGS:
        if key not in base or key not in m or key not in METRICS:
            continue
        direction, a_abs, a_rel = METRICS[key]
        allow = max(a_abs, a_rel * abs(base[key]))
        delta = m[key] - base[key] if direction == "lower" else base[key] - m[key]
        (worse if delta > allow else better if delta < -allow else []).append(name)
    return worse, better


def glance(rows, out=print):
    """rows: [{"label", "metrics", "verdict"}]; the first row is the baseline. One line per row: numbers, the distribution strip, what is worse / better than the baseline."""
    out(f"{'variant':<30} {'':<5} {'rate':>5} {'late%':>6} {'bunch%':>6} {'p99us':>6} {'p99.9':>6} {'max us':>7} {'stall':>5}  {'distribution':<8}  vs the first row")
    for i, r in enumerate(rows):
        m = r["metrics"]
        if not m.get("intervals"):
            out(f"{r['label'][:30]:<30} {r.get('verdict', '?'):<5} no usable motion captured")
            continue
        worse, better = ([], []) if i == 0 else vs_base(rows[0]["metrics"], m)
        note = "(baseline)" if i == 0 else (f"WORSE: {' '.join(worse)}" if worse else "") + ("  " if worse and better else "") + (f"better: {' '.join(better)}" if better else "") or "same"
        out(f"{r['label'][:30]:<30} {r.get('verdict', '?'):<5} {m['rate_hz']:>5.0f} {m['late_pct']:>6.2f} {m['early_pct']:>6.2f} {m['p99_us']:>6.0f} {m['p999_us']:>6.0f} {m['max_us']:>7.0f} {m['stalls']:>5.1f}  "
            f"{spark(m.get('hist')):<8}  {note}")
    out("distribution bins, interval / polling period: " + " | ".join(HIST_NAMES) + "   (log scale: blank 0.01 %, full 100 %)")


def _vlabel(v):
    if isinstance(v, bool):
        return "on" if v else "off"
    if isinstance(v, dict):
        return v["left"] if v.get("left") == v.get("right") else f"{v.get('left')}/{v.get('right')}"
    return str(v)


def parse_values(items):
    """['lock-lead=92,80,72'] -> {'lock-lead': [92, 80, 72]}; on/off become booleans, numbers ints, click-mode words a both-buttons value."""
    out = {}
    for item in items or []:
        name, _, vals = item.partition("=")
        if not vals:
            raise ValueError(f"--values {item!r}: expected name=value,value")
        parsed = []
        for t in vals.split(","):
            t = t.strip()
            v = True if t in ("on", "true") else False if t in ("off", "false") else int(t) if t.lstrip("-").isdigit() else t
            parsed.append({"left": v, "right": v} if name == "click-mode" else v)
        out[name.strip()] = parsed
    return out


def sweep_variants(base, names, values, factorial=False):
    """[(changes, label)]: the baseline first, then each name flipped on its own (or every combination of the alternatives with `factorial`)."""
    import itertools
    alts = {n: [v for v in values.get(n, SWEEP_VALUES.get(n, [])) if v != base[n]] for n in names}
    out = [({}, "base")]
    if factorial:
        for combo in itertools.product(*[[base[n]] + alts[n] for n in names]):
            chg = {n: v for n, v in zip(names, combo) if v != base[n]}
            if chg:
                out.append((chg, " ".join(f"{n}={_vlabel(v)}" for n, v in chg.items())))
    else:
        for n in names:
            out += [({n: v}, f"{n}={_vlabel(v)}") for v in alts[n]]
    return out


def auto_lead_values(base_lead, lo=24, step=8, n=5):
    """Lock-lead values to try below the current one: base - 8, -16, ... in whole 4 us steps (the setting's granularity), never under `lo`."""
    out = []
    for k in range(1, n + 1):
        v = max(lo, ((base_lead - step * k) // 4) * 4)
        if v < base_lead and v not in out:
            out.append(v)
    return out


def lead_advice(results, margin=8, floor=0.15):
    """From a sweep over lock-lead (baseline first): where the knee is, and a suggestion with a safety margin.
    A lead 'held' when its late + missed share is not above the baseline's by more than max(`floor`, 3 x the spread of the baseline's own repeats) percentage points.
    That is far tighter than the compare allowance (1 point, tuned for stutter) because a lead that is too short shows up as a few more late reports, not as a failure. A verdict of FAIL
    from a one-off stall does not decide it. The knee is the first lead, walking down, that did not hold with the next lower one not holding either; one failure between passes is reported as
    noise. If the lowest lead tried held, there is no knee in the range: it says so and asks for lower values. One short sample per value is a hint, not a result."""
    base = results[0]
    bw = [w for w in base.get("windows", []) if w.get("intervals")]
    spread = (max(w["late_pct"] + w["missed_pct"] for w in bw) - min(w["late_pct"] + w["missed_pct"] for w in bw)) if len(bw) > 1 else 0.0
    tol = max(floor, 3 * spread)
    bl = base["metrics"].get("late_pct", 0) + base["metrics"].get("missed_pct", 0)
    pts = []
    for r in results:
        lead = r.get("device", {}).get("settings", {}).get("lock-lead")
        if lead is None or not r["metrics"].get("intervals"):
            continue
        excess = r["metrics"]["late_pct"] + r["metrics"]["missed_pct"] - bl if r is not base else 0.0
        pts.append((lead, excess <= tol, excess))
    pts.sort(reverse=True)
    if len(pts) < 2:
        return "lead: not enough usable variants to say anything"
    top = pts[0][0]
    knee = None
    for i, (lead, ok, _) in enumerate(pts):
        if not ok and (i + 1 >= len(pts) or not pts[i + 1][1]):
            knee = lead
            break
    lone = [lead for i, (lead, ok, _) in enumerate(pts) if not ok and lead != knee and not (knee and lead < knee)]
    note = (f" (isolated worse value at {', '.join(map(str, lone))} us with lower leads fine: noise, repeat those)" if lone else "")
    held = [lead for lead, ok, _ in pts if ok and (knee is None or lead > knee)]
    best = min(held) if held else top
    band = f"noise band +-{tol:.2f} points of late+missed (baseline {bl:.2f} %)"
    if knee is None:
        low = pts[-1][0]
        sug = min(top, low + margin)
        return (f"lead: no knee down to {low} us ({band}){note}: the lowest value tried still held, so the optimum is below it. Try lower: "
                f"`ko1 e2e sweep --vary lock-lead --values lock-lead={low - 4},{low - 8},{low - 12},{low - 16},{low - 20} --repeat 3`. Until then {sug} us is safe on this evidence "
                f"(about {top - sug} us less read-to-frame wait than {top}); confirm over minutes of real use")
    sug = min(top, best + margin)
    return (f"lead: the knee is at {knee} us ({band}){note}; {best} us was the lowest that held. With a {margin} us margin: `ko1 cfg set lock-lead {sug}` "
            f"(about {top - sug} us less read-to-frame wait). One sample per value is noisy: repeat, then confirm over several minutes of real use")


def run_sweep(m, wired, cap, names=SWEEP_DEFAULT, values=None, factorial=False, seconds=4, label="", out=print, settle=0.5, sleep=time.sleep, repeat=1):
    """One short capture per setting variant, settings restored afterwards (also when interrupted). Returns the result dicts, baseline first."""
    import contextlib
    import io
    import ko1_cfg

    def put(n, v):
        with contextlib.redirect_stdout(io.StringIO()):                     # apply_typed reports each write; the sweep prints its own lines
            ko1_cfg.apply_typed(m, n, v)
    state = device_state(m, wired, out)
    polling, dpi = state["polling"] or 1000, state["dpi_now"] or 800
    base, skipped = {}, []
    for n in names:
        try:
            base[n] = ko1_cfg.read_typed(m, n)
        except Exception:                                   # noqa: BLE001 - this firmware does not have that setting
            skipped.append(n)
    names = [n for n in names if n in base]
    if skipped:
        out(f"skipped (not on this firmware): {', '.join(skipped)}")
    if not names:
        raise RuntimeError("none of the settings exist on this firmware (a stock-like build has nothing to sweep: see `ko1 cfg options`)")
    values = dict(values or {})
    if "lock-lead" in names and "lock-lead" not in values and isinstance(base["lock-lead"], int):
        values["lock-lead"] = auto_lead_values(base["lock-lead"] or 80)                      # 0 = the default, 80 us
    variants = sweep_variants(base, names, values, factorial)
    out("current: " + ", ".join(f"{n}={_vlabel(base[n])}" for n in names) + "   (put back afterwards; if this is interrupted hard, set them yourself with ko1 cfg set)")
    out(f"{len(variants)} variants x {repeat} x about {seconds} s: move the mouse in fast circles now and keep going until it says done")
    results, dirty = [], set()
    try:
        for chg, name in variants:
            for n, v in chg.items():
                put(n, v)
                dirty.add(n)
            sleep(settle)
            del cap.events[:]
            mets, verds, seen = capture_windows(cap, polling, dpi, seconds, repeat, repeat, max(20, 4 * seconds * repeat), True, out=lambda *a: None)
            agg = aggregate(mets)
            if not mets:
                v, why = "FAIL", [f"no {seconds} s of fast steady motion: keep circling the whole time"]
            if mets and len(mets) < repeat:
                v, why = "FAIL", [f"only {len(mets)} of {repeat} samples of fast steady motion: keep circling the whole time"]
            else:
                v, why = overall(verds, agg, polling, seconds)
            results.append({"schema": SCHEMA, "time": time.strftime("%Y-%m-%dT%H:%M:%S"), "label": f"{label}{name}", "host": {"platform": sys.platform},
                            "device": dict(state, settings={**state.get("settings", {}), **{n: base[n] for n in names}, **chg}), "variant": {n: v_ for n, v_ in chg.items()},
                            "capture": {"window_s": seconds, "windows": len(mets), "steady_seconds_seen": seen, "min_speed_cm_s": MIN_SPEED_CM_S},
                            "windows": mets, "window_verdicts": [x[0] for x in verds], "metrics": agg, "verdict": v, "reasons": why})
            out(f"  {name:<30} {v}" + (f"  {agg['rate_hz']:.0f} Hz late {agg['late_pct']:.2f}% p99 {agg['p99_us']:.0f} us" if agg.get("intervals") else "")
                + (f"   <- {why[0][:90]}" if v != "PASS" and why else ""))
            for n in chg:                                   # back to the baseline between variants: each one is judged against the same state
                put(n, base[n])
    finally:
        for n in sorted(dirty):
            try:
                put(n, base[n])
            except Exception as e:                          # noqa: BLE001 - say which one, the user can set it by hand
                out(f"!! could not put {n} back to {_vlabel(base[n])}: {e}; set it with `ko1 cfg set {n} ...`")
    return results


# ------------------------------------------------------------------ compare
def median_metrics(runs):
    keys = {k for r in runs for k in r["metrics"] if k in METRICS}
    return {k: statistics.median(r["metrics"][k] for r in runs if k in r["metrics"]) for k in keys}


def compare(a_runs, b_runs):
    """B against A: [(metric, a, b, status)] with status 'worse' | 'better' | 'same' (inside the noise allowance)."""
    a, b = median_metrics(a_runs), median_metrics(b_runs)
    rows = []
    for k, (direction, absol, rel) in METRICS.items():
        if k not in a or k not in b:
            continue
        allow = max(absol, rel * abs(a[k]))
        delta = b[k] - a[k] if direction == "lower" else a[k] - b[k]       # positive = worse
        rows.append((k, a[k], b[k], "worse" if delta > allow else "better" if delta < -allow else "same"))
    return rows


def settings_diff(a_runs, b_runs):
    a, b = a_runs[-1]["device"], b_runs[-1]["device"]
    out = []
    for k in ("mouse_fw", "receiver_fw", "polling", "dpi_now", "features"):
        if a.get(k) != b.get(k):
            out.append(f"{k}: {a.get(k)} -> {b.get(k)}")
    for k in sorted(set(a.get("settings", {})) | set(b.get("settings", {}))):
        x, y = a.get("settings", {}).get(k), b.get("settings", {}).get(k)
        if x != y:
            out.append(f"setting {k}: {x} -> {y}")
    return out


def load_runs(paths):
    runs = []
    for p in paths:
        with open(p, encoding="utf-8") as f:
            r = json.load(f)
        if r.get("schema") != SCHEMA or "metrics" not in r:
            raise SystemExit(f"{p} is not a ko1 e2e result (schema {SCHEMA})")
        runs.append(r)
    return runs


def do_compare(a_paths, b_paths, out=print):
    a, b = load_runs(a_paths), load_runs(b_paths)
    out(f"A: {len(a)} run(s) {[r.get('label') for r in a]}   B: {len(b)} run(s) {[r.get('label') for r in b]}")
    if {r.get("mode", "smoke") for r in a} != {r.get("mode", "smoke") for r in b}:
        out("note: one side is smoke and the other slow: they share no metrics, nothing to compare")
    if sum(r["capture"].get("windows", 1) for r in a) < 4 or sum(r["capture"].get("windows", 1) for r in b) < 4:
        out("note: fewer than 4 samples on a side; link noise (radio, other devices) is large, so treat 'worse' as a hint, not a result")
    for line in settings_diff(a, b):
        out(f"  changed: {line}")
    worse = 0
    for k, x, y, status in compare(a, b):
        worse += status == "worse"
        out(f"  {k:11s} {x:10.2f} -> {y:10.2f}  {status.upper() if status != 'same' else 'same (inside the noise allowance)'}")
    out("REGRESSION" if worse else "no regression beyond the noise allowance")
    return 1 if worse else 0


# ------------------------------------------------------------------ command line
def main(argv=None, cap=None):
    ap = argparse.ArgumentParser(prog="ko1 e2e", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--via", choices=["auto", "receiver", "wired"], default="auto")
    ap.add_argument("--backend", choices=["auto", "hidraw", "hidapi"], default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sm = sub.add_parser("smoke", help="device state + a fast capture of the report stream, judged")
    sm.add_argument("--window", type=int, default=6, help="seconds of fast steady motion per sample (default 6)")
    sm.add_argument("--min-windows", type=int, default=2, help="stop after this many clean samples (default 2)")
    sm.add_argument("--max-windows", type=int, default=5, help="most samples taken when some are not clean (default 5)")
    sm.add_argument("--windows", type=int, help="take exactly this many samples")
    sm.add_argument("--timeout", type=int, default=60, help="give up after this many seconds in total")
    sm.add_argument("--label", default="", help="a name for this run (the build, what changed)")
    sm.add_argument("--out", default="e2e_results", help="folder for the result file")
    lv = sub.add_parser("live", help="live feedback while you move things (dongle, cables, the mouse); runs until Ctrl+C")
    lv.add_argument("--seconds", type=int, default=0, help="stop after this many seconds (default: until Ctrl+C)")
    sl = sub.add_parser("slow", help="device state + a capture of slow, sporadic motion: off-grid reports, hitches, jumps, direction flips, speed wobble")
    sl.add_argument("--seconds", type=int, default=30, help="length of the capture (default 30)")
    sl.add_argument("--label", default="", help="a name for this run (the build, what changed)")
    sl.add_argument("--out", default="e2e_results", help="folder for the result file")
    sw = sub.add_parser("sweep", help="a quick glance at the distribution for each setting variant (run-time switches, no reflash)")
    sw.add_argument("--vary", default=",".join(SWEEP_DEFAULT), help="settings to flip, comma separated (default %(default)s; also click-mode, lock-lead, ...)")
    sw.add_argument("--values", action="append", metavar="NAME=V,V", help="values to try for a setting instead of its flip, e.g. lock-lead=92,80,72")
    sw.add_argument("--factorial", action="store_true", help="every combination of the listed settings, not each one on its own")
    sw.add_argument("--seconds", type=int, default=4, help="seconds of fast steady motion per sample (default 4)")
    sw.add_argument("--repeat", type=int, default=1, help="samples per variant, pooled (medians; worst case for the tail): 3 is much steadier than 1")
    sw.add_argument("--label", default="", help="a prefix for the saved runs' labels")
    sw.add_argument("--out", default="e2e_results", help="folder for the result files")
    rw = sub.add_parser("raw", help="the report timeline itself (kernel timestamps) for the latency-block analysis: steady circles, no pauses")
    rw.add_argument("--seconds", type=int, default=30, help="length of the capture (default 30)")
    rw.add_argument("--label", default="", help="a name for this run (the build, what changed)")
    rw.add_argument("--out", default="e2e_results", help="folder for the result file")
    tr = sub.add_parser("trace", help="every report's motion and every click, for glitches: spikes, reversals, stalls, gaps, and how close each is to a click")
    tr.add_argument("--seconds", type=int, default=20, help="length of the capture (default 20)")
    tr.add_argument("--label", default="", help="a name for this run (the build, what changed)")
    tr.add_argument("--out", default="e2e_results", help="folder for the result file")
    tb = sub.add_parser("table", help="the same glance table from saved runs; the first file is the baseline")
    tb.add_argument("files", nargs="+", metavar="RUN.json")
    cp = sub.add_parser("compare", help="runs A against runs B, medians, regressions flagged")
    cp.add_argument("a", nargs="+", metavar="A.json")
    cp.add_argument("--vs", nargs="+", required=True, metavar="B.json")
    a = ap.parse_args(argv)
    if a.cmd == "compare":
        return do_compare(a.a, a.vs)
    if a.cmd == "table":
        runs = load_runs(a.files)
        glance([{"label": r.get("label") or os.path.basename(f), "metrics": r["metrics"], "verdict": r["verdict"]} for f, r in zip(a.files, runs)])
        return 0
    import ko1_cfg
    import ko1_hid
    import ko1_link
    try:
        if a.backend:
            ko1_hid.set_backend(a.backend)
        dev, pid = ko1_cfg.open_device(a.via, None)
        wired = pid == ko1_cfg.PID_WIRED
        m = ko1_cfg.Mouse(ko1_cfg.Link(dev, 0.02, False), 0 if wired else 2, None)
        if cap is None:
            cap = (ko1_link.EvdevCapture() if sys.platform.startswith("linux") else ko1_link.RawCapture())
            if hasattr(cap, "wait_focus"):
                cap.wait_focus(15, print)
        if a.cmd == "live":
            run_live(m, wired, cap, a.seconds)
            return 0
        if a.cmd == "sweep":
            return _main_sweep(a, m, wired, cap)
        if a.cmd == "slow":
            r = run_slow(m, wired, cap, a.seconds, a.label)
        elif a.cmd == "raw":
            r = run_raw(m, wired, cap, a.seconds, a.label)
        elif a.cmd == "trace":
            r = run_trace(m, wired, cap, a.seconds, a.label)
        else:
            n = a.windows
            r = run_smoke(m, wired, cap, a.window, n or a.min_windows, n or a.max_windows, a.timeout, a.label, fixed=bool(n),
                          live=LivePrinter())
    except (ko1_cfg.CfgError, RuntimeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    {"slow": print_slow, "raw": print_raw, "trace": print_trace}.get(a.cmd, print_result)(r)
    os.makedirs(a.out, exist_ok=True)
    path = os.path.join(a.out, f"{time.strftime('%Y%m%d-%H%M%S')}_{a.label or 'run'}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(r, f, indent=2)
    print(f"saved {path}")
    return 1 if r["verdict"] == "FAIL" else 0


def _main_sweep(a, m, wired, cap):
    names = [n.strip() for n in a.vary.split(",") if n.strip()]
    try:
        results = run_sweep(m, wired, cap, names, parse_values(a.values), a.factorial, a.seconds, f"{a.label}-" if a.label else "", repeat=max(1, a.repeat))
    except (ValueError, RuntimeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    os.makedirs(a.out, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for r in results:
        path = os.path.join(a.out, f"{stamp}_{re.sub(r'[^A-Za-z0-9=._-]+', '_', r['label'])}.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(r, f, indent=2)
    print(f"\nsaved {len(results)} runs to {a.out}/{stamp}_*  (ko1 e2e table / compare read them)\n")
    glance([{"label": r["label"], "metrics": r["metrics"], "verdict": r["verdict"]} for r in results])
    if "lock-lead" in names:
        print("\n" + lead_advice(results))
    return 1 if all(r["verdict"] == "FAIL" for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
