#!/usr/bin/env python3
"""feel_model.py -- what each timing mechanism does to the cursor, measured where it is seen: per display refresh.

    python3 work/feel_model.py [--seconds 20] [--seeds 4] [--json]
    python3 work/feel_model.py --one rate=4000 fps=75 lock=plock servo=fine ring=stock display=240

Written for out/analysis/state_review_20261111.md. Labels as everywhere: V code, M measured, D datasheet / devicetree, P public source, H inferred.

Why per display refresh: a game or desktop sums the reports that arrived since its last frame. What reaches the eye is that sum. A mechanism that
moves 50 us of motion between two 250 us reports is invisible if both reports land in the same frame. So every scenario is scored by the error of
the displayed displacement per frame, in microseconds of motion (velocity-free: multiply by counts/us for counts), and by its share of a frame.

The chain (one object per stage, each with the repo's numbers):
  * sensor: frames end every Tf * (1 + e); a read returns the motion up to the last frame that ended >= SP before it (SP 28 us, P: XBAB SensorLock
    article). Motion is exact (no count rounding): rounding adds +-1 count per report on top, see the note.
  * reads: plock on: locked to the frame-build slot, read = build - lead (+ lock jitter); off + xtal: a crystal grid that drifts against the
    host-locked radio grid at the mouse's 18 ppm (M); off, stock clock: FLL16M open loop, about 2000 ppm slow with a +-100 ppm 1 s wander (M, lean_lock.md
    s8/s9; D: timer130 is clocked by fll16m, open-loop accuracy 20000 ppm, nrf54h20.dtsi).
  * read -> queued: triangular 30..62 us, mean 46 (M, LAT build, direct path).
  * radio: a frame goes in the first slot whose build time (arrival - BUILD_AIR) is after it is queued; slots every 125 us (4/8 kHz, V). Arrival
    phase d after the SOF: fine servo = set point +- 0.5 us; coarse = sawtooth 79 -> 35 at 18 us/s, then +44 (M, rxlog / sof_servo.md).
    A no-ACK costs one slot for a share NOACK_LOST of the unacked frames (3.5 % unacked at 4 kHz, M; how many were really lost is U).
  * dongle: evaluation -> endpoint armed, the v9 histogram (M, 4 kHz: 93 % in 30..40 us, p99.9 ~71).
  * USB: the host takes the oldest armed report at each poll (4 kHz: every 250 us, at the microframe edge after the arrival microframe; poll
    position ~0 relative to the SOF, M v9). Ring stock: FIFO. coalesce: a new report merges into the newest queued entry when the ring holds >= 2
    (out/rx_coalesce_patch.py, V).
  * empty: a share of reads whose frame is not sent (the counts ride with the next); each one leaves a poll empty or drains a backlog.
    RXTIMELOG measured ~3 % slots without a frame at 4 kHz on 2026-10-31 (M, before xtal); the share today is U.
  * events: a link gap of G ms every `gap_every` s (M: 88 of 179 e2e windows hold one 10.5..15 ms gap): stock drops the motion of slots inside it
    (state 7 drops motion, plan/02 item 6, V), abs delivers it with the first frame after it.
  * display: frames every 1e6 / Hz at a random phase; the game reads all reports collected by the frame start.
The model says nothing about feel itself; it ranks effect sizes. Unknowns stay parameters: BUILD_AIR, NOACK_LOST, the gap's semantics.
"""
import argparse
import bisect
import json
import math
import random
from collections import deque

SP = 28.0              # sensor processing after a frame ends, us (P: XBAB)
BUILD_AIR = 50.0       # frame build + air before arrival, us (U; a constant: it only shifts phases)
NOACK = 0.035          # unacked share at 4 kHz (M)
NOACK_LOST = 0.5       # share of those whose frame really did not arrive (U)
MOUSE_PPM = 18e-6      # mouse crystal fast against the host (M)


def dongle_proc(rng):
    """Evaluation -> endpoint armed, us: the v9 histogram at 4 kHz (M)."""
    u = rng.random()
    if u < 0.93:
        return rng.uniform(30, 40)
    if u < 0.98:
        return rng.uniform(40, 50)
    if u < 0.995:
        return rng.uniform(50, 60)
    if u < 0.999:
        return rng.uniform(60, 72)
    return rng.uniform(72, 90)


def run(rate=4000, fps=50.0, err=0.0, lock="plock", lead=80.0, lock_jit=4.0, servo="fine", setpoint=30.0, ring="stock",
        display=240, gap_ms=0.0, gap_every=12.0, gap_mode="stock", noack=NOACK, empty=0.0, seconds=20.0, seed=1):
    rng = random.Random(seed)
    P = 1e6 / rate                      # poll period
    S = 125.0                           # radio slot
    per = int(round(P / S))             # slots per report (2 at 4 kHz, 1 at 8 kHz)
    T = seconds * 1e6
    tf = fps * (1 + err)
    phi_f = rng.uniform(0, tf)
    phi_r = rng.uniform(0, P)

    def arrival_phase(t):
        if servo == "fine":
            return setpoint + rng.uniform(-0.5, 0.5)
        return 79.0 - ((MOUSE_PPM * t) % 44.0)          # coarse: the stock sawtooth

    def frame_end_before(t):
        return phi_f + math.floor((t - phi_f) / tf) * tf

    # radio slots: k -> (build time, arrival time)
    def slot(k):
        a = k * S + arrival_phase(k * S)
        return a - BUILD_AIR, a

    # reads
    reads = []
    if lock == "plock":
        k = per - 1                                      # build slots aligned so the arrival microframe is the one before a poll
        while k * S < T:
            b, _ = slot(k)
            reads.append(b - lead + rng.uniform(-lock_jit, lock_jit))
            k += per
    elif lock == "xtal":
        n = 0
        while True:
            r = phi_r + n * P * (1 - MOUSE_PPM)
            if r >= T:
                break
            reads.append(r)
            n += 1
    else:                                                # stock clock: FLL16M open loop
        r, t = phi_r, 0.0
        while r < T:
            reads.append(r)
            ppm = 2000e-6 + 100e-6 * math.sin(2 * math.pi * r / 1e6)   # slow against the crystal grid (M: lean_lock.md s8)
            r += P * (1 + ppm)

    gaps = []
    if gap_ms > 0:
        t = rng.uniform(0, gap_every * 1e6)
        while t < T:
            gaps.append((t, t + gap_ms * 1000))
            t += gap_every * 1e6

    def in_gap(t):
        return any(a <= t < b for a, b in gaps)

    # reads -> reports ready at the dongle
    reports = []                                         # (ready, data_time, disp)
    last_data = None
    carry = 0.0
    last_ready = 0.0
    for r in reads:
        data = frame_end_before(r - SP)
        if last_data is None:
            last_data = data
            continue
        disp = data - last_data
        last_data = data
        q = r + rng.triangular(30, 62, 46)
        k = max(0, math.floor((q + BUILD_AIR - 125.0) / S))   # the earliest slot whose build can still be after q (d <= 125)
        while slot(k)[0] < q:
            k += 1
        if rng.random() < noack * NOACK_LOST:
            k += 1
        _, arr = slot(k)
        if in_gap(arr):
            if gap_mode == "abs":
                carry += disp
            continue
        if rng.random() < empty:                          # a slot without a frame: the stock sums carry the counts to the next one (M: ~3 % on 2026-10-31)
            carry += disp
            continue
        disp += carry
        carry = 0.0
        ready = max(arr + dongle_proc(rng), last_ready)
        last_ready = ready
        reports.append((ready, data, disp))

    # polls: at the microframe edge after the arrival microframe; one report per poll
    delivered = []                                       # (poll time, cumulative position, data time)
    pos = 0.0
    rq = deque()
    i = 0
    m = 1
    late = 0
    polls = 0
    backlog = 0
    while m * P < T:
        q = m * P
        while i < len(reports) and reports[i][0] <= q:
            rd, data, disp = reports[i]
            if ring == "coalesce" and len(rq) >= 2:
                _, _, d0 = rq[-1]
                rq[-1] = (rd, data, d0 + disp)
            else:
                rq.append(reports[i])
            i += 1
        polls += 1
        if rq:
            rd, data, disp = rq.popleft()
            pos += disp
            delivered.append((q, pos, data))
            if rq and rq[0][0] <= q:                     # a report already waiting for the next poll: a standing backlog
                backlog += 1
        else:
            late += 1
        m += 1

    # display frames
    D = 1e6 / display
    times = [d[0] for d in delivered]
    phi_d = rng.uniform(0, D)
    errs, ages = [], []
    prev = None
    j = 1
    while phi_d + j * D < T:
        t = phi_d + j * D
        idx = bisect.bisect_right(times, t) - 1
        if idx >= 0:
            p = delivered[idx][1]
            ages.append(t - delivered[idx][2])
            if prev is not None and t > 0.5e6:
                errs.append(p - prev - D)
            prev = p
        j += 1
    errs.sort(key=abs)
    n = len(errs)
    std = math.sqrt(sum(e * e for e in errs) / n)
    p99 = abs(errs[int(0.99 * (n - 1))])
    worst = abs(errs[-1])
    big = sum(1 for e in errs if abs(e) > 0.25 * D)
    ages.sort()
    return {"late_pct": 100.0 * late / polls, "backlog_pct": 100.0 * backlog / polls, "err_std_us": std, "err_std_pct": 100 * std / D, "err_p99_pct": 100 * p99 / D,
            "err_max_pct": 100 * worst / D, "big_per_s": big / (n * D / 1e6), "age_mean_us": sum(ages) / len(ages),
            "age_p99_us": ages[int(0.99 * (len(ages) - 1))]}


def avg(cfg, seeds, seconds):
    rs = [run(seconds=seconds, seed=s, **cfg) for s in range(1, seeds + 1)]
    out = {k: sum(r[k] for r in rs) / len(rs) for k in rs[0]}
    out["err_max_pct"] = max(r["err_max_pct"] for r in rs)
    return out


BASE = dict(rate=4000, fps=50.0, err=0.003, lock="plock", servo="fine", ring="stock", display=240)

SCENARIOS = [
    ("A0 reference without late frames (no lost first sends)", dict(noack=0.0)),
    ("A1 reference: 4 kHz, 20k fps (integer), plock, fine, 240 Hz", {}),
    ("A2 same, 360 Hz display", dict(display=360)),
    ("A3 same, 540 Hz display", dict(display=540)),
    ("A4 8 kHz, 16k fps (integer), 240 Hz", dict(rate=8000, fps=62.5, lead=54)),
    ("A5 1 kHz, 20k fps, 240 Hz", dict(rate=1000, lead=80)),
    ("B1 fps 13.3k (3.33 frames per read)", dict(fps=75.0)),
    ("B2 fps 16k (4 per read)", dict(fps=62.5)),
    ("B3 fps 20k, sensor clock 1 % off", dict(err=0.01)),
    ("B4 8 kHz, fps 13.3k (1.67 per read)", dict(rate=8000, fps=75.0, lead=54)),
    ("B5 8 kHz, fps 20k (2.5 per read)", dict(rate=8000, fps=50.0, lead=54)),
    ("C1 no lock, xtal (read crystal, drifts 18 ppm vs grid)", dict(lock="xtal")),
    ("C2 no lock, stock clock (FLL16M open loop)", dict(lock="stock")),
    ("C3 plock with pre-xtal re-roll (+-11 us per clear)", dict(lock_jit=11.0)),
    ("D1 coarse servo (stock sawtooth)", dict(servo="coarse")),
    ("D2 fine servo, set point 50", dict(setpoint=50.0)),
    ("D3 coarse servo + coalesce", dict(servo="coarse", ring="coalesce")),
    ("D4 fine + coalesce", dict(ring="coalesce")),
    ("D5 fine 50 + coalesce", dict(setpoint=50.0, ring="coalesce")),
    ("E1 11 ms gap every 12 s, stock (motion dropped)", dict(gap_ms=11.0)),
    ("E2 11 ms gap every 12 s, abs (delivered after)", dict(gap_ms=11.0, gap_mode="abs")),
]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--seconds", type=float, default=20.0)
    ap.add_argument("--seeds", type=int, default=4)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--one", nargs="*", help="key=value overrides of the reference, one scenario")
    a = ap.parse_args()
    if a.one is not None:
        cfg = dict(BASE)
        for kv in a.one:
            k, v = kv.split("=", 1)
            cfg[k] = type(BASE.get(k, 0.0))(v) if k in BASE and not isinstance(BASE[k], str) else (float(v) if v.replace(".", "").isdigit() else v)
        print(json.dumps(avg(cfg, a.seeds, a.seconds), indent=1))
        return
    rows = []
    for name, over in SCENARIOS:
        cfg = dict(BASE, **over)
        rows.append((name, avg(cfg, a.seeds, a.seconds)))
    if a.json:
        print(json.dumps(rows, indent=1))
        return
    print(f"{'scenario':58s} {'late%':>6} {'bklg%':>6} {'err std':>8} {'std %':>6} {'p99 %':>6} {'max %':>6} {'>25%/s':>7} {'age':>5} {'age99':>6}")
    for name, r in rows:
        print(f"{name:58s} {r['late_pct']:6.2f} {r['backlog_pct']:6.1f} {r['err_std_us']:7.1f}u {r['err_std_pct']:6.2f} {r['err_p99_pct']:6.1f} {r['err_max_pct']:6.1f} "
              f"{r['big_per_s']:7.3f} {r['age_mean_us']:5.0f} {r['age_p99_us']:6.0f}")


if __name__ == "__main__":
    main()
