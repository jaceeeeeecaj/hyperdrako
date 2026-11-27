"""native_check.py -- the modules as source (src/) against the patched build of the same selection: every hooked entry on random states, the same final RAM, peripheral
accesses, calls and result.   native_check.py [trials]"""
import collections, random, struct, sys
sys.path[:0] = ["src", "out", "work", "."]
import mouse_build as sb, modbuild as mb, motion_patch as mp, queue_build as qb, stockdiff as sd, relink_boot
KERN = {0x0E073814: ["r0", "r1", "r2"], 0x0E0737D0: ["r0"], 0x0E07D89A: ["r0", "r1"], 0x0E07C580: ["r0"], 0x0E07B370: ["r0"], 0x0E07B3D8: ["r0", "r2", "r3"], 0x0E07B000: ["r0", "m7@1"], 0x0E082A86: ["r0"], 0x0E07C580: ["r0"], 0x0E07C614: ["r0"], 0x0E0737D0: ["r0"], 0x0E0737EC: ["r0"], 0x0E06E448: [], 0x230028BC: ["r0", "m3@1"], 0x0E06BF3C: ["r0", "r1"],
        0x0E06C138: [], 0x0E06C1E0: [], 0x0E0705F8: ["r0"], 0x0E06A86C: [], 0x0E06CBD8: ["r0"], 0x0E06CC24: [], 0x0E081994: ["r0", "r1", "r2"], 0x0E081956: ["r0", "r1", "r2"], 0x0E081AE4: ["r0", "r1", "r2"], 0x0E081B2C: ["r0", "r1", "r2"], 0x0E081B16: ["r0", "r1", "r2"], 0x0E081AEE: ["r0", "r1", "r2"], 0x0E06A8A8: ["r0"], 0x0E07BAA0: ["r0"], 0x0E084EA0: ["r0", "m3@1"]}


class M(sd.Machine):
    def __init__(self, img, A, ab=None):
        super().__init__("mouse", b""); self.inv = {A(a): (a, s) for a, s in KERN.items()}; self.A = A
        self.uc.mem_map(0, 0x10000); self.uc.mem_map(0xE000E000, 0x1000); self.uc.mem_write(img.base, bytes(img.buf)); n = 0x23003820 - 0x23000C58; self.uc.mem_write(0x23000C58, img.get(0x23000C58, n))
        o = (img.sym["d_databss"] if hasattr(img, "sym") else 0x0E08967C) - img.base; self.uc.mem_write(0x23003820, bytes(img.buf[o:o + 0x2648])); self.uc.mem_write(0x2301B300, b"\x70\x47" * 64); self.snap = self.uc.mem_read(0x23000000, 0x40000)
    def stock(self, v):                                    # (a constant's address as stock has it)
        return next((x for x in (0x0E085108,) if self.A(x) == v), v)
    def _code(self, uc, a, size, _):
        if self.done: return
        if a == sd.RET: self.done = True; uc.emu_stop(); return
        sp = self.inv.get(a)
        if sp and a != self.entry:
            args = [(("m", bytes(uc.mem_read(self.reg("r" + x[-1]), int(x[1:x.index("@")])))) if x[0] == "m" else self.reg(x)) for x in sp[1]]
            self.log.append(("call", sp[0], *[self.stock(x) if isinstance(x, int) else x for x in args])); i = self.cnt[a]; self.cnt[a] += 1
            uc.reg_write(self.C.UC_ARM_REG_R0, random.Random((self.seed << 8) + i + sp[0]).choice([0, 0, 1, 0xFFFFFFF5])); lr = self.reg("lr")
            for k in ("R1", "R2", "R3", "R12"): uc.reg_write(getattr(self.C, "UC_ARM_REG_" + k), 0xDEAD0000 + len(self.log))
            uc.reg_write(self.C.UC_ARM_REG_PC, lr | 1); return
        self.steps += 1; self.seen.add(a)


def state(r):
    m = []; put = lambda a, d: m.append((a, d)); S = 0x2300B7A8
    put(S, bytes(r.choice([0, 0, 1, 2, 5, r.randrange(256)]) for _ in range(160)))
    put(S + 112, bytes(32)); put(S + 92, bytes([r.choice([0, 1, 0xF0])]))
    put(0x2300452D, bytes.fromhex("") + r.randbytes(0))
    for k in range(7): put(0x2300452D + 7 * k, bytes([r.choice([0, 1]), r.choice([0, 1, 2]), r.randrange(16), r.randrange(2), r.randrange(2), r.choice([0xFF, 0, 1, 3, 5, 7]), r.randrange(2)]))
    for p in (0x5F938000, 0x5F938200, 0x5F938400, 0x5F938C00): put(p + 0xC, struct.pack("<I", r.getrandbits(32))); [put(p + 0x80 + 4 * k, struct.pack("<I", r.choice([0, 2, 0xC, 1, r.getrandbits(8)]))) for k in range(16)]
    for c in range(8): put(0x5F934510 + 4 * c, struct.pack("<I", r.choice([0x30081, 0x300A4 | 1, 0x304A1, 0x10081, 0x300A1 + 0x400, r.getrandbits(18)])))
    put(0x2300A977, bytes(r.choice([0, 1, 2, r.randrange(256)]) for _ in range(96))); put(0x2300AE77, bytes([r.randrange(3)])); put(0x2300AA21, r.randbytes(8)); put(0x2300AACB, bytes([r.choice([1, 2, 4, 8])]))
    put(0x2300AE83, bytes([r.choice([0, 1, 2])])); put(0x23009D40, struct.pack("<I", r.choice([0, 1, 2, 3, r.getrandbits(8)]))); put(0x23009C70, struct.pack("<I", r.choice([0, 0, 1, 4]))); put(0x2300B20A, bytes([r.randrange(4), r.randrange(2)]))
    put(0x2300A868, struct.pack("<I", r.choice([0, 1]) and 0x0E0705F9)); put(0x2300BD2D, bytes([1])); put(0x2300BD22, bytes([0xB7, 0])); put(0x2300AAC6, bytes([6, 0, 1])); put(0x230084CC, struct.pack("<I", 1)); put(0x2300A8F4, bytes(4)); put(0x2300BD2C, b"\0"); put(0x2300BD1F, bytes([r.randrange(2)]))
    put(sd.OUTB, bytes([r.choice([0xA0, 0x20, 0, 0x80]), 0xB7]) + r.randbytes(4)); put(0x23009D28, struct.pack("<I", 0x0E086454)); put(0x23003B4C, struct.pack("<I", 0x5F9A5000)); put(0x230083C0, bytes([r.randrange(2)]))
    put(0x2301B400, r.randbytes(64)); put(0x2300A860, struct.pack("<II", 0x2301B301, 0x2301B301)); put(0x230064F0, r.randbytes(64)); put(0x230084C8, struct.pack("<I", sd.OUTB + 0x80)); put(0x230084C4, struct.pack("<I", sd.OUTB + 0xC0))
    return m


ENTRIES = [("button edge", 0x23000E10, lambda r: [r.randrange(7), r.randrange(2), r.getrandbits(8), r.getrandbits(8)], 0), ("click report", 0x230016AC, lambda r: [r.randrange(256), r.randrange(2), r.randrange(6), 0x2301B400], 0),
           ("engine timer start", 0x23000C60, lambda r: [r.choice([0, 1, 2, 3, 4, 0x82, 0x83]), r.choice([1, 8, 28])], 1), ("read tick", 0x0E07CC84, lambda r: [], 0), ("decode", 0x0E07CA04, lambda r: [sd.OUTB, 6], 0)]


def check(trials=400, quiet=False, mut=None, ref=None, build_kw={}, N=None):       # N: a source build made already (what ko1 install flashes)                # mut: a selection whose source build is wrong on purpose
    on, opts = qb.YOURS; on = on + ["motion-queue"]; o2 = dict(opts, **{f"{m}.impl": "c" for m in sb.modules.IMPL_C if m in on})
    comp = mb.compose(mb.sp.load_image(mb.STOCK_PATH), on, o2)
    if ref:                                                # the passes after the modules (irq level, clock) on the composed build, as ko1 install runs them
        import ko1_flash, tempfile, irq_level_patch as ip, apply_patch as ap_, json, os
        t = tempfile.mkdtemp(); f = os.path.join(t, "a.hex"); ko1_flash.write_hex(f, mb.IMAGE_BASE, bytes(comp[0]))
        for k, (spec, arg) in enumerate(((lambda p: ip.make_spec(p, build_kw["irq_level"], mb.free_cave(mb.sp.load_image(mb.STOCK_PATH), on, o2) if hasattr(mb, "free_cave") else None), None),)):
            g = os.path.join(t, f"s{k}.json"); json.dump(spec(f), open(g, "w")); h = os.path.join(t, f"b{k}.hex"); sys.argv[:] = ["apply_patch", f, g, h]; ap_.main(); f = h
        comp = (bytes(ko1_flash.load_hex(f)[1]),) + tuple(comp[1:])
    at = {k: int(v, 16) if isinstance(v, str) else v for k, v in comp[2].items() if not isinstance(v, list)}
    img = mp.Img.__new__(mp.Img); img.base, img.buf, img.fl, img.ram, img.n = mb.IMAGE_BASE, bytearray(comp[0]), *sd.IMG["mouse"]
    N = N or sb.moved(on, dict(opts, **(mut or {})), **build_kw); y = relink_boot.sym(N); wrap = {a: y[s] & ~1 for a, s in N.mods["wraps"].items()}
    A, B = M(img, lambda a: a), M(N, lambda a: N.A(a)); bad = []
    differ = [i for i in range(0x40000) if A.snap[i] != B.snap[i]]          # pointers into flash, where the images differ
    if ref: ENTRIES_ = ENTRIES + [("SPI set-up", 0x0E06BB0C, lambda r: [], 1), ("read timer start", 0x0E06C138, lambda r: [], 1)]
    own = [(f"own: {sy}", at[w], (lambda r: [r.choice([0, 1, 2, r.getrandbits(8)]), r.getrandbits(16), 0, 0]), 0, sy) for w, sy in (("WLND", "as_wlnd"), ("WLFT", "as_wlft"), ("WXON", "xt_wxon"), ("WXOF", "xt_wxof"), ("WPTH", "path_wpth"), ("WCKR", "ck_core"))]
    for name, a, args, ret, *sy in (ENTRIES_ if ref else ENTRIES) + (own if not ref else []):
        d = 0; w = 0
        for k in range(trials):
            r = random.Random(f"{name}{k}"); mem = state(r); g = args(r)
            mem2 = [(x, struct.pack("<I", N.A(0x0E086454))) if x == 0x23009D28 else (x, struct.pack("<I", N.A(0x0E0705F8) | 1)) if x == 0x2300A868 and any(v) else (x, v) for x, v in mem]
            e = (y[sy[0]] & ~1) if sy else wrap.get(a, N.A(a)); X = A.run(a, k, g, mem); Y = B.run(e, k, g, mem2)
            ra, rb = bytearray(X["ram"]), bytearray(Y["ram"])
            for z in (ra, rb): z[0xC58:0x3820] = bytes(0x3820 - 0xC58); z[0x9D28:0x9D2C] = bytes(4); z[0xA868:0xA86C] = bytes(4)
            for i in differ: ra[i] = rb[i] = 0
            for i in [i for i in range(0, 0x40000, 4) if ra[i:i + 4] != rb[i:i + 4]]:      # a code address: the same function, where it is in each image
                p_, q_ = struct.unpack_from("<I", ra, i)[0], struct.unpack_from("<I", rb, i)[0]
                if p_ & 1 and 0x0E067000 < p_ < 0x0E08C000 and q_ == N.A(p_ & ~1) | 1: rb[i:i + 4] = ra[i:i + 4]
            why = [q for q in ("fault", "log", "regs") if X[q] != Y[q]] + (["ram"] if ra != rb else []) + (["r0"] if ret and X["r0"] != Y["r0"] else []) + (["stock fault"] if X["fault"] else [])
            w += len(X["log"]) > 0
            if why:
                d += 1
                if d == 1: bad.append((name, k, why, X["fault"], Y["fault"], [(p, q) for p, q in zip(X["log"], Y["log"]) if p != q][:2], len(X["log"]), len(Y["log"]), [hex(0x23000000 + i) for i in range(0x40000) if ra[i] != rb[i]][:6]))
        if not quiet: print(f"{name:20} differences {d} of {trials}; with any access or call {w}")
    return bad


if __name__ == "__main__":
    b = check(int(sys.argv[1]) if len(sys.argv) > 1 else 400)
    for x in b: print(x)
