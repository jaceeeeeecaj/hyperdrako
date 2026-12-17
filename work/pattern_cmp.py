#!/usr/bin/env python3
"""pattern_cmp.py LABEL [--seconds 6 --settle 2 --only P1,P3] -- a quick comprehensive run on the servo rig, any build (no tracing needed):
for each motion pattern, the Teensy's ground truth at the sensor (the data's age at each read: MOTION / NCS, work/teensy_edges.py) and the
host's report stream (evdev, KO-ONE nodes grabbed): report intervals, and how evenly the counts arrive (the counts per report vary when the
sensor's frames beat against the reads). Appends one row per pattern to out/rig/pattern_cmp.jsonl; prints a table.

    python3 work/pattern_cmp.py acq_v8          (mouse in link mode; QC_NODE=receiver is set here)"""
import argparse, json, os, select, statistics as st, struct, sys, threading, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "out")]
os.environ.setdefault("QC_NODE", "receiver")

PATTERNS = [   # (name, servo loop: FROM TO LEG_MS PAUSE_MS)
    ("P1 fast wide", "loop 30 150 150 0"),
    ("P2 medium", "loop 30 150 400 0"),
    ("P3 slow", "loop 30 150 1500 0"),
    ("P4 crawl", "loop 70 110 4000 0"),
    ("P5 small flicks", "loop 85 95 50 0"),
    ("P6 flick + stop", "loop 40 140 150 150"),
    ("P7 stop-go", "loop 50 130 250 600"),
    ("P8 micro adjust", "loop 88 92 300 100"),
    ("P9 medium + short stop", "loop 30 150 600 30"),
]


def host_capture(seconds, out, fd):
    """(t, dx, dy) per report (one SYN_REPORT)"""
    import quick_cmp as qc
    rows = []; dx = dy = 0; t_end = time.time() + seconds
    qc.drain(fd)
    while time.time() < t_end:
        if not select.select([fd], [], [], 0.2)[0]: continue
        try: b = os.read(fd, 24 * 512)
        except BlockingIOError: continue
        for k in range(0, len(b), 24):
            sec, us, ty, code, val = struct.unpack("llHHi", b[k:k + 24])
            if ty == 2 and code == 0: dx += val
            elif ty == 2 and code == 1: dy += val
            elif ty == 0 and code == 0 and (dx or dy): rows.append((sec + us / 1e6, dx, dy)); dx = dy = 0
    out["rows"] = rows


def host_stats(rows):
    iv = [(b[0] - a[0]) * 1e6 for a, b in zip(rows, rows[1:])]
    run = [x for x in iv if x < 2000]                      # (within motion; stops and turnarounds out)
    run.sort()
    # count evenness: consecutive reports at the poll interval in steady motion -- |c_i - c_i-1| / mean(c), c = |dx| + |dy|
    jit = []; nom = run[len(run) // 2] if run else 0
    for a, b, i in zip(rows, rows[1:], iv):
        if 0.7 * nom <= i <= 1.3 * nom:                    # (consecutive reports at the usual interval: steady motion)
            ca, cb = abs(a[1]) + abs(a[2]), abs(b[1]) + abs(b[2])
            if ca + cb >= 4: jit.append(abs(cb - ca) / ((ca + cb) / 2))
    tot = sum(abs(r[1]) + abs(r[2]) for r in rows)
    q = lambda v, f: round(v[min(len(v) - 1, int(f * len(v)))], 3) if v else None
    js = sorted(jit); tj = sorted(abs(x - nom) for x in run)   # (timing jitter: each interval's distance from the usual one)
    return dict(reports=len(rows), counts=tot, int_mean=round(st.mean(run), 1) if run else None, int_p50=q(run, 0.5), int_p90=q(run, 0.9),
                int_p99=q(run, 0.99), int_max=round(max(iv), 1) if iv else None,
                tj_mean=round(st.mean(tj), 1) if tj else None, tj_p50=q(tj, 0.5), tj_p90=q(tj, 0.9), tj_p99=q(tj, 0.99),
                jit_mean=round(st.mean(js), 3) if js else None, jit_p50=q(js, 0.5), jit_p90=q(js, 0.9), jit_p99=q(js, 0.99), jit_n=len(js)), \
        dict(intervals=[round(x, 1) for x in run], jitter=[round(x, 3) for x in js])


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__); ap.add_argument("label"); ap.add_argument("--seconds", type=float, default=6)
    ap.add_argument("--settle", type=float, default=2); ap.add_argument("--only", default="")
    ap.add_argument("--ft", type=float, default=None, help="the frame period, us (default: fitted over 55..110 us; give it for 125 us frames)"); a = ap.parse_args(argv)
    import serial, termios, quick_cmp as qc, teensy_edges as te
    from spilog import find_port
    t = serial.Serial(find_port("16c0"), 115200, timeout=0.3); t.write(b"\r"); time.sleep(0.2); t.read(65536)
    sv = serial.Serial(find_port("2341"), 115200, timeout=0.3); at = termios.tcgetattr(sv.fd); at[2] &= ~termios.HUPCL; termios.tcsetattr(sv.fd, termios.TCSANOW, at)
    time.sleep(0.2); sv.read(4096)
    def servo(c):                                          # (its output drained each time: unread, it stalls the Arduino -- plan/75)
        sv.reset_input_buffer(); sv.write(b"x\r"); sv.flush(); time.sleep(0.05); sv.write((c + "\r").encode()); sv.flush()
    pats = [p for p in PATTERNS if not a.only or p[0].split()[0] in a.only.split(",")]
    fd = qc.grab_node(); res = []; rawall = {}
    try:
        for name, cmd in pats:
            servo(cmd); t_set = time.time() + a.settle
            while time.time() < t_set: qc.drain(fd); time.sleep(0.05)
            host = {}; th = threading.Thread(target=host_capture, args=(a.seconds, host, fd)); th.start()
            caps, t0 = [], time.time()
            while time.time() - t0 < a.seconds - 0.5:
                sv.reset_input_buffer(); caps.append(te.capture(t))
            th.join(); servo("off"); time.sleep(0.3); qc.drain(fd)
            ft = a.ft or te.frame_period(caps); ages, _, _ = te.analyse(caps, ft, split=True); ages.sort(); n = len(ages)
            q = lambda f: round(ages[min(n - 1, int(f * n))], 1) if n else None
            row = dict(label=a.label, pattern=name, servo=cmd, t=time.time(), frame_us=ft, reads=n,
                       age_mean=round(st.mean(ages), 1) if n else None, age_p50=q(0.5), age_p90=q(0.9), age_p99=q(0.99),
                       age_sd=round(st.pstdev(ages), 1) if n else None, age_spread=round(q(0.99) - q(0.01), 1) if n else None)
            hs, raw = host_stats(host["rows"]); row.update(hs)
            res.append(row); rawall[name] = dict(ages=[round(x, 2) for x in ages], **raw); print(json.dumps(row), flush=True)
    finally:
        servo("off"); time.sleep(0.3); qc.drain(fd); os.close(fd); sv.close(); t.close()
    open(os.path.join(os.path.dirname(HERE), "out", "rig", "pattern_cmp.jsonl"), "a").write("".join(json.dumps(x) + "\n" for x in res))
    json.dump(rawall, open(os.path.join(os.path.dirname(HERE), "out", "rig", f"pattern_raw_{a.label}.json"), "w"))   # (the distributions)
    print(f"\n{a.label}:")
    for r in res:
        print(f"  {r['pattern']:24s} frame {r['frame_us'] or 0:6.2f} | age mean/p50/p90/p99 {r['age_mean']}/{r['age_p50']}/{r['age_p90']}/{r['age_p99']} sd {r['age_sd']} "
              f"p1-p99 {r['age_spread']} | reports {r['reports']} interval mean/p50/p90/p99 {r['int_mean']}/{r['int_p50']}/{r['int_p90']}/{r['int_p99']} "
              f"timing jitter mean/p50/p90/p99 {r['tj_mean']}/{r['tj_p50']}/{r['tj_p90']}/{r['tj_p99']} | count jitter mean/p50/p90/p99 "
              f"{r['jit_mean']}/{r['jit_p50']}/{r['jit_p90']}/{r['jit_p99']} (n {r['jit_n']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
