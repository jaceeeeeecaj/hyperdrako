#!/usr/bin/env python3
"""zmap.py -- every function of a stock image, named (zmatch CSVs) or vendor (plan/24 step 0a).

Function starts: every bl / blx / b.w target inside the image, the vector table's entries, RAM-code targets mapped back to flash; a function
runs to the next start. Named = a zmatch row at that address. Prints the totals and the largest unnamed functions (the vendor's code).
    zmap.py STOCK.hex NAMES.csv [NAMES.csv ...] [--top 40] [--out CSV]
"""
import argparse, csv, struct, sys, os
sys.path[:0] = [os.path.dirname(os.path.dirname(os.path.abspath(__file__)))]
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB
import ko1_flash

ap = argparse.ArgumentParser(); ap.add_argument("stock"); ap.add_argument("names", nargs="+"); ap.add_argument("--top", type=int, default=40); ap.add_argument("--out")
a = ap.parse_args()
base, buf = ko1_flash.load_hex(a.stock)[:2]; buf = bytes(buf); end = base + len(buf)
RAM_SRC, RAM_RUN, RAM_LEN = (0x0E086AB4, 0x23000C58, 0x2BCC) if base == 0x0E067000 else (0x0E0C44BC, 0x230007A0, 0x3B48)   # (the RAM-code blocks)
def to_flash(t):
    if RAM_SRC and RAM_RUN <= t < RAM_RUN + RAM_LEN: return t - RAM_RUN + RAM_SRC
    return t
md = Cs(CS_ARCH_ARM, CS_MODE_THUMB); md.skipdata = True
starts = set()
for i in md.disasm(buf, base):
    if i.mnemonic in ("bl", "blx", "b.w") and i.op_str.startswith("#"):
        t = to_flash(int(i.op_str[1:], 16))
        if base <= t < end and i.mnemonic != "b.w": starts.add(t & ~1)
for k in range(16, 16 + 480):                              # vector table
    v = struct.unpack("<I", buf[4 * k:4 * k + 4])[0]
    if v & 1 and base <= (v & ~1) < end: starts.add(v & ~1)
names = {}
for f in a.names:
    for r in csv.DictReader(open(f)):
        names.setdefault(int(r["stock_addr"], 16), (r["name"], r["source"]))
starts |= set(names)
st = sorted(starts)
rows = []
for j, s in enumerate(st):
    size = (st[j + 1] if j + 1 < len(st) else end) - s
    n = names.get(s)
    rows.append((s, size, n[0] if n else "", n[1] if n else "vendor?"))
named = [r for r in rows if r[2]]; vend = [r for r in rows if not r[2]]
print(f"{a.stock}: {len(rows)} functions; named {len(named)} ({sum(r[1] for r in named)} bytes), unnamed {len(vend)} ({sum(r[1] for r in vend)} bytes)")
print("largest unnamed:")
for s, size, _, _ in sorted(vend, key=lambda r: -r[1])[:a.top]:
    print(f"  {s:#010x} {size:6}")
if a.out:
    with open(a.out, "w", newline="") as f:
        w = csv.writer(f); w.writerow(("addr", "size", "name", "source")); w.writerows([(f"{s:#010x}", z, n, src) for s, z, n, src in rows])
