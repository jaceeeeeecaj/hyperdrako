#!/usr/bin/env python3
"""lf_soak.py -- plan/71 s1: the long-frame state's soak. Power-on boots (Teensy ctrlreset + the link to radio), then bursts (quick_cmp, input
grabbed) with random pauses; the long state is detected from the Teensy's frame alone (> 88 us: the sensor's step ~17 % long, 2026-12-16), no
lab read during the soak (reads switch banks). On a catch: bank 0 status and P by lab read, the flight recorder, and the boot ends.

    python3 work/lf_soak.py ELF [--boots 10 --bursts 6 --pmin 1 --pmax 10 --long 16] [--soft]   (--soft: no ctrlreset, the link switch only)"""
import argparse, json, os, random, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "out")]
import flock_diag as fd


def run_burst(lbl):
    r = subprocess.run([sys.executable, "-u", os.path.join(HERE, "quick_cmp.py"), lbl, "--rounds", "1", "--seconds", "2", "--settle", "0.3"],
                       capture_output=True, text=True, env={**os.environ, "QC_NODE": "receiver"}, timeout=90)
    for l in reversed(r.stdout.splitlines()):
        if l.startswith("{"):
            try: return eval(l)
            except Exception: pass
    return None


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("elf"); ap.add_argument("--boots", type=int, default=10); ap.add_argument("--bursts", type=int, default=6)
    ap.add_argument("--pmin", type=float, default=1); ap.add_argument("--pmax", type=float, default=10); ap.add_argument("--long", type=float, default=16)
    ap.add_argument("--soft", action="store_true"); ap.add_argument("--out", default=os.path.join(os.path.dirname(HERE), "out", "rig", "lf_soak.jsonl"))
    a = ap.parse_args()
    fd.VARS = ("fl_trs", "fl_trl", "fl_gaps", "fl_gdef", "fl_gchk", "fl_cunl", "fl_cals", "fl_cur", "rt_n")
    Y = fd.syms(a.elf)
    def rd():
        t = fd.Teensy(); o = {}
        for n, (ad, sz) in Y.items(): o[n] = (t.words(ad & ~3, 1)[0] >> (8 * (ad & 3))) & ((1 << (8 * min(sz, 4))) - 1)
        t.s.close(); return o
    tot = caught = 0
    for b in range(a.boots):
        if not a.soft:
            t = fd.Teensy(); t.cmd("ctrlreset yes", tmo=30); t.s.close(); time.sleep(8)
        for _ in range(1 if a.soft else 2):
            subprocess.run(["python3", os.path.join(HERE, "ko1_dbg.py"), "--via", "wired", "link", "auto" if a.soft else "wireless"], capture_output=True, timeout=30); time.sleep(3)
            if a.soft: subprocess.run(["python3", os.path.join(HERE, "ko1_dbg.py"), "--via", "wired", "link", "wireless"], capture_output=True, timeout=30); time.sleep(3)
        time.sleep(4)
        longk = random.randrange(1, a.bursts) if a.long else -1
        for k in range(a.bursts):
            p = a.long if k == longk else round(random.uniform(a.pmin, a.pmax), 1)
            if k: time.sleep(p)
            r = run_burst(f"lf{b}_{k}") or {}; tot += 1
            ft = r.get("frame_us") or 0; s = rd()
            rec = dict(boot=b, burst=k, pause=p if k else 0, frame=ft, age=r.get("age_mean"), p90=r.get("age_p90"), **s)
            bad = ft > 88
            print(f"boot {b} burst {k} pause {rec['pause']:4} frame {ft:6.2f} age {rec['age']} p90 {rec['p90']} trs {s['fl_trs']} gdef {s['fl_gdef']}/{s['fl_gchk']} cunl {s['fl_cunl']}" + ("  << LONG" if bad else ""), flush=True)
            if bad:
                caught += 1
                q = subprocess.run([sys.executable, "/tmp/claude-0/-app/c31af97e-58b7-5db4-a96a-933f7b74d08a/scratchpad/sregs.py"], capture_output=True, text=True, timeout=120)
                rec["regs"] = q.stdout.strip(); print("   ", rec["regs"], flush=True)
            open(a.out, "a").write(json.dumps(rec) + "\n")
            if bad: break
    print(f"done: {caught} long-frame catches in {tot} bursts", flush=True)


if __name__ == "__main__":
    main()
