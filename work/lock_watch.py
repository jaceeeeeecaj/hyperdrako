#!/usr/bin/env python3
"""lock_watch.py -- the frame lock's instability, burst by burst: the Teensy's frame / data age (quick_cmp), the sensor's frame registers read
live (6:53, 6:62, 7:42, 0:40), the lock's state and stock's sensor-driver bytes (SWD).
    python3 work/lock_watch.py ELF [--bursts 8]"""
import argparse, os, subprocess, sys, json
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "out")]
import flock_diag as fd, sensor_lab as sl


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("elf"); ap.add_argument("--bursts", type=int, default=8); a = ap.parse_args()
    fd.VARS = ("fl_cal", "fl_cals", "fl_cq6", "fl_pbo", "fl_cur", "fl_p0c", "fl_r", "fl_ravg", "fl_plk", "fl_cunl", "fl_cpin", "fl_gaps", "fl_writes", "r_bss")
    Y = fd.syms(a.elf); t = fd.Teensy()
    rb = Y.pop("r_bss")[0] if "r_bss" in Y else None
    import mouse_trace as mt
    link, tg = mt.link_for("wired")
    def m(addr): return rb + (addr - (0x2300AAC8 - 19544)) if rb else addr
    def snap():
        o = {}
        for k, (ad, n) in Y.items():
            w = t.words(ad & ~3, 1)[0]; v = (w >> (8 * (ad & 3))) & ((1 << (8 * min(n, 4))) - 1)
            o[k] = v - (1 << 32) if n == 4 and v >> 31 else (v - 256 if n == 1 and k == "fl_pbo" and v > 127 else v)
        w = t.words(m(0x2300BD20) & ~3, 4); o["drv_BD22"] = hex((w[0] >> 16) & 255); o["drv_up"] = (w[3] >> 8) & 255; o["drv_req"] = w[3] & 255
        return o
    for k in range(a.bursts):
        r = subprocess.run([sys.executable, "-u", os.path.join(HERE, "quick_cmp.py"), f"watch{k}", "--rounds", "1", "--seconds", "3", "--settle", "2"],
                           capture_output=True, text=True, env={**os.environ, "QC_NODE": "receiver"}, timeout=90)
        last = [l for l in r.stdout.splitlines() if l.startswith("{")]
        q = json.loads(last[-1].replace("'", '"').replace("None", "null").replace("True", "true").replace("False", "false")) if last else {}
        regs = {f"{b}:{g:02X}": sl.z(link, tg, 3, b, g)["value"] for b, g in ((6, 0x53), (6, 0x62), (7, 0x42), (0, 0x40))}
        s = snap()
        print(f"burst {k}: frame {q.get('frame_us')}, age {q.get('age_mean')} / {q.get('age_p90')} | sensor {regs} | "
              f"lock cal {s['fl_cal']} x{s['fl_cals']} q6 {s['fl_cq6']} pbo {s['fl_pbo']} cur {s['fl_cur']} p0 {s['fl_p0c']} r {s['fl_r']} ravg {s['fl_ravg']} "
              f"plk {s['fl_plk']} cunl {s['fl_cunl']} gaps {s['fl_gaps']} | driver up {s['drv_up']} req {s['drv_req']} status {s['drv_BD22']}", flush=True)


if __name__ == "__main__":
    main()
