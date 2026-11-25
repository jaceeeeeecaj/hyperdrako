#!/usr/bin/env python3
"""zcheck.py -- how far zmatch / zfuncs can be trusted, measured on reference builds whose symbols are known (run in /root/zref, its venv).
    starts: function starts found by zfuncs against the symbol table      prec: a known build named from differently configured ones
    loo: 40 % of the reference functions hidden (stand-ins for vendor code): how many hidden functions still get a name (must stay ~1 %)
    zcheck.py starts|prec|loo [REF ...]"""
import contextlib, csv, io, os, random, subprocess, sys, tempfile
from collections import Counter, defaultdict
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE)]
import zfuncs, zmatch
from elftools.elf.elffile import ELFFile
S = "build/kitchen_sof/zephyr/zephyr"


def truth():
    t = defaultdict(set)
    for s in ELFFile(open(S + ".elf", "rb")).get_section_by_name(".symtab").iter_symbols():
        if s["st_info"]["type"] == "STT_FUNC":
            t[s["st_value"] & ~1].add(s.name.split(".")[0])
    return t


def run(ref, hidden=0.0, seed=0):
    orig, hid = zmatch.load_ref, set()
    def load(e, m):
        f, o = orig(e, m)
        names = sorted({x[0].split(".")[0] for x in f})
        hid.update(random.Random(seed).sample(names, int(hidden * len(names))))
        return [x for x in f if x[0].split(".")[0] not in hid], o
    zmatch.load_ref = load
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            return zmatch.main([S + ".hex", f"build/{ref}/zephyr/zephyr.elf", f"build/{ref}/zephyr/zephyr.map"]), hid
    finally:
        zmatch.load_ref = orig


T, mode, refs = truth(), sys.argv[1], sys.argv[2:] or ["x_pmd"]
if mode == "starts":
    e = ELFFile(open(S + ".elf", "rb"))
    segs = [(s["p_paddr"], s.data()) for s in e.iter_segments() if s["p_type"] == "PT_LOAD" and s["p_filesz"] and s["p_paddr"] >= 0xE000000]
    base = min(p for p, _ in segs); buf = bytearray(max(p + len(d) for p, d in segs) - base)
    for p, d in segs:
        buf[p - base:p - base + len(d)] = d
    got = zfuncs.starts(zmatch.disasm(zmatch.md(), bytes(buf), base), base, bytes(buf))
    for n, g in zip(("called", "pointer", "tail call"), got):
        print(f"{n}: {len(g)}, {len(g & set(T))} true")
    print(f"recall {len(set().union(*got) & set(T))} of {sum(base <= t < base + len(buf) for t in T)}")
else:
    tot = Counter()
    for ref in refs:
        for seed in range(4 if mode == "loo" else 1):
            rows, hid = run(ref, 0.4 if mode == "loo" else 0.0, seed)
            for r in rows:
                t = T[int(r[0], 16)]
                good = r[1].split(".")[0] in t
                tot[r[4].split()[0], "right" if good else "wrong"] += 1
                if not good:
                    print("  wrong", r[0], r[1], r[4], r[3], "insns; is", t)
    for k in sorted(tot):
        print(*k, tot[k])
