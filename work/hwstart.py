#!/usr/bin/env python3
"""hwstart.py -- the hardware read start's switch and counters (plan/63; KO1_MOUSE_HWSTART=1 builds; the debug channel's 'H', 0x48).

    python3 work/hwstart.py [on|off|status|init] [--via auto|wired|receiver]

init: plan/65's one-time grant check (~3 s after boot): its status and the IronSide version word it saw.

Off at every boot. Prints: on, the state (0 off, 1 armed, 2 a disarm waiting for a running burst), arms (from off), re-arms (each SPI end),
bursts the compare started, late starts (armed after the compare: started by the read interrupt), low bits only.
"""
import argparse, os, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "out")]


def hs(link, target, v):
    import ko1_cfg as kc
    for _ in range(8):
        r = link.xfer(kc.pkt(target, 13, 1, 0x96, 1, 0x48, v), rounds=4, poll=30)
        if r[3] == 16 and r[6] == 0x48:
            b = bytes(r)
            return dict(on=b[7], state=b[8], arms=b[9] | b[10] << 8, rearms=b[11] | b[12] << 8, hw_bursts=b[13] | b[14] << 8, late=b[15])
        if r[3] == 16 and r[6] != 0x48:
            raise SystemExit(f"unexpected reply {bytes(r[:20]).hex()} (a build without KO1_MOUSE_HWSTART does not answer 'H')")
        time.sleep(0.05)
    raise SystemExit("no answer to 'H' (a build without KO1_MOUSE_HWSTART does not have it)")


INIT = {0: "not run yet", 1: "grant live (the hardware start may arm)", 2: "written, resetting", 3: "another IronSide: nothing written",
        4: "UICR's PERIPHCONF elsewhere: nothing written", 5: "the vendor table differs: nothing written", 6: "the slot not empty: nothing written",
        7: "the write failed (erased again)", 8: "entry in the table but not live", 9: "not live (build without the write)"}


def init_status(link, target):
    import ko1_cfg as kc
    for _ in range(8):
        r = link.xfer(kc.pkt(target, 13, 1, 0x96, 1, 0x48, 3), rounds=4, poll=30)
        if r[3] == 16 and r[6] == 0x48:
            b = bytes(r); v = int.from_bytes(b[8:12], "little")
            return dict(init=b[7], meaning=INIT.get(b[7], "?"), ironside=f"{v >> 24}.{v >> 16 & 255}.{v >> 8 & 255}+{v & 255}" if v else "-")
        time.sleep(0.05)
    raise SystemExit("no answer to 'H'")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", nargs="?", default="status", choices=("on", "off", "status", "init")); ap.add_argument("--via", default="auto")
    a = ap.parse_args(argv)
    import mouse_trace as mt
    link, target = mt.link_for(a.via)
    print(init_status(link, target) if a.cmd == "init" else hs(link, target, {"on": 1, "off": 0, "status": 2}[a.cmd]))


if __name__ == "__main__":
    main()
