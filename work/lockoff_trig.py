#!/usr/bin/env python3
"""lockoff_trig.py -- does switching the lock off (fl_on 0 over SWD: P back to the build's) put the sensor into the long-frame state?
Power-on boots: a locked burst, the switch, two bursts.   python3 work/lockoff_trig.py ELF [--boots 3]"""
import argparse, os, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "out")]
import flock_diag as fd
from state_regs import burst


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("elf"); ap.add_argument("--boots", type=int, default=3); a = ap.parse_args()
    fd.VARS = ("fl_on",); Y = fd.syms(a.elf); t = fd.Teensy()
    for b in range(a.boots):
        t.cmd("ctrlreset yes", tmo=30); time.sleep(8)
        for _ in range(2): subprocess.run(["python3", os.path.join(HERE, "ko1_dbg.py"), "--via", "wired", "link", "wireless"], capture_output=True, timeout=30); time.sleep(3)
        time.sleep(4)
        x = burst(f"lo{b}")
        ad = Y["fl_on"][0]; w0 = t.words(ad & ~3, 1)[0]; sh = 8 * (ad & 3)
        t.cmd(f"poke {ad & ~3:#x} {w0 & ~(0xFF << sh):#x}", tmo=10); time.sleep(1)
        y, z = burst(f"lo{b}o1"), burst(f"lo{b}o2")
        print(f"boot {b}: on {x} | off {y} | off {z}", flush=True)


if __name__ == "__main__":
    main()
