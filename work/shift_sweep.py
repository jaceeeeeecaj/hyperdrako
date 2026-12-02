#!/usr/bin/env python3
"""shift_sweep.py -- the sensor -> host age (work/e2e_age.py) against the receiver servo's SOF shift (`ko1 cfg rxservo on --shift S`, plan/37).

    sudo python3 work/shift_sweep.py [--shifts 0,30,...] [--captures 3] [--json FILE]

Per shift: set it, let the servo move the link (--settle s), measure; then the table (age median, p90, its stages). Needs e2e_age.py's builds."""
import argparse, json, os, subprocess, sys, time, io, contextlib, statistics
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, ROOT, os.path.join(ROOT, "out")]
import e2e_age as ea  # noqa: E402


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--shifts", default="-60,-40,-20,0,20,40,60"); ap.add_argument("--captures", type=int, default=3)
    ap.add_argument("--settle", type=float, default=3.0); ap.add_argument("--json")
    ap.add_argument("--pll", action="store_true", help="sweep the radio PLL's target instead (`ko1 cfg pll --target T`, us after the SOF; builds with --pll)")
    a = ap.parse_args(); out = {}
    for s in [int(x) for x in a.shifts.split(",")]:
        what = ["pll", "--target", str(s)] if a.pll else ["rxservo", "on", "--shift", str(s)]
        r = subprocess.run([sys.executable, os.path.join(ROOT, "ko1.py"), "cfg", "--via", "receiver", *what], capture_output=True, text=True, timeout=60)
        if r.returncode: print(f"{what[0]} {s}: {r.stdout[-200:]} {r.stderr[-200:]}"); continue
        import mouse_trace as mt
        ml, mtg = mt.link_for("wired"); ea.synth(ml, mtg, 1, a.settle + 2, 0)   # (frames flowing while it settles: the PLL steps only on frames)
        time.sleep(a.settle)
        if a.pll:
            st = subprocess.run([sys.executable, os.path.join(ROOT, "ko1.py"), "cfg", "--via", "receiver", "pll"], capture_output=True, text=True, timeout=60).stdout.strip().splitlines()
            print(f"  pll after settling: {st[-1][:160] if st else '?'}", flush=True)
        f = os.path.join("/tmp", f"sweep_{s}.json")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            ea.main(["--captures", str(a.captures), "--json", f])
        d = json.load(open(f)); rows = []
        for mc, dc in d["captures"]:
            rows += ea.join([tuple(e) for e in mc], [tuple(e) for e in dc], d["mhz_m"], d["mhz_d"], 10.2)[0]
        ages = sorted(x["age"] for x in rows)
        if not ages: print(f"shift {s:3d}: no pulses joined"); continue
        med = lambda k: statistics.median(x[k] for x in rows)
        out[s] = dict(n=len(ages), age=med("age"), p90=ages[int(.9 * (len(ages) - 1))], min=ages[0], max=ages[-1], read_to_frame=med("read_to_frame"),
                      frame_to_armed=med("frame_to_armed"), armed_to_taken=med("armed_to_taken"))
        o = out[s]
        print(f"{'target' if a.pll else 'shift'} {s:3d}: n {o['n']:3d}  age med {o['age']:6.1f}  min {o['min']:6.1f}  p90 {o['p90']:6.1f}  max {o['max']:6.1f} | read->frame {o['read_to_frame']:6.1f}  "
              f"frame->armed {o['frame_to_armed']:5.1f}  armed->taken {o['armed_to_taken']:6.1f}", flush=True)
    if a.json: json.dump(out, open(a.json, "w"))


if __name__ == "__main__":
    main()
