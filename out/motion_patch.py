#!/usr/bin/env python3
"""motion_patch.py -- the stock image with its motion path replaced, in place, by fw/motion (plan/24 step 0). EXPERIMENTAL, never run on hardware.

Each replaced stock function frees its bytes (code and literal pool). Our functions go into those bytes: at the stock address where they fit, else
elsewhere in the freed bytes of the same memory (RAM code stays in the RAM-code block, so it runs from RAM as stock's does) with `b.w` at the stock
address. Entries, vectors, pointers and all other code stay as they are; the image keeps its size. With --on HEX it goes onto a module build instead: the
functions a module edits (and those whose C contains them) stay the module's, and, where the kept ones leave too little room, the fewest more stay stock's.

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
    def __init__(self, dev, path=None):
        self.dev, self.path = dev, path or stock_hex(dev)
        self.base, b = ko1_flash.load_hex(self.path)[:2]
        self.buf = bytearray(b)
        self.fl, self.ram, self.n = sd.IMG[dev]

    def off(self, a):
        return (a - self.ram + self.fl if a >= 0x20000000 else a) - self.base

    def get(self, a, n):
        return bytes(self.buf[self.off(a):self.off(a) + n])

    def run(self, f):                                      # flash address -> run address
        return f - self.fl + self.ram if self.fl <= f < self.fl + self.n else f


import functools


@functools.lru_cache(None)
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


_EXT = {}


def extent(img, addr):
    k = (img.dev, img.path, addr)
    if k not in _EXT: _EXT[k] = _extent(img, addr)
    return _EXT[k]


def _extent(img, addr):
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
            if m == "ldr" and re.fullmatch(r"pc, \[r\d+, r\d+, lsl #2\]", i.op_str):   # (a word jump table: `adr rX, table; ldr.w pc, [rX, rY, lsl #2]`, btn_main's)
                prev = [x for x in sorted(code) if a - 14 <= x < a]
                ds = [x for j in prev for x in CS.disasm(img.get(j, 4), j)]
                adr = [x for x in ds if x.mnemonic == "adr"][-1]; c = int([x for x in ds if x.mnemonic == "cmp"][-1].op_str.split("#")[1], 0)
                tb = ((adr.address + 4) & ~3) + int(adr.op_str.split("#")[1], 0)
                for k in range(c + 1):
                    todo.append(int.from_bytes(img.get(tb + 4 * k, 4), "little") & ~1)
                    code[tb + 4 * k] = 4
                break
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


# C that contains another function's C (inlined or called directly): when that one stays the module's, so does this one
USES = {"radio_send": ("q_put",), "frame_build": ("q_get", "q_get_len"), "slot_start": ("frame_build", "q_count", "q_get", "q_get_len"), "paw_tick": ("spi_burst",),
        "rx_dispatch": ("frame_get", "push_msg"), "frame_get": ("ring_take",), "hid_in_complete": ("ring_pop", "ring_peek", "report_submit"), "slot_irq": ("slot_miss", "slot_next"),
        "radio_irq": ("ack_payload",)}


def excluded(dev, img, also=()):
    """Functions the given image (a module build) changes, and those whose C uses them: they stay as they are in it."""
    st = Img(dev)
    st.entries = {f.addr for f in sd.FNS[dev]} | {st.run(int(r["addr"], 16)) for r in csv.DictReader(open(os.path.join(ROOT, "out", "analysis", "zmap", f"functions_{dev}.csv")))}
    ch = {st.run(st.base + (k & ~1)) for k in range(len(st.buf)) if st.buf[k] != img.buf[k]}
    out = {f.name for f in sd.FNS[dev] if extent(st, f.addr) & ch} | set(also)
    while True:
        more = {n for n, u in USES.items() if set(u) & out and any(f.name == n for f in sd.FNS[dev])} - out
        if not more: return out, ch
        out |= more


def section_refs(obj):
    """{section: sections its relocations refer to}."""
    from elftools.elf.elffile import ELFFile
    out = {}
    with open(obj, "rb") as f:
        e = ELFFile(f)
        for s in e.iter_sections():
            if s["sh_type"] not in ("SHT_REL", "SHT_RELA"): continue
            sym = e.get_section(s["sh_link"])
            for r in s.iter_relocations():
                y = sym.get_symbol(r["r_info_sym"])["st_shndx"]
                if isinstance(y, int): out.setdefault(e.get_section(s["sh_info"]).name, set()).add(e.get_section(y).name)
    return out


def section_refs_sym(obj, name, readelf=None):
    """{section: count} of the relocations in obj that refer to the symbol `name` (the SDK's readelf: no Python ELF package on the build path)."""
    import subprocess
    if readelf is None:
        import relink
        readelf = relink.SDK + "readelf"
    out, sec = {}, None
    for line in subprocess.run([readelf, "-rW", obj], capture_output=True, text=True, check=True).stdout.splitlines():
        m = re.match(r"Relocation section '\.rela?(\S+)'", line)
        if m: sec = m[1]; continue
        f = line.split()
        if sec and len(f) >= 5 and f[4] == name: out[sec] = out.get(sec, 0) + 1
    return out


def walk(img, lo, ins):
    """Halfwords of the module code behind the stock image that control flow reaches (from every branch into it and every odd pointer to it)."""
    end = img.base + len(img.buf); todo, out = [], set()
    for i in ins:
        t = re.search(r"#(0x[0-9a-f]+)$", i.op_str)
        if t and i.mnemonic in ("bl", "b.w") and lo <= int(t[1], 16) < end and i.address < lo + 0x10000000 and not lo <= i.address < end: todo.append(int(t[1], 16))
    for k in range(0, len(img.buf) - 3, 2):
        v = struct.unpack_from("<I", img.buf, k)[0]
        if v & 1 and lo <= v < end: todo.append(v & ~1)
    for k in range(0, len(img.buf) - 9, 2):                # movw/movt pairs to it
        i = img.buf[k:k + 8]
        if i[1] & 0xFB == 0xF2 and i[0] & 0xF0 == 0x40 and i[5] & 0xFB == 0xF2 and i[4] & 0xF0 == 0xC0:
            im = lambda b: (b[0] & 15) << 12 | (b[1] >> 2 & 1) << 11 | (b[3] >> 4 & 7) << 8 | b[2]
            v = im(i) | im(i[4:]) << 16
            if v & 1 and lo <= v < end: todo.append(v & ~1)
    while todo:
        a = todo.pop()
        while lo <= a < end - 1 and a not in out:
            i = next(CS.disasm(img.get(a, 4), a), None)
            if i is None: break
            out |= {a + k for k in range(0, i.size, 2)}
            t = re.search(r"#(0x[0-9a-f]+)$", i.op_str); m = i.mnemonic.replace(".w", "")
            if t and (m in ("bl", "cbz", "cbnz") or re.fullmatch(r"b(eq|ne|hs|lo|mi|pl|vs|vc|hi|ls|ge|lt|gt|le|)", m)): todo.append(int(t[1], 16))
            if m in ("b", "bx", "udf") or "pc}" in i.op_str or i.op_str.startswith("pc"): break
            a += i.size
    return out


_OBJ = {}; _DIS = {}
_DEPTH = []                                                # (inside _try)


def _try(dev, only, mut, path, room):
    _DEPTH.append(1)
    try: return build(dev, only, mut, path, room)
    except SystemExit: return None
    finally: _DEPTH.pop()


def build(dev, only=None, mut=None, path=None, room=()):
    img = Img(dev, path)
    skip, changed_by = excluded(dev, img, room) if path else (set(), set())
    fns = [f for f in sd.FNS[dev] if f.name not in skip and f.name not in sd.RELINK_ONLY.get(dev, ())]   # (relink-only: the source build's; this image keeps stock's)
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
        e = extent(img, h)
        if not e & changed_by: dead[h] = e
    ins = _DIS[dev, path] if (dev, path) in _DIS else [i for lo, hi in ((img.base, img.fl), (img.ram, img.ram + img.n), (img.fl + img.n, img.base + len(img.buf))) for i in CS.disasm(img.get(lo, hi - lo), lo)]
    _DIS[dev, path] = ins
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
    refs, live, stock_len = [], reach(dev), len(Img(dev).buf)
    for lo, hi in ((img.base, img.fl), (img.ram, img.ram + img.n), (img.fl + img.n, img.base + len(img.buf))):
        for i in [i for i in ins if lo <= i.address < hi]:
            if i.address in free or (i.address not in live and not (path and (i.address in changed_by or i.address >= img.base + stock_len and i.address < 0x20000000))):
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
    if path: live = live | walk(img, img.base + stock_len, ins)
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
    objs = _OBJ[dev, mut] if (dev, mut) in _OBJ else cbuild.compile_gcc([p], defines=["MOTION_IMAGE=1"], incs=[os.path.dirname(src)], outdir=t)
    _OBJ[dev, mut] = objs
    sec = cbuild.sections(objs[0])
    want = {}
    byname = {f.name: f for f in fns}
    sect = {re.sub(r"\.(constprop|isra|part|cold)\.?\d*$", "", s[6:]): s for s in sec if s.startswith(".text.")}
    parked, pa = {}, 0x0E700000                            # the C of the functions that stay the module's: linked out of the way, not used (checked below)
    for s_ in sec:
        if s_[6:] in skip: parked[s_] = pa; pa += 0x1000
    if parked:                                             # and the helpers only they use
        uses = section_refs(objs[0]); live_s = [x for x in sec if x not in parked and x[6:] in byname]; seen_s = set(live_s)
        while live_s:
            for x in uses.get(live_s.pop(), ()):
                if x in sec and x not in seen_s and x not in parked: seen_s.add(x); live_s.append(x)
        for s_ in sec:
            if s_ not in seen_s and s_ not in parked and s_.startswith(".text."): parked[s_] = pa; pa += 0x1000
    allsec = dict(sec); sec = {k: v for k, v in sec.items() if k not in parked}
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
    for n in set(TO_FLASH[dev]) & set(byname):
        avail -= {byname[n].addr + k for k in range(0, 8, 2)}
    for f in fns:                                          # the first 4 bytes of every entry stay for its b.w until it is placed
        avail -= {f.addr, f.addr + 2}
    import random
    tail0 = max(TAIL[dev][0], (img.base + len(img.buf) + 15) & ~15)
    tend = TAIL[dev][1] if not path else 0x0E09F000 if dev == "mouse" else 0x0E0DE000      # (behind a module build: regions proven on hardware 2026-11-14 / -15)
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
    for k in range(60000 if not path else 120 if _DEPTH else 3000):                                 # largest first; if that does not fit, seeded variations of the order and of the use of the own address
        rng = random.Random(k)
        o = order if not k else sorted(sec, key=lambda s: -sec[s] * rng.uniform(1 - min(.8, k / 3000), 1))
        place, tramp, iv, tail = {}, {}, iv0, tail0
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
                if tail > tend: raise SystemExit(f"{dev}: the tail page is full")
            else:
                why = why or f"{s} ({n} bytes)"
                break
        else:
            done = k
            break
    if done is None and path and not _DEPTH:               # no room: a module that keeps its function also keeps its bytes. The fewest functions that stay stock's
        import itertools
        c = sorted((f.name for f in fns if f.addr >= 0x20000000), key=lambda n: sec.get(f".text.{n}", 0))
        for n_ in (1, 2, 3):
            for r_ in itertools.combinations(c, n_):
                x = _try(dev, only, mut, path, r_)
                if x: x[0].room = r_; return x
    if done is None:
        raise SystemExit(f"{dev}: does not fit: {why}; RAM code {sum(sec[x] for x in sec if not flash(x))}, RAM freed {2 * sum(x >= 0x20000000 for x in free)}")
    avail = {x for a, b in iv for x in range(a, b, 2)}
    out = cbuild.link(objs, dict(place, **parked), {}, outdir=t)
    out = {k: v for k, v in out.items() if k not in parked}
    new = Img(dev, path)
    if tail > tail0:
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
    new.skip = skip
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
    if new.path != stock_hex(dev):
        ko1_flash.write_hex(out, new.base, bytes(new.buf)); return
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
    sd.map_nvic(S.uc); sd.map_nvic(P.uc); S.radio_model = P.radio_model = True
    P.uc.mem_write(new.base, bytes(new.buf))
    fl, ram, n = sd.IMG[dev]
    if new.path != stock_hex(dev):                         # (a module build: it is the reference)
        ref = Img(dev, new.path)
        S.uc.mem_write(ref.base, bytes(ref.buf)); S.uc.mem_write(ram, ref.get(ram, n)); S.unicorn_fix(); S.snap = S.uc.mem_read(0x23000000, 0x40000)
    P.uc.mem_write(ram, new.get(ram, n)); P.unicorn_fix()
    P.snap = P.uc.mem_read(0x23000000, 0x40000)
    cr = set(range(0)) ; bad = []
    import random
    for f in sd.FNS[dev]:
        if only and f.name not in only or f.name in getattr(new, "skip", ()) or f.name in sd.RELINK_ONLY.get(dev, ()): continue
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
    ap = argparse.ArgumentParser(); ap.add_argument("dev", choices=sd.FNS); ap.add_argument("--out"); ap.add_argument("--on", metavar="HEX", help="a module build to put the C into (default: the stock image)"); ap.add_argument("--trials", type=int, default=500)
    a = ap.parse_args()
    new, place, tramp, refs, sec, avail = build(a.dev, path=a.on)
    if a.on: print(f"stay the build's own: {', '.join(sorted(new.skip)) or 'none'}")
    print(f"{a.dev}: {len(sec)} sections, {sum(sec.values())} bytes, {len(place) - len(tramp)} at their own place or helpers, {len(tramp)} through b.w; {2 * len(avail)} freed bytes left")
    for x in refs: print(f"  REFERENCE into freed bytes from {x[0]:#010x}: {x[1]}")
    img = Img(a.dev, a.on); new.codebytes = {new.run(new.base + k) for k in range(len(img.buf)) if new.buf[k] != img.buf[k]}
    bad = check(a.dev, new, a.trials)
    print("\n".join(bad) or "  equal to stock")
    if refs or bad: sys.exit(1)
    if a.out: write_hex(a.dev, new, a.out); print("wrote", a.out)


if __name__ == "__main__":
    main()
