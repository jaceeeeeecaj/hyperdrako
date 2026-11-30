"""catch_bad_boot.py PREFIX [TRIES] -- reboot (Teensy) until a boot's sampler shows the long queue wait (median > 200 us), then take an
event trace of that boot over the cable (work/mouse_trace.py) with synthetic motion on: PREFIX_sampler.json, PREFIX_trace.json."""
import json, os, statistics, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "out")]
import phase_boots as pb, mouse_trace as mt, ko1_dbg as kd

prefix = sys.argv[1]; tries = int(sys.argv[2]) if len(sys.argv) > 2 else 12
for k in range(tries):
    d = pb.one_boot(k, prefix + "_try")
    if not d: continue
    R = [r for r in d["sampler"] if r[1] >= 8]
    w = statistics.median(r[2] / 4 for r in R[-100:]) if R else 0
    print(f"try {k}: queue wait (last 100 windows) median {w:.0f} us", flush=True)
    if w > 200:
        os.replace(f"{prefix}_try_{k}.json", f"{prefix}_sampler.json")
        link, target = mt.link_for("wired")
        kd.synth(link, target, 4, 20)
        try:
            mt.main(["--via", "wired", "--captures", "3", "--json", f"{prefix}_trace.json"])
        finally:
            kd.synth(link, target, 0, 0)
        print("caught:", f"{prefix}_trace.json"); sys.exit(0)
print("no bad boot in", tries, "tries"); sys.exit(1)
