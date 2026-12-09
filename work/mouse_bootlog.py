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
    w = kd.peek(link, target, BLG, 31)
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
    # (2026-12-09, MOD_RESETINFO) the conditions, the reboot log, the watchdog's hang record
    def cond(v):
        t, word, adc, st = v
        if not t: return "none yet"
        if (word & 0xFF) > 100 or word >> 26 or adc > 0xFFFF or st > 0xFF or t > 0x7FFFFFFF:
            return "not recorded (a build without the snapshot)"
        return (f"at {fmt(t)}: battery {word & 0xFF} %{' (100 % latched)' if word >> 25 & 1 else ''}, {'charging' if word >> 8 & 1 else 'not charging'}, "
                f"link {'up' if word >> 16 & 1 else 'down'}, USB {'present' if word >> 24 & 1 else 'absent'}, battery ADC {adc}, battery state {st}")
    if any(w[23:31]) or any(w[27:31]):
        print(f"  conditions now (every 0.1 s): {cond(w[23:27])}")
        print(f"  conditions just before the last warm start: {cond(w[27:31])}")
    rl = kd.peek(link, target, 0x2FC0FC00, 19)
    if rl[0] == 0x3242524B:
        names = {1: "stock reset 0x0E06B664", 2: "stock reset 0x0E06EDB4 (bootloader entry / ko1 flash)", 3: "stock reset 0x0E070F34", 4: "Zephyr sys_reboot 0x0E074370"}
        n, nxt = rl[1], rl[2] & 3
        print(f"  stock software resets logged: {n} (newest last)")
        for k in range(min(n, 4)):
            i = (nxt - min(n, 4) + k) % 4; which, lr, t, word = rl[3 + 4 * i: 7 + 4 * i]
            print(f"    {names.get(which, which)}: called from {lr:#010x}, at {fmt(t)} uptime, battery {word & 0xFF} %, {'charging' if word >> 8 & 1 else 'not charging'}, USB {'present' if word >> 24 & 1 else 'absent'}")
    else:
        print("  stock software resets logged: none (or a build without the reboot log)")
    wd = kd.peek(link, target, 0x2FC0FCE0, 4)
    if wd[0] == 0x31445F4B:
        print(f"  WATCHDOG HANG recorded: PC {wd[1]:#010x}, LR {wd[2]:#010x}, {wd[3] / 1e6:.1f} s after its boot")
    else:
        print("  watchdog hang record: none")
    print("  (a warm start with no stock reset, no crash and no hang record: the system-mode thread's wired / wireless switch)")
    print("(crash log and the fault's stack words: work/ko1_dbg.py crash; battery: ./ko1 cfg get battery)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
