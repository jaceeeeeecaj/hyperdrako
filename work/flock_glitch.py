#!/usr/bin/env python3
"""flock_glitch.py -- the frame lock's safety counters and the glitch recorder (fw/motion/mouse_motion.c, spi_end_isr): motion reads with a delta
no hand makes (> 1000 counts in one read), each with its raw burst and how many reads before it the SPI watchdog last fired and the tail last
used the SPI (0 = in that same read).

    python3 work/flock_glitch.py ELF [--via wired|receiver]
"""
import argparse, os, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "out")]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("elf"); ap.add_argument("--via", default="wired")
    a = ap.parse_args(argv)
    import mouse_trace as mt, ko1_dbg as kd, sensor_sample as ss
    S = ss.syms(a.elf); link, tg = mt.link_for(a.via)
    def pk(addr, n=1):
        for _ in range(6):
            try: return kd.peek(link, tg, addr, n)
            except SystemExit: time.sleep(0.1)
        raise SystemExit("no answer")
    w = lambda n: pk(S[n] & ~3)[0]
    c = {n: w(n) for n in ("rt_n", "fl_gln", "fl_wd", "fl_late", "fl_twrites", "fl_writes", "fl_probes", "fl_tstall", "pl_late", "pl_latemax")}
    print(f"reads {c['rt_n']}  glitches {c['fl_gln']}  watchdog recoveries {c['fl_wd']}  tail work skipped as late {c['fl_late']}  "
          f"P writes {c['fl_writes']} (tail {c['fl_twrites']})  probes {c['fl_probes']}")
    print(f"read-timer stalls recovered {c['fl_tstall']}  late CC0 writes caught {c['pl_late']} (worst {c['pl_latemax'] / 16:.1f} us late)")
    gl = []
    for k in range(4): gl += pk(S["fl_gl"] + 16 * 2 * k, 8)
    for i in range(min(c["fl_gln"], 8)):
        rn, w0, w1, ctx = gl[4 * i: 4 * i + 4]
        b = (w0.to_bytes(4, "little") + w1.to_bytes(4, "little"))[1:7]
        dx = int.from_bytes(b[2:4], "little", signed=True); dy = int.from_bytes(b[4:6], "little", signed=True)
        wd, tb = ctx >> 16, ctx & 0xFFFF; r = rn & 0xFFFF
        print(f"  glitch at read {rn}: dx {dx:+d} dy {dy:+d}  burst {b.hex(' ')}  watchdog {(r - wd) & 0xFFFF} reads before, tail SPI {(r - tb) & 0xFFFF} reads before")


if __name__ == "__main__":
    main()
