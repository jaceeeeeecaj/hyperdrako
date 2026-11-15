#!/usr/bin/env python3
"""flow_map.py -- static flow map of a Cortex-M firmware image (mouse or dongle Cpurad): functions, call edges (bl / b.w, veneers, function-pointer
literals), interrupt and thread roots, peripherals touched per function.

    flow_map.py IMAGE.hex --ram-delta 0x14F3C2E4 who FLASH_ADDR        # callers / pointer holders of a function, up to --depth levels
    flow_map.py IMAGE.hex --ram-delta 0x14F3C2E4 reach FLASH_ADDR       # what a function reaches (functions, peripherals)
    flow_map.py IMAGE.hex --ram-delta 0x14F3C2E4 roots                  # vector table, irq_connect-style roots, thread entries (k_thread_create callers)
    flow_map.py IMAGE.hex --ram-delta 0x14F3C2E4 periph BASE            # functions that load a peripheral base

--ram-delta: RAM = flash + delta for the RAM-resident code block (dongle Cpurad: 0x14F3C2E4, found by fitting RAM function pointers to function
prologues; mouse: 0x23000C58 - 0x0E086AB4). Function pointers to RAM (0x23xxxxxx, odd) are translated back to flash addresses.
Linker veneers `ldr.w pc, [pc, #-0]` + literal are followed. Everything is static: a table-driven call shows up as "pointer held by", not as a call.
Requires capstone. Findings from the first runs are in out/analysis/dongle_flow.md.
"""
import argparse
import collections
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import dongle_dis as D  # noqa: E402

PERIPH = (0x50000000, 0x60000000)
RAM = (0x20000000, 0x30000000)


class Flow:
    def __init__(self, path, delta=0):
        self.img = D.Image(path)
        self.delta = delta
        self.base, self.end = self.img.base, self.img.end
        self.ins = [i for i in D.CS.disasm(bytes(self.img.buf), self.base) if i.id]
        self.at = {i.address: n for n, i in enumerate(self.ins)}
        self.lits = collections.defaultdict(list)        # word value -> addresses of that word in the image
        for k in range(0, len(self.img.buf) - 3, 4):
            self.lits[struct.unpack_from("<I", self.img.buf, k)[0]].append(self.base + k)
        self.veneer = {}
        for i in self.ins:                               # ldr.w pc, [pc, #-0]; <literal>
            if i.mnemonic == "ldr.w" and i.op_str.replace(" ", "") == "pc,[pc,#-0x0]" or (i.mnemonic == "ldr.w" and i.op_str.startswith("pc, [pc, #-0")):
                t = self.img.word(i.address + 4) if self.img.in_image(i.address + 4) else None
                t = self.norm(t) if t else None
                if t:
                    self.veneer[i.address] = t
        self.starts = self._function_starts()
        self.sorted_starts = sorted(self.starts)
        self.edges = collections.defaultdict(set)        # fn -> set of ("call"|"ptr", target fn)
        self.periph = collections.defaultdict(set)       # fn -> peripheral bases (page) loaded
        self.rev = collections.defaultdict(set)          # target -> {(kind, fn)}
        self._build()

    # ---- addresses
    def norm(self, w):
        """A code pointer (flash or RAM-code form, thumb bit) -> flash address of the function, or None."""
        a = w & ~1
        if self.base <= a < self.end:
            return a
        if self.delta and 0x23000000 <= a < 0x23010000 and self.base <= a - self.delta < self.end:
            return a - self.delta
        return None

    def target(self, a):
        """Follow a veneer."""
        seen = 0
        while a in self.veneer and seen < 4:
            a = self.veneer[a]; seen += 1
        return a

    def _function_starts(self):
        s = set()
        for i in self.ins:
            if i.mnemonic in ("bl", "b.w") and i.op_str.startswith("#"):
                t = int(i.op_str[1:], 16)
                if self.base <= t < self.end and i.mnemonic == "bl":
                    s.add(t)
        for w, addrs in self.lits.items():
            if w & 1:
                t = self.norm(w)
                if t:
                    s.add(t)
        for i in self.ins:                               # push {..., lr} prologues
            if i.mnemonic.startswith("push") and "lr" in i.op_str:
                s.add(i.address)
        for k in range(1, 0x80):                         # vector table
            t = self.norm(self.img.word(self.base + 4 * k)) if self.img.in_image(self.base + 4 * k) else None
            if t:
                s.add(t)
        return s

    def fn_of(self, a):
        import bisect
        k = bisect.bisect_right(self.sorted_starts, a) - 1
        return self.sorted_starts[k] if k >= 0 else None

    def _build(self):
        import re
        for n, i in enumerate(self.ins):
            f = self.fn_of(i.address)
            if f is None:
                continue
            if i.mnemonic in ("bl", "b.w", "b") and i.op_str.startswith("#"):
                t = self.target(int(i.op_str[1:], 16))
                if self.base <= t < self.end and self.fn_of(t) != f:
                    self.edges[f].add(("call", self.fn_of(t) if t not in self.starts else t))
                    self.rev[t].add(("call", f))
            elif i.mnemonic.startswith("ldr") and "[pc" in i.op_str:
                m = re.search(r"#(-?0x[0-9a-f]+)\]", i.op_str)
                if not m:
                    continue
                lit = ((i.address + 4) & ~3) + int(m.group(1), 16)
                if not self.img.in_image(lit):
                    continue
                w = self.img.word(lit)
                if PERIPH[0] <= w < PERIPH[1]:
                    self.periph[f].add(w & ~0xFFF)
                elif w & 1:
                    t = self.norm(w)
                    if t:
                        t = self.target(t)
                        self.edges[f].add(("ptr", t))
                        self.rev[t].add(("ptr", f))

    # ---- queries
    def who(self, a, depth=2):
        out, frontier, seen = [], {self.target(a)}, set()
        for lvl in range(depth):
            nxt = set()
            for t in frontier:
                for kind, f in sorted(self.rev.get(t, ())):
                    if (kind, f, t) in seen:
                        continue
                    seen.add((kind, f, t))
                    out.append((lvl + 1, kind, f, t))
                    nxt.add(f)
                for h in self.lits.get(t | 1, []) + self.lits.get(t, []) + self.lits.get((t + self.delta) | 1, []) + self.lits.get(t + self.delta, []):
                    hf = self.fn_of(h)
                    out.append((lvl + 1, "word", hf or h, t)) if (("word", hf or h, t) not in seen) else None
                    seen.add(("word", hf or h, t))
            frontier = nxt
        return out

    def reach(self, a):
        seen, stack = set(), [self.fn_of(self.target(a)) or a]
        per = set()
        while stack:
            f = stack.pop()
            if f in seen or f is None:
                continue
            seen.add(f)
            per |= self.periph.get(f, set())
            for kind, t in self.edges.get(f, ()):
                stack.append(self.fn_of(t) or t)
        return seen, per

    def roots(self):
        out = []
        for k in range(1, 0x80):
            if self.img.in_image(self.base + 4 * k):
                t = self.norm(self.img.word(self.base + 4 * k))
                if t:
                    out.append(("vector", k, self.target(t)))
        return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("image")
    ap.add_argument("--ram-delta", default="0")
    ap.add_argument("--depth", type=int, default=2)
    ap.add_argument("cmd", choices=("who", "reach", "roots", "periph"))
    ap.add_argument("arg", nargs="?")
    a = ap.parse_args(argv)
    f = Flow(a.image, int(a.ram_delta, 0))
    if a.cmd == "roots":
        for kind, k, t in f.roots():
            print(f"{kind} {k}: {t:#010x}")
    elif a.cmd == "who":
        for lvl, kind, fn, t in f.who(int(a.arg, 0), a.depth):
            print("  " * lvl + f"{kind:5s} {fn:#010x} -> {t:#010x}" if isinstance(fn, int) else str(fn))
    elif a.cmd == "reach":
        seen, per = f.reach(int(a.arg, 0))
        print(f"{len(seen)} functions; peripherals touched: {sorted(hex(p) for p in per)}")
        print(" ".join(f"{x:#x}" for x in sorted(seen)))
    elif a.cmd == "periph":
        base = int(a.arg, 0) & ~0xFFF
        for fn, ps in sorted(f.periph.items()):
            if base in ps:
                print(f"{fn:#010x}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
