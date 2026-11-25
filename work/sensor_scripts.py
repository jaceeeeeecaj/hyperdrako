"""sensor_scripts.py -- the PAW3950 set-up scripts of an image, read out by running them: {name: [(kind, a, b)]}; `gen` writes fw/sensor/scripts.h (stock's) and src/sensor.py's module overrides."""
import os, struct, sys
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE); sys.path[:0] = [os.path.join(ROOT, "out"), HERE, ROOT]
import motion_patch as mp, stockdiff as sd
SCRIPTS = {"startup": 0x0E08335C, "mode_b": 0x0E083952, "mode_c": 0x0E083C50, "mode_d": 0x0E083F4E, "copy1": 0x0E084324, "copy2": 0x0E08464C, "copy3": 0x0E084978}
WR, RD, DLY = 0x0E06BDB8, 0x0E06BE28, 0x0E082800


class R(sd.Machine):
    def __init__(self, img=None):
        super().__init__("mouse", b"")
        if img: self.uc.mem_write(img.base, bytes(img.buf))
    def _code(self, uc, a, size, _):
        if self.done: return
        if a == sd.RET: self.done = True; uc.emu_stop(); return
        if a in (WR, RD, DLY):
            r0, r1 = self.reg("r0"), self.reg("r1")
            self.log.append(("w", r0 & 0xFF, r1 & 0xFF) if a == WR else ("r", r0 & 0xFF, 0) if a == RD else ("delay", r0, r1))
            if a == RD: uc.mem_write(r1, bytes([self.fill]))
            uc.reg_write(self.C.UC_ARM_REG_PC, self.reg("lr") | 1); return
        self.steps += 1; self.seen.add(a)


def read(img=None, which=SCRIPTS):
    m, out = R(img), {}
    for n, a in which.items():
        L = []
        for m.fill in (0x00, 0xFF):
            x = m.run(a, 0, [], []); assert not x["fault"], (n, x["fault"]); L.append(x["log"])
        ops = []
        for p, q in zip(*L):
            if p[0] == "w" and p != q:                     # written back: and-mask, or-bits
                assert p[1] == q[1]; ops.append(("rmw", p[1], (q[2] & ~p[2]) & 0xFF, p[2]))
            elif p[0] == "r": ops.append(("r", p[1]))
            else: ops.append(p)
        out[n] = ops
    return out


def show():
    S = read()
    for n, o in S.items(): print(n, len(o), [x for x in o if x[0] != "w"])


def rows(ops):
    """the C table's rows: [(reg, val, index of the value a module may change or None)]"""
    out = []
    for x in ops:
        if x[0] == "w": out.append((f"0x{x[1]:02X}", x[2]))
        elif x[0] == "delay": assert x[1] % 100 == 0; out.append(("W_DELAY", x[1] // 100))
        elif x[0] == "r": out.append(("W_READ", x[1]))
        else: out += [("W_BACK", x[1]), (f"0x{x[2]:02X}", x[3])]
    return out


def gen():
    S = read(); H = ["/* scripts.h -- the PAW3950 set-up scripts of stock 1.9.2.5 (work/sensor_scripts.py gen): { register, value } in order.", "   SV(script, row, stock's value): a module's value, or stock's. */"]
    for n, o in S.items():
        r = [f"{{{a}, SV({n}, {k}, 0x{v:02X})}}" for k, (a, v) in enumerate(rows(o))]
        H += [f"static const struct op script_{n}[] = {{"] + ["    " + ", ".join(r[j:j + 5]) + "," for j in range(0, len(r), 5)] + ["    {W_END, 0},", "};"]
    open(os.path.join(ROOT, "fw", "sensor", "scripts.h"), "w").write("\n".join(H) + "\n")


def overrides(img):
    """{(script, row): value} where the image's scripts differ from stock's; only scripts that still are scripts (a patched build uses some of their space for code)"""
    i = mp.Img.__new__(mp.Img); i.base, i.buf = 0x0E067000, bytearray(img); S = read(); out = {}
    for n, a in SCRIPTS.items():
        try: R = read(i, {n: a})[n]
        except AssertionError: continue
        p, q = rows(S[n]), rows(R)
        if len(p) != len(q): continue
        for k, (x, y) in enumerate(zip(p, q)):
            assert x[0] == y[0], (n, k, x, y)
            if x != y: out[n, k] = y[1]
    return out


if __name__ == "__main__": gen() if sys.argv[1:] == ["gen"] else show()
