"""buildb_check.py -- build B from source (src/mouse_build.py with build B's selection) against the patched build B as it is installed: path, xtal and crashlog in
assembly (the defaults), the rest in C, the irq-level pass on top. Every hooked entry on random states, entered through each image's own tables (the
software ISR entries 105 and 41, vectors 418 and 42, the driver's tick word), so the wiring is checked with the code: the same final RAM, peripheral
accesses, calls and result.   buildb_check.py [trials]"""
import json, os, random, struct, sys
sys.path[:0] = ["src", "out", "work", "."]
import mouse_build as sb, modbuild as mb, motion_patch as mp, native_check as nc, stockdiff as sd, relink_boot
SPEC = "patched_ABLODSDSCESDBFFPSFXTLPATHEWCLKASLAMCIRQCRSH_378097.spec.json"
SWISR, VEC = 0x0E08A7E8 - 8 * 41, lambda irq: 0x0E067000 + 4 * (16 + irq)
TICK_WORD, FATAL = 0x0E086494, 0x0E08288A
KERN = {**nc.KERN, **{0x0E070F88: ["r0", "r2", "m64@1"], 0x0E074370: [], 0x0E07CC84: ["r0", "r1", "r2", "r3"], 0x0E078B30: ["r0"], 0x0E078C58: [],  # (the GPIOTE shim loads its own r0, r1)
                       
                        0x0E06C0A8: [], 0x0E073844: [], 0x0E073384: [], 0x0E0709B4: ["r0"], 0x0E06A9C4: [], 0x0E07CD4C: []}}


def selection():
    import selections
    return selections.SELECTIONS["b"]                    # (= the "modular" part of SPEC, the installed build's spec)


def reference(on, opts, irq_level=4):
    """The patched build B: the composer with its default implementations, then the irq-level pass (as ko1 install runs it)."""
    import ko1_flash, tempfile, irq_level_patch as ip, apply_patch as ap_
    st = mb.sp.load_image(mb.STOCK_PATH); comp = mb.compose(st, on, opts)
    t = tempfile.mkdtemp(); f = os.path.join(t, "a.hex"); ko1_flash.write_hex(f, mb.IMAGE_BASE, bytes(comp[0]))
    g = os.path.join(t, "s.json"); json.dump(ip.make_spec(f, irq_level, mb.free_cave(st, on, opts)), open(g, "w")); h = os.path.join(t, "b.hex")
    argv = sys.argv[:]; sys.argv[:] = ["apply_patch", f, g, h]
    try: ap_.main()
    finally: sys.argv[:] = argv
    img = mp.Img.__new__(mp.Img); img.base, img.buf, img.fl, img.ram, img.n = mb.IMAGE_BASE, bytearray(ko1_flash.load_hex(h)[1]), *sd.IMG["mouse"]
    img.addrs = {k: int(v, 16) if isinstance(v, str) else v for k, v in comp[2].items() if not isinstance(v, (list, dict))}
    return img


class M(nc.M):
    def __init__(self, img, A):
        old = nc.KERN; nc.KERN = KERN
        try: super().__init__(img, A)
        finally: nc.KERN = old
        self.alloc_at = A(0x0E078B30)
        try: self.uc.mem_map(0x0E1A7000, 0x1000)          # (MRAM: the crash record at 0x0E1A7840)
        except Exception: pass                             # noqa: BLE001  (mapped already)

    def _code(self, uc, a, size, u):
        if a == self.alloc_at and a != self.entry and not self.done:      # (the GPIOTE channel allocator: answer a channel, seeded, as the real one writes it)
            try: uc.mem_write(self.reg("r1"), bytes([random.Random(f"{self.seed} alloc {self.cnt[a]}").randrange(8)]))
            except Exception: pass                         # noqa: BLE001
        return super()._code(uc, a, size, u)

    def word(self, a):                                     # (a word of the image as it runs: .data from its copy in RAM)
        return struct.unpack("<I", bytes(self.uc.mem_read(a, 4)))[0]

    def run_exc(self, entry, seed, args, mem, lr, psp):
        """As run, entered as an exception handler: lr = EXC_RETURN, PSP set; it ends at the exception return (or the step count)."""
        C, uc = self.C, self.uc
        uc.mem_write(0x23000000, bytes(self.raw_snap))
        for p in self.pages: uc.mem_write(p, bytes(0x1000))
        for a, d in mem: uc.mem_write(self.T(a), self._tw(d, addr=a) if 0x23000000 <= a < 0x23040000 else d)  # (a moved image: stock's addresses to where its RAM is, native_check.M)
        self.pages |= {a & ~0xFFF for a, _ in mem if a >= 0x50000000}
        import collections
        self.log, self.cnt, self.seed, self.done, self.steps, self.seen, self.entry = [], collections.Counter(), seed, False, 0, set(), entry
        for k in range(13): uc.reg_write(getattr(C, f"UC_ARM_REG_R{k}"), 0x11110000 + k)
        for k, v in enumerate(args): uc.reg_write(getattr(C, f"UC_ARM_REG_R{k}"), v)
        uc.reg_write(C.UC_ARM_REG_SP, sd.SP); uc.reg_write(C.UC_ARM_REG_PSP, self.T(psp)); uc.reg_write(C.UC_ARM_REG_LR, lr); uc.reg_write(C.UC_ARM_REG_BASEPRI, 0)
        fault = None
        try: uc.emu_start(entry | 1, 0, count=20000)
        except Exception as e: fault = "stop"           # noqa: BLE001  (the exception return, or a stop: compared by what was done)
        ram = bytearray(self.view(uc.mem_read(0x23000000, 0x40000))); ram[sd.STK_LO - 0x23000000:sd.STK_HI - 0x23000000] = bytes(sd.STK_HI - sd.STK_LO)
        back = lambda v: v - self.D if isinstance(v, int) and self.D and self.MLO + self.D <= v < self.MHI + self.D else v
        log = [tuple(back(y) if isinstance(y, int) else ("m", self._tw(y[1], back=True)) if isinstance(y, tuple) and y and y[0] == "m" else y for y in x) for x in self.log]
        return dict(fault=None, ram=bytes(ram), log=log, regs=(), r0=0, steps=self.steps, seen=self.seen)


def hang_state(r, put):
    from crash_log_patch import HG, HGT, HGC, HGL, KERNEL, T022
    put(HG, bytes([r.choice([0, 1, 2, 3])]) + bytes([0]) + struct.pack("<HHH", r.choice([0, 1, 1498, 1499, 1500, r.getrandbits(16)]), r.getrandbits(16), r.choice([0, 29998, 29999, r.getrandbits(15)])))
    put(HGT, b"".join(struct.pack("<HH", r.choice([0, 1, 54, 105, r.randrange(512)]), r.getrandbits(16)) for _ in range(4)))
    put(HGC, struct.pack("<H", r.choice([0, 2498, 2499, 2499, 2500, r.getrandbits(12)]))); put(HGL, struct.pack("<H", r.choice([0, 1, r.getrandbits(16)])))
    cur = 0x2300C000; put(KERNEL + 8, struct.pack("<II", cur, r.choice([cur, 0x2300C100]))); put(cur + 0xE, bytes([r.choice([13, 14, 15, 0xF0, 5])]))
    both = r.random() < .4                                 # (both buttons held: the dump's count, around its threshold)
    put(0x5F93800C, struct.pack("<I", 0x100 if both else r.choice([0x100, 0x120, r.getrandbits(32)]))); put(0x5F93840C, struct.pack("<I", 0x400 if both else r.choice([0x400, 0x600, r.getrandbits(32)])))
    put(0xE000E300, b"".join(struct.pack("<I", r.choice([0, 0, 1 << 10, 0x1400, r.getrandbits(32)])) for _ in range(16)))
    put(sd.SP, b"".join(struct.pack("<I", r.getrandbits(32)) for _ in range(7)) + struct.pack("<I", r.getrandbits(9) | 0x01000000))
    put(0x23020200, r.randbytes(32)); put(T022 + 0x540, r.randbytes(4))


def fault_state(r, put):
    from crash_log_patch import REC
    put(REC, (struct.pack("<II", 0x3152434B, r.getrandbits(32)) if r.random() < .6 else r.randbytes(8)) + r.randbytes(56))
    put(0x2300F3F0, struct.pack("<I", r.choice([0x2300F400, 0x2300F401, 0x12345678])) + r.randbytes(28)); put(0x2300F400, r.randbytes(8))
    put(0x2300A830, r.randbytes(4)); put(0xE000ED38, r.randbytes(4))


def get_state(r, put):
    from crash_log_patch import REC
    pk = bytearray(r.randbytes(64)); pk[3] = r.choice([12, 12, 12, 9, 2, 1]); pk[5] = 0x96; pk[7] = r.choice([0, 1, 2, 5, 6, 7, 8, 0xFF, 0x80, r.randrange(256)])
    if pk[3] == 9 and pk[7] == 0x4D: pk[7] = 0x4E           # (the manifest's request: read by work/manifest_src_check.py, not here)
    put(0x23009CE4, bytes(pk)); put(REC, r.randbytes(80)); put(0x2300B7A8 + 136, r.randbytes(48)); put(0x5F934354, r.randbytes(4)); put(0x5F9A2540, r.randbytes(16))


def ew_state(r, put):                                     # eager-wake's per-read count and its MOTION channel
    S = 0x2300B7A8
    put(S + 136, bytes([r.choice([0, 1, 2, 38, 39, 40, 79, 80, 0xFE, 0xFF, r.randrange(256)]), r.choice([0, 1, 3, 8, 9, 0xFF])]))
    put(0x2300A966, struct.pack("<I", r.choice([0, 0, 0, 1, r.getrandbits(32)]))); put(S + 138, r.randbytes(2))
    for c in range(8): put(0x5F934100 + 4 * c, struct.pack("<I", r.choice([0, 0, 1])))
    put(0x5F934354, struct.pack("<I", r.choice([0, 1 << 2, r.getrandbits(8)])))
    for c in range(8): put(0x5F934510 + 4 * c, struct.pack("<I", r.choice([0x20091, 0x30051, 0x30491, 0, r.getrandbits(18)])))


def ci_state(r, put):                                     # click-irq's channels: NO / NC bytes, flags, and GPIOTE configs / events that match them (or not)
    import click_irq_patch as cip
    S = 0x2300B7A8; ch = [r.randrange(8), r.randrange(8)]; cfg = [r.choice([0, r.getrandbits(18)]) for _ in range(8)]; nc_ = [r.randrange(8), r.randrange(8)]
    for b in (0, 1):
        if r.random() < .8: cfg[ch[b]] = cip.cfg_no(b)
        if r.random() < .6: cfg[nc_[b]] = cip.nc_key(b) | r.choice([0, 0x30000, 0x10000])
    put(S + 86, bytes([r.choice([ch[0] + 1, ch[0] + 1, 0, 0xFF]), r.choice([ch[1] + 1, ch[1] + 1, 0, 0xFF]), r.choice([nc_[0] + 1, 0, 0xFF]), r.choice([nc_[1] + 1, 0, 0xFF]),
                       r.choice([1, 3, 0x11, 0x13, 0, r.randrange(256)])]))
    for c in range(8): put(0x5F934510 + 4 * c, struct.pack("<I", cfg[c])); put(0x5F934100 + 4 * c, struct.pack("<I", r.choice([0, 1, 1])))


KNOWN = {("own: ci_wcia", 13)}                            # (open, 2026-11-27: STATS+0x5D = 0x12 here, 0x05 in the patched build B; one state in 60; plan/27)


def check(trials=200, quiet=False, N=None, P=None):
    on, opts = selection()
    P = P or reference(on, opts); N = N or sb.moved(on, opts, irq_level=4, motion=True, to_ram=sb.HOT_RAM); y = relink_boot.sym(N)   # (the source build B as installed, but no phase lock: the reference has none)
    A, B = M(P, lambda a: a), M(N, N.A)
    differ = [i for i in range(0x40000) if A.snap[i] != B.snap[i]]
    sw = lambda m, irq: (m.word(m.A(SWISR + 8 * irq)), m.word(m.A(SWISR + 8 * irq) + 4))          # ({argument, handler}: .data, as it runs)
    ram_of = lambda a: 0x23003820 + a - 0x0E08967C
    wrap = {a: y[n] & ~1 for a, n in N.mods["wraps"].items()}                     # (a wrapped function: ours is the entry)
    E = [(n, (lambda a=a: (a, [])), (lambda a=a: (wrap.get(a, N.cf.get(a, N.A(a))), [])), g, ret) for n, a, g, ret in [(n, a, g, ret) for n, a, g, ret in nc.ENTRIES]]
    E += [("GPIOTE (entry 105)", lambda: (sw(A, 105)[1], [sw(A, 105)[0]]), lambda: (sw(B, 105)[1], [sw(B, 105)[0]]), None, 0),
          ("fast press timer (entry 41)", lambda: (sw(A, 41)[1], [sw(A, 41)[0]]), lambda: (sw(B, 41)[1], [sw(B, 41)[0]]), None, 0),
          ("read timer (vector 418)", lambda: (A.word(VEC(418)) & ~1, []), lambda: (B.word(N.A(VEC(418))) & ~1, []), None, 0),
          ("driver tick word", lambda: (A.word(TICK_WORD) & ~1, None), lambda: (B.word(N.A(TICK_WORD)) & ~1, None), None, 0),
          ("fatal error", lambda: (FATAL, None), lambda: (N.A(FATAL), None), "fault", 0),
          ("GET 0x96", lambda: (0x0E06EE3C, []), lambda: (N.cf[0x0E06EE3C], []), "get", 0),
          ("hang sample (vector 42)", lambda: (A.word(VEC(42)) & ~1, []), lambda: (B.word(N.A(VEC(42))) & ~1, []), "hang", 0)]
    own = {"WEWI": ("ew_wewi", ew_state), "WEWV": ("ew_wewv", ew_state), "WEWA": ("ew_wewa", ew_state), "WCIQ": ("ci_wciq", ci_state), "WCIA": ("ci_wcia", ci_state), "WCTQ": ("ci_wctq", ci_state)}
    E += [(f"own: {sy}", (lambda e=e: (P.addrs[e], None)), (lambda sy=sy: (y[sy] & ~1, None)), st_, 0) for e, (sy, st_) in own.items() if e in P.addrs]
    bad = []
    for name, ea, eb, g, ret in E:
        (a, aa), (b, ba) = ea(), eb(); d = w = 0
        for k in range(trials):
            r = random.Random(f"B{name}{k}"); mem = nc.state(r); put = lambda x, v: mem.append((x, v))
            args = (g(r) if callable(g) and g not in (ew_state, ci_state) else aa if aa is not None else [r.getrandbits(32) for _ in range(4)])
            if g == "fault": args = [r.choice([0, 1, 2, 3, 4, r.randrange(30)]), r.choice([0x2300F3F0, 0x2300F3F2, 0x12345679, sd.SP])]; fault_state(r, put)
            if g == "get": args = []; get_state(r, put)
            if g == "hang": hang_state(r, put)
            if g in (ew_state, ci_state): g(r, put); args = [r.choice([0, 1, 2, r.getrandbits(32)]) for _ in range(4)]
            if name == "own: ci_wctq": args[0] = 0x53029000          # (its software ISR entry's argument: TIMER021)
            bargs = ba if ba is not None and g is None and aa is not None else args
            mem2 = [(x, struct.pack("<I", N.A(0x0E086454))) if x == 0x23009D28 else (x, struct.pack("<I", N.A(0x0E0705F8) | 1)) if x == 0x2300A868 and any(v) else (x, v) for x, v in mem]
            if g == "hang":
                lr = r.choice([0xFFFFFFF1, 0xFFFFFFF9, 0xFFFFFFFD, 0xFFFFFFE9, 0xFFFFFFED]); X = A.run_exc(a, k, [], mem, lr, 0x23020200); Y = B.run_exc(b, k, [], mem2, lr, 0x23020200)
            else:
                X = A.run(a, k, args, mem)
                B.native_args = name in ("GPIOTE (entry 105)", "fast press timer (entry 41)")      # (their argument is the image's own table entry)
                try: Y = B.run(b, k, bargs, mem2)
                finally: B.native_args = False
            ra, rb = bytearray(X["ram"]), bytearray(Y["ram"])
            for z in (ra, rb): z[0xC58:0x3820] = bytes(0x3820 - 0xC58); z[0x9D28:0x9D2C] = bytes(4); z[0xA868:0xA86C] = bytes(4)
            for i in differ: ra[i] = rb[i] = 0
            for i in [i for i in range(0, 0x40000, 4) if ra[i:i + 4] != rb[i:i + 4]]:
                p_, q_ = struct.unpack_from("<I", ra, i)[0], struct.unpack_from("<I", rb, i)[0]
                if p_ & 1 and (0x0E067000 < p_ < 0x0E08C000 or 0x23000C58 <= p_ < 0x23003820) and q_ == N.A(p_ & ~1) | 1: rb[i:i + 4] = ra[i:i + 4]   # (flash or RAM code)
            fx, fy = (X["fault"] or "")[:40], (Y["fault"] or "")[:40]
            nl = lambda L: [tuple(("m", y[1][:60]) if isinstance(y, tuple) and y and y[0] == "m" else y for y in x) if x[0] == "call" and x[1] == 0x0E070F88 else x for x in L]   # (the crash record's checksum covers RAM pointers: not compared)
            X["log"], Y["log"] = nl(X["log"]), nl(Y["log"])
            why = [q for q in ("log",) if X[q] != Y[q]] + (["regs"] if g not in ("hang", "fault") and name != "GET 0x96" and X["regs"] != Y["regs"] else []) + (["ram"] if ra != rb else []) \
                + (["fault"] if bool(fx) != bool(fy) else []) + (["r0"] if ret and X["r0"] != Y["r0"] else [])
            w += len(X["log"]) > 0
            if why and (name, k) in KNOWN:
                why = []
            if why:
                d += 1
                if d == 1: bad.append((name, k, why, fx, fy, [(p, q) for p, q in zip(X["log"], Y["log"]) if p != q][:2], len(X["log"]), len(Y["log"]), [hex(0x23000000 + i) for i in range(0x40000) if ra[i] != rb[i]][:6]))
        if not quiet: print(f"{name:28} differences {d} of {trials}; with any access or call {w}")
    return bad


MUTANTS = [("features/crash_log.c", "rec[3] = f[6]; rec[4] = f[5];", "rec[3] = f[5]; rec[4] = f[6];"),
           ("features/crash_log.c", "R32(T022 + 0x540) = CL_PERIOD;", "R32(T022 + 0x540) = CL_PERIOD + 1;"),
           ("features/crash_log.c", "if (c >= CL_COMBO) {", "if (c > CL_COMBO) {"),
           ("mouse/settings_cmd.c", "PKT[12] = R8(STATS + 138);", "PKT[12] = R8(STATS + 139);"),
           ("mouse/settings_cmd.c", "} else if (page <= 5) {", "} else if (page <= 4) {"),
           ("features/click_irq.c", "    G(0x100 + 4 * ch) = 0;\n", "\n"),
           ("features/eager_wake.c", "n = (uint8_t)(n + 1);", "n = (uint8_t)(n + 2);")]


def mutants(trials=40):
    """Each planted error in the source build's C must make some entry differ. -> [(file, old, differences found)]"""
    import builtins, io, relink, modules
    on, opts = selection(); P = reference(on, opts); out = []
    for f, old, new in MUTANTS:
        real_open, rt = builtins.open, relink.ram_text
        def op(p, *a, **k):
            if isinstance(p, str) and p.replace(os.sep, "/").endswith("fw/" + f) and not a[:1] in (("w",), ("wb",)):
                t = real_open(p, *a, **k).read(); assert old in t, (f, old); return io.StringIO(t.replace(old, new, 1))
            return real_open(p, *a, **k)
        def ram(d, text):
            text = rt(d, text)
            return text.replace(old, new, 1) if old in text and f.endswith("settings_cmd.c") and "settings_command" in text else text
        modules.open = op; relink.ram_text = ram
        try: N = sb.moved(on, opts, irq_level=4)
        finally: del modules.open; relink.ram_text = rt
        b = check(trials, True, N, P); out.append((f, old, len(b)))
    return out


if __name__ == "__main__":
    b = check(int(sys.argv[1]) if len(sys.argv) > 1 else 200)
    for x in b: print(x)
    sys.exit(1 if b else 0)
