#!/usr/bin/env python3
"""report_counts.py -- how evenly the counts arrive at the host under constant synthetic motion (plan/37): the receiver's raw mouse reports
(hidraw) while the mouse sends the octagon (2 counts a read): per report |dx| + |dy|, the share of empty and doubled reports, the intervals.

    sudo python3 work/report_counts.py [--seconds 8] [--amp 2]       (the mouse on its cable in link mode; a source build with synthetic motion)"""
import argparse, collections, glob, os, select, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, ROOT, os.path.join(ROOT, "out")]


def receiver_mouse_node():
    for d in sorted(glob.glob("/sys/class/hidraw/hidraw*")):
        try:
            ue = open(os.path.join(d, "device", "uevent")).read(); desc = open(os.path.join(d, "device", "report_descriptor"), "rb").read()
        except OSError: continue
        if "RECEIVER" in ue.upper() and b"\x05\x01\x09\x02" in desc: return "/dev/" + os.path.basename(d)
    sys.exit("no receiver mouse interface")


def measure(seconds, amp):
    import e2e_age as ea, mouse_trace as mt
    link, target = mt.link_for("wired")
    fd = os.open(receiver_mouse_node(), os.O_RDONLY | os.O_NONBLOCK)
    ea.synth(link, target, amp, seconds + 2, 0); time.sleep(0.5)
    while True:                                            # (drain)
        try: os.read(fd, 64)
        except BlockingIOError: break
    cnt, ts, t0 = [], [], time.monotonic()
    while time.monotonic() - t0 < seconds:
        r, _, _ = select.select([fd], [], [], 0.1)
        if not r: continue
        try: d = os.read(fd, 64)
        except BlockingIOError: continue
        ts.append(time.monotonic()); dx = int.from_bytes(d[2:4], "little", signed=True); dy = int.from_bytes(d[4:6], "little", signed=True)
        cnt.append(abs(dx) + abs(dy))
    ea.synth(link, target, 0, 0, 0); os.close(fd)
    return cnt, ts


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--seconds", type=float, default=8); ap.add_argument("--amp", type=int, default=2)
    a = ap.parse_args()
    cnt, ts = measure(a.seconds, a.amp)
    h = collections.Counter(cnt); n = len(cnt)
    iv = sorted((b - c) * 1e6 for c, b in zip(ts, ts[1:]))
    print(f"{n} reports in {a.seconds:g} s ({n / a.seconds:.0f}/s); counts per report: " + ", ".join(f"{k}: {v} ({100 * v / n:.2f} %)" for k, v in sorted(h.items())))
    odd = sum(v for k, v in h.items() if k not in (a.amp, 2 * a.amp))      # (the octagon: amp on the axes, 2 amp on the diagonals; anything else: reads in the wrong report)
    print(f"  odd reports (empty, doubled, split): {odd} ({100 * odd / n:.3f} %);  host-side interval p50 {iv[len(iv) // 2]:.0f} us, p99 {iv[int(.99 * len(iv))]:.0f}")


if __name__ == "__main__":
    main()
