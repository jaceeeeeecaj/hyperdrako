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
import statistics
import sys
import time

SCHEMA = 1
MIN_SPEED_CM_S = 25.0          # slower seconds are not judged: empty ticks look like lost reports
MOTION_GAP = 0.02              # an interval longer than this is a pause, not a late report
STALL_MIN, STALL_MAX = 0.02, 0.3
# per-metric: (direction, noise allowance as absolute, as fraction of the baseline). Worse than baseline + max(abs, rel*baseline) is a regression.
METRICS = {
    "late_pct":   ("lower", 1.0, 0.5),
    "early_pct":  ("lower", 0.5, 0.5),
    "missed_pct": ("lower", 1.0, 0.5),
    "p99_us":     ("lower", 250.0, 0.25),
    "p999_us":    ("lower", 600.0, 0.5),
    "max_us":     ("lower", 2500.0, 1.0),
    "stalls":     ("lower", 0.0, 0.0),
    "rate_hz":    ("higher", 30.0, 0.02),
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
            "holes": len(holes), "hole_max_ms": max(holes) * 1e3 if holes else 0.0}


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
    cp = sub.add_parser("compare", help="runs A against runs B, medians, regressions flagged")
    cp.add_argument("a", nargs="+", metavar="A.json")
    cp.add_argument("--vs", nargs="+", required=True, metavar="B.json")
    a = ap.parse_args(argv)
    if a.cmd == "compare":
        return do_compare(a.a, a.vs)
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
        n = a.windows
        r = run_smoke(m, wired, cap, a.window, n or a.min_windows, n or a.max_windows, a.timeout, a.label, fixed=bool(n),
                      live=LivePrinter())
    except (ko1_cfg.CfgError, RuntimeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    print_result(r)
    os.makedirs(a.out, exist_ok=True)
    path = os.path.join(a.out, f"{time.strftime('%Y%m%d-%H%M%S')}_{a.label or 'run'}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(r, f, indent=2)
    print(f"saved {path}")
    return 1 if r["verdict"] == "FAIL" else 0


if __name__ == "__main__":
    sys.exit(main())
