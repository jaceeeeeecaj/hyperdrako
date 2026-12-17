#!/usr/bin/env python3
"""fl_sanity.py ELF [--rates 4000,8000] -- a quick frame-lock sanity run per polling rate (plan/77 E0's smallest form): the lock's geometry
and health counters over SWD, then onset_shape.py (16 onsets: re-lock, edge -> read) and pattern_cmp.py (2 servo patterns: steady ages,
report intervals). Restores the rate it found. Prints one summary per rate."""
import argparse, json, os, re, statistics as st, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE); sys.path[:0] = [HERE, ROOT, os.path.join(ROOT, "out")]
VARS = ("fl_rdc", "fl_nfc", "fl_p0c", "fl_tgc", "fl_cur", "fl_writes", "fl_gln", "fl_gdef", "pm_rs", "rt_n", "on_xn", "rt_miss")


def q(v, f): v = sorted(v); return round(v[min(len(v) - 1, int(f * len(v)))], 1) if v else None


def main():
    ap = argparse.ArgumentParser(description=__doc__); ap.add_argument("elf"); ap.add_argument("--rates", default="4000,8000")
    ap.add_argument("--label", default="alpha9"); a = ap.parse_args()
    import serial, flock_diag as fdg
    from spilog import find_port
    fdg.VARS = VARS; Y = fdg.syms(a.elf)
    def regs():
        ts = serial.Serial(find_port("16c0"), 115200, timeout=0.3); ts.write(b"\r"); time.sleep(0.2); ts.read(65536); out = {}
        for k in VARS:
            if k not in Y: continue
            ad, sz = Y[k]; n = 5 if k == "pm_rs" else 1
            ts.reset_input_buffer(); ts.write(f"dump {ad & ~3:08X} {n}\r".encode()); r = b""; end = time.time() + 10
            while time.time() < end and b"DUMP END" not in r: r += ts.read(4096)
            w = [int(x, 16) for m in re.finditer(r"^[0-9A-F]{8}:((?: [0-9A-F]{8})+)", r.decode(errors="replace").replace("\r", ""), re.M) for x in m.group(1).split()]
            out[k] = sum(w[:5]) if k == "pm_rs" else ((w[0] >> (8 * (ad & 3))) & ((1 << (8 * sz)) - 1) if sz < 4 else w[0])
        ts.close(); return out
    ko1 = lambda *x: subprocess.run([os.path.join(ROOT, "ko1"), *x], capture_output=True, text=True).stdout
    was = re.search(r"polling\s*:\s*(\d+)", ko1("cfg", "show")); was = was.group(1) if was else "4000"
    res = {}
    try:
        for rate in a.rates.split(","):
            ko1("cfg", "set", "polling", rate); time.sleep(2)
            r0 = regs()
            ft = 125.0 if rate == "8000" and r0.get("fl_nfc") == 1 else (r0["fl_rdc"] / r0["fl_nfc"] / 16 if r0.get("fl_nfc") else 250 / 3)
            lab = f"{a.label}_{rate[:-3]}k"
            subprocess.run([sys.executable, os.path.join(HERE, "onset_shape.py"), lab, "--reps", "2", "--pauses", "0,1", "--ft", f"{ft:.2f}"],
                           stdout=subprocess.DEVNULL, check=True)
            subprocess.run([sys.executable, os.path.join(HERE, "pattern_cmp.py"), lab, "--only", "P2,P7", "--seconds", "5", "--ft", f"{ft:.2f}"], stdout=subprocess.DEVNULL, check=True)
            r1 = regs()
            T = json.load(open(os.path.join(ROOT, "out", "rig", f"onset_{lab}.json")))
            raw = json.load(open(os.path.join(ROOT, "out", "rig", f"pattern_raw_{lab}.json")))
            steady = [x for p in raw.values() for x in p["ages"]]
            res[rate] = dict(geometry={k: r0.get(k) for k in ("fl_rdc", "fl_nfc", "fl_p0c", "fl_tgc", "fl_cur")}, frame_us=round(ft, 2),
                             onsets=len(T), wait_p50=q([t["age_t"][0] for t in T if t.get("age_t")], .5), wait_p90=q([t["age_t"][0] for t in T if t.get("age_t")], .9),
                             age1_mean=round(st.mean([t["ages"][0] for t in T if t["ages"]]), 1) if T else None,
                             age2_6_mean=round(st.mean([x for t in T for x in t["ages"][1:6]]), 1), age2_6_p90=q([x for t in T for x in t["ages"][1:6]], .9),
                             age7_40_mean=round(st.mean([x for t in T for x in t["ages"][6:40]]), 1), age7_40_p99=q([x for t in T for x in t["ages"][6:40]], .99),
                             steady_mean=round(st.mean(steady), 1) if steady else None, steady_p99=q(steady, .99), steady_n=len(steady),
                             d={k: (r1[k] - r0[k]) & 0xFFFFFFFF for k in ("fl_writes", "fl_gln", "fl_gdef", "pm_rs", "rt_n", "on_xn", "rt_miss") if k in r0})
            print(rate, json.dumps(res[rate]), flush=True)
    finally:
        ko1("cfg", "set", "polling", was)
    json.dump(res, open(os.path.join(ROOT, "out", "rig", f"fl_sanity_{a.label}.json"), "w"), indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
