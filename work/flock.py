#!/usr/bin/env python3
"""flock.py -- the frame lock prototype's switch and status (plan/57; KO1_MOUSE_FLOCK=1 builds; the debug channel's 'Q').

    python3 work/flock.py [on|off|status] [--target US] [--via wired|receiver]
"""
import argparse, os, struct, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "out")]


def q(link, target, on, tgt_us=0, mode=None, nf=0, rate=None):
    import ko1_cfg as kc
    for _ in range(8):
        r = link.xfer(kc.pkt(target, 13, 1, 0x96, 1, 0x51, on, tgt_us, 0 if mode is None else mode + 1, nf, 0 if rate is None else (max(-127, min(127, round(rate * 128))) & 0xFF) or 1), rounds=4, poll=30)
        if r[3] == 16 and r[6] == 0x51:
            if r[7] == 0xEE: raise SystemExit("this build has no frame lock (KO1_MOUSE_FLOCK=1)")
            b = bytes(r)
            return dict(on=b[7], P=b[8], target_us=(b[9] | b[10] << 8) / 16, edges=struct.unpack_from("<I", b, 11)[0],
                        steers=struct.unpack_from("<I", b, 15)[0], last_error_us=struct.unpack_from("<h", b, 19)[0] / 16, mode=b[21] & 15, frames_per_read=b[21] >> 4)
        time.sleep(0.05)
    raise SystemExit("no answer to 'Q'")


def guard(link, target, lo=None, hi=0, every=0, off=8):
    """the write guard (plan/61 s11, 'A'): lo / hi us around the frame edge (None: only ask; 0 / 0: off), every: 1 all writes / 0 shortening
    only, off: the 0x42 write's offset in us -> dict(lo, hi, every, off, deferred, checked)"""
    import ko1_cfg as kc
    for _ in range(8):
        r = link.xfer(kc.pkt(target, 13, 1, 0x96, 1, 0x41, lo or 0, hi, every, off, 0 if lo is None else 1), rounds=4, poll=30)
        if r[3] == 16 and r[6] == 0x41:
            b = bytes(r)
            return dict(lo=b[7], hi=b[8], every=b[9], off=b[10], deferred=struct.unpack_from("<I", b, 11)[0], checked=struct.unpack_from("<I", b, 15)[0], mfar=b[19])
        time.sleep(0.05)
    raise SystemExit("no answer to 'A' (a build without the write guard?)")


def far_cap(link, target, cap):
    """the far step's cap (1..4, 0 = the build's 4; plan/61 s11, 'A' [12] = 2)"""
    import ko1_cfg as kc
    for _ in range(8):
        r = link.xfer(kc.pkt(target, 13, 1, 0x96, 1, 0x41, cap, 0, 0, 0, 2), rounds=4, poll=30)
        if r[3] == 16 and r[6] == 0x41: return bytes(r)[19]
        time.sleep(0.05)
    raise SystemExit("no answer to 'A'")


def rate_clamp(link, target, margin):
    """the learned rate kept within margin / 64 step of the nominal (plan/61 s12, 'A' [12] = 3; 0 off) -> the margin now"""
    import ko1_cfg as kc
    for _ in range(8):
        r = link.xfer(kc.pkt(target, 13, 1, 0x96, 1, 0x41, margin, 0, 0, 0, 3), rounds=4, poll=30)
        if r[3] == 16 and r[6] == 0x41: return bytes(r)[20]
        time.sleep(0.05)
    raise SystemExit("no answer to 'A'")


def vec_capture(link, target, on):
    """MOTION's time from on_vec's capture at the interrupt's entry (1) or fl_edge's own (0) (plan/61 s12, 'A' [12] = 4) -> the state"""
    import ko1_cfg as kc
    for _ in range(8):
        r = link.xfer(kc.pkt(target, 13, 1, 0x96, 1, 0x41, int(on), 0, 0, 0, 4), rounds=4, poll=30)
        if r[3] == 16 and r[6] == 0x41: return bytes(r)[21]
        time.sleep(0.05)
    raise SystemExit("no answer to 'A'")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", nargs="?", default="status", choices=("on", "off", "status")); ap.add_argument("--target", type=int, default=0); ap.add_argument("--via", default="wired")
    ap.add_argument("--mode", type=int, choices=range(255), help="v3: bit 7 decoy writes (P rewritten unchanged), bit 0 the learned rate, bit 1 proportional steps (3 both, 0 = v2), bit 2 observe only (no steering), bit 3 the edge's IRQ at level 2, bit 4 the pause probe (0x01:53), bit 5 NO tail writes, bit 6 NO SPI watchdog")
    ap.add_argument("--nf", type=int, default=0, choices=(0, 1, 2, 3, 4, 255), help="frames a read 1..4, 255 automatic; 0 keep")
    ap.add_argument("--rate", type=float, help="seed the learned rate, steps a read (+ = frames earlier; 1/128 resolution)")
    a = ap.parse_args(argv)
    import mouse_trace as mt
    link, target = mt.link_for(a.via)
    print(q(link, target, {"on": 1, "off": 0, "status": 2}[a.cmd], a.target, a.mode, a.nf, a.rate))


if __name__ == "__main__":
    main()
