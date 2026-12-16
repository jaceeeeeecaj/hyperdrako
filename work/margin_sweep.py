#!/usr/bin/env python3
"""margin_sweep.py -- plan/71 s2: the frame lock's margin swept on one boot, arms interleaved. The margin is the gap the lock leaves between
the frame's data being ready and the read (target = frame - margin, set live by 'Q' [9] in us after the read: no reflash). Per power-on boot
(Teensy ctrlreset + the link to radio): R rounds of the arms in shuffled order; each arm: the target set, the servo on (input grabbed), a
settle, then Teensy captures (the data's age at each read, work/teensy_edges.py). Ages pooled per arm: mean, p50, p90, p99, max, and the share
> 75 us (a frame slip: the read missed the newest frame). The build's target is put back at the end.

    python3 work/margin_sweep.py [--margins 18,15,12,10,8] [--boots 3 --rounds 3 --seconds 3] [--json out/rig/margin_sweep.json]"""
import argparse, json, os, random, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE); sys.path[:0] = [HERE, ROOT, os.path.join(ROOT, "out")]
os.environ.setdefault("QC_NODE", "receiver")


def pct(a, q): return a[min(len(a) - 1, int(q * len(a)))]


def main():
    ap = argparse.ArgumentParser(description=__doc__); ap.add_argument("--margins", default="18,15,12,10,8")
    ap.add_argument("--boots", type=int, default=3); ap.add_argument("--rounds", type=int, default=3); ap.add_argument("--seconds", type=float, default=3)
    ap.add_argument("--settle", type=float, default=0.6); ap.add_argument("--json", default=os.path.join(ROOT, "out", "rig", "margin_sweep.json"))
    a = ap.parse_args()
    import quick_cmp as qc, teensy_edges as te, flock_diag as fd, flock, mouse_trace as mt, serial
    from spilog import find_port
    ms = [float(x) for x in a.margins.split(",")]
    ft = 1e6 / 4000 / 3                                    # (83.33 us: 3 frames a 250 us read)
    ages = {m: [] for m in ms}; per = []; longs = []; raw = {}
    for b in range(a.boots):
        t = fd.Teensy(); t.cmd("ctrlreset yes", tmo=30); t.s.close(); time.sleep(8)
        for _ in range(2): subprocess.run([sys.executable, os.path.join(HERE, "ko1_dbg.py"), "--via", "wired", "link", "wireless"], capture_output=True, timeout=30); time.sleep(3)
        time.sleep(4)
        for r in range(a.rounds):
            order = ms[:]; random.shuffle(order)
            for m in order:
                link, tg = mt.link_for("wired"); flock.q(link, tg, 2, round(ft - m)); time.sleep(0.05); st = flock.q(link, tg, 2); link = None   # (the reply carries the target in use: read it back)
                ts = serial.Serial(find_port("16c0"), 115200, timeout=0.3); ts.write(b"\r"); time.sleep(0.2); ts.read(65536)
                fdn = qc.grab_node(); caps = []
                try:
                    qc.servo("loop 30 150 300 0"); time.sleep(a.settle)
                    t0 = time.time()
                    while time.time() - t0 < a.seconds: caps.append(te.capture(ts))
                finally:
                    qc.servo(None); time.sleep(0.3); qc.drain(fdn); os.close(fdn); ts.close()
                fr = te.frame_period(caps)
                if fr > 88:                                # (the sensor's long-frame state (plan/71 s1): counted, kept out of the arm's ages; a soft
                    longs.append(dict(boot=b, round=r, margin=m, frame=fr)); print(f"  LONG frame {fr:.2f} us at margin {m}: soft reset", flush=True)
                    for mode in ("auto", "wireless"): subprocess.run([sys.executable, os.path.join(HERE, "ko1_dbg.py"), "--via", "wired", "link", mode], capture_output=True, timeout=30); time.sleep(4)
                    time.sleep(3); continue                #  reset restores it)
                ag, _, _ = te.analyse(caps, fr); ag.sort()
                ages[m] += ag; raw.setdefault(str(m), []).append([round(x, 2) for x in ag])
                row = dict(boot=b, round=r, margin=m, target_us=st["target_us"], frame=fr, n=len(ag),
                           mean=round(sum(ag) / len(ag), 2) if ag else None, p90=round(pct(ag, .9), 1) if ag else None, max=round(ag[-1], 1) if ag else None)
                per.append(row); print(row, flush=True)
    link, tg = mt.link_for("wired"); flock.q(link, tg, 2, round(ft - 18))   # (fl_target: the build's margin back; a power cycle clears it anyway)
    print("\nmargin  n      mean   p50   p90   p99   max   >75us")
    summ = {}
    for m in ms:
        g = sorted(ages[m]); n = len(g)
        if not n: continue
        s = dict(n=n, mean=round(sum(g) / n, 2), p50=round(pct(g, .5), 1), p90=round(pct(g, .9), 1), p99=round(pct(g, .99), 1), max=round(g[-1], 1),
                 slip=round(sum(1 for x in g if x > 75) / n * 100, 2)); summ[m] = s
        print(f"{m:5.0f}  {n:5d}  {s['mean']:6.2f} {s['p50']:5.1f} {s['p90']:5.1f} {s['p99']:5.1f} {s['max']:5.1f}  {s['slip']:5.2f} %")
    print(f"long-frame catches: {len(longs)} {longs}")
    json.dump(dict(per=per, summary=summ, longs=longs, raw=raw, t=time.time()), open(a.json, "w"), indent=1)


if __name__ == "__main__":
    main()
