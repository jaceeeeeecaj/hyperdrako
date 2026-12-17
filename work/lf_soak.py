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


def recorder(elf):
    """the flight recorder (fl_tr, 256 x 4 words, oldest first) read over SWD before anything touches the sensor"""
    v = fd.VARS; fd.VARS = ("fl_tr", "fl_ti"); Y = fd.syms(elf); fd.VARS = v
    t = fd.Teensy(); ti = t.words(Y["fl_ti"][0], 1)[0]; w = t.words(Y["fl_tr"][0], 1024); t.s.close()
    return [w[4 * (i & 255):4 * (i & 255) + 4] for i in range(max(0, ti - 256), ti)]


def regs():
    """bank 0 status (0x02..0x0B, 0x17, 0x40), P and the frame multipliers by lab read (after the recorder: reads switch banks)"""
    import sensor_lab as sl, mouse_trace as mt
    link, tg = mt.link_for("wired"); o = []
    for b, r in [(0, r) for r in list(range(0x02, 0x0C)) + [0x17, 0x40]] + [(7, 0x42), (6, 0x53), (6, 0x62)]:
        v = sl.z(link, tg, 3, b, r); o.append(f"{b:02X}:{r:02X}={v.get('value') if v.get('ok') else '?'}")
    return " ".join(o)


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("elf"); ap.add_argument("--boots", type=int, default=10); ap.add_argument("--bursts", type=int, default=6)
    ap.add_argument("--pmin", type=float, default=1); ap.add_argument("--pmax", type=float, default=10); ap.add_argument("--long", type=float, default=16)
    ap.add_argument("--phold-off", action="store_true", help="the idle hold off after each boot (rc.2's dither: a higher catch rate for the hunt)")
    ap.add_argument("--escape", default="dump,E1,E2,E3,E4", help="lf_escape's steps on a catch")
    ap.add_argument("--soft", action="store_true"); ap.add_argument("--out", default=os.path.join(os.path.dirname(HERE), "out", "rig", "lf_soak.jsonl"))
    a = ap.parse_args()
    fd.VARS = ("fl_trs", "fl_trl", "fl_gaps", "fl_gdef", "fl_gchk", "fl_cunl", "fl_cals", "fl_cur", "rt_n", "fl_lfr", "fl_lfq", "pm_recals", "pm_rc6c", "pm_rs", "fl_jn", "fl_writes")   # (plan/75: pm_rs = natural restarts)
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
        if a.phold_off: print("   ", subprocess.run([sys.executable, os.path.join(HERE, "phold.py"), a.elf, "off"], capture_output=True, text=True, timeout=60).stdout.strip().splitlines()[-1], flush=True)
        longk = random.randrange(1, a.bursts) if a.long else -1
        for k in range(a.bursts):
            p = a.long if k == longk else round(random.uniform(a.pmin, a.pmax), 1)
            if k: time.sleep(p)
            r = run_burst(f"lf{b}_{k}") or {}; tot += 1
            ft = r.get("frame_us") or 0; s = rd()
            rec = dict(boot=b, burst=k, pause=p if k else 0, frame=ft, age=r.get("age_mean"), p90=r.get("age_p90"), **s)
            bad = ft > 88
            print(f"boot {b} burst {k} pause {rec['pause']:4} frame {ft:6.2f} age {rec['age']} p90 {rec['p90']} trs {s['fl_trs']} gdef {s['fl_gdef']}/{s['fl_gchk']} cunl {s['fl_cunl']} lfr {s.get('fl_lfr')} recal {s.get('pm_recals')}/{s.get('pm_rc6c')} restarts {s.get('pm_rs')} jumps {s.get('fl_jn')}" + ("  << LONG" if bad else ""), flush=True)
            if bad:
                caught += 1
                rec["recorder"] = recorder(a.elf); print(f"    recorder: {len(rec['recorder'])} decisions kept", flush=True)   # (first: SWD only)
                rec["regs"] = regs(); print("   ", rec["regs"], flush=True)
                q = subprocess.run([sys.executable, "-u", os.path.join(HERE, "lf_escape.py"), "--steps", a.escape], capture_output=True, text=True, timeout=600)   # (plan/71: what restores it)
                rec["escape"] = q.stdout[-3000:]; print("    escape:", " | ".join(l for l in q.stdout.splitlines() if "frame" in l), flush=True)
            open(a.out, "a").write(json.dumps(rec) + "\n")
            if bad: break
    print(f"done: {caught} long-frame catches in {tot} bursts", flush=True)


if __name__ == "__main__":
    main()
