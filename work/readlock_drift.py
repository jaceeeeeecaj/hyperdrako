"""readlock_drift.py -- plan/50: the mouse's read lock (fw/motion/mouse_motion.c pl_step) when its read timer (TIMER130, global domain) runs off its
slot timer by more than the anchor's 500 ppm (one 1/16 us tick a read with --slot16): seen on one boot in ~20 on the hardware (reads ~500 ppm slow,
a sawtooth). The chain simulator (out/chain2.py, rdrift) with the frequency term and without it (PL_FMAX=0): the read phase's error (the lock's
own measure, from the image's slot timer captures, sampled every 2 ms), its range over the last 100 ms, the read period it settles on, every
count delivered.   readlock_drift.py [--rdrift -800 -600 -300 0 300 600] [--us 400000]"""
import argparse, math, sys
sys.path[:0] = ["src", "out", "work", "tests", "."]
RDT, SLOT, LEAD = 0x5F9A2000, 0x53028000, 32


def run(rdrift, freq, us):
    import mouse_build as sb, selections, chain2, dongle
    on, opts = selections.SELECTIONS["a"]
    M = sb.moved(on, dict(opts, **{"motion-queue": "1"}), irq_level=4, clock=128, motion=True, to_ram=sb.HOT_RAM, ramdelta=0x100000, phase_lock=LEAD,
                 grid125=True, pll=True, slot16=True, motion_defines=() if freq else ("PL_FMAX=0",))
    D = dongle.moved([m for m in dongle.YOURS if m != "chainstat"] + ["usbdirect", "pll"], channels=(78,), grid125=True)
    def mot(t):
        a = t / 1e6 * 5.5 * 2 * math.pi
        return (40 * math.cos(a) + t * 0.02, 40 * math.sin(a))
    s = chain2.Sim2(M, D, period=125, radio=125, seed=3, hops=[78] * 5, drift=-18.0, slot16=True, motion=mot, rdrift=rdrift, **dict(chain2.HW_2026_12))
    m = s.m; errs = []; t = 0.0
    while t < us:
        t = min(us, t + 2000.0); s.run(t)
        ph, p, fb = m.r32(SLOT + 0x55C), m.r32(SLOT + 0x54C), m.r32(SLOT + 0x558)
        if p and ph < p and fb < p:
            e = ph - (fb - LEAD * 16)
            if e > p // 2: e -= p
            if e <= -(p // 2): e += p
            errs.append((t, e / 16))
    r = s.result(us - 100000)
    tail = [e for tt, e in errs if tt > us - 100000]
    return dict(range=(min(tail), max(tail)) if tail else (float("nan"), float("nan")), period=m.r32(RDT + 0x540), ok=r["sensed"] == r["delivered"],
                age=(r["stages"].get("age_read") or {}).get("p50"))


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--rdrift", type=float, nargs="+", default=[-800, -600, -300, 0, 300, 600]); ap.add_argument("--us", type=float, default=400000.0)
    a = ap.parse_args()
    for rd in a.rdrift:
        for freq in (False, True):
            r = run(rd, freq, a.us); rg = r["range"]
            print(f"read timer {rd:+5.0f} ppm  {'freq term' if freq else 'anchor only'}: phase error, last 100 ms {rg[0]:+6.2f} .. {rg[1]:+6.2f} us"
                  f" (span {rg[1] - rg[0]:5.2f})  period {r['period']} ticks  age p50 {r['age']}  all delivered {r['ok']}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
