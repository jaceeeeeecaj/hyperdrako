#!/usr/bin/env python3
"""boot_lock.py -- the real-use case: a reset (power-on), the mouse still for IDLE s (the idle lock calibrates by the probe), then the
first motion: is it locked from the start? Per boot: the lock's state after the idle time, then the first burst's data age (quick_cmp), then
a second burst. Capped; the servo only through quick_cmp (input grabbed first).
    python3 work/boot_lock.py ELF [--boots 3 --idle 6]"""
import argparse, json, os, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "out")]
import flock_diag as fd


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("elf"); ap.add_argument("--boots", type=int, default=3); ap.add_argument("--idle", type=float, default=6)
    a = ap.parse_args()
    fd.VARS = ("fl_cal", "fl_cals", "fl_cq6", "fl_pbo", "fl_ravg", "pp_n", "pp_early", "pp_late", "pp_skip", "fl_pn", "pp_acq", "pp_scans", "pp_acqs", "pp_acq_q6", "pp_lost", "pp_rej", "pp_rf", "pp_rfs", "pp_good", "pp_e", "fl_e")
    Y = fd.syms(a.elf); t = fd.Teensy()
    def snap():
        o = {}
        for k, (ad, n) in Y.items():
            w = t.words(ad & ~3, 1)[0]; v = (w >> (8 * (ad & 3))) & ((1 << (8 * min(n, 4))) - 1)
            if n == 4 and v >> 31: v -= 1 << 32
            if n == 1 and k == "fl_pbo" and v > 127: v -= 256
            o[k] = v
        return o
    def burst(lbl):
        r = subprocess.run([sys.executable, "-u", os.path.join(HERE, "quick_cmp.py"), lbl, "--rounds", "1", "--seconds", "2", "--settle", "0.3"],
                           capture_output=True, text=True, env={**os.environ, "QC_NODE": "receiver"}, timeout=60)
        L = [l for l in r.stdout.splitlines() if ": frame" in l]
        return L[-1].split("; host")[0] if L else r.stdout.strip()[-200:]
    for b in range(a.boots):
        print(f"boot {b}: " + [l for l in t.cmd("ctrlreset yes", tmo=30).splitlines() if "BOOTSTATUS" in l][-1].strip(), flush=True)
        time.sleep(8)
        subprocess.run(["python3", os.path.join(HERE, "ko1_dbg.py"), "--via", "wired", "link", "wireless"], capture_output=True, timeout=30); time.sleep(5)
        subprocess.run(["python3", os.path.join(HERE, "ko1_dbg.py"), "--via", "wired", "link", "wireless"], capture_output=True, timeout=30)
        time.sleep(a.idle)
        s = snap(); n = max(s["pp_n"], 1)
        print(f"  after {a.idle:.0f} s still: cal {s['fl_cal']} (x{s['fl_cals']}, q6 {s['fl_cq6']}: 0 = by the probe), base offset {s['fl_pbo']}, rate avg {s['fl_ravg'] / 65536:+.3f} step, "
              f"probes {s['pp_n']} (early {100 * s['pp_early'] / n:.0f} %, skipped {s['pp_skip']}); acquired x{s['pp_acqs']} at P {s['pp_acq_q6'] / 64:.2f} ({s['pp_scans']} scans), lost {s["pp_lost"]}, rejected {s["pp_rej"]}", flush=True)
        if "pp_good" in s: print(f"  idle loop: in lock {s['pp_good']} scans, last e {s['pp_e'] / 16:+.1f} us; reference {s.get('pp_rf', 0) / 16:.1f} us (x{s.get('pp_rfs', 0)})", flush=True)
        print("  first motion:  " + burst(f"boot{b}_first"), flush=True)
        if "pp_rf" in s: time.sleep(1); s = snap(); print(f"  after it: reference {s['pp_rf'] / 16:.1f} us (x{s['pp_rfs']}), motion e {s['fl_e'] / 16:+.1f} us", flush=True)
        print("  second burst:  " + burst(f"boot{b}_second"), flush=True)


if __name__ == "__main__":
    main()
