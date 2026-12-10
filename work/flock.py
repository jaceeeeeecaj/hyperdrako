#!/usr/bin/env python3
"""flock.py -- the frame lock prototype's switch and status (plan/57; KO1_MOUSE_FLOCK=1 builds; the debug channel's 'Q').

    python3 work/flock.py [on|off|status] [--target US] [--via wired|receiver]
"""
import argparse, os, struct, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "out")]


def q(link, target, on, tgt_us=0):
    import ko1_cfg as kc
    for _ in range(8):
        r = link.xfer(kc.pkt(target, 13, 1, 0x96, 1, 0x51, on, tgt_us), rounds=4, poll=30)
        if r[3] == 16 and r[6] == 0x51:
            if r[7] == 0xEE: raise SystemExit("this build has no frame lock (KO1_MOUSE_FLOCK=1)")
            b = bytes(r)
            return dict(on=b[7], P=b[8], target_us=(b[9] | b[10] << 8) / 16, edges=struct.unpack_from("<I", b, 11)[0],
                        steers=struct.unpack_from("<I", b, 15)[0], last_error_us=struct.unpack_from("<h", b, 19)[0] / 16)
        time.sleep(0.05)
    raise SystemExit("no answer to 'Q'")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", nargs="?", default="status", choices=("on", "off", "status")); ap.add_argument("--target", type=int, default=0); ap.add_argument("--via", default="wired")
    a = ap.parse_args(argv)
    import mouse_trace as mt
    link, target = mt.link_for(a.via)
    print(q(link, target, {"on": 1, "off": 0, "status": 2}[a.cmd], a.target))


if __name__ == "__main__":
    main()
