"""mouse_bootlog.py [--via wired|receiver|auto] -- the mouse's boot log (fw/motion/mouse_motion.c blg_start, retained RAM 0x2FC0FF00, 2026-12-08):
warm starts since the last cold one (a reset with power kept: a fault, the watchdog, a software reset, a flash), each with how long the session
before it ran; the crash log next to it says which of them were faults. A cold start (power lost: off / on, an empty battery, a brown-out deep
enough) begins the log again: the log's own session count then starts over. Also the battery and charge state now."""
import argparse, os, struct, sys
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.dirname(os.path.dirname(os.path.abspath(__file__)))]
import ko1_dbg as kd

BLG, TICK = 0x2FC0FF00, 1.024e-3


def fmt(ticks):
    s = ticks * TICK
    return f"{s / 3600:.1f} h" if s >= 3600 else f"{s / 60:.1f} min" if s >= 60 else f"{s:.1f} s"


def main(argv=None):
    ap = argparse.ArgumentParser(); ap.add_argument("--via", default="auto", choices=("auto", "wired", "receiver")); a = ap.parse_args(argv)
    link, target = kd.link_for(a.via)
    w = kd.peek(link, target, BLG, 23)
    if None in w:
        print("the mouse refused the read (retained RAM not readable by its debug peek?)"); return 1
    if w[0] != 0x474F4C42:
        print("no boot log: a build without it, or the first 3 s after a cold start"); return 0
    warm, up, sess, idx = w[1], w[2], w[3], w[4]
    print(f"this session: start {sess} after the last cold start, up {fmt(up)}; warm starts since that cold start: {warm}")
    ring = [(w[5 + 2 * k], w[6 + 2 * k]) for k in range(8)]
    rows = sorted([r for r in ring if r[0]], key=lambda r: r[0])
    for n, prev in rows[-8:]:
        print(f"  start {n}: after a session of {fmt(prev)}")
    rr = lambda v: ", ".join(n for b, n in ((0, "WDT0"), (1, "WDT1"), (2, "software reset"), (3, "lockup"), (4, "debugger")) if v >> b & 1) or ("none set" if not v else hex(v))
    print(f"  reset reason seen at this start: {rr(w[21])}; at the one before: {rr(w[22])}")
    print("(crash log: work/ko1_dbg.py crash; battery: ./ko1 cfg get battery)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
