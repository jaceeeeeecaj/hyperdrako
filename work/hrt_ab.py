"""hrt_ab.py -- plan/49: the receiver's report path, the HRT owner (IRQ 41 above the kernel's lock) against the EGU path, in the chain simulator
(out/chain2.py: both images executed, the host's SOF and polls, the receiver's derived set point learning its edge): the same mouse, seeds, host
and motion as tests/test_setpoint.py. Per run, over the last 120 ms: the age from the sensor read to the host taking the report (the
simulator's quantiles), arm -> taken, the edge and target the receiver learned, every count sensed delivered.   hrt_ab.py [--seeds 1 2 3]"""
import argparse, math, os, struct, sys
sys.path[:0] = ["src", "out", "work", "tests", "."]
import test_setpoint as ts

POLLS = {"early (SOF + 4)": lambda r: 4.0 + abs(r.gauss(0, 1.0)), "hw-like (SOF + 9)": lambda r: 9.0 + abs(r.gauss(0, 1.5)),
         "late (SOF + 70)": lambda r: 70.0 + abs(r.gauss(0, 1.5))}


def run(hrt, poll, seed, us=520000.0):
    os.environ["KO1_DONGLE_HRT"] = "1" if hrt else "0"
    import mouse_build as sb, selections, chain2, dongle
    on, opts = selections.SELECTIONS["a"]
    M = sb.moved(on, dict(opts, **{"motion-queue": "1"}), irq_level=4, clock=128, motion=True, to_ram=sb.HOT_RAM, ramdelta=0x100000, phase_lock=40, grid125=True, pll=True, slot16=True)
    D = dongle.moved([m for m in dongle.YOURS if m != "chainstat"] + ["usbdirect", "pll"], channels=(78,), grid125=True)
    def mot(t):
        if t < ts.IDLE: return (0.0, 0.0)
        tm = t - ts.IDLE; a = tm / 1e6 * 5.5 * 2 * math.pi
        return (40 * math.cos(a) + tm * 0.02, 40 * math.sin(a))
    def tw(s):
        raw = s.d.uc._uc if hasattr(s.d.uc, "_uc") else s.d.uc
        raw.mem_write(ts.PL, struct.pack("<I", 0x504C4C31) + bytes([2, 2]) + bytes(0x7A))
    s = chain2.Sim2(M, D, period=250, radio=125, seed=seed, hops=[78] * 5, drift=-18.0, tweak=tw, slot16=True, motion=mot, **dict(chain2.HW_2026_12, poll=poll))
    raw = s.d.uc._uc if hasattr(s.d.uc, "_uc") else s.d.uc
    s.run(us)
    q = bytes(raw.mem_read(ts.PQ, 0x120)); w = lambda o: struct.unpack_from("<i", q, o)[0]
    tail = [x[3] - x[1] for x in s.stage if x[0] > us - 120000]
    r = s.result(us - 120000)
    return dict(edge=w(232) / 16, target=w(272) / 16, take=max(tail) if tail else None, age=r["stages"]["age_read"], ok=r["sensed"] == r["delivered"])


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--seeds", type=int, nargs="+", default=[3]); ap.add_argument("--polls", nargs="+", default=list(POLLS)); a = ap.parse_args()
    for name in a.polls:
        for seed in a.seeds:
            for hrt in (False, True):
                r = run(hrt, POLLS[name], seed)
                g = r["age"]
                print(f"{name:18s} seed {seed} {'HRT' if hrt else 'EGU'}: age p50 {g.get('p50', 0):6.1f} p90 {g.get('p90', 0):6.1f} p99 {g.get('p99', 0):6.1f} max {g.get('max', 0):6.1f}"
                      f"  edge {r['edge']:6.1f} target {r['target']:6.1f}  arm->take max {r['take']:5.1f}  all delivered {r['ok']}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
