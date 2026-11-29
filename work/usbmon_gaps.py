#!/usr/bin/env python3
"""usbmon_gaps.py -- the PC's side of the mouse's interrupt endpoint, from the kernel's usbmon: how fast the host driver resubmits the URB
after each report, and where reports wait (plan/31, 2026-11-29: at a slip the dongle had the report in the endpoint, not NAKing, and two of
the host's polls did not take it; the host polls an interrupt endpoint only while a URB is queued for it).

    sudo modprobe usbmon
    sudo python3 work/usbmon_gaps.py [--seconds 10] [--ep 1]

Prints, for the receiver's mouse endpoint (interrupt IN): reports completed; the completion -> resubmission delay (C -> S: while it is
longer than a microframe, nothing can be polled); the intervals between completions; and the longest resubmission delays with what
followed. usbmon timestamps are the kernel's, in us.
"""
import argparse
import glob
import os
import sys
import time


def find_dev(name="KO-ONE 8K RECEIVER"):
    for d in glob.glob("/sys/bus/usb/devices/*"):
        try:
            if name in open(os.path.join(d, "product")).read():
                return int(open(os.path.join(d, "busnum")).read()), int(open(os.path.join(d, "devnum")).read())
        except OSError:
            continue
    raise SystemExit(f"no USB device with '{name}' in its product name")


def q(xs):
    if not xs: return "n 0"
    s = sorted(xs); n = len(s); p = lambda f: s[min(n - 1, int(f * n))]
    return f"n {n:6d}  min {s[0]:7.1f}  med {p(.5):7.1f}  p90 {p(.9):7.1f}  p99 {p(.99):7.1f}  p99.9 {p(.999):7.1f}  max {s[-1]:7.1f} us"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seconds", type=float, default=10); ap.add_argument("--ep", type=int, default=1)
    a = ap.parse_args(argv)
    bus, dev = find_dev()
    path = f"/sys/kernel/debug/usb/usbmon/{bus}u"
    if not os.path.exists(path):
        raise SystemExit(f"{path} missing: sudo modprobe usbmon (and debugfs mounted at /sys/kernel/debug)")
    tag = f"Ii:{bus}:{dev:03d}:{a.ep}"
    print(f"reading {path} for {a.seconds:.0f} s, endpoint {tag}: move the mouse in steady circles")
    ev = []
    t_end = time.monotonic() + a.seconds
    with open(path) as f:
        while time.monotonic() < t_end:
            line = f.readline()
            if not line: continue
            p = line.split()
            if len(p) > 3 and p[3] == tag and p[2] in ("C", "S"):
                ev.append((int(p[1]), p[2]))
    # (usbmon's timestamp is 32-bit us: unwrap)
    out, base, last = [], 0, None
    for t, k in ev:
        if last is not None and t < last - (1 << 31): base += 1 << 32
        last = t; out.append((t + base, k))
    comp = [t for t, k in out if k == "C"]
    c2s, waits = [], []
    for (t, k), (t2, k2) in zip(out, out[1:]):
        if k == "C" and k2 == "S": c2s.append(t2 - t); waits.append((t2 - t, t))
    iv = [b - a_ for a_, b in zip(comp, comp[1:])]
    print(f"reports completed: {len(comp)} ({len(comp) / a.seconds:.0f}/s)")
    print(f"  completion -> resubmission (C -> S)   {q(c2s)}")
    print(f"  between completions                   {q(iv)}")
    for lim in (100, 125, 250):
        print(f"  resubmissions later than {lim:3d} us: {sum(1 for x in c2s if x > lim)} ({100 * sum(1 for x in c2s if x > lim) / max(1, len(c2s)):.2f} %)")
    worst = sorted(waits, reverse=True)[:8]
    if worst and comp:
        print("  the longest C -> S, and the interval to the next completion:")
        for d, t in worst:
            nxt = next((c for c in comp if c > t), None)
            print(f"    at {(t - comp[0]) / 1e6:8.3f} s: resubmitted after {d} us, the next report {nxt - t if nxt else '?'} us after")
    return 0


if __name__ == "__main__":
    sys.exit(main())
