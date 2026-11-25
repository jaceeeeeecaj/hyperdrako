#!/usr/bin/env python3
"""zdis.py mouse|dongle START END : code reachable from START (run addresses for RAM code), compact, literals resolved, data skipped, names."""
import csv, os, re, struct, sys
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE); sys.path[:0] = [ROOT, HERE, os.path.join(ROOT, "out")]
import ko1_flash, stockdiff, capstone
dev, lo, hi = sys.argv[1], int(sys.argv[2], 16), int(sys.argv[3], 16)
fl, ram, n = stockdiff.IMG[dev]; D = ram - fl
base, buf = ko1_flash.load_hex(os.path.join(ROOT, "official-firmware", f"54H_{dev}_Cpurad_App_v01.09.02.05.hex"))[:2]; buf = bytes(buf)
off = lambda a: (a - D if a >= 0x20000000 else a) - base
W = lambda a: struct.unpack_from("<I", buf, off(a))[0]
nm = {int(r["stock_addr"], 16): r["name"] for r in csv.DictReader(open(f"{ROOT}/out/analysis/zmap/names_{dev}.csv"))}
nm.update({f.addr: f.name for f in stockdiff.FNS[dev]})
cs = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB | capstone.CS_MODE_MCLASS)
todo, out = [lo], {}
while todo:
    a = todo.pop()
    while lo <= a < hi and a not in out:
        i = next(cs.disasm(buf[off(a):off(a) + 4], a), None)
        if not i: break
        s = f"{i.mnemonic} {i.op_str}"; q = re.search(r"\[pc, #(0x[0-9a-f]+|\d+)\]", i.op_str); out[a] = None
        if q and i.mnemonic.startswith("ldr"): s = f"{i.mnemonic} {i.op_str.split(',')[0]}, ={W(((a + 4) & ~3) + int(q[1], 0)):#x}"
        t = re.search(r"#(0x[0-9a-f]+)$", i.op_str); t = int(t[1], 16) if t and re.match(r"(b|cb)", i.mnemonic) and not i.mnemonic.startswith("bic") else None
        if t and i.mnemonic in ("bl", "b.w"):
            v = t
            if t >= 0x20000000 and W(t) == 0xF000F8DF: v = W(t + 4) & ~1
            s += f"  ; {nm.get(v, nm.get(v - D if v >= 0x20000000 else v, hex(v)))}"
        out[a] = s
        if i.mnemonic in ("tbb", "tbh"):
            z = 1 if i.mnemonic == "tbb" else 2; prev = [x for x in sorted(out) if x < a][-2:]
            c = next((int(re.search(r"#(0x[0-9a-f]+|\d+)", out[x])[1], 0) for x in reversed(sorted(y for y in out if a - 12 <= y < a)) if out[x].startswith("cmp")), 0)
            for k in range(c + 1):
                d = buf[off(a) + 4 + k] if z == 1 else struct.unpack_from("<H", buf, off(a) + 4 + 2 * k)[0]
                todo.append(a + 4 + 2 * d); out[a] += f" {k}->{(a + 4 + 2 * d) & 0xFFFF:04x}"
            break
        if t and i.mnemonic != "bl": todo.append(t)
        if i.mnemonic in ("b", "b.w", "bx") or "pc}" in i.op_str: break
        a += i.size
for a in sorted(out): print(f"{a & 0xFFFFFF:06x} {out[a]}".replace("#0x2300", "#").replace(".w ", " "))
