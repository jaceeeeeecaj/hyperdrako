#!/usr/bin/env python3
"""pm_survey.py -- where an image handles idle, sleep, clocks and power (nRF54H20 research, plan/11-power-and-clocks.md).

    pm_survey.py IMAGE.hex [--ram-delta N]

Lists: every WFI / WFE and the function holding it, every literal that points into the System Control Space (SCB, SysTick, NVIC) with its users,
and every peripheral page the code loads, with the number of functions using it. The names are only a guide: the nRF54H20 map is not in the repo.
"""
import argparse
import os
import struct
import sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import flow_map as FM  # noqa: E402


def fn_of(f, addr):
    import bisect
    k = bisect.bisect_right(f.sorted_starts, addr) - 1
    return f.sorted_starts[k] if k >= 0 else None


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--ram-delta", type=lambda x: int(x, 0), default=0)
    a = ap.parse_args(argv)
    f = FM.Flow(a.image, a.ram_delta)
    print(f"image {f.base:#x}..{f.end:#x}, {len(f.starts)} functions")
    print("\n== WFI / WFE")
    for i in f.ins:
        if i.mnemonic in ("wfi", "wfe", "wfi.w", "wfe.w"):
            fn = fn_of(f, i.address)
            print(f"  {i.address:#x} {i.mnemonic} in function {fn:#x}" if fn else f"  {i.address:#x} {i.mnemonic}")
    print("\n== literals into the System Control Space (0xE000xxxx)")
    for v, addrs in sorted(f.lits.items()):
        if 0xE0000000 <= v < 0xE0100000:
            print(f"  {v:#x}: {len(addrs)} literal(s), functions {sorted({hex(fn_of(f, x) or 0) for x in addrs})[:6]}")
    print("\n== peripheral pages loaded (literal values 0x50000000..0x5FFFFFFF, grouped by 4 KiB page)")
    pages = {}
    for v, addrs in f.lits.items():
        if 0x50000000 <= v < 0x60000000:
            pages.setdefault(v & ~0xFFF, []).append((v, addrs))
    for page in sorted(pages):
        users = {fn_of(f, x) for _, addrs in pages[page] for x in addrs}
        offs = sorted({v & 0xFFF for v, _ in pages[page]})
        print(f"  {page:#x}: {len(users)} function(s); literal offsets {[hex(o) for o in offs][:8]}")


if __name__ == "__main__":
    main()
