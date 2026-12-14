#!/usr/bin/env python3
"""ps_idle.py -- plan/68: the idle trick. Does writing 0:40 = 0x83 (out of rest) restart the PAW3950's frame at a fixed time? Each trial: rest
allowed (0:40 = 0x03) or not (control), the mouse still for WAIT s, the one-shot wake armed ('Z' 8: the next read's slot writes 0x83 at OFF us
and reads 0x01:53 back to back), the samples read over SWD; the first change's delay after the write, trial after trial.
    python3 work/ps_idle.py --elf ELF [--trials 8 --wait 3 --off 60] [--control]"""
import argparse, json, os, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "out")]
import sensor_lab as sl, puresync as ps


def z9(link, target, i):
    import ko1_cfg as kc
    for _ in range(8):
        r = link.xfer(kc.pkt(target, 13, 1, 0x96, 1, 0x5A, 9, i, 0, 0), rounds=4, poll=30)
        if r[3] == 16 and r[6] == 0x5A and r[7] == 1: return bytes(r)
        time.sleep(0.05)
    raise SystemExit("no answer to 'Z' 9")


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--elf"); ap.add_argument("--trials", type=int, default=8)
    ap.add_argument("--wait", type=float, default=3); ap.add_argument("--off", type=int, default=60); ap.add_argument("--control", action="store_true")
    ap.add_argument("--json"); a = ap.parse_args()
    import mouse_trace as mt
    link, target = mt.link_for("wired")
    ps.z(link, target, 5, 0, 0x40, 0x83); ps.z(link, target, 6, 0, a.off)      # (the register: 0:40 = 0x83; periodic writes off; the offset)
    rows = []
    try:
        for k in range(a.trials):
            if not a.control: sl.z(link, target, 2, 0, 0x40, 0x03)              # (rest allowed)
            time.sleep(a.wait)
            ps.z(link, target, 8, 1)
            time.sleep(0.4)
            h = z9(link, target, 0xFF); done, n, tw = h[8], h[9], (h[10] | h[11] << 8) / 16
            smp = []
            for i in range(min(n, 64)):
                b = z9(link, target, i); smp.append(((b[9] | b[10] << 8 | b[11] << 16) / 16, b[8]))
            ch = next((i for i in range(1, len(smp)) if smp[i][1] != smp[i - 1][1]), None)
            ts = [round(t_ - tw, 1) for t_, _ in smp]
            r = dict(k=k, done=done, write_us=round(tw, 1), n=n, values=[v for _, v in smp], t_after_write=ts,
                     change_after_write=(round(smp[ch - 1][0] - tw, 1), round(smp[ch][0] - tw, 1)) if ch else None)
            rows.append(r)
            vs = r["values"]; nz = next((i for i, v in enumerate(vs) if v), None)
            print(f"trial {k}: {n} samples to {ts[-1] if ts else None} us after the write; first nonzero at "
                  f"{ts[nz] if nz is not None else None} us; first change {r['change_after_write']}; distinct values {len(set(vs))}", flush=True)
    finally:
        sl.z(link, target, 2, 0, 0x40, 0x83); ps.z(link, target, 8, 0)           # (rest off again, as stock leaves it)
    if a.json: json.dump(rows, open(a.json, "w"))


if __name__ == "__main__":
    main()
