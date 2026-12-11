#!/usr/bin/env python3
"""relink.py -- the stock image as a tree of relocatable units (plan/26): units = functions with their pools, data objects; every reference between units symbolic.
    relink.py split mouse|dongle     analysis only: coverage of the separation code / pool / table / data, references, what is unexplained
    relink.py build mouse|dongle [--shift N] [--out HEX]   assemble + link; without --shift it must equal stock byte for byte
Code is found by following control flow from every known start (vectors, names, branch targets, odd pointers), never by a linear sweep."""
import argparse, bisect, collections, csv, os, re, struct, subprocess, sys
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE); Z = os.path.join(ROOT, "out", "analysis", "zmap")
sys.path[:0] = [HERE, os.path.join(ROOT, "out"), ROOT]
import capstone, motion_patch as mp, stockdiff as sd  # noqa: E402
CS = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB | capstone.CS_MODE_MCLASS)
RAMCODE = {"mouse": (0x23000C58, 0x23003820), "dongle": (0x230007A0, 0x230026E0)}
DATA = {"mouse": (0x0E08967C, 0x2648), "dongle": (0x0E0C63FC, 0x1BF8)}        # .data's flash image
VECT = {"mouse": 16 + 471, "dongle": 16 + 471}
COND = "eq|ne|hs|lo|mi|pl|vs|vc|hi|ls|ge|lt|gt|le|cs|cc"
INS = {}
RAMS = {"mouse": dict(data=(0x23003820, 0x23005E68), bss=(0x23005E70, 0x2300BD30), noinit=(0x2300BD31, 0x23024000)), "dongle": dict(data=(0x230026E0, 0x230042D8), bss=(0x230042E0, 0x23008438), noinit=(0x23008439, 0x23020000))}
MPU = {"mouse": (0x0E085E4C, 0x23000C60), "dongle": (0x0E0C3BDC, 0x230007A0)}      # the MPU's RAM-code region: the word with its size, its start


# functions reached only through b.w tail calls (a call would make them starts): listed, so a neighbour our C replaces does not take them along
# (the link then fails "undefined reference to L_<a>", the sign of another one). 0x23001480: from 0x230017E8's switch, after gpio_dispatch (2026-12-03)
EXTRA_STARTS = {"mouse": {0x23001480}}


class Split:
    """Addresses here are run addresses (RAM code at its RAM address)."""
    def __init__(self, dev, path=None):
        self.dev, self.path, self.img = dev, path, mp.Img(dev, path); i = self.img      # (path: a module build's hex: its appended code is units too)
        self.stock_end = i.base + len(mp.Img(dev).buf); self.xlo = (self.stock_end + 15) & ~15 if dev == "mouse" else self.stock_end
        self.base, self.end = i.base, i.base + len(i.buf); self.rlo, self.rhi = RAMCODE[dev]; self.rfl = i.fl
        self.dfl, self.dn = DATA[dev]
        self.kind, self.why = {}, {}                       # halfword -> 'c' first halfword of an instruction, 'C' rest, 'p' pool, 't' table
        self.insn, self.calls, self.lits, self.tabs, self.bad = {}, collections.defaultdict(set), {}, {}, []
        self.starts = set(); self.atabs = {}; self.adrs = {}; self.noret_hits = set(); self.conf = set()

    def incode(self, a): return self.base + 4 * VECT[self.dev] <= a < self.rodata() or self.rlo <= a < self.rhi or self.xlo <= a < self.end

    def w(self, a): return struct.unpack("<I", self.img.get(a, 4))[0]

    def seed(self):
        i, todo = self.img, set()
        for k in range(VECT[self.dev]):
            v = self.w(self.base + 4 * k)
            if v & 1 and self.incode(v & ~1): todo.add(v & ~1)
        for r in csv.DictReader(open(f"{Z}/class_{self.dev}.csv")):
            a = i.run(int(r["addr"], 16))
            if r["class"] in ("named", "in_c", "read") and self.incode(a): todo.add(a)
            elif r["code_bytes"] == "4" and self.incode(a):      # (a lone `b.w` veneer's target is a function too: 0x0E07DA0C -> 0x0E06C58C, which
                x = next(CS.disasm(i.get(a, 4), a), None)          #  otherwise shared 0x0E06C348's unit, replaced by our C since vendor batch 12)
                if x is not None and x.mnemonic == "b.w" and self.incode(int(x.op_str[1:], 0)): todo.add(int(x.op_str[1:], 0))
        todo |= {f.addr for f in sd.FNS[self.dev]}
        todo |= EXTRA_STARTS.get(self.dev, set())            # (functions reached only by tail-call jumps: not found as starts, they share a neighbour's unit)
        import glob
        srcs = [os.path.join(ROOT, "fw", "motion", f"{self.dev}_motion.c")] + glob.glob(os.path.join(ROOT, "fw", self.dev, "*.[cS]")) + (glob.glob(os.path.join(ROOT, "fw", "sensor", "*.c")) if self.dev == "mouse" else [])
        for f in srcs:                                     # (what our C calls)
            t = open(f).read(); todo |= {int(x, 16) for x in re.findall(r"(?:EXT\(|S_)(0x[0-9A-F]{8})", t)}
        return todo

    def walk(self, todo):
        todo = list(todo)
        while todo:
            s = todo.pop(); self.flow(s, todo)

    def flow(self, s, todo):
        st = [(s, None)]
        while st:
            a, _ = st.pop(); prev = []
            while True:
                if a in self.insn: break
                if not self.incode(a): self.bad.append((a, "flow out of the code")); break
                if self.kind.get(a) and prev and prev[-1].mnemonic == "bl" and self.kind[a] in "pat": self.noret_hits.add(int(prev[-1].op_str[1:], 0)); break
                if self.kind.get(a): self.bad.append((a, f"flow into {self.kind[a]}")); break
                x = next(CS.disasm(self.img.get(a, 4), a), None)
                if x is None:
                    h = struct.unpack("<H", self.img.get(a, 2))[0]
                    self.bad.append((a, f"undecodable {self.img.get(a, 4).hex()}")); break
                self.insn[a] = x; self.kind[a] = "c"
                for k in range(2, x.size, 2): self.kind[a + k] = "C"
                m = x.mnemonic.split(".")[0]; op = x.op_str; t = re.search(r"#(0x[0-9a-f]+|\d+)$", op)
                q = re.search(r"\[pc, #-?(0x[0-9a-f]+|\d+)\]", op)
                if q and m.startswith(("ldr", "ldrd", "vldr")):
                    neg = "#-" in q[0]; lit = ((a + 4) & ~3) + (-1 if neg else 1) * int(q[1], 0); n = 8 if m == "ldrd" or "d" in op[:2] and m == "vldr" else 4
                    if not (lit == (a + 4) & ~3 and "pc," in op[:3] and False): self.lits[a] = (lit, n)
                    for k in range(0, n, 2):
                        if self.kind.get(lit + k) in ("c", "C"): self.bad.append((a, f"literal in code {lit:#x}")); self.conf.add(lit + k)
                        self.kind[lit + k] = "p"
                if m == "adr" and self.addr_table(a, x, prev, st): prev.append(x); a += x.size; continue
                if m == "adr" and re.search(r", #(0x[0-9a-f]+|\d+)$", op):      # an address near by, in the same unit (tied)
                    v = ((a + 4) & ~3) + int(op.split("#")[1], 0); self.adrs[a] = v
                elif m == "adr" or (m in ("add", "addw", "sub", "subw") and re.search(r", pc, #", op)):
                    self.bad.append((a, f"adr {x.mnemonic} {op}"))
                if m in ("tbb", "tbh"): self.table(a, x, prev, st); break
                if m == "bl" and t:
                    v = int(t[1], 0); self.calls[a].add(v)
                    if self.incode(v): todo.append(v); self.starts.add(v)
                    if self.noret(v): break
                elif t and (m in ("cbz", "cbnz") or re.fullmatch(f"b({COND})", m)): st.append((int(t[1], 0), a)); self.calls[a].add(int(t[1], 0))
                elif m == "b" and t: self.calls[a].add(int(t[1], 0)); st.append((int(t[1], 0), a)); break
                elif m in ("bx", "udf") or m.startswith("pop") and "pc" in op or m.startswith("ldm") and "pc}" in op or m.startswith("ldr") and op.startswith("pc,"):
                    if not self.init_it(prev): break
                elif m == "mov" and op.startswith("pc,"): self.bad.append((a, "mov pc")); break
                prev.append(x); a += x.size

    def init_it(self, prev):                               # inside an IT block: execution goes on
        for n, x in enumerate(reversed(prev[-4:])):
            if re.fullmatch(r"it[te]{0,3}", x.mnemonic): return len(x.mnemonic) - 1 > n
        return False

    NORET = {"mouse": set(), "dongle": set()}
    def noret(self, v): return v in self.NORET[self.dev]

    def addr_table(self, a, x, prev, st):
        """`adr rT, table ; ldr.w pc, [rT, rI, lsl #2]`: a table of absolute (odd) code addresses behind it."""
        rt, off = x.op_str.split(", #"); lo = ((a + 4) & ~3) + int(off, 0)
        y = next(CS.disasm(self.img.get(a + x.size, 4), a + x.size), None)
        if y is None or not y.mnemonic.startswith("ldr") or not re.match(rf"pc, \[{rt}, r\w+, lsl #2\]", y.op_str): return False
        n = None
        for z in reversed(prev[-10:]):
            if z.mnemonic.startswith("cmp") and "#" in z.op_str: n = int(z.op_str.split("#")[1], 0) + 1; break
        if n is None: self.bad.append((a, "address table without a bound")); return True
        k = 0
        while k < n:
            v = self.w(lo + 4 * k)
            if not v & 1 or not self.incode(v & ~1): self.bad.append((a, f"address table entry {k} of {n} is {v:#x}")); break
            st.append((v & ~1, a)); self.kind[lo + 4 * k] = self.kind[lo + 4 * k + 2] = "a"; k += 1
        self.atabs[a] = (lo, k)
        return True

    def table(self, a, x, prev, st):
        z = 1 if x.mnemonic.startswith("tbb") else 2
        lo, n = a + 4, None
        for y in reversed(prev[-8:]):
            if y.mnemonic.startswith("cmp") and "#" in y.op_str: n = int(y.op_str.split("#")[1], 0) + 1; break
        if n is None: self.bad.append((a, "table without a bound")); return
        # the bound of `cmp; bhi` is inclusive, of `bhs` / `blo` exclusive
        bx = [y.mnemonic for y in prev[-8:] if y.mnemonic.startswith(("bhi", "bhs", "bls", "blo"))]
        if bx and bx[-1].startswith(("bhs",)): n -= 1
        ent = [int.from_bytes(self.img.get(lo + z * k, z), "little") for k in range(n)]
        self.tabs[a] = (lo, z, n)
        for k in range(0, (n * z + 1) // 2 * 2, 2): self.kind[lo + k] = "t"
        for e in ent: st.append((lo + 2 * e, a))

    def data_pointers(self):
        """odd words in constants, .data and pools that point at code"""
        out = set()
        for a in [*range(self.base, self.rfl, 4), *range(self.rfl + self.rhi - self.rlo, self.stock_end - 3, 4)]:
            if self.kind.get(a) in ("c", "C", "t"): continue
            v = struct.unpack("<I", self.img.buf[a - self.base:a - self.base + 4])[0]
            if v & 1 and self.incode(v & ~1) and (a >= self.rodata() or self.kind.get(a) == "p"): out.add(v & ~1)
        for a in range(self.rfl + self.rhi - self.rlo + 2, self.stock_end - 3, 4):     # packed tables in .data: only a push is believed
            v = struct.unpack("<I", self.img.buf[a - self.base:a - self.base + 4])[0]
            if v & 1 and self.incode(v & ~1) and not self.kind.get((v & ~1) + 1) and (self.img.get(v & ~1, 2)[1] in (0xB4, 0xB5) or self.img.get(v & ~1, 2) == b"\x2d\xe9"): out.add(v & ~1)
        for a in [*range(self.rlo, self.rhi, 4), *range(self.xlo + 3 & ~3, self.end - 3, 4)]:
            if self.kind.get(a) == "p" and self.w(a) & 1 and self.incode(self.w(a) & ~1): out.add(self.w(a) & ~1)
        for v, n in self.lits.values():
            if v % 4 and self.w(v) & 1 and self.incode(self.w(v) & ~1): out.add(self.w(v) & ~1)
        return out

    extra = collections.defaultdict(set)

    def find_pairs(self):
        """movw / movt that build one address: {address of either: (value, partner)}"""
        ins = sorted(a for a in self.insn if self.insn[a].mnemonic in ("movw", "movt", "mov.w") or 1)
        for k, a in enumerate(ins):
            x = self.insn[a]
            if x.mnemonic != "movw": continue
            rd, lo = x.op_str.split(", #")
            for b in ins[k + 1:k + 10]:
                y = self.insn[b]
                if y.mnemonic == "movt" and y.op_str.split(", #")[0] == rd:
                    self.pairs[a] = self.pairs[b] = (int(y.op_str.split("#")[1], 0) << 16 | int(lo, 0), b if b != a else a); break
                if y.op_str.split(",")[0] == rd and not y.mnemonic.startswith(("str", "cmp", "tst")): break

    def unreached(self):
        """functions nothing refers to: a gap in the code that begins with a push"""
        out = set()
        for lo, hi in ((self.base + 4 * VECT[self.dev], self.rodata()), (self.rlo, self.rhi)):      # (not the modules': what they append is called)
            a = lo
            while a < hi:
                if not self.kind.get(a) and (a == lo or self.kind.get(a - 2) or self.img.get(a - 2, 2) in (b"\0\0", b"\0\xbf")):
                    h = self.img.get(a, 2)
                    if h[1] in (0xB4, 0xB5) or self.img.get(a, 4)[:2] == b"\x2d\xe9": out.add(a)
                a += 2
        return out

    def rodata(self): return {"mouse": 0x0E084EB0, "dongle": 0x0E0C31F0}[self.dev]

    def run(self):
        self.pairs = {}
        self.starts |= self.seed() | self.extra[self.dev, self.path]; todo = self.starts
        while todo:
            self.walk(todo); self.find_pairs(); new = {v for v in self.data_pointers() | {v & ~1 for v, _ in self.pairs.values() if v & 1 and self.incode(v & ~1)} if v not in self.insn}; new = {v for v in new if not self.kind.get(v)}
            self.starts |= new; todo = new
        more = self.unreached()
        if more - self.starts:
            self.extra[self.dev, self.path] |= more; self.starts |= more; self.walk(more); return self.run()
        # code that runs into a literal found later: the call in front of it does not return
        for c in self.conf:
            x = next((self.insn[c - k] for k in (0, 2) if c - k in self.insn), None)
            b = x.address if x else c
            for _ in range(6):                             # back over the wrongly decoded words to the call
                pr = next((self.insn[b - k] for k in (2, 4) if b - k in self.insn and self.insn[b - k].size == k), None)
                if pr is None: break
                if pr.mnemonic == "bl": self.noret_hits.add(int(pr.op_str[1:], 0)); break
                b = pr.address
        if self.noret_hits - self.NORET[self.dev]:
            self.NORET[self.dev] |= self.noret_hits; self.__init__(self.dev, self.path); return self.run()
        return self


def report(s):
    n = collections.Counter(); gaps = []
    for lo, hi in ((s.base + 4 * VECT[s.dev], s.rodata()), (s.rlo, s.rhi), (s.xlo, s.end)):
        a = lo
        while a < hi:
            k = s.kind.get(a)
            if k: n["code" if k in "cC" else "pool" if k == "p" else "table"] += 2; a += 2; continue
            b = a
            while b < hi and not s.kind.get(b): b += 2
            raw = s.img.get(a, b - a)
            if b - a <= 2 and raw in (b"\x00\xbf", b"\0\0"): n["padding"] += b - a
            else: n["unexplained"] += b - a; gaps.append((b - a, a))
            a = b
    print(s.dev, dict(n), "starts", len(s.starts), "problems", len(s.bad), collections.Counter(re.sub(r"0x\w+|[0-9a-f]{8}", "", w)[:24] for _, w in s.bad).most_common(8))
    gaps.sort(reverse=True); print("  unexplained runs", len(gaps), [(hex(a), z) for z, a in gaps[:25]])
    for x in s.bad[:12]: print("   ", hex(x[0]), x[1])
    return gaps



def units(s):
    """[(lo, hi)] of the code regions: cut at every start, joined where something only a fixed distance can reach crosses a cut."""
    out = []
    for lo, hi in ((s.base + 4 * VECT[s.dev], s.rodata()), (s.rlo, s.rhi)) + (((s.xlo, s.end),) if s.end > s.xlo else ()):
        cut = sorted({lo} | {x for x in s.starts if lo < x < hi and s.kind.get(x) == "c"}); par = list(range(len(cut)))
        at = lambda a: bisect.bisect_right(cut, a) - 1
        join = []
        def tie(a, b):
            if lo <= a < hi and lo <= b < hi and at(a) != at(b): join.append((min(at(a), at(b)), max(at(a), at(b))))
            elif not (lo <= b < hi): s.bad.append((a, f"fixed reference leaves the region: {b:#x}"))
        for a, x in s.insn.items():
            if not lo <= a < hi: continue
            m = x.mnemonic
            for v in s.calls.get(a, ()):
                if x.size == 2 or m.startswith("cb") or (x.size == 4 and not (m.startswith("bl") or m.startswith("b"))): tie(a, v)
            if a in s.lits: tie(a, s.lits[a][0])
            if a in s.tabs: tie(a, s.tabs[a][0]); [tie(a, e) for e in tabent(s, a)]
            if a in s.atabs: tie(a, s.atabs[a][0])
            if a in s.adrs: tie(a, s.adrs[a])
            nx = a + x.size                                 # fall through into the next unit
            if at(nx) != at(a) and nx < hi and not ends(s, a): tie(a, nx)
        keep = [True] * len(cut)
        for i, j in join:
            for k in range(i + 1, j + 1): keep[k] = False
        c = [x for x, k in zip(cut, keep) if k] + [hi]
        out += list(zip(c, c[1:]))
    return out


def tabent(s, a):
    lo, z, n = s.tabs[a]
    return [lo + 2 * int.from_bytes(s.img.get(lo + z * k, z), "little") for k in range(n)]


def ends(s, a):
    x = s.insn[a]; m = x.mnemonic.split(".")[0]
    return m in ("b", "bx", "udf", "tbb", "tbh") or "pc}" in x.op_str or x.op_str.startswith("pc,") or m == "bl" and s.noret(int(x.op_str[1:], 0)) or s.kind.get(a + x.size) not in ("c", "C")


def names(s):
    n, used = {}, set()
    def put(a, nm):
        nm = re.sub(r"\W", "_", nm.split("|")[0]) or f"fn_{a:08x}"
        while nm in used or re.fullmatch(r"r\d+|sp|lr|pc", nm): nm += f"_{a:08x}"
        used.add(nm); n[a] = nm
    for f in sd.FNS[s.dev]: put(f.addr, f.name)
    for r in csv.DictReader(open(f"{Z}/class_{s.dev}.csv")):
        a = s.img.run(int(r["addr"], 16))
        if r["name"] and a not in n and s.kind.get(a) == "c": put(a, r["name"])
    return n


def ramexpr(dev, v):
    for name, (lo, hi) in RAMS[dev].items():
        if lo <= v <= hi: return name, v - (lo & ~1)


def emit(s, us, pad=0, order=None, drop=(), objs=None, ramdelta=0, mods=None):
    """(assembly, linker script): every unit its own section"""
    nm = names(s); lab = {}
    ulo = [u[0] for u in us]
    def unit_of(a): k = bisect.bisect_right(ulo_s, a) - 1; return us_s[k]
    us_s = sorted(us); ulo_s = [u[0] for u in us_s]
    ro, dlo = s.rodata(), s.dfl; rlma = s.rfl; after = s.rfl + s.rhi - s.rlo
    data_units = [("rodata", ro, rlma), ("databss", after, s.dfl + s.dn), ("tail", s.dfl + s.dn, s.xlo if s.end > s.xlo else s.end)]       # constants; what lies behind the RAM code's load image (.data's image and the rest)
    stat = collections.Counter(); targets = set()
    def sym(v, odd):
        """the symbolic form of address v (code: |1 handled by the caller), or None"""
        if s.incode(v):
            k = s.kind.get(v)
            if k == "c" or (not odd and k): targets.add(v); return f"L_{v:08x}"
            if not odd: targets.add(v); return f"L_{v:08x}" if v % 2 == 0 else None
            return None
        for name, lo, hi in data_units:
            if lo <= v < hi or v == hi == s.stock_end: return f"d_{name} + {v - lo}" if v != lo else f"d_{name}"
        if v == rlma: return "__ramcode_lma"
        return None
    def word(a, v):
        """a pointer-sized word at a"""
        if s.base <= v < s.end and v < s.base + 4 * VECT[s.dev]: return None
        if a == MPU[s.dev][0]: stat["MPU size"] += 1; return f".word r_data - {MPU[s.dev][1]:#x}"
        for name, (lo, hi) in RAMS[s.dev].items():          # RAM objects: the section's place + the offset (the order inside a section stays)
            if lo <= v <= hi:
                if v == hi and name != "noinit": RELOCATED.add(a); return f".word r_{name}_end"
                b = lo & ~1; stat[f"RAM {name}"] += 1; RELOCATED.add(a); return f".word r_{name} + {v - b}"
        if v & 1 and s.incode(v & ~1):
            y = sym(v & ~1, True)
            if y: stat["code pointers"] += 1; RELOCATED.add(a); return f".word {y} + 1"
            stat["odd, not code"] += 1; return None
        if s.incode(v) and v & 1 == 0:
            if s.rlo <= v < s.rhi and v != s.rlo: stat["even RAM-code words left alone"] += 1; return None
            if v == s.rlo: return None
            y = sym(v, False); stat["even code addresses"] += 1; RELOCATED.add(a); log.append((a, v)); return f".word {y}" if y else None
        y = sym(v, False)
        if y: stat["data pointers"] += 1; RELOCATED.add(a); return f".word {y}"
        return None
    log = []; body = {}; lit2 = {v for v, n in s.lits.values() if v % 4}      # (a module's `ldr.w pc` with its word on a halfword boundary)
    def code_unit(lo, hi):
        L, a = [], lo
        while a < hi:
            k = s.kind.get(a)
            if k == "c":
                x = s.insn[a]; m = x.mnemonic.split(".")[0]; v = next(iter(s.calls.get(a, ())), None)
                if v is not None and not lo <= v < hi:
                    cond = re.fullmatch(f"b({COND})", m)
                    if x.size == 4 and (m in ("bl", "b") or cond):
                        targets.add(v); L.append((a, f"{m}.w L_{v:08x}" if m != "bl" else f"bl L_{v:08x}", f"{x.mnemonic} {nm.get(v, hex(v))}")); stat["branches"] += 1; a += 4; continue
                if a in s.pairs:
                    w = word(a, s.pairs[a][0])
                    if w and m in ("movw", "movt"): stat["movw / movt"] += 1; L.append((a, f"{m} {x.op_str.split(',')[0]}, #:{'lower' if m == 'movw' else 'upper'}16:({w[6:]})", "")); a += 4; continue
                L.append((a, ".inst.w 0x%04x%04x" % struct.unpack("<HH", s.img.get(a, 4)) if x.size == 4 else ".inst.n 0x%04x" % struct.unpack("<H", s.img.get(a, 2)), f"{x.mnemonic} {x.op_str}")); a += x.size; continue
            if k in ("p", "a") and (a % 4 == 0 and a - 2 not in lit2 or a in lit2) and s.kind.get(a + 2) == k and a + 4 <= hi:
                w = word(a, s.w(a)); L.append((a, w and w.replace(".word", ".4byte") or f".word {s.w(a):#x}", "")); a += 4; continue
            if a + 1 == hi: L.append((a, ".byte 0x%02x" % s.img.get(a, 1)[0], "")); break      # (an odd end: a manifest)
            L.append((a, ".short 0x%04x" % struct.unpack("<H", s.img.get(a, 2)), "" if k else "padding")); a += 2
        return L
    us = [u for u in us if u[0] not in drop]
    for lo, hi in us: body[lo] = code_unit(lo, hi)
    dbody = {}
    for name, lo, hi in data_units:
        L, a = [], lo
        while a < hi:
            if a % 4 == 2 and a + 4 <= hi:                  # packed tables: a code pointer on a halfword boundary
                v = struct.unpack("<I", s.img.buf[a - s.base:a - s.base + 4])[0]
                if v & 1 and v & ~1 in s.starts: targets.add(v & ~1); stat["code pointers, packed"] += 1; RELOCATED.add(a); L.append((a, f".4byte L_{v & ~1:08x} + 1", "")); a += 4; continue
                L.append((a, ".short 0x%04x" % struct.unpack("<H", s.img.buf[a - s.base:a - s.base + 2]), "")); a += 2; continue
            if a % 4 == 0 and a + 4 <= hi and name == "databss":
                v = struct.unpack("<I", s.img.buf[a + 2 - s.base:a + 6 - s.base])[0] if a + 6 <= hi else 0
                if v & 1 and v & ~1 in s.starts: L.append((a, ".short 0x%04x" % struct.unpack("<H", s.img.buf[a - s.base:a - s.base + 2]), "")); a += 2; continue
            if a % 4 == 0 and a + 4 <= hi:
                w0 = struct.unpack("<I", s.img.buf[a - s.base:a - s.base + 4])[0]; w = word(a, w0); L.append((a, w or f".word {w0:#x}", "")); a += 4
            else: L.append((a, ".byte 0x%02x" % s.img.buf[a - s.base], "")); a += 1
        dbody[name] = L
    vec = []
    for k in range(VECT[s.dev]):
        v = s.w(s.base + 4 * k); w = word(s.base + 4 * k, v); vec.append((s.base + 4 * k, w or f".word {v:#x}", ""))
    out = ["\t.syntax unified", "\t.thumb", "\t.cpu cortex-m33", "\t.fpu fpv5-sp-d16", ""]
    def section(n, L, al, align, addrs):
        out.append(f'\t.section {n},"{al}",%progbits\n\t.balign {align}')
        if al == "ax": out.append(f"\t.global U_{L[0][0]:08x}\nU_{L[0][0]:08x}:")
        for a, t, c in L:
            if a in targets or a in nm or a in s.starts and al == "ax":
                fnc = a in s.starts and al == "ax"
                out.append((f"\t.thumb_func\n" if fnc else "") + f"\t.global L_{a:08x}\nL_{a:08x}:" + (f"\n\t.thumb_func\n\t.global S_0x{a:08X}\nS_0x{a:08X}:" if fnc else "") + (f"\n\t.global {nm[a]}\n{nm[a]}:" if a in nm and a in addrs else ""))
            if mods is not None and (a in mods["calls"] or a in mods.get("sites", {}) or a in mods.get("ptrs", {})): mods.setdefault("marks", {})[a] = len(out)
            out.append(f"\t{t}" + (f"\t@ {c}" if c else ""))
        if pad and al == "ax" and ".fl." in n: out.extend(["\t.inst.n 0xde00"] * (pad // 2))
    allc = {a for L in body.values() for a, _, _ in L}
    # an address in the middle of nothing (a target that is not at an emitted boundary)
    miss = {t for t in targets if t not in allc}
    out.append("\t.global d_vectors"); section(".vectors", vec, "a", 4, set())
    ru_ = set((mods or {}).get("ram_units", ()))           # (stock flash units placed in the RAM code: plan/27, the hot path from RAM)
    for lo, hi in us: section(f".text.{'ram' if lo >= 0x20000000 or lo in ru_ else 'ext' if lo >= s.xlo else 'fl'}.{lo:08x}", body[lo], "ax", 2, allc)
    for name in dbody:
        out.append(f'\t.global d_{name}'); out.append(f'\t.section .{name},"a",%progbits\n\t.balign 4\nd_{name}:')
        for a, t, _ in dbody[name]:
            if mods is not None and a in mods.get("ptrs", {}): mods.setdefault("marks", {})[a] = len(out)      # (a function pointer in constants or .data's image)
            out.append(f"\t{t}")
    if order is not None:
        import random
        us = list(us); fu = [u for u in us if u[0] < s.xlo]; xu = [u for u in us if s.xlo <= u[0] < 0x20000000]; ru = [u for u in us if u[0] >= 0x20000000 and u[0] != s.rlo]; first = [u for u in us if u[0] == s.rlo]
        r = random.Random(order); r.shuffle(fu); r.shuffle(ru); r.shuffle(xu); ru.sort(key=lambda u: u[0] % 4); us = fu + first + ru + xu      # (RAM code: the 4-aligned first, so nothing grows)
    ex = [u for u in us if s.xlo <= u[0] < 0x20000000 and u[0] not in ru_]
    fl = [u for u in us if u[0] < s.xlo and u[0] not in ru_]; rm = [u for u in us if u[0] >= 0x20000000] + [u for u in us if u[0] in ru_]
    if objs: objs = dict(objs, flash=[*objs["flash"], ".rodata .rodata.*"])
    k1, k2 = ("", "") if objs else ("KEEP(", ")")          # (with C: what nothing refers to any more goes)
    odd2 = {lo for lo, hi in us if lo % 4 and any(s.kind.get(a) in ("p", "a", "t") or a in s.adrs or a in s.lits for a in range(lo, hi, 2))}      # (pools in a unit that begins between words: it must stay between words)
    al = lambda lo: ". = ALIGN(4); " if lo % 4 == 0 else ". = ((. + 1) & ~3) + 2; " if lo in odd2 else ""
    rd = RAMS[s.dev]; D = f"{ramdelta:#x}"
    D = f"({D} + __ramcode_end - {s.rhi:#x})"      # the RAM code grew: everything behind it moves by a multiple of 64 (the stacks' alignment)
    S_ = s.rhi - s.rlo
    sz = {n: hi - (lo & ~1) for n, (lo, hi) in rd.items()}
    ramsyms = [f"  r_data = {rd['data'][0]:#x} + {D}; r_data_end = r_data + {sz['data']:#x} + SIZEOF(.cdata);", f"  r_bss = {rd['bss'][0]:#x} + {D} + ((SIZEOF(.cdata) + 63) & ~63); r_bss_end = r_bss + {sz['bss']:#x} + SIZEOF(.cbss);",
               f"  r_noinit = {rd['noinit'][0] & ~1:#x} + {D} + ((SIZEOF(.cdata) + 63) & ~63) + ((SIZEOF(.cbss) + 63) & ~63);"]
    ld = ["SECTIONS {", f"  . = {s.base:#x};", "  .flash : { KEEP(*(.vectors))"] + [f"    {al(lo)}{k1}*(.text.fl.{lo:08x}){k2}" for lo, _ in fl] + [f"    . = ALIGN(4); *({x})" for x in (objs or {}).get("flash", ())] + ["    . = ALIGN(4);" if pad else "", "    KEEP(*a.o(.rodata)) . = ALIGN(4); __ramcode_lma = .; }", f"  .ramcode {s.rlo:#x} : AT(__ramcode_lma) {{"] + [f"    {al(lo)}{k1 if lo != s.rlo else 'KEEP('}*(.text.ram.{lo:08x}){k2 if lo != s.rlo else ')'}" for lo, _ in rm] + [f"    . = ALIGN(4); *({x})" for x in (objs or {}).get("ram", ())] + ["    . = ALIGN(4); __ramcode_used = .; . = (. > {S_}) ? {S_} + ((. - {S_} + 63) & ~63) : {S_}; ".replace("{S_}", str(S_)) + "__ramcode_end = .; }", *ramsyms,
          "  .databss (__ramcode_lma + SIZEOF(.ramcode)) : AT(__ramcode_lma + SIZEOF(.ramcode)) { KEEP(*(.databss)) }",
          f"  .cdata (r_data + {sz['data']:#x}) : AT(LOADADDR(.databss) + SIZEOF(.databss)) {{ *(.data .data.*) . = ALIGN(8); }}", f"  .tail (LOADADDR(.databss) + SIZEOF(.databss) + SIZEOF(.cdata)) : AT(LOADADDR(.databss) + SIZEOF(.databss) + SIZEOF(.cdata)) {{ KEEP(*(.tail)) }}",
          "  .ext (ADDR(.tail) + SIZEOF(.tail)) : AT(ADDR(.tail) + SIZEOF(.tail)) {" + " ".join(f"{al(lo)}KEEP(*(.text.ext.{lo:08x}))" for lo, _ in ex) + (" . = ALIGN(4); *(.text.mod .text.mod.*) " if mods else "") + " }",
          "  .cold (ADDR(.ext) + SIZEOF(.ext)) : AT(ADDR(.ext) + SIZEOF(.ext)) { . = ALIGN(4); *(.text.cold .text.cold.*) }",   # (tangential modules, after
          # everything else and after the linker's veneers at the end of .ext: a build with them keeps every other address, plan/55 T6)
          f"  .cbss (r_bss + {sz['bss']:#x}) (NOLOAD) : {{ *(.bss .bss.*) . = ALIGN(8); }}", "}"]
    if mods is not None:                                   # (entries of `out` hold several lines)
        cnt, pos = 0, []
        for x in out: pos.append(cnt); cnt += x.count("\n") + 1
        mods["lines"] = {a: pos[k] for a, k in mods.get("marks", {}).items()}
    return "\n".join(out) + "\n", "\n".join(ld) + "\n", stat, miss, log


def _sdk():
    """The binutils of the same Zephyr SDK toolchain the C is compiled with (out/cbuild.py gcc(): .tools/arm-zephyr-eabi, HYPERDRAKO_GCC, ...)."""
    try:
        import cbuild
        return cbuild.gcc()[:-len("gcc")]
    except Exception:  # noqa: BLE001  (no toolchain: build() says so when it is needed)
        return "/root/zref/sdk/arm-zephyr-eabi/bin/arm-zephyr-eabi-"


SDK = _sdk()


def ram_text(dev, text):
    """C with stock's RAM addresses as symbol + offset: they follow the RAM's layout."""
    def ram(m):
        r = ramexpr(dev, int(m[1], 16)); return f"RAMA({r[0]}, {r[1]})" if r else m[0]
    return "\n".join(l if l.lstrip().startswith(("/*", "*")) else re.sub(r"\b(0x23[0-9A-Fa-f]{6})u?\b", ram, l) for l in text.split("\n"))


def c_replacements(dev, extra=(), defines=(), more=(), edit=None, motion=True, to_ram=(), exclude=()):
    """Our C: the motion path (fw/motion) and `more` = [(file, {C name: stock address})]: {"objs": [...], "names": {C name: stock address}, "sections": {"flash": [...], "ram": [...]}}.
    edit(file, text) may change a source's text (a build's values)."""
    import cbuild, tempfile
    t, objs, names, flash, ram = tempfile.mkdtemp(prefix="relink_c_"), [], {}, [], []
    keep = lambda n: (motion is True or n in motion) and n not in exclude   # (motion: True all, False none, or the names that replace stock's; exclude: never)
    files = ([(f"fw/motion/{dev}_motion.c", {f.name: f.addr for f in sd.FNS[dev] if keep(f.name)})] if motion else []) + list(more)
    for f, nm in files:
        src = os.path.join(ROOT, f); d = os.path.join(t, os.path.dirname(f)); os.makedirs(d, exist_ok=True)
        for h in os.listdir(os.path.dirname(src)):
            if h.endswith(".h"):
                x = open(os.path.join(os.path.dirname(src), h)).read(); open(os.path.join(d, h), "w").write(edit(os.path.join(os.path.dirname(f), h), x) if edit else x)
        os.makedirs(os.path.join(t, "fw", "motion"), exist_ok=True); import shutil
        for h in os.listdir(os.path.join(ROOT, "fw", "motion")):          # (m33.h, trace.h: included from other folders too)
            if h.endswith(".h"): shutil.copy(os.path.join(ROOT, "fw", "motion", h), os.path.join(t, "fw", "motion", h))
        text = open(src).read(); text = edit(f, text) if edit else text; p = os.path.join(t, f); open(p, "w").write(ram_text(dev, text))
        o = cbuild.compile_gcc([p], defines=["MOTION_IMAGE=1", "SRC_TREE=1", *defines], incs=[d]); names.update(nm); objs += o
        for x in cbuild.sections(o[0]):
            if x.startswith(".text."):
                n = x[6:]; (ram if n in to_ram else flash if n.startswith(("f_and", "far_")) or n in mp.TO_FLASH[dev] or nm.get(n, 0x23000000 if "motion/" in f else 0) < 0x20000000 else ram).append(x)   # (to_ram: flash functions of stock's moved into the RAM code, plan/27)
    if extra:
        o = cbuild.compile_gcc(list(extra), defines=["MOTION_IMAGE=1", "SRC_TREE=1"]); objs += o
        for k in o: ram += [x for x in cbuild.sections(k) if x.startswith(".text.")]
    unused = [f.name for f in sd.FNS[dev] if motion and not keep(f.name)]      # (in the object, not replacing stock's (left out, or excluded): renamed)
    return dict(objs=objs, names=names, sections=dict(flash=flash, ram=ram), unused=unused)


def apply_mods(s, asm, mods):
    """The modules' edits of the stock source: a call site calls ours; every reference to a wrapped function goes to ours, which can call the original."""
    L = asm.split("\n")
    for a, sy in mods["wraps"].items():
        n = 0
        for i, x in enumerate(L):
            if re.search(rf"\b(L_{a:08x}|S_0x{a:08X})\b", x) and not x.endswith(":") and ".global" not in x: L[i] = re.sub(rf"\b(L_{a:08x}|S_0x{a:08X})\b", sy, x); n += 1
        if a in mods.get("wraps_c", ()):                  # (our C replaces the wrapped function: its stock body is gone; our C is orig_<a>, build())
            assert not any(x == f"L_{a:08x}:" for x in L), f"wrap {a:#x}: replaced by our C, yet its stock body is still emitted"
            continue
        for i, x in enumerate(L):
            if x == f"L_{a:08x}:": L[i] = f"\t.thumb_func\n\t.global orig_{a:08x}\norig_{a:08x}:\nL_{a:08x}:"; break
        else: raise SystemExit(f"wrap {a:#x}: not a function")
        assert n or a in mods.get("wraps_optional", ()) or a in mods.get("wraps_c_refs", ()), f"wrap {a:#x}: nothing refers to it"   # (a trace wrap of a stock function our C made unused: nothing to trace there)
    for a, sy in mods.get("ptrs", {}).items():             # a pool word that holds a function's address: ours instead
        i = mods["lines"][a]; assert L[i].lstrip().startswith((".word", ".4byte")) and "+ 1" in L[i], (hex(a), L[i]); L[i] = f"\t.4byte {sy}\t@ module"
    for a, (n, sy) in mods.get("sites", {}).items():       # n bytes of straight-line instructions: one call of ours, which does what they did
        i = mods["lines"][a]; k, got = i, 0
        while got < n:
            m = re.search(r"\.inst\.(n|w) ", L[k]); assert m, (hex(a), L[k]); got += 2 if m[1] == "n" else 4; L[k] = "" if k > i else f"\tbl {sy}\t@ module"; k += 1
        assert got == n, hex(a)
    for a, sy in mods["calls"].items():
        if a not in mods["lines"]: continue                 # (inside a function our C replaces: the call is in the C)
        x = s.insn.get(a); assert x is not None and x.size == 4 and x.mnemonic.split(".")[0] in ("bl", "b"), f"call site {a:#x}"
        i = mods["lines"][a]; L[i] = f"\t{'bl' if x.mnemonic == 'bl' else 'b.w'} {sy}\t@ module"
    return "\n".join(L)


def build(s, pad=0, order=None, c=None, ramdelta=0, mods=None):
    """mods: {'objs': [(object, {symbol: stock address | ('orig', address) | our C name})], 'calls': {site: symbol}, 'wraps': {stock address: symbol}} (src/modules.py)"""
    import tempfile
    us = units(s); t = tempfile.mkdtemp(prefix="relink_"); objs, drop, skip = [f"{t}/a.o"], set(), set()
    if c and s.path:                                       # a module build: what a module edits stays the module's
        skip = mp.excluded(s.dev, s.img)[0]; c = dict(c, names={n: a for n, a in c["names"].items() if n not in skip})
    if c:
        lo = {u[0]: u for u in us}
        for n, a in c["names"].items():
            assert a in lo, f"{n}: {a:#x} is not a unit of its own"
            inner = [x for x in s.starts if lo[a][0] < x < lo[a][1]]
            assert not inner, f"{n}: other functions in its unit: {[hex(x) for x in inner]}"
            drop.add(a)
    # A module's wrapper on a function our C replaces (plan/26: the click module's edge handler, timer start, dispatch): the wrapper stays in front.
    # Every reference (stock's asm, our C through S_0x<a>, other modules) goes to the wrapper; our C function is renamed orig_<a>, which the wrapper
    # calls as the original. Our C must not call it by its own name (that would go around the wrapper): checked on the objects below.
    wc = {a: (n, (mods or {}).get("wraps", {})[a]) for n, a in (c or {"names": {}})["names"].items() if a in (mods or {}).get("wraps", {})}
    if wc: mods = dict(mods, wraps_c=set(wc))
    if c and mods and mods.get("wraps"):                   # (a wrapped function our C calls through S_0x<a> (EXT): redirected to the wrapper below; it counts as a reference,
                                                           #  e.g. linkmode's wrap of 0x0E06E4C0 once our C replaced its only stock caller, the USB status callback, 2026-12-03)
        und = set()
        for o in c["objs"]:
            und |= {m[1] for m in re.finditer(r"^\s+U (S_0x([0-9A-F]{8}))$", subprocess.run([SDK + "nm", o], capture_output=True, text=True).stdout, re.M)}
        mods = dict(mods, wraps_c_refs={int(x[4:], 16) for x in und} & set(mods["wraps"]))
    asm, ld, stat, miss, log = emit(s, us, pad, order, drop, (c and c["sections"]) or (mods and dict(flash=[], ram=[])), ramdelta, mods=mods)
    if mods: asm = apply_mods(s, asm, mods)
    if c:
        for n, a in c["names"].items():
            if a not in wc: asm = re.sub(rf"\b(L_{a:08x}|S_0x{a:08X})\b", n, asm)
    open(f"{t}/a.s", "w").write(asm); open(f"{t}/l.ld", "w").write(ld)
    def run(*k):
        r = subprocess.run(k, capture_output=True, text=True)
        if r.returncode: raise SystemExit(f"{os.path.basename(k[0])}: {r.stderr[:3000]}")
        return r.stdout
    if not os.path.exists(SDK + "as"):
        raise SystemExit("no ARM toolchain for the source build: Zephyr SDK 0.17.1's arm-zephyr-eabi in hyperdrako/.tools/ (work/toolchain_setup.sh), or HYPERDRAKO_GCC = its gcc")
    run(SDK + "as", "-mthumb", "-o", f"{t}/a.o", f"{t}/a.s")
    if c:
        red = [f"--redefine-sym=S_0x{a:08X}={n}" for n, a in c["names"].items() if a not in wc] + [f"--redefine-sym=S_0x{a:08X}={w}" for a, w in (mods or {}).get("wraps", {}).items()] \
            + [f"--redefine-sym={n}=orig_{a:08x}" for a, (n, w) in wc.items()] + [f"--redefine-sym={n}=unused_{n}" for n in set(skip) | set(c.get("unused", ()))]
        for a, (n, w) in wc.items():                       # (a direct call of the wrapped function by its C name goes around the wrapper: refused)
            for o in c["objs"]:
                for sec, refs in mp.section_refs_sym(o, n).items():
                    if sec != f".text.{n}": raise SystemExit(f"{n} ({a:#x}) is wrapped by {w}, but our C calls it by name in {sec}: call it through S_0x{a:08X} (EXT) so the wrapper stays in front")
        for k, o in enumerate(c["objs"]):
            run(SDK + "objcopy", *red, o, f"{t}/c{k}.o"); objs.append(f"{t}/c{k}.o")
    for k, (o, sy) in enumerate((mods or {}).get("objs", ())):
        red = []
        for n, v in sy.items():
            if isinstance(v, str):                         # (another module's function, by its name)
                red.append(f"--redefine-sym={n}={v}"); continue
            a = v[1] if isinstance(v, tuple) else v & ~1
            nm = next((x for x, y in (c or {"names": {}})["names"].items() if y == a), None) if not isinstance(v, tuple) else None
            red.append(f"--redefine-sym={n}=" + (f"orig_{a:08x}" if isinstance(v, tuple) else mods["wraps"].get(a) or nm or f"S_0x{a:08X}"))
        run(SDK + "objcopy", *red, o, f"{t}/m{k}.o"); objs.append(f"{t}/m{k}.o")
    run(SDK + "ld", "-T", f"{t}/l.ld", *(["--no-enum-size-warning", "--no-wchar-size-warning"] if mods else []), *(["--gc-sections", "-e", "0", *[f"--undefined={k}" for k in c.get("keep", ())]] if c else []), "-Map", f"{t}/a.map", "-o", f"{t}/a.elf", *objs)
    run(SDK + "objcopy", "-O", "binary", "-j", ".flash", "-j", ".ramcode", "-j", ".databss", "-j", ".cdata", "-j", ".tail", "-j", ".ext", "-j", ".cold", f"{t}/a.elf", f"{t}/a.bin")
    return open(f"{t}/a.bin", "rb").read(), us, stat, miss, log, t


class Moved:
    """A built (moved) image with the map stock address -> its address; what chain.Dev takes as an image."""
    def __init__(self, dev, pad=0, order=None, c=None, ramdelta=0, path=None, mods=None):
        s = Split(dev, path).run(); b, us, *_, t = build(s, pad, order, c, ramdelta, mods); self.t = t; self.c = c;  self.s, self.dev = s, dev
        r = subprocess.run([SDK + "nm", f"{t}/a.elf"], capture_output=True, text=True).stdout
        self.u = {int(m[2], 16): int(m[1], 16) for m in re.finditer(r"^([0-9a-f]{8}) \w U_([0-9a-f]{8})$", r, re.M)}
        self.sym = {m[2]: int(m[1], 16) for m in re.finditer(r"^([0-9a-f]{8}) \w (d_\w+|__ramcode_lma)$", r, re.M)}
        g = {m[2]: int(m[1], 16) for m in re.finditer(r"^([0-9a-f]{8}) \w (\w+)$", r, re.M)}
        self.ramdelta = g["r_data"] - s.rhi               # (what the RAM really moved by: more than asked for when the RAM code grew)
        self.ramcode_end = g["__ramcode_end"]             # (the RAM code can reach past stock's block: what follows it is moved RAM)
        self.cf = {a: (g[n] if n in g else g[f"orig_{a:08x}"]) & ~1 for n, a in (c or {}).get("names", {}).items()      # (a wrapped one: our C is orig_<a>)
                   if (n in g or f"orig_{a:08x}" in g) and a not in self.u}
        self.ulo = sorted(self.u); self.base, self.buf = s.base, b; self.lma = self.sym["__ramcode_lma"]

    def get(self, a, n):                                   # (as motion_patch.Img.get: the RAM block from its load image)
        o = (a - self.s.rlo + self.lma if a >= 0x20000000 else a) - self.base
        return bytes(self.buf[o:o + n])

    def A(self, a):
        if not self.s.base <= a < self.s.end and not self.s.rlo <= a < self.s.rhi: return a
        if a < self.s.base + 4 * VECT[self.dev]: return a
        if a >= 0x20000000 or a < self.s.rodata() or a >= self.s.xlo:
            if a in self.cf: return self.cf[a]
            lo = self.ulo[bisect.bisect_right(self.ulo, a) - 1]; return self.u[lo] + a - lo
        return self.sym["d_rodata"] + a - self.s.rodata() if a < self.s.rfl else self.sym["d_databss"] + a - (self.s.rfl + self.s.rhi - self.s.rlo) if a < self.s.dfl + self.s.dn else self.sym["d_tail"] + a - (self.s.dfl + self.s.dn)


def cdata_size(M):
    """Bytes of initialised data our C put in .cdata (r_data_end - r_data - stock's .data)."""
    import subprocess
    r = subprocess.run([SDK + "nm", f"{M.t}/a.elf"], capture_output=True, text=True).stdout
    g = {m[2]: int(m[1], 16) for m in re.finditer(r"^([0-9a-f]{8}) \w (\w+)$", r, re.M)}
    lo, hi = RAMS[M.dev]["data"]
    return g["r_data_end"] - g["r_data"] - (hi - (lo & ~1))


def no_cdata(M, dev):
    """Product builds: no initialised variables in our C. The relinker places them (.cdata after stock's .data, stock's .bss and noinit moved
    further), but every harness and tool that reads stock's RAM assumes ONE shift for all of it (out/chain2.py MovedRam, the checks' rigs,
    the debug peeks): with .cdata they read the wrong places (2026-12-08: the chain simulator lost the link at 11.9 ms; plan/42)."""
    n = cdata_size(M)
    if n:
        raise SystemExit(f"{dev}: {n} bytes of initialised variables in our C (.cdata): not supported in a product build (plan/42, work/relink.py "
                         f"no_cdata). Make them zero-initialised and set them at run time.")


def audit(s):
    """What could still hold an absolute code / constant address without a relocation: raw words, movw / movt pairs, unaligned words in data."""
    us = units(s); out = collections.defaultdict(list); rel = RELOCATED
    emit(s, us)
    rng = lambda v: s.base + 4 * VECT[s.dev] <= (v & ~1) < s.end or s.rlo <= (v & ~1) < s.rhi
    for k in range(0, len(s.img.buf) - 3, 2):
        f_ = s.base + k; a = f_ if f_ >= s.rfl + s.rhi - s.rlo else s.img.run(f_); v = struct.unpack_from("<I", s.img.buf, k)[0]
        if not rng(v) or a in rel or s.kind.get(a) in ("c", "C") or s.kind.get(a + 2) in ("c", "C") or a - 2 in rel or a + 2 in rel: continue
        out["words (aligned)" if a % 4 == 0 else "words (unaligned)"].append((a, v))
    ins = sorted(s.insn)
    for i, a in enumerate(ins):
        x = s.insn[a]
        if x.mnemonic == "movw":
            rd, lo = x.op_str.split(", #")
            for b in ins[i + 1:i + 8]:
                y = s.insn[b]
                if y.mnemonic == "movt" and y.op_str.split(", #")[0] == rd:
                    v = int(y.op_str.split("#")[1], 0) << 16 | int(lo, 0)
                    if rng(v): out["movw/movt"].append((a, v))
    return out


RELOCATED = set()

if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("cmd", choices=("split", "build", "audit")); ap.add_argument("dev", choices=RAMCODE); ap.add_argument("--c", action="store_true", help="the motion path from fw/motion instead of stock's"); ap.add_argument("--shift", type=int, default=0); ap.add_argument("--order", type=int); ap.add_argument("--on", help="a module build's hex instead of the stock image"); ap.add_argument("--out", help="write a hex"); ap.add_argument("--asm", help="keep the generated assembly here"); a = ap.parse_args()
    s = Split(a.dev, a.on).run()
    if a.cmd == "split": report(s)
    elif a.cmd == "audit":
        for k, v in audit(s).items(): print(a.dev, k, len(v), [(hex(x), hex(y)) for x, y in v[:30]])
    else:
        b, us, stat, miss, log, t = build(s, a.shift, a.order, c_replacements(a.dev) if a.c else None); ref = bytes(s.img.buf)
        print(a.dev, len(us), "units", dict(stat), "missing targets", [hex(x) for x in sorted(miss)][:10], "even code addresses", [(hex(x), hex(y)) for x, y in log][:20], t)
        if a.out: import ko1_flash; ko1_flash.write_hex(a.out, s.base, b); print("wrote", a.out)
        if a.asm: import shutil; shutil.copy(f"{t}/a.s", a.asm); shutil.copy(f"{t}/l.ld", a.asm + ".ld")
        if not a.shift and a.order is None and not a.c:
            d = [k for k in range(min(len(b), len(ref))) if b[k] != ref[k]]
            print("size", len(b), len(ref), "differing bytes", len(d), [hex(s.img.run(s.base + k)) for k in d[:10]]); sys.exit(bool(d) or len(b) != len(ref))
        print("size", len(b), "stock", len(ref))
