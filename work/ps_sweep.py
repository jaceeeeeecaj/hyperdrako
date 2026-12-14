#!/usr/bin/env python3
"""ps_sweep.py -- plan/68: which sensor register, written at a set time after the read, restarts the frame? Each register stock writes
(out/disasm/stock.asm, bank and register) is read and its own value written back by PureSync (every EVERY reads, OFF us after the read);
the servo moves, the Teensy measures the data age; a restart shows as the age's spread collapsing (p90 far under a free frame).
    python3 work/ps_sweep.py LIST [--every 4 --off 60 --json F]   (LIST: lines 'bank 0xREG [values]')"""
import argparse, json, os, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "out")]
import serial, teensy_edges as te, quick_cmp as q, sensor_lab as sl, puresync as ps
from spilog import find_port
SKIP = {(0, 0x3A), (0, 0x3B)}


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("list"); ap.add_argument("--every", type=int, default=4); ap.add_argument("--off", type=int, default=60)
    ap.add_argument("--json"); a = ap.parse_args()
    regs = []
    for ln in open(a.list):
        p = ln.split()
        if len(p) >= 2:
            b, r = int(p[0]), int(p[1], 16)
            if b < 32 and (b, r) not in SKIP and r < 0x7F: regs.append((b, r))
    import mouse_trace as mt
    link, target = mt.link_for("wired")
    t = serial.Serial(find_port("16c0"), 115200, timeout=0.3); t.write(b"\r"); time.sleep(0.2); t.read(65536)
    def age():
        caps = [te.capture(t, 6000) for _ in range(2)]
        ft = te.frame_period(caps); ag = sorted(te.analyse(caps, ft)[0]) if ft else []
        return (ft, round(sum(ag) / len(ag), 1), round(ag[9 * len(ag) // 10], 1), len(ag)) if ag else (ft, None, None, 0)
    out = []
    qq = subprocess.Popen([sys.executable, os.path.join(HERE, "input_quiet.py"), "900"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        q.servo("loop 30 150 300 0"); time.sleep(2)
        print("baseline (off):", age(), flush=True)
        for (b, r) in regs:
            try:
                cur = sl.z(link, target, 3, b, r)["value"]
                ps.z(link, target, 5, b, r, cur); ps.z(link, target, 6, a.every, a.off)
                time.sleep(0.25); res = age(); st = ps.z(link, target, 6, 0, 0)
            except SystemExit as e:
                res, cur, st = ("error", str(e)), None, None
            row = dict(bank=b, reg=r, val=cur, frame=res[0], age_mean=res[1] if len(res) > 1 else None, age_p90=res[2] if len(res) > 2 else None, ps=st)
            out.append(row)
            flag = " <<<" if isinstance(row["age_p90"], (int, float)) and row["age_p90"] < 55 else ""
            print(f"{b:2d}:{r:02X}={cur if cur is None else hex(cur)} frame {res[0]} age {row['age_mean']} / p90 {row['age_p90']} {st}{flag}", flush=True)
        print("baseline (off):", age(), flush=True)
    finally:
        try: ps.z(link, target, 6, 0, 0)
        except SystemExit: pass
        q.servo(None); qq.terminate()
        if a.json: json.dump(out, open(a.json, "w"))


if __name__ == "__main__":
    main()
