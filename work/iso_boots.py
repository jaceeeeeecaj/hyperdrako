#!/usr/bin/env python3
"""iso_boots.py -- the long-frame state's isolation: power-on boots of the flashed build, each 6 s still then two bursts (the Teensy's frame);
P read back after (lab read, 7:0x42).   python3 work/iso_boots.py [--boots 10 --bursts 2]"""
import argparse, os, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "out")]
import flock_diag as fd, sensor_lab as sl
from state_regs import burst


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--boots", type=int, default=10); ap.add_argument("--bursts", type=int, default=2); a = ap.parse_args()
    t = fd.Teensy()
    import mouse_trace as mt
    for b in range(a.boots):
        t.cmd("ctrlreset yes", tmo=30); time.sleep(8)
        for _ in range(2): subprocess.run(["python3", os.path.join(HERE, "ko1_dbg.py"), "--via", "wired", "link", "wireless"], capture_output=True, timeout=30); time.sleep(3)
        time.sleep(4)
        r = [burst(f"iso{b}{chr(97 + k)}") for k in range(a.bursts)]
        link, target = mt.link_for("wired")
        print(f"boot {b}: {' | '.join(r)} | P {sl.z(link, target, 3, 7, 0x42).get('value')}", flush=True)


if __name__ == "__main__":
    main()
