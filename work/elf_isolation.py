#!/usr/bin/env python3
"""elf_isolation.py A.elf B.elf -- plan/55 T6 on two linked builds (the relinker's /tmp/relink_*/a.elf right after each build): does B (a build
with a tangential feature) keep every function and variable of A (the build without it) at the same address with the same instructions?

Prints the symbols only in one build, the ones that moved, the ones at the same address with different instructions (objdump, so a branch
whose target moved counts), and the RAM layout (r_data / r_bss / r_noinit from the link maps next to the ELFs, when present). A moved
symbol or a stock RAM base that moved is a T6 failure; a different instruction is one unless it is a declared gate site or the difference is
explained (e.g. two of the linker's veneers trading places inside one cache line, 2026-12-11).

    python3 work/elf_isolation.py /tmp/x/rx_plain.elf /tmp/x/rx_ota.elf [--hot radio_irq,slot_next,rx_dispatch]
(first written for the receiver's bulk mode taking its interrupts by vector, 2026-12-11; plan/55's work/hotdiff.py, on hex files with the
tier registry, is still to write)
"""
import argparse, os, re, subprocess, sys
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "out")]


def nm(elf):
    import relink
    out = {}
    for line in subprocess.run([relink.SDK + "nm", "-S", "--defined-only", elf], capture_output=True, text=True, check=True).stdout.splitlines():
        p = line.split()
        if len(p) == 4: out[p[3]] = (int(p[0], 16), int(p[1], 16), p[2])
        elif len(p) == 3: out.setdefault(p[2], (int(p[0], 16), 0, p[1]))
    return out


def disasm(elf):
    import relink
    text = subprocess.run([relink.SDK + "objdump", "-d", elf], capture_output=True, text=True, check=True).stdout
    fn, cur = {}, None
    for line in text.splitlines():
        m = re.match(r"^([0-9a-f]+) <(.+)>:$", line)
        if m: cur = m.group(2); fn[cur] = []; continue
        if cur and re.match(r"^\s+[0-9a-f]+:", line): fn[cur].append(re.sub(r"\s+", " ", line.strip()))
    return fn


def ram_bases(elf):
    mp = os.path.join(os.path.dirname(elf), "a.map") if not os.path.exists(elf[:-4] + ".map") else elf[:-4] + ".map"
    if not os.path.exists(mp): return None
    t = open(mp).read()
    return {k: int(v, 16) for v, k in re.findall(r"^\s+0x([0-9a-f]+)\s+(r_data|r_bss|r_noinit)\s", t, re.M)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("a"); ap.add_argument("b"); ap.add_argument("--hot", default="", help="names to report one by one")
    a = ap.parse_args(argv)
    A, B = nm(a.a), nm(a.b); DA, DB = disasm(a.a), disasm(a.b)
    both = set(A) & set(B)
    moved = sorted(n for n in both if A[n][0] != B[n][0])
    code = sorted(n for n in both if A[n][0] == B[n][0] and n in DA and n in DB and DA[n] != DB[n])
    print(f"in both: {len(both)}; only in A: {sorted(set(A) - set(B))}; only in B: {sorted(set(B) - set(A))}")
    print(f"MOVED ({len(moved)}): " + ", ".join(f"{n} {A[n][0]:#x}->{B[n][0]:#x}" for n in moved))
    print(f"same address, different instructions ({len(code)}): {code}")
    ra, rb = ram_bases(a.a), ram_bases(a.b)
    if ra and rb:
        print("RAM layout: " + ("same " + str({k: hex(v) for k, v in ra.items()}) if ra == rb else f"DIFFERENT A {ra} B {rb}"))
    for n in [x for x in a.hot.split(",") if x]:
        print(f"  {n}: {'absent' if n not in A else 'MOVED' if n in moved else 'different' if n in code else 'identical'}")
    return 1 if moved or (ra and rb and ra != rb) else 0


if __name__ == "__main__":
    sys.exit(main())
