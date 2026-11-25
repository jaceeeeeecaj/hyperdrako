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
sys.path[:0] = [os.path.dirname(HERE), HERE]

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


def callees(insns):
    """bl / blx targets of an instruction list."""
    return [int(op[1:], 16) & ~1 for _, _, mn, op in insns if mn in ("bl", "blx") and op.startswith("#")]


def callee_check(s_seg, r_insns, named_at, ref_name_at):
    """(agreements, disagreements) between the stock function's calls to already-named functions and the reference function's callees."""
    r_names = {ref_name_at.get(t) for t in callees(r_insns)} - {None}
    agree = dis = 0
    for t in callees(s_seg):
        n = named_at.get(t)
        if n is None:
            continue
        if n in r_names:
            agree += 1
        else:
            dis += 1
    return agree, dis


def stock_function_starts(s_insns, base, buf):
    """The stock image's function starts, pointer targets and tail calls included (zfuncs.py)."""
    import zfuncs
    return set().union(*zfuncs.starts(s_insns, base, buf))


def load_archive(ar_path):
    """Functions of every object in a static library (picolibc, libgcc): [(name, 0, code)], {name: member}. Relocations are unresolved
    (bl targets point nowhere), which the tokens mask anyway."""
    import subprocess, tempfile, glob as _g
    from elftools.elf.elffile import ELFFile
    tool = os.environ.get("ZREF_AR", "/root/zref/sdk/arm-zephyr-eabi/bin/arm-zephyr-eabi-ar")
    funcs, objs = [], {}
    with tempfile.TemporaryDirectory() as t:
        subprocess.run([tool, "x", os.path.abspath(ar_path)], cwd=t, check=True)
        for o in sorted(_g.glob(os.path.join(t, "*.o"))):
            with open(o, "rb") as f:
                e = ELFFile(f)
                symtab = e.get_section_by_name(".symtab")
                if symtab is None:
                    continue
                for sym in symtab.iter_symbols():
                    if sym["st_info"]["type"] != "STT_FUNC" or sym["st_size"] < 4 or sym["st_shndx"] in ("SHN_UNDEF", "SHN_ABS"):
                        continue
                    sec = e.get_section(sym["st_shndx"])
                    off = sym["st_value"] & ~1
                    funcs.append((sym.name, 0, sec.data()[off:off + sym["st_size"]]))
                    objs[sym.name] = os.path.basename(ar_path) + "(" + os.path.basename(o) + ")"
    return funcs, objs


def load_ref(elf_path, map_path):
    if elf_path.endswith(".a"):
        return load_archive(elf_path)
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
    if "libgcc" in o:
        return "libgcc"
    if o.startswith("libc.a(") or "picolibc" in o:
        return "picolibc"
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
    ref_name_at = {ra: name for name, ra, _ in funcs}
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
    for _round in range(5):                                 # (passes 2 and 3 again while they find more: each name is a new anchor and callee check)
        if a.elf.endswith(".a"):
            break                                          # (a library has no link order to anchor on)
        _before = len(rows)
        # pass 2, anchored: functions come from the same object files in the same order in both builds; an unnamed stock function between two
        # named neighbours is compared with the reference functions between the same two, by sequence similarity (tolerates inserted / removed
        # instructions from configuration differences). Accepted at >= 0.75 and a unique best.
        import difflib
        ref_by_addr = sorted(funcs, key=lambda f: f[1])
        ref_pos = {name: i for i, (name, _, _) in enumerate(ref_by_addr)}
        named_at = {int(r[0], 16): r[1] for r in rows}
        s_starts = sorted(set(stock_function_starts(s_insns, base, buf)) | set(named_at))
        added = 0
        named_list = sorted(named_at.items())
        for j, sa in enumerate(s_starts):
            if sa in named_at or sa in taken:
                continue
            prev_n = max(((x, n) for x, n in named_list if x < sa), default=None)
            next_n = min(((x, n) for x, n in named_list if x > sa), default=None)
            if not prev_n or not next_n or prev_n[1] not in ref_pos or next_n[1] not in ref_pos:
                continue
            lo_i, hi_i = sorted((ref_pos[prev_n[1]], ref_pos[next_n[1]]))
            cands = [f for f in ref_by_addr[lo_i + 1:hi_i] if f[0] not in {r[1] for r in rows}]
            if not cands or len(cands) > 40:
                continue
            s_end = s_starts[j + 1] if j + 1 < len(s_starts) else base + len(buf)
            i0 = addr_idx.get(sa)
            if i0 is None:
                continue
            seg = []
            for ins in s_insns[i0:]:
                if ins[0] >= s_end:
                    break
                seg.append(ins)
            if len(seg) < a.min_insns:
                continue
            st = tokens(seg, sa, s_end)
            scored = []
            for name, ra, code in cands:
                r_insns = disasm(m, code, ra)
                rt = tokens(r_insns, ra, ra + len(code))
                if not 0.6 <= len(rt) / max(1, len(st)) <= 1.6:
                    continue
                ag, di = callee_check(seg, r_insns, named_at, ref_name_at)
                if di:
                    continue                                   # (a call to a named function the reference does not make: not this one)
                scored.append((difflib.SequenceMatcher(None, st, rt, autojunk=False).ratio(), name, len(code), len(r_insns), ag))
            scored.sort(reverse=True)
            if scored and scored[0][0] >= (0.75 if scored[0][4] else 0.85) and (len(scored) == 1 or scored[0][0] - scored[1][0] >= 0.1):
                ratio, name, size, ni, _ = scored[0]
                src = src_of(objs.get(name))
                rows.append((f"{sa:#010x}", name, s_end - sa, len(seg), f"anchored {ratio:.2f}", src))
                taken.add(sa)
                covered += s_end - sa
                by_src[src][0] += 1
                by_src[src][1] += s_end - sa
                added += 1
        print(f"  (anchored pass: {added} more)")
        # pass 3, large functions anywhere: mnemonic-level similarity (register choices and operands differ with configuration), a long identical
        # run, a unique best. Only functions of >= 40 instructions, sizes within 0.7..1.4 of each other; accepted at mnemonic ratio >= 0.75 with a
        # run of >= max(20, 8 % of the length) and a margin of >= 0.05 over the next candidate.
        from collections import Counter
        import math
        named_names = {r[1] for r in rows}
        ref_big = []
        for name, ra, code in funcs:
            if name in named_names:
                continue
            ri = disasm(m, code, ra)
            if len(ri) >= 40:
                mn = [x[2] for x in ri]
                ref_big.append((name, len(code), mn, Counter(mn), ri))
        def cos(c1, c2):
            dot = sum(v * c2.get(k, 0) for k, v in c1.items())
            return dot / (math.sqrt(sum(v * v for v in c1.values())) * math.sqrt(sum(v * v for v in c2.values())) or 1)
        added3 = 0
        s_starts = sorted(set(s_starts) | {int(r[0], 16) for r in rows})
        for j, sa in enumerate(s_starts):
            if sa in taken or any(int(r[0], 16) == sa for r in rows):
                continue
            s_end = s_starts[j + 1] if j + 1 < len(s_starts) else base + len(buf)
            i0 = addr_idx.get(sa)
            if i0 is None:
                continue
            seg = [x for x in s_insns[i0:i0 + 4000] if x[0] < s_end]
            if len(seg) < 40:
                continue
            smn = [x[2] for x in seg]
            sc = Counter(smn)
            pre = sorted(((cos(sc, rc), n, sz, rmn, ri) for n, sz, rmn, rc, ri in ref_big if 0.7 <= len(rmn) / len(smn) <= 1.4), reverse=True)[:4]
            scored = []
            cur_named = {int(r[0], 16): r[1] for r in rows}
            for _, n, sz, rmn, ri in pre:
                if n in named_names:
                    continue
                ag, di = callee_check(seg, ri, cur_named, ref_name_at)
                if di and (ag < 3 * di or len(smn) < 80):
                    continue                               # (a large function with mostly agreeing callees may differ in one inlined call)
                sm = difflib.SequenceMatcher(None, smn, rmn, autojunk=False)
                run = max((b_.size for b_ in sm.get_matching_blocks()), default=0)
                scored.append((sm.ratio(), run, n, sz, ag, di))
            scored.sort(reverse=True)
            if scored:
                r0, run0, n0, sz0, ag0, di0 = scored[0]
                if r0 >= (0.75 if ag0 else 0.85) and (run0 >= max(20, 0.08 * len(smn)) or ag0 >= 5 and not di0 and (len(scored) == 1 or r0 - scored[1][0] >= 0.25)) and (len(scored) == 1 or r0 - scored[1][0] >= 0.05):
                    if di0 and (r0 < 0.8 or len(scored) > 1 and r0 - scored[1][0] < 0.25):
                        continue
                    src = src_of(objs.get(n0))
                    rows.append((f"{sa:#010x}", n0, s_end - sa, len(seg), f"similar {r0:.2f}", src))
                    named_names.add(n0)
                    taken.add(sa)
                    covered += s_end - sa
                    by_src[src][0] += 1
                    by_src[src][1] += s_end - sa
                    added3 += 1
        print(f"  (similarity pass: {added3} more)")
        if len(rows) == _before:
            break
    # pass 4, ordered: between two named neighbours the linker keeps the object order, so what is unnamed there in the stock image is matched to
    # the reference's unnamed functions between the same two, as an order-preserving alignment on mnemonics. Accepted at a mnemonic ratio
    # >= 0.6 (>= 0.8 without an agreeing callee, >= 0.85 under 12 instructions), no disagreeing callee, and 0.1 over any other pairing.
    if not a.elf.endswith(".a"):
        import difflib
        ref_by_addr = sorted(funcs, key=lambda f: f[1])
        ref_pos = {}
        for i, (name, _, _) in enumerate(ref_by_addr):
            ref_pos.setdefault(name, i)
        named_at = {int(r[0], 16): r[1] for r in rows}
        used = set(named_at.values())
        s_starts = sorted(stock_function_starts(s_insns, base, buf) | set(named_at))
        anchors = [(sa, named_at[sa]) for sa in s_starts if sa in named_at and named_at[sa] in ref_pos]
        added = 0
        for (a0, n0), (a1, n1) in zip(anchors, anchors[1:]):
            gap = [x for x in s_starts if a0 < x < a1 and x not in named_at]
            p0, p1 = ref_pos[n0], ref_pos[n1]
            if not gap or not 1 < p1 - p0 <= 25 or len(gap) > 20:
                continue
            cands = [f for f in ref_by_addr[p0 + 1:p1] if f[0] not in used]
            scored = {}
            for sa in gap:
                nx = min((x for x in s_starts if x > sa), default=base + len(buf))
                i0 = addr_idx.get(sa)
                if i0 is None:
                    continue
                seg = [x for x in s_insns[i0:i0 + 3000] if x[0] < nx]
                smn = [x[2] for x in seg]
                for c, (name, ra, code) in enumerate(cands):
                    ri = disasm(m, code, ra)
                    if len(ri) < 4 or not 0.6 <= len(ri) / max(1, len(smn)) <= 1.6:
                        continue
                    ag, di = callee_check(seg, ri, named_at, ref_name_at)
                    if di:
                        continue
                    ra_ = difflib.SequenceMatcher(None, smn, [x[2] for x in ri], autojunk=False).ratio()
                    if ra_ >= (0.85 if len(ri) < 12 else 0.6 if ag else 0.8):
                        scored[sa, c] = (ra_, nx - sa, len(seg))
            for (sa, c), (ra_, size, ni) in sorted(scored.items(), key=lambda kv: -kv[1][0]):
                if any(o[0] >= ra_ - 0.1 for k, o in scored.items() if (k[0] == sa) != (k[1] == c)):
                    continue                               # (another pairing of either is about as good)
                name = cands[c][0]
                if sa in named_at or name in used:
                    continue
                done = [(x, ref_pos[named_at[x]]) for x in gap if x in named_at]
                if any((x < sa) != (q < ref_pos[name]) for x, q in done):
                    continue                               # (order not preserved)
                src = src_of(objs.get(name))
                rows.append((f"{sa:#010x}", name, size, ni, f"ordered {ra_:.2f}", src))
                named_at[sa] = name
                used.add(name)
                covered += size
                by_src[src][0] += 1
                by_src[src][1] += size
                added += 1
        print(f"  (ordered pass: {added} more)")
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
