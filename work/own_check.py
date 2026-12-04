"""own_check.py -- our C outside the motion path (src/own.py) against the image it came from: stock, and stock with the value modules patched in (frozen: src/patched_ref.py).   own_check.py [trials]"""
import random, struct, sys
sys.path[:0] = ["src", "out", "work", "."]
import mouse_build as sb, motion_patch as mp, own, patched_ref, relink_boot, selections, sensor_scripts as ss, stock, stockdiff as sd, native_check as nc


COVER = {}
DETAIL = None                                                 # (case, function): stock instructions run
CALLS = {**{0x2301B340 + 4 * j: f"slot{j}" for j in range(12)}, 0x2301B300: "cb", 0x2301B310: "cb2", 0x2301B320: "cb3", 0x0E0711A4: "save", 0x0E06E410: "e410", 0x0E06E428: "rate", 0x0E06E448: "transport", 0x0E06E608: "e608", 0x0E07CD4C: "squal", 0x0E07C8D4: "lodq", 0x0E07C7D8: "put", 0x0E07C7CC: "purge", 0x0E07BEE0: "sleep", 0x0E07CE1C: "restart", 0x0E07B0B4: "get"}


class S(nc.M):
    """nc.M with the sensor's register functions answered"""
    def _code(self, uc, a, size, u):
        if a in self.sens and a != self.entry and not self.done:
            k = self.sens[a]; r0, r1 = self.reg("r0"), self.reg("r1")
            self.log.append(("w", r0 & 0xFF, r1 & 0xFF) if k == "w" else ("r", r0 & 0xFF) if k == "r" else ("delay", r0))
            if k == "r" and (self.seed & 3): uc.mem_write(r1, bytes([self.seed * 37 & 0xFF]))      # (seed & 3 == 0: the read failed, the byte as it was)
            uc.reg_write(self.C.UC_ARM_REG_PC, self.reg("lr") | 1); return
        k = self.kern.get(a)
        if k and a != self.entry and not self.done:
            r = [self.reg(f"r{i}") for i in range(4)]
            if k == "get":
                if self.got: self.log.append(("get",)); self.done = True; uc.reg_write(self.C.UC_ARM_REG_PC, sd.RET | 1); uc.emu_stop(); return
                self.got = True; self.log.append(("get", r[0], r[2], r[3])); uc.mem_write(r[1], self.msg)
            else: self.log.append((k,) + ((bytes(uc.mem_read(r[0], 12)), r[2], r[3]) if k == "put" else tuple(r[:2]) if k in ("sleep", "save") else () if k in ("cb3", "slot2") else (r[0], r[1]) if k in ("cb2", "slot4") else (r[0],) if k.startswith("slot") or k in ("cb", "e410", "rate", "e608", "lodq") else ()) + (self.reg("basepri"),))
            if k == "sleep" and len(self.log) > 1 + (self.seed >> 2 & 3): uc.mem_write(0x2300A8F8, bytes(4))
            n = self.cnt[k]; self.cnt[k] += 1; uc.reg_write(self.C.UC_ARM_REG_R0, random.Random(self.seed + len(self.log)).choice([1, 2, 4, 5, 7]) if k.startswith("slot") or k in ("cb", "cb2", "cb3", "rate", "transport") else 1 if k == "put" and n < (self.seed & 1) else 0)
            for x in ("R1", "R2", "R3", "R12"): uc.reg_write(getattr(self.C, "UC_ARM_REG_" + x), 0xDEAD0000)
            uc.reg_write(self.C.UC_ARM_REG_PC, self.reg("lr") | 1); return
        return super()._code(uc, a, size, u)


CASES = {"fixed": (["fix-a", "fix-b", "sds", "ce-static", "fps-fixed", "debounce-fixed", "motion-queue", "lod"], dict(selections.SELECTIONS["a"][1])), "stock": ([], {}), "panel": (["debounce-fixed", "motion-queue", "fps-fixed"], {"debounce-fixed.post": "panel", "debounce-fixed.pre": "stock", "motion-queue": "5", "fps-fixed": "8-16k"})}


def check(trials=60, quiet=True, wrong=None):
    bad = []
    for case, (on, opts) in CASES.items():
        opts = {k: v for k, v in opts.items() if k.split(".")[0] in on}
        img = mp.Img.__new__(mp.Img); img.base, img.buf, img.fl, img.ram, img.n = stock.IMAGE_BASE, bytearray(patched_ref.image(on, opts)[0] if on else stock.load_image()), *sd.IMG["mouse"]
        N = sb.moved(on, dict(opts, **(wrong or {})))
        A, B = S(img, lambda a: a), S(N, lambda a: N.A(a))
        for m in (A, B): m.sens = {m.A(ss.WR): "w", m.A(ss.RD): "r", m.A(ss.DLY): "d"}
        for m in (A, B): m.kern = {m.A(a): k for a, k in CALLS.items()}
        for f, names in own.MOUSE:
            for n, a in names.items():
                if n not in N.mods.get("skip", ()):
                    d, cov = 0, set()
                    for k in range(trials):
                        r = random.Random(f"{n}{k}"); mem = [(0x230064F0, bytes([r.randrange(256) for _ in range(4)]) + bytes([r.randrange(3)]) + r.randbytes(700)), (0x2300AA96, r.randbytes(8)), (0x2300B4E9, r.randbytes(0x830))]
                        g = [r.randrange(7)] if n == "radio_queue_init" else []
                        for m in (A, B): m.got = False
                        a1 = r.choice([0, 1, 2, 3, 4, 5, 7, 0x80, 0x82, 0x87, 0x18A7F, 0x7FFF, 800, 8000, r.getrandbits(32)]); A.msg = B.msg = struct.pack("<III", r.choice([2, 2, 3, 3, *range(12)]), r.choice([a1, a1, 1, 2, 3, 4, 4, 5, 5, 0x1B57, 0x1B58]), r.choice([0, 1, 2, 3, 1600, 26000, 0x1B57, 0x1B58, r.getrandbits(32)]))
                        if n == "paw_main": mem += [(0x2300A96C, r.randbytes(4)), (0x2300A8F4, struct.pack("<II", 0, r.choice([0, 0, 1])) + b""), (0x2300BD20, bytes(r.choice([0, 1, 2, 3, r.randrange(256)]) for _ in range(16))), (0x2300BD22, bytes([r.choice([0xB7, 0xBF, 0]), r.randrange(2)])), (0x2300BD2A, bytes([r.randrange(4), r.choice([4, 4, 0])])), (0x2300A860, struct.pack("<II", 0x2301B301, 0x2301B301)), (0x23009D28, struct.pack("<I", 0x2301B500)), (0x2301B510, struct.pack("<I", r.choice([0, 0x2301B301])))]
                        for m in (A, B): m.one = True
                        if n == "settings_command":
                            pk = bytearray(r.randbytes(64)); pk[3] = r.choice([2, 3, 4, 2]); pk[5] = r.choice([*range(0x15), *range(0x80, 0x98), 8, 8, 0x0B, 0x13, 0x13, 0x13, 0x13, 0, 0, 0, 3, 1, 2, r.randrange(256)]); pk[6] = r.choice([0, 1, 1, 2, 3]); pk[7] = r.choice([0, 1, 2, 3, 5, 6, 7, 0x82, 0x87, r.randrange(256)]) if pk[5] != 1 else r.randrange(9)
                            if pk[5] == 0x13 and r.random() < .5: pk[7] = 0; pk[6] = 1; F13 = True
                            else: F13 = False
                            blk = bytearray(r.randbytes(700)); blk[0] = 0; blk[4] = r.choice([0, 0, 0, 1, 2])
                            for q_ in range(3): blk[0xD6 * q_ + 0x3D] = r.randrange(8); blk[0xD6 * q_ + 0x3E] = r.randrange(5); blk[0xD6 * q_ + 0x53] = r.choice([8, 0x10, 0x11, 0x1F, 0x20, 0x40]); blk[0xD6 * q_ + 0x5B] = r.randrange(2)
                            if F13: blk[0x53] = r.choice([0x10, 0x11, 0x0F]); blk[4] = 0
                            fp = lambda: struct.pack("<I", r.choice([0, 0x2301B301, 0x2301B301, 0x2301B301]))
                            mem = [(0x23009CE4, bytes(pk)), (0x230064F0, bytes(blk)), (0x23009D24, bytes([r.choice([2, 3, 3, 1])])), (0x23009D28, struct.pack("<I", 0x2301B500 if r.random() < .9 or pk[5] in (3, 11) else 0)), (0x2301B500, b"".join((lambda v: struct.pack("<I", v and 0x2301B341 + 4 * j) if not (j == 2 and pk[5] == 11) else struct.pack("<I", 0x2301B349))(struct.unpack("<I", struct.pack("<I", 0x2301B301) if j == 3 and pk[5] == 11 else fp())[0]) for j in range(12))), (0x2300AE84, bytes([r.randrange(2)])), (0x2300BD20, r.randbytes(16)), (0x2300AE42, r.randbytes(0x40))]
                        X, Y = A.run(a, k, g, mem), B.run(N.cf[a], k, g, mem)
                        cov |= X["seen"]
                        ra, rb = bytearray(X["ram"]), bytearray(Y["ram"])
                        for z in (ra, rb):
                            z[0xC58:0x5E68] = bytes(0x5E68 - 0xC58)
                        if X["fault"] or Y["fault"] or X["log"] != Y["log"] or ra != rb or n != "paw_main" and X["regs"] != Y["regs"]:
                            d += 1
                            if DETAIL is not None and len(DETAIL) < 30: DETAIL.append((n, bytes(mem[0][1][:12]).hex() if n == 'settings_command' else '', [hex(x) for x in X['regs']], [hex(x) for x in Y['regs']], X['log'], Y['log'], [hex(0x23000000 + q) for q in range(0x40000) if ra[q] != rb[q]][:8], [(hex(0x23000000+q), ra[q], rb[q]) for q in range(0x40000) if ra[q] != rb[q]][:4]))
                    COVER[case, n] = cov
                    if d: bad.append((case, n, d, X["fault"], Y["fault"], len(X["log"]), len(Y["log"])))
                    if not quiet: print(f"{case:6} {n:20} differences {d} of {trials}; instructions {X['steps']} -> {Y['steps']}")
    return bad


if __name__ == "__main__":
    for x in check(int(sys.argv[1]) if len(sys.argv) > 1 else 60, False): print(x)
