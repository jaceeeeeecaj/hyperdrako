#!/usr/bin/env python3
"""usb_phase_sim.py -- reference simulation of the wait between a frame reaching the dongle and the host's poll (deliverable C of AGENT_TASK_usb_submit_phase.md).

    usb_phase_sim.py table [--frames N] [--seed S]     # every strategy on the same parameters
    usb_phase_sim.py curve [--hz 8000]                 # the trade-off against the target phase, and against the hold margin
    usb_phase_sim.py params                            # what is decoded and what is a placeholder
    usb_phase_sim.py sawtooth                          # the measured parameters must reproduce the stock 8 kHz sawtooth before anything else is trusted
    usb_phase_sim.py measured [--seconds S] [--runs N] # free run, coarse servo, band shifts, fine servo at set points 50..75, with the measured parameters
    usb_phase_sim.py sensitivity [--seconds S] [--runs N]   # drift size and sign, jitter, a heavier processing tail, offset, stretch overhead, gaps, lost frames

A model, not a measurement: every number it prints depends on the parameters in `Params`, and the ones marked U below have never been measured. Replace them with `ko1 cfg rxlog` results.
`Measured` (the sawtooth, measured and sensitivity commands) holds the rxlog values instead, on the time base of the log: phases are RX phases, the arrival is RX, not the firmware's frame end.
The mouse grid and the stock servo come from work/sof_servo_model.py, which is checked against the real code. Times are us, measured from the host's SOF edges (t = 0 is an edge).

Strategies
    stock    submit as soon as the report is built; the stock servo runs only where the firmware starts it (the link came up at 8 kHz).
    target   the servo runs, its band moved `shift` us later (a firmware change).
    hold     submit is held until `margin` us before the predicted poll (a firmware change). The arrival is not moved.
"""
import argparse
import json
import os
import random
import sys
from dataclasses import dataclass, replace

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import sof_servo_model as sm  # noqa: E402


@dataclass
class Params:
    hz: int = 4000
    drift_ppm: float = 2.0          # U  mouse grid against the host. Sign decides the servo's regime (out/analysis/sof_servo.md)
    timer_ppm: float = 5.0          # U  dongle timer against the host; only the 8 kHz gap check feels it
    arrival_jitter: float = 1.0     # U  frame end, us rms
    poll_offset: float = 15.0       # U  the IN token after the SOF edge. Host-controller dependent; `rxlog` COLLECT phase measures it
    poll_jitter: float = 1.0        # U
    poll_skip: float = 0.0          # U  share of microframes without a poll
    proc_min: float = 10.0          # H  radio END -> endpoint armed, fastest (README_latency 10..30; the arm is one hop later than that note knew)
    proc_max: float = 30.0          # H
    tail_p: float = 0.01            # U  share of frames that collide with USB / kernel work
    tail_max: float = 60.0          # U  extra us in those frames
    loss: float = 0.0               # U  lost frames
    duty: float = 0.97              # U  share of report slots with a frame. Without gaps a late report at 8 kHz leaves a standing one-poll backlog in the ring
    latency: float = 8.0            # U  SOF edge -> stock capture (thread)
    latency_jitter: float = 3.0     # U


UNMEASURED = {"drift_ppm": "mouse vs host clock, sign and size", "timer_ppm": "dongle timer vs host", "arrival_jitter": "frame end jitter", "poll_offset": "host poll position in the microframe",
              "poll_jitter": "host poll jitter", "poll_skip": "skipped polls", "proc_min/proc_max": "dongle processing (estimate from README_latency, excludes nothing measured)",
              "tail_p/tail_max": "processing tail", "duty": "share of slots carrying a frame", "latency/latency_jitter": "SOF -> stock capture"}


def arrivals(p, frames, seed, servo=False, shift=0.0, isr=False):
    """Frame ends from the closed loop in the model. servo False: the free-running grid (4 kHz stock: the state machine never starts)."""
    per = 1e6 / p.hz
    c = sm.Loop(hz=p.hz, drift_ppm=p.drift_ppm, start_d=random.Random(seed).uniform(0, 125), latency=p.latency, latency_jitter=p.latency_jitter, arrival_jitter=p.arrival_jitter,
                sof_started=servo, isr_capture=isr, loss=p.loss, frame_duty=p.duty, timer_ppm=p.timer_ppm, timer_phase=random.Random(seed + 1).uniform(0, 250), measure_shift=shift, seed=seed)
    rows = sm.run_loop(c, seconds=frames * per / 1e6)
    return [r[0] for r in rows], sum(1 for r in rows if r[3])


def poll_time(n, p, rng):
    return n * 125.0 + p.poll_offset + rng.gauss(0, p.poll_jitter)


def proc(p, rng):
    x = rng.uniform(p.proc_min, p.proc_max)
    if rng.random() < p.tail_p:
        x += rng.uniform(0, p.tail_max)
    return x


def run(p, arr, seed, hold=None):
    """arr: frame ends. hold: the margin before the predicted poll, or None. Returns per-report (wait after arrival, collect time, missed)."""
    rng = random.Random(seed)
    polls = {}

    def poll(n):
        if n not in polls:
            polls[n] = None if rng.random() < p.poll_skip else poll_time(n, p, rng)
        return polls[n]

    out = []
    last_collect = -1
    for ta in arr:
        ready = ta + proc(p, rng)
        best = ready                                  # what an immediate submit could make
        if hold is not None:
            # the prediction: this microframe's poll if there is room, else the next; offset known exactly (flatters hold)
            n = int((ready - p.poll_offset) // 125) + 1
            rel = n * 125.0 + p.poll_offset - hold
            ready = max(ready, rel) + rng.uniform(0, 3)         # the release itself goes through a timer and a thread (U)
        n = int(ready // 125)
        while True:
            t = poll(n)
            if t is not None and t >= ready and n > last_collect:
                break
            n += 1
        k = int(best // 125)
        while True:
            t0 = poll(k)
            if t0 is not None and t0 >= best:
                break
            k += 1
        last_collect = n
        out.append((t - ta, t, t > t0 + 1))
    return out


def stats(runs, seconds):
    """runs: [(rows, moves)] over many start phases, pooled: a free grid at small drift stays put for a whole run, so only the pool shows the distribution."""
    all_w, dev, missed, n, moves = [], [], 0, 0, 0
    per = None
    for rows, mv, per in runs:
        rows = rows[len(rows) // 10:]
        all_w += [r[0] for r in rows]
        dev += [abs((b[1] - a[1] + per / 2) % per - per / 2) for a, b in zip(rows, rows[1:])]   # against the report grid: a gap frame is not an error
        missed += sum(r[2] for r in rows)
        n += len(rows)
        moves += mv
    all_w.sort()
    dev.sort()
    pick = lambda v, q: v[min(len(v) - 1, int(q * len(v)))]
    late = sum(1 for x in all_w if x > pick(all_w, 0.5) + 60)
    return {"n": n, "late_pct": 100.0 * late / n, "mean": sum(all_w) / n, "p1": pick(all_w, 0.01), "p50": pick(all_w, 0.5), "p99": pick(all_w, 0.99), "spread": pick(all_w, 0.99) - pick(all_w, 0.01), "max": all_w[-1],
            "missed_pct": 100.0 * missed / n, "interval_dev_p99": pick(dev, 0.99), "moves_per_s": moves / (seconds * len(runs))}


def strategy(p, name, frames, seeds, shift=0.0, margin=8.0):
    runs = []
    per = 1e6 / p.hz
    for seed in seeds:
        if name == "stock":
            arr, moves = arrivals(p, frames, seed, servo=p.hz == 8000)
            rows = run(p, arr, seed)
        elif name == "target":
            arr, moves = arrivals(p, frames, seed, servo=True, shift=shift, isr=True)
            rows = run(p, arr, seed)
        else:
            arr, moves = arrivals(p, frames, seed, servo=p.hz == 8000)
            rows = run(p, arr, seed, hold=margin)
        runs.append((rows, moves, per))
    return stats(runs, frames / p.hz)


def line(label, r):
    return (f"{label:38s} {r['mean']:7.1f} {r['p1']:6.1f} {r['p50']:6.1f} {r['p99']:6.1f} {r['spread']:6.1f} {r['max']:6.0f} {r['missed_pct']:7.2f} {r['late_pct']:7.2f} {r['interval_dev_p99']:7.1f} {r['moves_per_s']:7.1f}")


HEAD = f"{'':38s} {'mean':>7s} {'p1':>6s} {'p50':>6s} {'p99':>6s} {'spread':>6s} {'max':>6s} {'miss %':>7s} {'late %':>7s} {'ivl p99':>7s} {'mv/s':>7s}"


# ---- the measured closed loop (rxlog_results_20261031.md, recomputed from the four logs; out/analysis/phase_alignment_sim.md)
# P(processing > m), m = us from RX to the poll, from the true +125 us misses of slow_4k per 5 us RX phase bin (bin centres; poll at RX phase 129)
MISS_MEASURED = ((31.5, 1.0), (36.5, 0.941), (41.5, 0.484), (46.5, 0.103), (51.5, 0.031), (56.5, 0.029), (61.5, 0.0))
# the same, as the results note gives it: its 7 % at 65 and 6 % at 75 count +10 us late hooks as misses, so it is an upper bound, kept for the sensitivity table
MISS_NOTE = ((31.5, 1.0), (36.5, 0.94), (41.5, 0.48), (46.5, 0.10), (51.5, 0.07), (56.5, 0.07), (61.5, 0.07), (66.5, 0.0))


@dataclass
class Measured:
    hz: int = 4000
    drift_ppm: float = -18.0        # M  mouse fast: RX phase falling 18 us/s at 4 kHz (slow_4k, 17.7..18.7 from the log's own timer)
    timer_ppm: float = 1800.0       # H  TIMER131 against the host, from the RX spacing
    arrival_jitter: float = 3.0     # M  residual of RX phase about the fitted tooth, sd 2.8..3.4 at 8 kHz; about 2 at 4 kHz. It is measured against the SOF hook, and taken as the d the firmware sees (H)
    poll_phase: float = 129.0       # M  the poll in RX phase terms: 125 + 4
    poll_jitter: float = 1.0        # M  modes 3..5; 8..9 at times
    rx_offset: float = 10.0         # H  RX phase = d + this. Fit: the top of the 8 kHz teeth is stock's landing on d = 75 (measured top 79, model top = 69 + offset). 236 instructions lie between the two captures (V)
    stretch_extra: float = 0.0      # U  grid move beyond the byte. The rival reading of the teeth needs 4.5 us here and an offset of 34.5; see `sawtooth`
    latency: float = 10.0           # H  SOF edge -> hid_sof_cb in usbd, fit to the teeth's floor: a frame that beats the thread finds cur = 0xFF and takes the blind +50 (8 kHz only)
    latency_jitter: float = 3.0     # U
    duty: float = 0.97              # M  about 3 % of the slots carry no frame
    ontime: float = 1.0             # U  share of frames that refresh arrival (t <= 51). `age` 212 in the first fine run says few do at 4 kHz, so `sensitivity` runs 0.1 too
    loss: float = 0.0               # U
    curve: tuple = MISS_MEASURED
    tail_scale: float = 1.0         # sensitivity: multiplies P(processing > m) above the median
    proc_shift: float = 0.0         # sensitivity: a uniformly slower dongle, us
    late_hook_p: float = 0.0        # sensitivity: a SOF hook late by about 12 us, 2 of 60 frames at RX 60..69 at 4 kHz (M, cause U): the poll is seen late and the wait grows, no miss


def survival(p, m):
    c = p.curve
    if m <= c[0][0]:
        s = c[0][1]
    elif m >= c[-1][0]:
        s = c[-1][1]
    else:
        s = 0.0
        for (a, x), (b, y) in zip(c, c[1:]):
            if a <= m <= b:
                s = x + (y - x) * (m - a) / (b - a)
                break
    return min(1.0, s * p.tail_scale) if s < 0.5 else s


def proc_measured(p, rng):
    """One draw from the empirical processing time: the inverse of `survival` by bisection on its table."""
    u = rng.random()
    lo, hi = 20.0, 90.0
    for _ in range(16):
        mid = (lo + hi) / 2
        if survival(p, mid) > u:
            lo = mid
        else:
            hi = mid
    return lo + p.proc_shift


def measured_run(p, seconds, seed, start=None, **loop):
    """One closed loop: returns per-frame rows (wait, RX phase, missed) and the grid moves (byte, frame index)."""
    rng = random.Random(seed * 7919 + 1)
    c = sm.Loop(hz=p.hz, drift_ppm=p.drift_ppm, start_d=random.Random(seed).uniform(0, 125) if start is None else start, latency=p.latency, latency_jitter=p.latency_jitter, arrival_jitter=p.arrival_jitter,
                loss=p.loss, frame_duty=p.duty, ontime=p.ontime, timer_ppm=p.timer_ppm, timer_phase=random.Random(seed + 1).uniform(0, 250), stretch_extra=p.stretch_extra, seed=seed, **loop)
    rows, moves, last = [], [], -1
    for i, (ta, ph, oc, byte) in enumerate(sm.run_loop(c, seconds)):
        rx = ta + p.rx_offset
        n = int((rx - p.poll_phase) // 125) + 1
        poll = n * 125.0 + p.poll_phase + rng.gauss(0, p.poll_jitter)
        ready = rx + proc_measured(p, rng)
        miss = ready > poll
        while ready > poll or n <= last:
            n += 1
            poll = n * 125.0 + p.poll_phase + rng.gauss(0, p.poll_jitter)
        last = n
        wait = poll - rx + (rng.uniform(8, 14) if rng.random() < p.late_hook_p else 0.0)
        rows.append((wait, (rx - 4) % 125 + 4, miss, ta))
        if byte:
            moves.append((byte, i))
    return rows, moves


def lock_time(rows, sp, band=3.0, width=64):
    """The first frame index where the mean RX phase over `width` frames sits within `band` of the set point; None if never."""
    total = sum(r[1] for r in rows[:width])
    for i in range(width, len(rows)):
        if abs(total / width - sp) <= band:
            return i - width
        total += rows[i][1] - rows[i - width][1]
    return None


def measured_stats(p, seconds, runs, seed=1, sp=None, settle=0.25, **loop):
    """Pooled over `runs` start phases. With a set point: only the frames after lock count, and the lock time is reported apart, because acquisition and hold are different questions."""
    w, ph, miss, n, mv, big, lock, sec = [], [], 0, 0, 0, 0, [], 0.0
    for s in range(seed, seed + runs):
        rows, moves = measured_run(p, seconds, s, **loop)
        first = int(len(rows) * settle)
        if sp is not None:
            k = lock_time(rows, sp)
            lock.append(None if k is None else (rows[k][3] - rows[0][3]) / 1e6)
            first = len(rows) if k is None else k
        keep = rows[first:]
        w += [r[0] for r in keep]
        ph += [r[1] for r in keep]
        miss += sum(r[2] for r in keep)
        n += len(keep)
        sec += (keep[-1][3] - keep[0][3]) / 1e6 if len(keep) > 1 else 0.0
        mv += sum(1 for b, i in moves if i >= first)
        big += sum(1 for b, i in moves if i >= first and b > 8)
    done = [x for x in lock if x is not None]
    res = {"lock_ok": len(done), "lock_n": len(lock), "lock_max": max(done) if done else None}
    if not n:
        return {**res, "n": 0, "mean": 0.0, "p1": 0.0, "p50": 0.0, "p99": 0.0, "p999": 0.0, "spread": 0.0, "miss": 0.0, "mv": 0.0, "big": 0.0, "ph_mean": 0.0, "ph_p1": 0.0, "ph_p99": 0.0, "hold": 0.0}
    w.sort()
    q = lambda v, x: v[min(len(v) - 1, int(x * len(v)))]
    mean_ph = sum(ph) / n
    ph.sort()
    return {**res, "n": n, "mean": sum(w) / n, "p1": q(w, 0.01), "p50": q(w, 0.5), "p99": q(w, 0.99), "p999": q(w, 0.999), "spread": q(w, 0.99) - q(w, 0.01), "miss": 100.0 * miss / n, "mv": mv / sec, "big": big / sec, "ph_mean": mean_ph,
            "ph_p1": q(ph, 0.01), "ph_p99": q(ph, 0.99), "hold": (q(ph, 0.99) - q(ph, 0.01)) / 2}


MHEAD = f"{'':34s} {'mean':>6s} {'p1':>6s} {'p99':>6s} {'p99.9':>6s} {'spread':>6s} {'miss %':>7s} {'mv/s':>7s} {'big/s':>6s} {'phase p1..p99':>14s} {'hold+-':>6s}"


def mline(label, r):
    return f"{label:34s} {r['mean']:6.1f} {r['p1']:6.1f} {r['p99']:6.1f} {r['p999']:6.1f} {r['spread']:6.1f} {r['miss']:7.2f} {r['mv']:7.1f} {r['big']:6.1f} {r['ph_p1']:6.1f}..{r['ph_p99']:6.1f} {r['hold']:6.1f}"


def sp_d(p, rx):
    """The set point in d units for an RX phase, by the firmware's fixed offset: the true offset of the run (p.rx_offset) may differ, as on the hardware."""
    return rx - sm.RX_OFFSET


def tooth_fit(p, seconds=40.0, seed=3, isr=True):
    """The 8 kHz sawtooth as the log shows it: the teeth between correction events (moves closer than 50 ms are one event), each tooth's first and last 4 %."""
    rows, moves = measured_run(p, seconds, seed, isr_capture=isr)
    starts, ends, last = [], [], None
    for b, i in moves:
        if last is None or i - last > 400:
            starts.append(i)
            if last is not None:
                ends.append(last)
        last = i
    floors, tops = [], []
    for e, st in zip(ends, starts[1:]):
        seg = rows[e + 10:st]
        if len(seg) > 1500:
            k = len(seg) // 25
            tops.append(sum(r[1] for r in seg[:k]) / k)
            floors.append(sum(r[1] for r in seg[-k:]) / k)
    return (sum(floors) / len(floors), sum(tops) / len(tops), len(floors), len(moves) / seconds) if floors else None


def cmd_sawtooth(a):
    print("8 kHz, stock servo, ISR capture (the logged build). Measured: floor 34.0..35.2, top 78.7..80.4, jump 44.5, four teeth of slow_8k, fitted.")
    print("Blind reading: the frame beats the usbd thread, cur = 0xFF, blind +50, then 200 - d lands on d = 75. Offset 10, thread latency 10.  Older reading: d wraps at 0, +40. Offset 34.5, and it needs 4.5 us from nowhere.")
    for label, kw in (("blind, offset 10, latency 10", {}), ("old: offset 34.5, no overhead, latency 3", {"rx_offset": 34.5, "latency": 3.0, "latency_jitter": 1.0}), ("old: offset 34.5, overhead 4.5, latency 3", {"rx_offset": 34.5, "stretch_extra": 4.5, "latency": 3.0, "latency_jitter": 1.0})):
        r = tooth_fit(Measured(hz=8000, duty=1.0, **kw))
        print(f"  {label:44s} floor {r[0]:5.1f}  top {r[1]:5.1f}  jump {r[1] - r[0]:5.1f}  teeth {r[2]}  moves/s {r[3]:.2f}")
    print("What each reading predicts at 4 kHz, coarse servo (no blind path: two SOFs between evaluations). rxlog cannot show this today, it excludes the servo:")
    for label, kw in (("blind, offset 10", {}), ("old, offset 34.5", {"rx_offset": 34.5})):
        r = measured_stats(Measured(**kw), 12.0, 4, isr_capture=True)
        print(f"  {label:44s} RX phase {r['ph_p1']:5.1f}..{r['ph_p99']:5.1f}  mean wait {r['mean']:5.1f}  p99 {r['p99']:5.1f}  miss {r['miss']:.2f} %")
    return 0


def cmd_measured(a):
    print(f"Simulation with measured parameters (Measured), not a measurement. 4 kHz, drift -18 ppm, {a.runs} runs of {a.seconds:g} s pooled, first quarter dropped. Wait from RX to collected, us. hold = half the p1..p99 width of the RX phase. big/s = moves over 8 us.\n{MHEAD}")
    p = Measured()
    print(mline("free run (servo off)", measured_stats(p, a.seconds, a.runs, sof_started=False)))
    for shift in (0, -5, -10):
        print(mline(f"coarse servo, shift {shift:+d}", measured_stats(p, a.seconds, a.runs, isr_capture=True, measure_shift=float(shift))))
    for rx in range(20, 80, 5):
        d = sp_d(p, rx)
        r = measured_stats(p, a.seconds, a.runs, sp=rx, isr_capture=True, fine_sp=d)
        print(mline(f"fine, RX {rx} (d {d}){'' if d <= sm.FINE_SP_MAX else ' over limit'}", r) + f"  locked {r['lock_ok']}/{r['lock_n']}" + (f", at worst {r['lock_max']:.1f} s" if r["lock_max"] is not None else ""))
    return 0


SENS = (("baseline: -18 ppm", {}), ("10 % of frames refresh arrival", {"ontime": 0.1}), ("no frame refreshes arrival", {"ontime": 0.0}), ("drift 0", {"drift_ppm": 0.0}), ("drift -6", {"drift_ppm": -6.0}), ("drift -30", {"drift_ppm": -30.0}), ("drift -60", {"drift_ppm": -60.0}),
        ("SLOW mouse +6", {"drift_ppm": 6.0}), ("SLOW mouse +18", {"drift_ppm": 18.0}), ("SLOW mouse +60", {"drift_ppm": 60.0}), ("jitter 1", {"arrival_jitter": 1.0}), ("jitter 6", {"arrival_jitter": 6.0}),
        ("note's curve (upper bound)", {"curve": MISS_NOTE}), ("tail x3", {"tail_scale": 3.0}), ("processing +5 us", {"proc_shift": 5.0}), ("processing +10 us", {"proc_shift": 10.0}), ("late hook 3 %", {"late_hook_p": 0.03}),
        ("old offset 34.5", {"rx_offset": 34.5}), ("offset 20", {"rx_offset": 20.0}), ("stretch overhead 4.5", {"stretch_extra": 4.5}), ("gaps: 50 % frames", {"duty": 0.5}), ("lost frames 2 %", {"loss": 0.02}), ("timer 5 ppm", {"timer_ppm": 5.0}))


def cmd_sensitivity(a):
    print(f"Simulation, not a measurement. Each row changes one parameter from `Measured`; {a.runs} runs of {a.seconds:g} s. The firmware's set point stays d {50} whatever the row does: under a wrong offset it lands elsewhere, as it would on the hardware.")
    for label, kw in SENS:
        p = replace(Measured(), **kw)
        print(f"\n{label}\n{MHEAD}")
        print(mline("free run", measured_stats(p, a.seconds, a.runs, sof_started=False)))
        print(mline("coarse servo, shift 0", measured_stats(p, a.seconds, a.runs, isr_capture=True)))
        r = measured_stats(p, a.seconds, a.runs, sp=50 + p.rx_offset, isr_capture=True, fine_sp=50)
        print(mline(f"fine, d 50 = RX {50 + p.rx_offset:g}", r) + f"  locked {r['lock_ok']}/{r['lock_n']}" + (f", at worst {r['lock_max']:.1f} s" if r["lock_max"] is not None else ""))
    return 0


def cmd_table(a):
    print("wait from radio END to the host's collect, us. All from the model, unmeasured parameters; see `params`.\nmiss % = collected later than the poll an immediate submit reaches; late % = more than 60 us behind the median; ivl p99 = report interval error against the grid; mv/s = grid moves")
    seeds = range(a.seed, a.seed + a.runs)
    for hz in (4000, 8000):
        for drift in (-20.0, -2.0, 2.0, 20.0):
            p = Params(hz=hz, drift_ppm=drift)
            print(f"\n{hz} Hz, mouse {drift:+.0f} ppm against the host (+ = slower)\n{HEAD}")
            print(line("stock" + ("" if hz == 8000 else " (no servo at this rate)"), strategy(p, "stock", a.frames, seeds)))
            for shift in (0.0, 20.0, 30.0, 40.0, 50.0):
                print(line(f"target: band +{shift:.0f} us (ISR capture)", strategy(p, "target", a.frames, seeds, shift=shift)))
            for m in (4.0, 8.0, 16.0):
                print(line(f"hold, margin {m:.0f} us", strategy(p, "hold", a.frames, seeds, margin=m)))
    return 0


def cmd_curve(a):
    print(f"{a.hz} Hz, drift {a.drift:+.0f} ppm: the trade-off\n{HEAD}")
    seeds = range(a.seed, a.seed + a.runs)
    for tail in ((0.01, 60.0), (0.05, 60.0), (0.01, 120.0)):
        p = Params(hz=a.hz, drift_ppm=a.drift, tail_p=tail[0], tail_max=tail[1])
        print(f"\ntail: {tail[0] * 100:.0f} % of frames up to +{tail[1]:.0f} us")
        for shift in range(0, 71, 10):
            print(line(f"target band +{shift} us", strategy(p, "target", a.frames, seeds, shift=float(shift))))
    return 0


def cmd_params(a):
    print("Decoded and checked against the code (sof_servo_model.py check): slot periods, slots per report, the servo's bounds, gating, hysteresis, the mouse's apply and restore.")
    print("Unmeasured placeholders in this simulation:")
    for k, v in UNMEASURED.items():
        print(f"  {k:24s} {v}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("table")
    t.add_argument("--frames", type=int, default=20000)
    t.add_argument("--runs", type=int, default=24)
    t.add_argument("--seed", type=int, default=1)
    c = sub.add_parser("curve")
    c.add_argument("--hz", type=int, default=4000)
    c.add_argument("--drift", type=float, default=2.0)
    c.add_argument("--frames", type=int, default=20000)
    c.add_argument("--runs", type=int, default=24)
    c.add_argument("--seed", type=int, default=1)
    sub.add_parser("params")
    sub.add_parser("sawtooth")
    for name in ("measured", "sensitivity"):
        m = sub.add_parser(name)
        m.add_argument("--seconds", type=float, default=8.0)
        m.add_argument("--runs", type=int, default=6)
    a = ap.parse_args(argv)
    return {"table": cmd_table, "curve": cmd_curve, "params": cmd_params, "sawtooth": cmd_sawtooth, "measured": cmd_measured, "sensitivity": cmd_sensitivity}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
