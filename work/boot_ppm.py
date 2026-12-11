#!/usr/bin/env python3
"""boot_ppm.py -- this boot's read-timer offset against the radio's slot timer (plan/50: ~1 boot in 20 ran ~500 ppm slow), read from outside:
memory reads only, nothing added to the firmware. Needs a --phase-lock build and the radio link up (it switches the link to radio for the
samples and back to auto). Each sample: the period the phase lock last set (pl_set, 1/16 us ticks) against nominal (pl_nom), and the
frequency term's trim (pl_trim, plan/50). The mean of pl_set - pl_nom per read is the offset the lock is correcting.

    python3 work/boot_ppm.py ELF [--n 60]                 (ELF: the running build's, for the symbol addresses; on the cable)
    python3 work/boot_ppm.py ELF --via receiver           (on battery, through the receiver; after a power cycle)
"""
import argparse, os, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "out")]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("elf"); ap.add_argument("--n", type=int, default=60); ap.add_argument("--keep-link", action="store_true")
    ap.add_argument("--via", choices=("wired", "receiver"), default="wired", help="receiver: on battery (the link is left as it is)")
    a = ap.parse_args(argv)
    import mouse_trace as mt, ko1_dbg as kd, sensor_sample as ss, stockaddr
    S = ss.syms(a.elf)
    for n in ("pl_set", "pl_nom", "pl_trim"):
        if n not in S: raise SystemExit(f"{n} not in the ELF: not a --phase-lock build")
    flags = stockaddr.Map(a.elf)(0x2300B20C)
    if a.via == "receiver": a.keep_link = True
    link, tg = mt.link_for(a.via)
    def pk(addr, n=1):
        for _ in range(6):
            try: return kd.peek(link, tg, addr, n)
            except SystemExit: time.sleep(0.1)
        raise SystemExit("no answer")
    if not a.keep_link:
        try: kd.main(["--via", "wired", "link", "wireless"])
        except (SystemExit, OSError): pass
        time.sleep(4); link, tg = mt.link_for("wired")
    try:
        nom = pk(S["pl_nom"])[0]
        ds, trims, up = [], set(), 0
        for _ in range(a.n):
            ds.append((pk(S["pl_set"])[0] - nom) if nom else 0)
            t = pk(S["pl_trim"])[0]; trims.add(t - (1 << 32) if t >> 31 else t)
            if flags is not None: up += (pk(flags & ~3)[0] >> 16 & 0xFFFF) == 0x0101
        js = [d for d in ds if abs(d) > 8 + max(abs(t) for t in trims)]   # (a jump correction: a re-sync, not drift; plan/50 keeps them out of the trim too)
        st = [d for d in ds if d not in js] or [0]
        m = sum(st) / len(st)
        print(f"nominal period {nom} ticks ({nom / 16:.1f} us); pl_set - nominal over {len(st)} samples: mean {m:+.3f} ticks, "
              f"min {min(st):+d} max {max(st):+d}; pl_trim {sorted(trims)}; jumps {len(js)} {js}" + (f"; link up in {up}/{len(ds)}" if flags is not None else ""))
        ppm = m / nom * 1e6 if nom else 0   # (pl_set = the whole-slot base - the error, the trim included: a longer period = a faster read timer)
        print(f"this boot: read timer about {ppm:+.0f} ppm (+ fast) against the slot timer (|ppm| near 500 or a trim != 0: a slow boot, plan/50)")
    finally:
        if not a.keep_link:
            try: kd.main(["--via", "wired", "link", "auto"])
            except (SystemExit, OSError): pass


if __name__ == "__main__":
    main()
