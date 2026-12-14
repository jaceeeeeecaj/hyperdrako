#!/usr/bin/env python3
"""state_regs.py -- one boot, two sensor states: locked (83.3 us frames) vs the long-frame state the lock's off-switch drops it into (95 us at P 67).
Reads banks (read only, 'Z' 3) in each and prints what differs. Power-on boots until a good one first.
    python3 work/state_regs.py ELF OUT.json [--banks 0,5,6,7]"""
import argparse, json, os, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "out")]
import flock_diag as fd, sensor_lab as sl


def burst(lbl):
    r = subprocess.run([sys.executable, "-u", os.path.join(HERE, "quick_cmp.py"), lbl, "--rounds", "1", "--seconds", "2", "--settle", "0.3"],
                       capture_output=True, text=True, env={**os.environ, "QC_NODE": "receiver"}, timeout=60)
    L = [l for l in r.stdout.splitlines() if ": frame" in l]; return L[-1].split("; host")[0] if L else "?"


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("elf"); ap.add_argument("out"); ap.add_argument("--banks", default="0,5,6,7"); a = ap.parse_args()
    fd.VARS = ("pp_acqs", "pp_lost", "fl_on")
    Y = fd.syms(a.elf); t = fd.Teensy()
    import mouse_trace as mt
    for b in range(8):
        t.cmd("ctrlreset yes", tmo=30); time.sleep(8)
        for _ in range(2): subprocess.run(["python3", os.path.join(HERE, "ko1_dbg.py"), "--via", "wired", "link", "wireless"], capture_output=True, timeout=30); time.sleep(3)
        time.sleep(4)
        if t.words(Y["pp_acqs"][0], 1)[0] == 1 and t.words(Y["pp_lost"][0], 1)[0] == 0: break
    link, target = mt.link_for("wired")
    def regs():
        o = {}
        for bk in map(int, a.banks.split(",")):
            for r in range(0x7F):
                v = sl.z(link, target, 3, bk, r); o[f"{bk:02X}:{r:02X}"] = v["value"] if v["ok"] else None
        return o
    print("locked:", burst("sr_on"), flush=True)
    A = [regs(), regs()]
    ad = Y["fl_on"][0]; w0 = t.words(ad & ~3, 1)[0]; sh = 8 * (ad & 3)
    t.cmd(f"poke {ad & ~3:#x} {w0 & ~(0xFF << sh):#x}", tmo=10); time.sleep(1)
    print("lock off:", burst("sr_off"), flush=True)
    B = [regs(), regs()]
    json.dump({"locked": A, "long": B}, open(a.out, "w"))
    for k in sorted(A[0]):
        va = {A[0][k], A[1][k]}; vb = {B[0][k], B[1][k]}
        if not va & vb: print(f"  {k}: locked {sorted(va, key=str)} long {sorted(vb, key=str)}")
    t.cmd(f"poke {ad & ~3:#x} {w0:#x}", tmo=10)


if __name__ == "__main__":
    main()
