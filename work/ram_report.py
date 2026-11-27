#!/usr/bin/env python3
"""ram_report.py -- where a source build's RAM (and flash) goes (plan/27): the RAM code, .data, .bss, noinit (stacks, heaps, buffers: the biggest owners
from out/analysis/zmap/rammap_mouse.csv), the trace ring, and what is free up to the radio core's RAM end (0x23030000).

    ram_report.py [--selection a|b] [--hot-ram] [--trace] [--ramdelta N]

The RAM code is the one region with a hard edge: .data starts right behind it, so code that does not fit moves all of RAM behind it (ramdelta, in steps of
64; the relink supports it, the hardware has not run it yet).
"""
import argparse, csv, os, sys
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path[:0] = [os.path.join(ROOT, d) for d in ("src", "work", "out")] + [ROOT]
RAM_END, STOCK_END, TR_BASE, TR_SIZE = 0x23030000, 0x230239A8, 0x2302A000, 16 + 8 * 1024


def report(N, top=8):
    import relink_boot
    y = relink_boot.sym(N); s = N.s; d = N.ramdelta
    rows = []
    used, cap = y["__ramcode_used"] - s.rlo, s.rhi - s.rlo
    rows.append(("RAM code", s.rlo, y["__ramcode_end"], f"{used:6d} used of {cap} in stock's block (+{y['__ramcode_end'] - s.rhi} beyond it)" if y["__ramcode_end"] > s.rhi else f"{used:6d} used of {cap}: {cap - used} free"))
    rows.append((".data", y["r_data"], y["r_data_end"], f"stock's + ours ({y['r_data_end'] - y['r_data'] - (0x23005E68 - 0x23003820)} bytes ours)"))
    rows.append((".bss", y["r_bss"], y["r_bss_end"], f"stock's + ours ({y['r_bss_end'] - y['r_bss'] - (0x2300BD30 - 0x23005E70)} bytes ours)"))
    end_noinit = STOCK_END + (y["r_noinit"] - 0x2300BD30)
    rows.append(("noinit", y["r_noinit"], end_noinit, "stacks, heaps, buffers (stock's, moved with the rest)" if d else "stacks, heaps, buffers (stock's)"))
    tr = "tr_rec" in y
    if tr: rows.append(("trace ring", TR_BASE, TR_BASE + TR_SIZE, "fixed, above stock's RAM"))
    hi = max(end_noinit, TR_BASE + TR_SIZE if tr else 0)
    rows.append(("free", hi, RAM_END, f"{RAM_END - hi} bytes to the RAM end" + (f" (+ {TR_BASE - end_noinit} below the ring)" if tr and TR_BASE > end_noinit else "")))
    print(f"RAM (0x23000000..{RAM_END:#x}, {(RAM_END - 0x23000000) // 1024} KB), RAM moved by {d:#x}:")
    for name, lo, hi_, what in rows:
        print(f"  {name:11s} {lo:#010x}..{hi_:#010x} {hi_ - lo:7d}  {what}")
    try:
        big = sorted(((int(r["end"], 16) - int(r["first"], 16), r["first"], r["owner"][:70]) for r in csv.DictReader(open(os.path.join(ROOT, "out", "analysis", "zmap", "rammap_mouse.csv"))) if r["section"] == "noinit"), reverse=True)[:top]
        print(f"  the biggest noinit objects (stock's addresses):")
        for n, a, o in big: print(f"    {a} {n:6d}  {o}")
    except OSError:
        pass
    fl_end = N.base + len(N.buf)
    print(f"flash: image {N.base:#x}..{fl_end:#x} ({len(N.buf)} bytes), {0x0E09F000 - fl_end} bytes to the partition end 0x0E09F000")
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser(prog="ram_report.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--selection", default="a"); ap.add_argument("--hot-ram", action="store_true"); ap.add_argument("--trace", action="store_true")
    ap.add_argument("--ramdelta", type=lambda v: int(v, 0), default=0)
    a = ap.parse_args(argv)
    import mouse_build as sb, selections
    on, opts = selections.SELECTIONS[a.selection]
    mv = {n for g in sb.MOTION_GROUPS.values() for n in g} - {"motion_cb"}
    N = sb.moved(on, opts, irq_level=4, clock=128, motion=mv, trace=a.trace, to_ram=sb.HOT_RAM if a.hot_ram else (), ramdelta=a.ramdelta)
    report(N)


if __name__ == "__main__":
    main()
