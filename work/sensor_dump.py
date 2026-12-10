#!/usr/bin/env python3
"""sensor_dump.py -- the PAW3950's registers read out bank by bank through the mouse (plan/57: the sensor's behaviour from its registers).

    python3 work/sensor_dump.py [--banks 0,5,6,7,9,c,d,18] [--passes 2] [--json OUT]       (the mouse on its cable; idle is fine)
    python3 work/sensor_dump.py --watch 0:0c,7:42 [--seconds 10]                          (chosen registers, read again and again)

Each read goes through the mouse's sensor thread (`ko1 cfg` peek_any: bank select, read, back to bank 0), ~50 ms; it takes the SPI for that
moment (one sensor read skipped). Left out: bank 0's motion and burst registers (0x02..0x06, 0x16: reading them clears the motion the
mouse would report) and 0x7F (the bank select). Passes are compared: a register that differs between passes is live (counters, exposure,
image statistics, timers), the rest configuration or constant.
"""
import argparse, json, os, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path[:0] = [ROOT, HERE, os.path.join(ROOT, "out")]
SKIP = {(0, r) for r in (0x02, 0x03, 0x04, 0x05, 0x06, 0x16)}


def mouse(via="wired"):
    import ko1_cfg as kc
    dev, pid = kc.open_device(via)
    return kc.Mouse(kc.Link(dev, 0.005), 0 if pid == kc.PID_WIRED else 2)


def read(m, b, r, tries=3):
    for _ in range(tries):
        try:
            return m.peek_any(b, r, wait=1.0)
        except Exception:
            time.sleep(0.05)
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--banks", default="0,5,6,7,9,c,d,18"); ap.add_argument("--passes", type=int, default=2)
    ap.add_argument("--upper", action="store_true", help="only 0x40..0x7E of each bank (0x00..0x3F read the same in every bank)")
    ap.add_argument("--json"); ap.add_argument("--watch"); ap.add_argument("--seconds", type=float, default=10); ap.add_argument("--via", default="wired")
    a = ap.parse_args(argv)
    m = mouse(a.via)
    if a.watch:
        regs = [tuple(int(x, 16) for x in p.split(":")) for p in a.watch.split(",")]
        t0 = time.time()
        while time.time() - t0 < a.seconds:
            vals = [read(m, b, r) for b, r in regs]
            print(f"{time.time() - t0:6.2f}s  " + "  ".join(f"{b:02X}:{r:02X}={'--' if v is None else f'{v:02X}'}" for (b, r), v in zip(regs, vals)), flush=True)
        return
    banks = [int(x, 16) for x in a.banks.split(",")]
    passes = []
    for p in range(a.passes):
        d = {}
        for b in banks:
            for r in range(0x40 if a.upper else 0, 0x80):
                if r == 0x7F or (b, r) in SKIP: continue
                d[f"{b:02X}:{r:02X}"] = read(m, b, r)
            print(f"pass {p}: bank {b:02X} done", flush=True)
        passes.append(d)
    keys = list(passes[0])
    live = [k for k in keys if len({ps.get(k) for ps in passes}) > 1]
    fail = [k for k in keys if any(ps.get(k) is None for ps in passes)]
    print(f"\n{len(keys)} registers, {len(live)} live (differ between passes), {len(fail)} unread")
    for k in live: print(f"  live {k}: " + " ".join(f"{ps[k]:02X}" if ps[k] is not None else "--" for ps in passes))
    for b in banks:
        row = [k for k in keys if k.startswith(f"{b:02X}:")]
        nz = [(k, passes[-1][k]) for k in row if passes[-1][k] not in (None, 0)]
        print(f"bank {b:02X}: {len(nz)} non-zero: " + " ".join(f"{k[3:]}={v:02X}" for k, v in nz))
    if a.json: json.dump(passes, open(a.json, "w"))


if __name__ == "__main__":
    main()
