#!/usr/bin/env python3
"""zmatch.py -- name the stock images' functions from a reference Zephyr build (plan/24 step 0a).

The vendor images are plain nRF Connect SDK v3.1.0 / Zephyr ncs-v3.1.0 built with GCC 12.2 (Zephyr SDK 0.17.1): their boot banners say so.
A reference build of the same sources (/root/zref, kbuild.sh) gives every kernel / driver / USB function with its name; this finds each one
in a stock image by its instruction sequence, with what linking changes masked: branch targets outside the function, pc-relative literal
loads, movw / movt immediates and the literal pools.

    zmatch.py STOCK.hex REF.elf [REF.map] [--out CSV] [--min-insns 6]

Needs pyelftools and capstone (the /root/zref venv has both). Output: one CSV row per stock function found (stock address, name, size,
instructions, exact / near, the object it comes from), and a summary (matches, bytes covered, by source directory).
"""
import argparse
import csv
import os
import re
import struct
import sys
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.dirname(HERE)]

from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB  # noqa: E402

BRANCH = re.compile(r"^(b|bl|blx|bx|cbz|cbnz|b\.w|b[a-z]{2}(\.w)?|tbb|tbh)$")
IMM = re.compile(r"#-?0x[0-9a-f]+|#-?\d+")


def md():
    m = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
    m.skipdata = True
    return m


def tokens(insns, lo, hi):
    """Normalised tokens of an instruction list (each (addr, size, mnemonic, op_str)); lo..hi = the function's own range."""
    out = []
    for a, sz, mn, op in insns:
        if mn == ".byte" or mn == ".short" or mn == ".long":
            out.append(("DATA",))
            continue
        if BRANCH.match(mn) and op.startswith("#"):
            t = int(op[1:], 16)
            op = f"+{t - lo:x}" if lo <= t < hi else "EXT"
        elif "pc" in op and mn.startswith(("ldr", "adr", "vldr")):
            op = re.sub(r"\[pc.*\]", "[pc,LIT]", op)
            op = re.sub(r"#-?0x[0-9a-f]+|#-?\d+", "LIT", op) if mn.startswith("adr") else op
        elif mn.startswith(("movw", "movt")):
            op = IMM.sub("IMM", op)
        out.append((mn, op))
    return out


def disasm(m, data, base):
    return [(i.address, i.size, i.mnemonic, i.op_str) for i in m.disasm(data, base)]


def load_ref(elf_path, map_path):
    from elftools.elf.elffile import ELFFile
    funcs = []
    with open(elf_path, "rb") as f:
        e = ELFFile(f)
        secs = [s for s in e.iter_sections() if s["sh_flags"] & 4 and s["sh_size"]]          # executable sections
        symtab = e.get_section_by_name(".symtab")
        seen = set()
        for s in symtab.iter_symbols():
            if s["st_info"]["type"] != "STT_FUNC" or s["st_size"] < 4:
                continue
            a = s["st_value"] & ~1
            if (a, s.name) in seen:
                continue
            seen.add((a, s.name))
            for sec in secs:
                if sec["sh_addr"] <= a < sec["sh_addr"] + sec["sh_size"]:
                    off = a - sec["sh_addr"]
                    funcs.append((s.name, a, sec.data()[off:off + s["st_size"]]))
                    break
    objs = {}
    if map_path and os.path.exists(map_path):
        cur = None
        for line in open(map_path, errors="ignore"):
            m_ = re.match(r"^ \.text\.(\S+)\s*$", line) or re.match(r"^ \.text\.(\S+)\s+0x[0-9a-f]+\s+0x[0-9a-f]+\s+(\S+)", line)
            if m_:
                cur = m_.group(1)
                if m_.lastindex == 2:
                    objs[cur] = m_.group(2)
                continue
            m2 = re.match(r"^\s+0x[0-9a-f]+\s+0x[0-9a-f]+\s+(\S+\.obj\S*)", line)
            if cur and m2 and cur not in objs:
                objs[cur] = m2.group(1)
            cur = None if not line.startswith(" ") else cur
    return funcs, objs


def src_of(obj):
    """A short source tag from the object path: kernel, arch, drivers/usb, subsys/usb, nrfx, soc, libc, app, ..."""
    if not obj:
        return "?"
    o = obj.replace("\\", "/")
    for key, tag in (("/kernel/", "kernel"), ("/arch/", "arch"), ("udc", "drivers/usb"), ("device_next", "subsys/usb"), ("subsys/usb", "subsys/usb"),
                     ("/drivers/", "drivers"), ("hal_nordic", "nrfx"), ("/soc/", "soc"), ("/libc/", "libc"), ("net_buf", "lib"),
                     ("/lib/", "lib"), ("libgcc", "libgcc"), ("/app/", "app")):
        if key in o:
            return tag
    return os.path.basename(o)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("stock")
    ap.add_argument("elf")
    ap.add_argument("map", nargs="?")
    ap.add_argument("--out")
    ap.add_argument("--min-insns", type=int, default=6)
    a = ap.parse_args(argv)
    import ko1_flash
    base, buf = ko1_flash.load_hex(a.stock)[:2]
    buf = bytes(buf)
    m = md()
    s_insns = disasm(m, buf, base)
    s_tok = tokens(s_insns, 0, 0)                          # (stock: every internal branch counts as EXT; compared with care below)
    addr_idx = {ins[0]: i for i, ins in enumerate(s_insns)}
    K = 6
    index = defaultdict(list)
    for i in range(len(s_tok) - K):
        key = tuple(t if t[0] in ("DATA",) or not BRANCH.match(t[0]) else (t[0], "BR") for t in s_tok[i:i + K])
        index[key].append(i)
    funcs, objs = load_ref(a.elf, a.map)
    rows, covered, by_src = [], 0, defaultdict(lambda: [0, 0])
    taken = set()
    for name, ra, code in sorted(funcs, key=lambda f: -len(f[2])):
        r_insns = disasm(m, code, ra)
        if len(r_insns) < a.min_insns:
            continue
        r_tok = tokens(r_insns, ra, ra + len(code))
        key = tuple(t if t[0] in ("DATA",) or not BRANCH.match(t[0]) else (t[0], "BR") for t in r_tok[:K])
        best = None
        for i in index.get(key, ()):
            sa = s_insns[i][0]
            if sa in taken:
                continue
            seg = s_insns[i:i + len(r_insns)]
            st = tokens(seg, sa, sa + len(code))
            same = sum(1 for x, y in zip(st, r_tok) if x == y)
            score = same / len(r_tok)
            if best is None or score > best[1]:
                best = (sa, score)
        if best and best[1] >= 0.9:
            sa, score = best
            taken.add(sa)
            src = src_of(objs.get(name))
            rows.append((f"{sa:#010x}", name, len(code), len(r_insns), "exact" if score == 1.0 else f"near {score:.2f}", src))
            covered += len(code)
            by_src[src][0] += 1
            by_src[src][1] += len(code)
    rows.sort()
    if a.out:
        with open(a.out, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(("stock_addr", "name", "size", "insns", "match", "source"))
            w.writerows(rows)
    code_size = len(buf)
    print(f"{a.stock}: {len(rows)} functions named, {covered} bytes ({100.0 * covered / code_size:.1f} % of the {code_size}-byte image)")
    for src, (n, b) in sorted(by_src.items(), key=lambda kv: -kv[1][1]):
        print(f"  {src:14} {n:4} functions {b:7} bytes")
    return rows


if __name__ == "__main__":
    main()
