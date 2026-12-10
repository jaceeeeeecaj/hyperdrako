#!/usr/bin/env python3
"""sensor_sample.py -- one PAW3950 register read N times back to back in the mouse's sensor thread, each read stamped with the core's cycle
counter (fw/sensor/paw_main.c, code 2 << 24): tells a counter (steps at its own rate) from a statistic (wanders) from a constant.

    python3 work/sensor_sample.py ELF PAGE:REG [PAGE:REG ...] [--n 64] [--mhz 128]
"""
import argparse, os, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path[:0] = [ROOT, HERE, os.path.join(ROOT, "out")]


def syms(elf):
    import relink
    out = {}
    for line in subprocess.run([relink.SDK + "nm", elf], capture_output=True, text=True, check=True).stdout.splitlines():
        p = line.split()
        if len(p) == 3: out[p[2]] = int(p[0], 16)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("elf"); ap.add_argument("regs", nargs="+"); ap.add_argument("--n", type=int, default=64); ap.add_argument("--mhz", type=float, default=128.0)
    a = ap.parse_args(argv)
    import ko1_cfg as kc, ko1_dbg as kd, mouse_trace as mt
    S = syms(a.elf)
    link, target = mt.link_for("wired")
    def peek(addr, n):
        for _ in range(5):
            try:
                return kd.peek(link, target, addr, n)
            except SystemExit:
                time.sleep(0.05)
        raise SystemExit("the debug peek does not answer")
    for spec in a.regs:
        pg, rg = (int(x, 16) for x in spec.split(":"))
        link.xfer(kc.pkt(target, 6, 1, 8, 1, pg, rg, a.n), strict=False)
        time.sleep(0.1)
        for _ in range(100):
            time.sleep(0.02)
            w = peek(S["paw_fs_n"] & ~3, 1)[0]
            if w is not None and (w >> 8 * (S["paw_fs_n"] & 3) & 0xFF) == a.n: break
        else:
            print(f"{spec}: no result (a build without the fast sample?)"); continue
        base = S["paw_fs_v"] & ~3; off = S["paw_fs_v"] - base
        vw = peek(base, (a.n + off + 3) // 4)
        raw = b"".join(w.to_bytes(4, "little") for w in vw)
        v = list(raw[off:off + a.n])
        t = peek(S["paw_fs_t"], a.n)
        cnt = [x & 0xFFFF for x in t]; per = [x >> 16 for x in t]
        dt = [((cnt[k + 1] - cnt[k]) % (per[k] or 1)) / 16.0 for k in range(a.n - 1)]   # (the read timer: 16 MHz, cleared at each read: unwrapped by the period)
        dv = [(v[k + 1] - v[k]) & 0xFF for k in range(a.n - 1)]
        print(f"{spec}: values {' '.join(f'{x:02X}' for x in v[:32])}{' ...' if a.n > 32 else ''}")
        ch = [k for k in range(1, a.n) if v[k] != v[k - 1]]
        sp = sorted(dt); tot = sum(dt)
        print(f"   read spacing median {sp[len(sp)//2]:.2f} us (period {per[0] / 16:.1f} us); distinct values {len(set(v))}; changes {len(ch)} in {tot:.1f} us"
              + (f" -> one change every {tot / len(ch):.1f} us" if ch and tot else ""))
        if len(ch) >= 2 and tot:
            ct = [sum(dt[:k]) for k in ch]
            gaps = [round(b - a_, 1) for a_, b in zip(ct, ct[1:])]
            print(f"   gaps between changes (us): {gaps[:16]}")


if __name__ == "__main__":
    main()
