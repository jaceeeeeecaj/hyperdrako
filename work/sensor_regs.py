#!/usr/bin/env python3
"""sensor_regs.py -- snapshot the sensor's register pages through the sensor thread (lod's register read, source builds) and find what changes
(plan/38: a frame counter would give the sensor's clock).

    python3 work/sensor_regs.py sweep [--pages 0-7] [--json F]     two full sweeps; prints every register that differs between them
    python3 work/sensor_regs.py watch PAGE:REG ... [--n 100]        sample those, with host times; a counter's rate per second

Page 0's motion registers (0x02..0x06, 0x12, 0x16, 0x50) are skipped: reading them takes counts from the read path.
"""
import argparse, json, os, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path[:0] = [ROOT, os.path.join(ROOT, "out")]
import ko1_cfg as kc  # noqa: E402
SKIP0 = {0x02, 0x03, 0x04, 0x05, 0x06, 0x12, 0x16, 0x50}


def mouse(via):
    dev, pid = kc.open_device(via)
    return kc.Mouse(kc.Link(dev, 0.02), 0 if pid == kc.PID_WIRED else 2)


def rd(m, pg, rg):
    for _ in range(3):
        try: return m.peek_any(pg, rg)
        except kc.CfgError: time.sleep(0.1)
    return None


def sweep(m, pages):
    out = {}
    for pg in pages:
        for rg in range(0x80):
            if rg == 0x7F or (pg == 0 and rg in SKIP0): continue
            out[f"{pg:02X}:{rg:02X}"] = rd(m, pg, rg)
        print(f"  page {pg:02X} read", flush=True)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("sweep", "watch")); ap.add_argument("regs", nargs="*")
    ap.add_argument("--pages", default="0-7"); ap.add_argument("--n", type=int, default=100); ap.add_argument("--json"); ap.add_argument("--via", default="wired")
    a = ap.parse_args(); m = mouse(a.via)
    if a.cmd == "sweep":
        lo, hi = (int(x, 16) for x in a.pages.split("-"))
        A = sweep(m, range(lo, hi + 1)); B = sweep(m, range(lo, hi + 1))
        diff = {k: (A[k], B[k]) for k in A if A[k] != B[k]}
        if a.json: json.dump({"a": A, "b": B}, open(a.json, "w"))
        print(f"{len(A)} registers, {len(diff)} differ between the sweeps:")
        for k, (x, y) in diff.items(): print(f"  {k}: {x} -> {y}")
        return 0
    regs = [tuple(int(x, 16) for x in r.split(":")) for r in a.regs]
    rows = []
    for _ in range(a.n):
        rows.append([time.monotonic()] + [rd(m, pg, rg) for pg, rg in regs])
    for j, (pg, rg) in enumerate(regs, 1):
        v = [r[j] for r in rows if r[j] is not None]; t = [r[0] for r in rows if r[j] is not None]
        steps = [(b - a_) % 256 for a_, b in zip(v, v[1:])]
        print(f"{pg:02X}:{rg:02X}  values {v[:12]}...  distinct {len(set(v))}  steps (mod 256) {sorted(set(steps))[:10]}")
    if a.json: json.dump({"regs": a.regs, "rows": rows}, open(a.json, "w"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
