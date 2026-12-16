#!/usr/bin/env python3
"""lf_trigger.py -- plan/71 s1: put the sensor into the long-frame state on demand. The servo runs (input grabbed); the lock's target jumps
between two values ('Q' [9], us after the read) every --every s, so the lock changes P near frame edges while it re-places the phase (the
margin sweep's arm switches caught it once, 2026-12-16). Every --check jumps the frame is measured from MOTION (Teensy); stops on > 88 us.
The build's target is put back.      python3 work/lf_trigger.py [--a 65 --b 77 --every 0.4 --check 5 --max 300]"""
import argparse, os, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "out")]
os.environ.setdefault("QC_NODE", "receiver")


def main():
    ap = argparse.ArgumentParser(description=__doc__); ap.add_argument("--a", type=int, default=65); ap.add_argument("--b", type=int, default=77)
    ap.add_argument("--every", type=float, default=0.4); ap.add_argument("--check", type=int, default=5); ap.add_argument("--max", type=int, default=300)
    a = ap.parse_args()
    import quick_cmp as qc, teensy_edges as te, flock, mouse_trace as mt, serial
    from spilog import find_port
    link, tg = mt.link_for("wired")
    ts = serial.Serial(find_port("16c0"), 115200, timeout=0.3); ts.write(b"\r"); time.sleep(0.2); ts.read(65536)
    fd = qc.grab_node(); found = None
    try:
        qc.servo("loop 30 150 300 0"); time.sleep(0.5)
        for k in range(a.max):
            flock.q(link, tg, 2, a.a if k % 2 else a.b); time.sleep(a.every)
            if k % a.check == a.check - 1:
                f = te.frame_period([te.capture(ts), te.capture(ts)])
                print(f"jump {k + 1}: frame {f:.2f} us", flush=True)
                if f > 88: found = k + 1; break
    finally:
        qc.servo(None); time.sleep(0.3); qc.drain(fd); os.close(fd); ts.close()
        flock.q(link, tg, 2, 65)
    print(f"long-frame state after {found} jumps" if found else f"not triggered in {a.max} jumps", flush=True)
    sys.exit(0 if found else 1)


if __name__ == "__main__":
    main()
