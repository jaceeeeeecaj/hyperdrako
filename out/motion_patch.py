#!/usr/bin/env python3
"""motion_patch.py -- the stock image with its motion path replaced, in place, by fw/motion (plan/24 step 0). EXPERIMENTAL, never run on hardware.

Each replaced stock function frees its bytes (code and literal pool). Our functions go into those bytes: at the stock address where they fit, else
elsewhere in the freed bytes of the same memory (RAM code stays in the RAM-code block, so it runs from RAM as stock's does) with `b.w` at the stock
address. Entries, vectors, pointers and all other code stay as they are; the image keeps its size. Standalone: built on the stock image, not
combinable with the modules that patch these functions.

Refused when anything outside the replaced functions refers into the freed bytes other than at a function's entry (branch, call, literal load,
pointer), or when the code does not fit.

    motion_patch.py mouse|dongle [--out HEX] [--trials N] [--only f1,f2,...]     builds, checks (the image's own functions against stock), prints the placement
"""
import argparse, bisect, csv, os, re, struct, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, ROOT]
import cbuild, ko1_flash, stockdiff as sd  # noqa: E402
import capstone  # noqa: E402

CS = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB | capstone.CS_MODE_MCLASS); CS.skipdata = True


def stock_hex(dev):
    return os.path.join(ROOT, "official-firmware", f"54H_{dev}_Cpurad_App_v01.09.02.05.hex")


class Img:
    def __init__(self, dev):
        self.dev = dev
        self.base, b = ko1_flash.load_hex(stock_hex(dev))[:2]
        self.buf = bytearray(b)
        self.fl, self.ram, self.n = sd.IMG[dev]

    def off(self, a):
        return (a - self.ram + self.fl if a >= 0x20000000 else a) - self.base

    def get(self, a, n):
        return bytes(self.buf[self.off(a):self.off(a) + n])

    def run(self, f):                                      # flash address -> run address
        return f - self.fl + self.ram if self.fl <= f < self.fl + self.n else f


def reach(dev):
    """Run addresses of every halfword of code fwir reaches (the project's symbols + the matched names), as a set."""
    sys.path.insert(0, os.path.join(ROOT, "work"))
    import fwir
    w = os.path.join(ROOT, "work")
    sym = open(os.path.join(w, "fwir_symbols_mouse.txt" if dev == "mouse" else "fwir_symbols_dongle_rad.txt")).read()
    have, names = set(re.findall(r"^(?:fn|isr|thread)\s+([0-9a-f]{8})", sym, re.M)), []
    for k, r in enumerate(csv.DictReader(open(os.path.join(ROOT, "out", "analysis", "zmap", f"functions_{dev}.csv")))):
        if r["addr"][2:] not in have:
            names.append(f"fn {r['addr'][2:]} zz{k}")
    fl, ram, n = sd.IMG[dev]
    with tempfile.TemporaryDirectory() as t:
        open(f"{t}/s", "w").write(sym + "\n" + "\n".join(names) + "\n")
        lf = fwir.Lifter(fwir.Image(stock_hex(dev), (fl, ram, n)), fwir.Symbols(f"{t}/s")).build()
        fwir.write_ir(lf, f"{t}/i")
        ir = fwir.IR(f"{t}/i")
    return {int(b[0], 16) + k for r in ir.f.values() for b in r["b"] for k in range(0, b[1], 2)}


def extent(img, addr):
    """Run addresses the function at addr owns: code reached from it without calls, its literal pool and jump tables, as [lo, hi)."""
    todo, code, pool = [addr], {}, set()
    while todo:
        a = todo.pop()
        while a not in code:
            i = next(CS.disasm(img.get(a, 4), a), None)
            code[a] = i.size
            q = re.search(r"\[pc, #(0x[0-9a-f]+|\d+)\]", i.op_str)
            if q and i.mnemonic.startswith("ldr"):
                pool.add(((a + 4) & ~3) + int(q[1], 0))
            t = re.search(r"#(0x[0-9a-f]+)$", i.op_str)
            if i.mnemonic in ("tbb", "tbh"):
                z = 1 if i.mnemonic == "tbb" else 2
                prev = [x for x in sorted(code) if a - 14 <= x < a]
                cmp_ = [x for j in prev for x in CS.disasm(img.get(j, 4), j) if x.mnemonic == "cmp"][-1]
                c = int(cmp_.op_str.split("#")[1], 0)
                for k in range(c + 1):
                    d = img.get(a + 4 + z * k, z)
                    todo.append(a + 4 + 2 * int.from_bytes(d, "little"))
                for k in range(0, (c + 1) * z, 2):
                    code[a + 4 + k] = 2
                break
            m = i.mnemonic.replace(".w", "").replace(".n", "")
            if t and (m in ("cbz", "cbnz") or re.fullmatch(r"b(eq|ne|hs|lo|mi|pl|vs|vc|hi|ls|ge|lt|gt|le|)", m)):
                v = int(t[1], 16)
                if not (m == "b" and v in img.entries and v != addr):   # (a tail call)
                    if addr <= v < addr + 0xA00:
                        todo.append(v)
            if m in ("b", "bx") or "pc}" in i.op_str or (m == "ldr" and i.op_str.startswith("pc")):
                break
            a += i.size
    own = {x + k for x, s in code.items() for k in range(0, s, 2)} | {x + k for x in pool for k in (0, 2)}
    return own


# words the scan takes for pointers that are instructions fwir does not reach (read 2026-11-24): `movne r3, #1; moveq r3, #0` in 0x0E06C760
NOT_POINTERS = {0x0E06C7CC}
# moved out of RAM for room: thread-level only (the protocol thread), each a few instructions plus calls
TO_FLASH = {"mouse": (), "dongle": ("report_build",)}
TAIL = {"mouse": (0x0E08BCE0, 0x0E08C000), "dongle": (0x0E0C8010, 0x0E0C9000)}
# called only from replaced code (their C is inline)
HELPERS = {"mouse": [0x23001CA8, 0x23001D3C, 0x23001D54, 0x23001E38, 0x23002D04, 0x2300369C],
           "dongle": [0x23000FD0, 0x23000FEC, 0x23001088, 0x230015A4, 0x2300254C, 0x2300257C, 0x230025B8, 0x230025EC]}


def build(dev, only=None, mut=None):
    img = Img(dev)
    fns = [f for f in sd.FNS[dev] if not only or f.name in only]
    st = {img.run(int(r["addr"], 16)) for r in csv.DictReader(open(os.path.join(ROOT, "out", "analysis", "zmap", f"functions_{dev}.csv")))}
    img.entries = st | {f.addr for f in fns}
    own = {f.name: extent(img, f.addr) for f in fns}
    free = set().union(*own.values())
    for x in sorted(free):                                 # alignment padding behind a replaced function or before a pool
        if x + 2 not in free and img.get(x + 2, 2) in (b"\x00\xbf", b"\x00\x00") and (x + 4 in free or (x + 4) % 16 == 0 or x + 4 in st):
            free.add(x + 2)
    # stock helpers whose only callers were replaced: their bytes are free too (checked by the reference scan: one still used is dropped again)
    dead = {}
    for h in HELPERS[dev]:
        dead[h] = extent(img, h)
    ins = [i for lo, hi in ((img.base, img.fl), (img.ram, img.ram + img.n), (img.fl + img.n, img.base + len(img.buf))) for i in CS.disasm(img.get(lo, hi - lo), lo)]
    while True:
        tot = free.union(*dead.values())
        used = set()
        for i in ins:
            t = re.search(r"#(0x[0-9a-f]+)$", i.op_str)
            if i.address not in tot and t and i.mnemonic in ("bl", "b", "b.w"):
                used.add(int(t[1], 16))
        for k in range(0, len(img.buf) - 3, 4):
            v = struct.unpack_from("<I", img.buf, k)[0]
            if v & 1 and img.run(img.base + k) not in tot:
                used.add(v & ~1)
        drop = [h for h in dead if h in used]
        if not drop: break
        for h in drop: del dead[h]
    free = free.union(*dead.values()) if dead else free
    # ---- nothing else may use these bytes
    entry = {f.addr for f in fns}
    refs, live = [], reach(dev)
    for lo, hi in ((img.base, img.fl), (img.ram, img.ram + img.n), (img.fl + img.n, img.base + len(img.buf))):
        for i in CS.disasm(img.get(lo, hi - lo), lo):
            if i.address in free or i.address not in live:
                continue
            t = re.search(r"#(0x[0-9a-f]+)$", i.op_str)
            q = re.search(r"\[pc, #(0x[0-9a-f]+|\d+)\]", i.op_str)
            if t and i.mnemonic.startswith(("b", "cb")) and not i.mnemonic.startswith(("bic", "bfi", "bfc", "bkpt")):
                v = int(t[1], 16)
                if v in free and v not in entry:
                    refs.append((i.address, f"{i.mnemonic} {v:#x}"))
            elif q and i.mnemonic.startswith("ldr"):
                v = ((i.address + 4) & ~3) + int(q[1], 0)
                if v in free:
                    refs.append((i.address, f"literal {v:#x}"))
    for k in range(0, len(img.buf) - 3, 4):
        v = struct.unpack_from("<I", img.buf, k)[0]
        here = img.run(img.base + k)
        if v & 1 and v & ~1 in free and v & ~1 not in entry and here not in free and here not in live and here + 2 not in live and here not in NOT_POINTERS:
            refs.append((here, f"pointer {v:#x}"))
    # ---- sections
    src = os.path.join(ROOT, "fw", "motion", f"{dev}_motion.c")
    t = tempfile.mkdtemp(prefix="motion_")
    text = open(src).read()
    if mut:
        assert mut[0] in text
        text = text.replace(mut[0], mut[1], 1)
    p = os.path.join(t, f"{dev}_motion.c"); open(p, "w").write(text)
    objs = cbuild.compile_gcc([p], defines=["MOTION_IMAGE=1"], incs=[os.path.dirname(src)], outdir=t)
    sec = cbuild.sections(objs[0])
    want = {}
    byname = {f.name: f for f in sd.FNS[dev]}
    sect = {re.sub(r"\.(constprop|isra|part|cold)\.?\d*$", "", s[6:]): s for s in sec if s.startswith(".text.")}
    if only:
        raise SystemExit("--only: not supported by the linker step yet")
    # ---- free runs (halfword sets -> intervals), per memory
    def runs(s):
        out, s = [], sorted(s)
        for a in s:
            if out and out[-1][1] == a:
                out[-1][1] = a + 2
            else:
                out.append([a, a + 2])
        return out
    place, tramp, pend = {}, {}, []
    avail = set(free)
    for n in TO_FLASH[dev]:
        avail -= {byname[n].addr + k for k in range(0, 8, 2)}
    for f in fns:                                          # the first 4 bytes of every entry stay for its b.w until it is placed
        avail -= {f.addr, f.addr + 2}
    import random
    order, why, done = sorted(sec, key=lambda s: -sec[s]), "", None
    flash = lambda s: s[6:].startswith(("f_and", "far_")) or s[6:] in TO_FLASH[dev] or (s[6:] in byname and byname[s[6:]].addr < 0x20000000)
    iv0 = [tuple(r) for r in runs(avail)]                  # free intervals, without the entries' first 4 bytes

    def take(iv, lo, hi):                                  # cut [lo, hi) out of the intervals; the entries' reserved bytes inside are the caller's
        out = []
        for a, b in iv:
            if hi <= a or b <= lo: out.append((a, b))
            else:
                if a < lo: out.append((a, lo))
                if hi < b: out.append((hi, b))
        return out
    for k in range(60000):                                 # largest first; if that does not fit, seeded variations of the order and of the use of the own address
        rng = random.Random(k)
        o = order if not k else sorted(sec, key=lambda s: -sec[s] * rng.uniform(1 - min(.8, k / 3000), 1))
        place, tramp, iv, tail = {}, {}, iv0, TAIL[dev][0]
        for s in o:
            f, n = byname.get(s[6:]), sec[s] + (sec[s] & 1)
            if f and f.addr % 4 == 0 and (not k or rng.random() < .8) and s[6:] not in TO_FLASH[dev] and any(a <= f.addr + 4 and f.addr + n <= b for a, b in iv):
                place[s] = f.addr
                iv = take(iv, f.addr, f.addr + n)
                continue
            fits = [(b - a, (a + 3) & ~3) for a, b in iv if (a < 0x20000000) == flash(s) and b - ((a + 3) & ~3) >= n]
            if f:
                tramp[f.addr] = s
            if fits:
                place[s] = min(fits)[1]
                iv = take(iv, place[s], place[s] + n)
            elif flash(s):                                 # flash code that does not fit: behind the image's end, in its last page (erased; runs on both devices: plan/08)
                place[s] = tail
                tail = (tail + n + 3) & ~3
                if tail > TAIL[dev][1]: raise SystemExit(f"{dev}: the tail page is full")
            else:
                why = why or f"{s} ({n} bytes)"
                break
        else:
            done = k
            break
    if done is None:
        raise SystemExit(f"{dev}: does not fit: {why}; RAM code {sum(sec[x] for x in sec if not flash(x))}, RAM freed {2 * sum(x >= 0x20000000 for x in free)}")
    avail = {x for a, b in iv for x in range(a, b, 2)}
    out = cbuild.link(objs, place, {}, outdir=t)
    new = Img(dev)
    if tail > TAIL[dev][0]:
        new.buf += b"\xff" * ((tail + 15 & ~15) - new.base - len(new.buf))
    for lo, hi in runs(free):                              # freed and unused: udf
        new.buf[new.off(lo):new.off(hi)] = b"\x00\xde" * ((hi - lo) // 2)
    assert all(len(b) == sec[s] for s, b in out.items()) and len(out) == len(sec), "the linker added code (a veneer)"
    for s, b in out.items():
        for i in CS.disasm(b, place[s]):                   # every direct call stays in its memory: no linker thunk outside our sections
            q = re.search(r"#(0x[0-9a-f]+)$", i.op_str)
            if i.mnemonic == "bl" and q:
                v = int(q[1], 16)
                assert any(place[x] <= v < place[x] + sec[x] for x in sec), f"{s}: call to {v:#x}"
        new.buf[new.off(place[s]):new.off(place[s]) + len(b)] = b
    for a, s in tramp.items():
        if (a < 0x20000000) == (place[s] < 0x20000000):
            new.buf[new.off(a):new.off(a) + 4] = bw(a, place[s])
        else:                                              # RAM to flash: ldr.w pc, [pc] and the address, as stock's veneers
            assert a % 4 == 0 and s[6:] in TO_FLASH[dev]
            new.buf[new.off(a):new.off(a) + 8] = struct.pack("<HHI", 0xF85F, 0xF000, place[s] | 1)
    changed = [k for k in range(len(img.buf)) if new.buf[k] != img.buf[k]]
    assert all(new.run(new.base + (k & ~1)) in free for k in changed), "a byte outside the replaced functions changed"
    return new, place, tramp, refs, sec, avail


def bw(a, t):
    d = t - (a + 4)
    assert abs(d) < 1 << 24
    s, d = (d >> 24) & 1, d & 0x1FFFFFF
    j1, j2 = (~((d >> 23) & 1) ^ s) & 1, (~((d >> 22) & 1) ^ s) & 1
    return struct.pack("<HH", 0xF000 | s << 10 | (d >> 12) & 0x3FF, 0x9000 | j1 << 13 | j2 << 11 | (d >> 1) & 0x7FF)


def write_hex(dev, new, out):
    """The stock file with the changed data bytes: same records, new checksums."""
    res, hi, n0 = [], 0, len(Img(dev).buf)
    def rec(a, t, d):
        r = bytes([len(d)]) + struct.pack(">H", a) + bytes([t]) + d
        return ":" + (r + bytes([-sum(r) & 0xFF])).hex().upper()
    for line in open(stock_hex(dev)):
        line = line.strip()
        b = bytearray.fromhex(line[1:])
        if b[3] == 4: hi = struct.unpack(">H", b[4:6])[0] << 16
        elif b[3] == 2: hi = struct.unpack(">H", b[4:6])[0] << 4
        elif b[3] == 0:
            a = hi + struct.unpack(">H", b[1:3])[0]
            b[4:-1] = new.buf[a - new.base:a - new.base + b[0]]
            b[-1] = -sum(b[:-1]) & 0xFF
        if b[3] == 1 and len(new.buf) > n0:                # appended code, before the end record
            for a in range(new.base + n0 & ~15, new.base + len(new.buf), 16):
                lo = max(a, new.base + n0)
                d = bytes(new.buf[lo - new.base:a + 16 - new.base])
                if a >> 16 != hi >> 16:
                    hi = a >> 16 << 16; res.append(rec(0, 4, struct.pack(">H", hi >> 16)))
                res.append(rec(lo & 0xFFFF, 0, d))
        res.append(":" + b.hex().upper())
    open(out, "w").write("\n".join(res) + "\n")


def check(dev, new, trials, only=None):
    """Every replaced entry of the patched image, at its stock address, against stock (stockdiff's comparison)."""
    S = sd.Machine(dev, b"")
    P = sd.Machine(dev, b"")
    P.uc.mem_write(new.base, bytes(new.buf))
    fl, ram, n = sd.IMG[dev]
    P.uc.mem_write(ram, new.get(ram, n))
    P.snap = P.uc.mem_read(0x23000000, 0x40000)
    cr = set(range(0)) ; bad = []
    import random
    for f in sd.FNS[dev]:
        if only and f.name not in only: continue
        d = 0; sa = sb = worst = 0
        for k in range(trials):
            rng, mem = random.Random(f"{f.name}{k}"), []
            args = f.setup(rng, lambda a, x: mem.append((a, x)))
            A, B = S.run(f.addr, k, args, mem), P.run(f.addr, k, args, mem)
            sa += A["steps"]; sb += B["steps"]; worst = max(worst, B["steps"] - A["steps"])
            ra, rb_ = bytearray(A["ram"]), bytearray(B["ram"])
            for a in new.codebytes:                        # (the replaced code itself differs, by intent)
                if a >= 0x20000000:
                    ra[a - 0x23000000] = rb_[a - 0x23000000] = 0
            why = [w for w in ("fault", "log", "regs") if A[w] != B[w]] + (["ram"] if ra != rb_ else []) + (["r0"] if f.ret and A["r0"] != B["r0"] else []) + (["stock fault"] if A["fault"] else [])
            if why:
                d += 1
                if d == 1: bad.append(f"{f.name} trial {k}: {why} {A['fault']} {B['fault']}")
        print(f"  {f.name:16} {f.addr:#010x} diffs {d}/{trials}  instr/run {sa / trials:6.1f} -> {sb / trials:6.1f}  worst +{worst}")
    return bad


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("dev", choices=sd.FNS); ap.add_argument("--out"); ap.add_argument("--trials", type=int, default=500)
    a = ap.parse_args()
    new, place, tramp, refs, sec, avail = build(a.dev)
    print(f"{a.dev}: {len(sec)} sections, {sum(sec.values())} bytes, {len(place) - len(tramp)} at their own place or helpers, {len(tramp)} through b.w; {2 * len(avail)} freed bytes left")
    for x in refs: print(f"  REFERENCE into freed bytes from {x[0]:#010x}: {x[1]}")
    img = Img(a.dev); new.codebytes = {new.run(new.base + k) for k in range(len(img.buf)) if new.buf[k] != img.buf[k]}
    bad = check(a.dev, new, a.trials)
    print("\n".join(bad) or "  equal to stock")
    if refs or bad: sys.exit(1)
    if a.out: write_hex(a.dev, new, a.out); print("wrote", a.out)


if __name__ == "__main__":
    main()
