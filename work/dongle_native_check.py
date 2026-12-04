"""dongle_native_check.py -- the dongle from source (src/dongle.py) against the patched build of the same modules (patched_RXSOFSERVO_RAD_K_C_T_D_X.hex): every entry the
modules touch, on random states (stockdiff's dongle states and our own), the same final RAM, peripheral accesses and calls.   dongle_native_check.py [trials]"""
import random, struct, sys
sys.path[:0] = ["src", "out", "work", "."]
import dongle as sb, motion_patch as mp, relink, relink_boot, stockdiff as sd
import os
REF = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "patched_RXSOFSERVO_RAD_K_C_T_D_X.hex")
REF_SHA256 = "b00724dbdfa2a994beba7d1c2a16a0aebfec581378bc5723743cf4b820206012"     # (built by: ko1 install dongle --dry-run --yes --dongle-features=sof,servo,layout,linkstat,chanset,chainstat,display,xtal --channels 2478; any other dongle install in this folder overwrites it)
STUBS = {0x0E0B29B0: "group6 stock", 0x0E0B1F74: "hfxo", 0x0E0C0CF4: "xfer next", 0x0E0BFF3C: "hid write", 0x0E0B87DC: "clean", 0x0E0B87EC: "inval",
         0x0E0BCFE8: "alloc", 0x0E0C29CE: "append", 0x230007EC: "long msg", 0x0E0B1DCC: "b1dcc", 0x23001700: "rate", 0x0E0C2692: "wait", 0x23001098: "lost", 0x23001570: "lost2"}
ARGS = {"group6 stock": 2, "xfer next": 4, "hid write": 3, "clean": 2, "inval": 2, "alloc": 1, "append": 2, "c22fc": 2, "long msg": 2, "rate": 1, "wait": 1}


def bl_target(img, a):
    import xtal_patch as xp
    return xp.bl_target(*struct.unpack("<HH", img.get(a, 4)), a)


MV_LO, MV_HI = 0x230026E0, 0x23020000                      # stock's .data, .bss and no-init RAM: moved up together when the RAM code grows (work/relink.py)


def shift_of(N):
    """How far a source build moved stock's RAM (its RAM code grown past stock's block, plus any ramdelta asked for): 0 for most builds."""
    return getattr(N, "ramdelta", 0) or 0                  # (relink's Moved: the RAM code's growth included)


def mv(a, sh): return a + sh if sh and MV_LO <= a < MV_HI else a
def unmv(a, sh): return a - sh if sh and MV_LO + sh <= a < MV_HI + sh else a


class M(sd.Machine):
    def __init__(self, img, A, sh=0):
        super().__init__("dongle", b""); self.A = A; self.inv = {A(a): n for a, n in STUBS.items()}
        for m in ((0, 0x10000), (0xE000E000, 0x1000), (0x2F000000, 0x1000000)): self.uc.mem_map(*m)
        self.uc.mem_write(img.base, bytes(img.buf)); self.uc.mem_write(0x230007A0, img.get(0x230007A0, MV_LO + sh - 0x230007A0)); self.unicorn_fix()
        o = (img.sym["d_databss"] if hasattr(img, "sym") else 0x0E0C63FC) - img.base; self.uc.mem_write(MV_LO + sh, bytes(img.buf[o:o + 0x1BF8]))
        self.snap = self.uc.mem_read(0x23000000, 0x40000)

    def _code(self, uc, a, size, _):
        if self.done: return
        if a == sd.RET: self.done = True; uc.emu_stop(); return
        n = self.inv.get(a)
        if n and a != self.entry:
            self.log.append(("call", n, *[self.reg(f"r{i}") for i in range(ARGS.get(n, 0))]))
            k = self.cnt[a]; self.cnt[a] += 1
            uc.reg_write(self.C.UC_ARM_REG_R0, random.Random(f"{self.seed} {k} {n}").choice([0, 0, 1, 5]) if n != "alloc" else 0x2301C000)
            for x in ("R1", "R2", "R3", "R12"): uc.reg_write(getattr(self.C, "UC_ARM_REG_" + x), 0xDEAD0000)
            uc.reg_write(self.C.UC_ARM_REG_PC, self.reg("lr") | 1); return
        self.steps += 1; self.seen.add(a)


def blocks(r, put):
    for b, n in ((0x23028080, 256), (0x23028180, 16), (0x23028200, 136), (0x23028300, 312)):
        d = bytearray(r.randbytes(n))
        if r.random() < .7: struct.pack_into("<I", d, 0, {0x23028080: 0x4B4E494C, 0x23028180: 0x4E414843, 0x23028200: 0x4E414353, 0x23028300: 0x314E4843}[b])
        if b == 0x23028080: d[6] = r.choice([0, 1])
        put(b, bytes(d))
    hop = r.choice([bytes([78] * 5), bytes([78] * 5), bytes([78] * 5), bytes([78] * 4 + [26]), bytes(r.randrange(2, 81) for _ in range(5))]); put(0x230083C6, hop); put(0x23008423, bytes([r.choice([78, hop[0], 3])]))
    put(0x5302C708, struct.pack("<I", r.choice([78, 78, 78 | 0x100, 26, hop[0]]))); put(0x5302C70C, struct.pack("<I", r.choice([0, 0x80000000])))
    put(0x23002EA7, bytes([r.choice([2, 76, 40, 80, 10, 77]) for _ in range(6)])); put(0x23006DE6, bytes([r.choice([0, 1, 2])]))
    put(0x5F9A3554, struct.pack("<I", r.choice([0, 1, 0x500, 0x501, 0xF901, 0xF900, r.getrandbits(16)]))); put(0x5F9A3544, struct.pack("<I", r.choice([0, 100, 249, 240]))); put(0x5F9A3548, r.randbytes(4))
    put(0x2F700928, struct.pack("<I", r.choice([0, 1, 3]))); put(0x2301B400, struct.pack('<IIII', r.getrandbits(32), 0x2301B400, r.getrandbits(32), r.getrandbits(32)) + bytes(8) + bytes([r.choice([0x81, 0x82, 0x01])]) + r.randbytes(8))
    put(0x2F0BFE00, r.randbytes(64)); put(0x2F0BFC00, r.randbytes(16))
    if r.random() < .5: put(0x2F0BFE20, struct.pack("<I", 0x31505041))


def g6(r, put):
    q = bytearray(r.randbytes(64)); q[5] = r.choice([0x68, 0x69, 0x70, 0x71, 0x75, 0x76, 0x78, 0x77, 0x6D, 0x12]); q[6] = r.choice([0, 1, 2, 3, 5, 9, 10, 255, r.randrange(256)]); q[7] = r.choice([0, 1, 4, 9, 10, 100, 249, 250, r.randrange(256)])
    if r.random() < .3: q[63] = 0
    put(0x23006D08, bytes(q)); put(0x2300841D, bytes([r.choice([0x40, 0x80, 8])])); put(0x230083C2, bytes([r.randrange(5)])); put(0x23006E1C, bytes([r.randrange(2)]))


def check(trials=200, quiet=False, wrong=None, ref=REF, N=None):      # ref: the patched radio core; N: the source build (what ko1 install flashes)
    from xtal_patch import bl_target as blt
    if ref == REF:
        import hashlib
        if hashlib.sha256(open(REF, "rb").read()).hexdigest() != REF_SHA256:
            raise SystemExit(f"{REF} is not the reference this check was made for (another dongle install overwrote it); rebuild it: see REF_SHA256 in {__file__}")
    P = mp.Img("dongle", ref); N = N or sb.moved(); y = relink_boot.sym(N)
    if wrong:
        import relink as rl
        o = rl.c_replacements
    sh = shift_of(N)                                       # (the source build's RAM moved: its side translated, inputs forward, RAM and logs back)
    A, B = M(P, lambda a: a), M(N, N.A, sh)
    def back(ram):                                         # (the source build's RAM as stock's layout)
        z = bytearray(ram)
        if sh:
            z[0x7A0:MV_LO - 0x23000000 + sh] = bytes(MV_LO - 0x23000000 + sh - 0x7A0)
            z[MV_LO - 0x23000000:MV_HI - 0x23000000] = bytes(ram[MV_LO - 0x23000000 + sh:MV_HI - 0x23000000 + sh])
            z[MV_HI - 0x23000000:MV_HI - 0x23000000 + sh] = bytes(sh)
        return z
    def back_log(log):
        if not sh: return log
        return [(e[0], e[1], e[2], unmv(e[3], sh)) if e[0] == "w" and len(e) == 4 else (e[0], e[1], *[unmv(v, sh) for v in e[2:]]) if e[0] == "call" else e for e in log]
    snapB = back(B.snap); snapA = bytearray(A.snap)
    if sh: snapA[MV_HI - 0x23000000:MV_HI - 0x23000000 + sh] = bytes(sh)
    differ = [i for i in range(0x40000) if snapA[i] != snapB[i]]         # pointers into flash in .data, where the images differ
    t = lambda a: blt(*struct.unpack("<HH", P.get(a, 4)), a)
    lit = lambda a: struct.unpack("<I", P.get(a, 4))[0] & ~1
    E = [("group 6", t(0x0E0B2E2A), y["group6"], g6, []), ("radio (vector 44)", 0x0E0B4AB0, N.A(0x0E0B4AB0), sd.d_irq, []), ("slot timer (vector 40)", 0x0E0B4AE4, N.A(0x0E0B4AE4), sd.d_slot, []),
         ("generator", 0x23000E90, y["chanset_gen"], sd.d_next, []), ("SOF hook", t(0x0E0B80CE), y["usb_sof_hook"], sd.d_sof, [0, 0, 0, 0, 0x2301B400])] + \
        ([("collect hook", t(0x0E0B817C), y["usb_col_hook"], lambda r, p: [], [0, 0, 0, 0, 0x2301B400]),                  # (chainstat's: a usbdirect build has none,
          ("arm hook", t(0x0E0C1682), y["arm_hook"], lambda r, p: [], [0x2301A000, 0x2301B400, 7, 9])] if "usb_col_hook" in y else []) + [   #  TIMER021 is usbdirect's)
         ("report submit", 0x23000C88, N.cf[0x23000C88], sd.d_sub, []),
         ("SOF callback", 0x23001908, N.cf.get(0x23001908, N.A(0x23001908)), sd.d_sof, []), ("xtal", t(0x0E0B20B6), y["xtal_start"], lambda r, p: [], [])]
    bad = []
    for name, ea, eb, setup, args in E:
        d = 0
        for k in range(trials):
            r = random.Random(f"{name}{k}"); mem = []; put = lambda a, v: mem.append((a, v))
            g = setup(r, put) or []; blocks(r, put)
            X, Y = A.run(ea, k, args or g, mem), B.run(eb, k, [mv(v, sh) for v in (args or g)], [(mv(a, sh), v) for a, v in mem])
            Y = dict(Y, log=back_log(Y["log"]), regs=tuple(unmv(v, sh) for v in Y["regs"]))
            ra, rb = bytearray(X["ram"]), back(Y["ram"])
            if sh: ra[MV_HI - 0x23000000:MV_HI - 0x23000000 + sh] = bytes(sh)
            for z in (ra, rb): z[0x7A0:0x26E0] = bytes(0x26E0 - 0x7A0)
            for i in differ: ra[i] = rb[i] = 0
            if "ud_boot" in y: ra[0x28600:0x28700] = rb[0x28600:0x28700] = bytes(0x100)  # (usbdirect's own state, above stock's RAM: written by it, plan/30; up to pll's block)
            if "pl_boot" in y: ra[0x28700:0x28780] = rb[0x28700:0x28780] = bytes(0x80)   # (pll's own state, plan/31)
            for i in range(0, 0x40000, 4):
                if ra[i:i + 4] != rb[i:i + 4]:
                    p_, q_ = struct.unpack_from("<I", ra, i)[0], struct.unpack_from("<I", rb, i)[0]
                    if (p_ & 1 and 0x0E0B1000 < p_ < 0x0E0E0000 or 0x230007A0 <= p_ < 0x230026E0) and q_ == (N.A(p_ & ~1) | (p_ & 1)): rb[i:i + 4] = ra[i:i + 4]
                    elif sh and q_ == mv(p_, sh) and q_ != p_: rb[i:i + 4] = ra[i:i + 4]   # (a pointer into the moved RAM)
            why = [w for w in ("fault", "log", "regs") if X[w] != Y[w] and not (w == "regs" and name in ("group 6", "radio (vector 44)", "slot timer (vector 40)", "generator", "SOF callback", "report submit", "xtal"))] + (["ram"] if ra != rb else [])
            if why:
                d += 1
                if d == 1: bad.append((name, k, why, X["fault"], Y["fault"], [(p, q) for p, q in zip(X["log"], Y["log"]) if p != q][:3], len(X["log"]), len(Y["log"]), [hex(0x23000000 + i) for i in range(0x40000) if ra[i] != rb[i]][:6]))
        if not quiet: print(f"{name:24} differences {d} of {trials}")
    return bad


if __name__ == "__main__":
    for x in check(int(sys.argv[1]) if len(sys.argv) > 1 else 200): print(x)


MUTANTS = [("c -= 250;", "c -= 256;"), ("B16(p + 4) = (u16)(B16(p + 4) + 1);", "B16(p + 2) = (u16)(B16(p + 2) + 1);"), ("apart(ch, s[0]) > 2", "apart(ch, s[0]) > 1"),
           ("if (b > 7) b = 7;", "if (b > 6) b = 6;"), ("| 2;\n        l[0] = 1;", "| 1;\n        l[0] = 1;"), ("q[10] = R8(PENDING);", "q[10] = R8(STATE);"), ("(int)RAD(0x70C) >= 0", "(int)RAD(0x70C) > 0"),
           ("if (B8(6)) {", "if (!B8(6)) {"), ("since(6, t, INFL, FINFL);", "since(6, t, TARM, FINFL);")]


def mutants(trials=60):
    """each planted error in the modules' C must show"""
    import relink as rl
    o, seen = rl.ram_text, []
    for old, new in MUTANTS:
        rl.ram_text = lambda dev, text, old=old, new=new: o(dev, text.replace(old, new, 1) if old in text else text)
        try: seen.append((old, bool(check(trials, True))))
        finally: rl.ram_text = o
    return seen
