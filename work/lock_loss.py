#!/usr/bin/env python3
"""lock_loss.py -- catch the motion loop (MOD_FLPLL) losing a held lock: power-on boots, idle, servo bursts (quick_cmp, input grabbed first),
until the flight recorder (fl_tr) freezes; then its history around the loss: per decision the read, e (us), P, rate, base, the modulator.
    python3 work/lock_loss.py ELF [--boots 6 --bursts 3]"""
import argparse, os, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "out")]
import flock_diag as fd


def s(v, b): return v - (1 << b) if v >> (b - 1) & 1 else v


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("elf"); ap.add_argument("--boots", type=int, default=6); ap.add_argument("--bursts", type=int, default=3)
    a = ap.parse_args()
    fd.VARS = ("fl_cal", "fl_pbo", "fl_r", "fl_ravg", "fl_cur", "fl_nfc", "fl_p0c", "fl_tgc", "fl_rdc", "fl_cals", "hc_use", "fl_tr", "fl_ti", "fl_trend", "fl_trs", "fl_trl", "pp_acqs", "pp_rej", "pp_lost")
    Y = fd.syms(a.elf); t = fd.Teensy()
    byte = lambda n: t.words(Y[n][0] & ~3, 1)[0] >> (8 * (Y[n][0] & 3)) & 0xFF
    for b in range(a.boots):
        t.cmd("ctrlreset yes", tmo=30); time.sleep(8)
        for _ in range(2): subprocess.run(["python3", os.path.join(HERE, "ko1_dbg.py"), "--via", "wired", "link", "wireless"], capture_output=True, timeout=30); time.sleep(3)
        time.sleep(4)
        print(f"boot {b}: acquisitions {t.words(Y['pp_acqs'][0], 1)[0]}, rejected {t.words(Y['pp_rej'][0], 1)[0]}, lost {t.words(Y['pp_lost'][0], 1)[0]}", flush=True)
        for k in range(a.bursts):
            r = subprocess.run([sys.executable, "-u", os.path.join(HERE, "quick_cmp.py"), f"ll{b}_{k}", "--rounds", "1", "--seconds", "2", "--settle", "0.3"],
                               capture_output=True, text=True, env={**os.environ, "QC_NODE": "receiver"}, timeout=60)
            L = [l for l in r.stdout.splitlines() if ": frame" in l]
            st = byte("fl_trs")
            print("  " + (L[-1].split("; host")[0] if L else "?") + f"  [recorder {st}, lock seen {byte('fl_trl')}]", flush=True)
            if st or not byte("fl_trl"):
                time.sleep(1)
                print("    state:", {n: (t.words(Y[n][0] & ~3, 1)[0] >> (8 * (Y[n][0] & 3))) & ((1 << (8 * min(Y[n][1], 4))) - 1) for n in ("fl_cal", "fl_pbo", "fl_r", "fl_ravg", "fl_cur", "fl_nfc", "fl_p0c", "fl_tgc", "fl_rdc", "fl_cals", "hc_use")})
                ti = t.words(Y["fl_ti"][0], 1)[0]; w = t.words(Y["fl_tr"][0], 768)
                for i in range(ti - 256, ti):
                    x = w[3 * (i & 255):3 * (i & 255) + 3]
                    print(f"    rd {x[0] >> 16:5d} e {s(x[0] & 0xFFFF, 16) / 16:+7.1f} P {x[1] & 0xFF:3d} r {s(x[1] & 0xFFFFFF00, 32) / 65536:+.3f} base {s(x[2] >> 24, 8):+d} p0 {x[2] >> 16 & 0xFF} acc {s(x[2] & 0xFFFF, 16) * 16 / 65536:+.2f}")
                return


if __name__ == "__main__":
    main()
