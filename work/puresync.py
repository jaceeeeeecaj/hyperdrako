#!/usr/bin/env python3
"""puresync.py -- plan/68: the PureSync-style frame sync (KO1_MOUSE_PURESYNC=1 builds). One sensor register is written at a set time after
the read, in the read chain's slot; if the write restarts the sensor's frame, the frames end at a fixed time before the next read. While on,
the frame lock hands off (P stays as it is).

    python3 work/puresync.py reg BANK REG VAL        the register written (default bank 0, 0x40 = 0x83); also switches it off
    python3 work/puresync.py on EVERY OFFSET_US      every EVERY reads, OFFSET_US after the read (the write's start)
    python3 work/puresync.py val2 V                  a second value written right after the first (0: none; 'reg' clears it)
    python3 work/puresync.py off
Reply: writes made / late / refused (low bytes of the counters).
"""
import argparse, os, sys
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "out")]


def z(link, target, sub, a=0, b=0, c=0):
    import ko1_cfg as kc, time
    for _ in range(8):
        r = link.xfer(kc.pkt(target, 13, 1, 0x96, 1, 0x5A, sub, a, b, c), rounds=4, poll=30)
        if r[3] == 16 and r[6] == 0x5A:
            if r[7] == 0xEE: raise SystemExit("this build has no 'Z' op")
            if not r[7]: raise SystemExit("not done (a build without PureSync answers 0: KO1_MOUSE_PURESYNC=1)")
            return dict(writes=r[9], late=r[10], refused=r[11])
        time.sleep(0.05)
    raise SystemExit("no answer to 'Z'")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("reg", "on", "off", "val2")); ap.add_argument("args", nargs="*", type=lambda x: int(x, 0))
    ap.add_argument("--via", default="wired"); a = ap.parse_args()
    import mouse_trace as mt
    link, target = mt.link_for(a.via)
    if a.cmd == "reg": print(z(link, target, 5, *a.args[:3]))
    elif a.cmd == "val2": print(z(link, target, 7, a.args[0]))
    elif a.cmd == "on": print(z(link, target, 6, a.args[0], a.args[1]))
    else: print(z(link, target, 6, 0, 0))


if __name__ == "__main__":
    main()
