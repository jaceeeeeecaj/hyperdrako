#!/usr/bin/env python3
"""boot_regs.py -- per power-on boot: is the idle lock good (one acquisition, no loss) or bad, and the sensor's banks (read only, 'Z' 3) after
6 s still; then the registers that differ between good and bad boots.   python3 work/boot_regs.py ELF OUT.json [--boots 6 --banks 0,6,7]"""
import argparse, json, os, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "out")]
import flock_diag as fd, sensor_lab as sl


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("elf"); ap.add_argument("out"); ap.add_argument("--boots", type=int, default=6)
    ap.add_argument("--banks", default="0,6,7"); ap.add_argument("--list", help="a file of 'bank reg ...' lines: only those registers"); a = ap.parse_args()
    LST = None
    if a.list:
        LST = sorted({(int(l.split()[0]), int(l.split()[1], 0)) for l in open(a.list) if len(l.split()) >= 2} | {(0, r) for r in range(0x02, 0x10)} | {(0, 0x6E), (0, 0x6F), (6, 0x50), (6, 0x53), (6, 0x62), (7, 0x42)})
    fd.VARS = ("pp_acqs", "pp_rej", "pp_lost")
    Y = fd.syms(a.elf); t = fd.Teensy()
    import mouse_trace as mt
    res = []
    for b in range(a.boots):
        t.cmd("ctrlreset yes", tmo=30); time.sleep(8)
        for _ in range(2): subprocess.run(["python3", os.path.join(HERE, "ko1_dbg.py"), "--via", "wired", "link", "wireless"], capture_output=True, timeout=30); time.sleep(3)
        time.sleep(4)
        st = {n: t.words(Y[n][0], 1)[0] for n in fd.VARS}
        good = st["pp_acqs"] == 1 and st["pp_lost"] == 0
        link, target = mt.link_for("wired")
        regs = {}
        for bk, r in (LST or [(bk, r) for bk in map(int, a.banks.split(",")) for r in range(0x7F)]):
            if True:
                v = sl.z(link, target, 3, bk, r)
                regs[f"{bk:02X}:{r:02X}"] = v["value"] if v["ok"] else None
        print(f"boot {b}: {'good' if good else 'BAD'} {st}", flush=True)
        res.append({"good": good, "st": st, "regs": regs})
        json.dump(res, open(a.out, "w"))
    G = [r["regs"] for r in res if r["good"]]; B = [r["regs"] for r in res if not r["good"]]
    for k in sorted(res[0]["regs"]):
        g = sorted(set(x[k] for x in G), key=str); bb = sorted(set(x[k] for x in B), key=str)
        if g and bb and not set(g) & set(bb): print(f"  {k}: good {g} bad {bb}")


if __name__ == "__main__":
    main()
