"""own_check.py -- our C outside the motion path (src/own.py) against the image it came from: stock, and stock with the value modules patched in.   own_check.py [trials]"""
import random, struct, sys
sys.path[:0] = ["src", "out", "work", "."]
import build as sb, modbuild as mb, motion_patch as mp, own, queue_build as qb, relink_boot, sensor_scripts as ss, stockdiff as sd, native_check as nc


class S(nc.M):
    """nc.M with the sensor's register functions answered"""
    def _code(self, uc, a, size, u):
        if a in self.sens and a != self.entry and not self.done:
            k = self.sens[a]; r0, r1 = self.reg("r0"), self.reg("r1")
            self.log.append(("w", r0 & 0xFF, r1 & 0xFF) if k == "w" else ("r", r0 & 0xFF) if k == "r" else ("delay", r0))
            if k == "r" and (self.seed & 3): uc.mem_write(r1, bytes([self.seed * 37 & 0xFF]))      # (seed & 3 == 0: the read failed, the byte as it was)
            uc.reg_write(self.C.UC_ARM_REG_PC, self.reg("lr") | 1); return
        return super()._code(uc, a, size, u)


CASES = {"fixed": (["fix-a", "fix-b", "sds", "ce-static", "fps-fixed", "debounce-fixed", "motion-queue"], dict(qb.YOURS[1])), "stock": ([], {}), "panel": (["debounce-fixed", "motion-queue", "fps-fixed"], {"debounce-fixed.post": "panel", "debounce-fixed.pre": "stock", "motion-queue": "5", "fps-fixed": "8-16k"})}


def check(trials=60, quiet=True, wrong=None):
    bad = []
    for case, (on, opts) in CASES.items():
        opts = {k: v for k, v in opts.items() if k.split(".")[0] in on}
        img = mp.Img.__new__(mp.Img); img.base, img.buf, img.fl, img.ram, img.n = mb.IMAGE_BASE, bytearray(mb.compose(mb.sp.load_image(mb.STOCK_PATH), on, opts)[0] if on else mb.sp.load_image(mb.STOCK_PATH)), *sd.IMG["mouse"]
        N = sb.moved(on, dict(opts, **(wrong or {})))
        A, B = S(img, lambda a: a), S(N, lambda a: N.A(a))
        for m in (A, B): m.sens = {m.A(ss.WR): "w", m.A(ss.RD): "r", m.A(ss.DLY): "d"}
        for f, names in own.MOUSE:
            for n, a in names.items():
                if n not in N.mods.get("skip", ()):
                    d = 0
                    for k in range(trials):
                        r = random.Random(f"{n}{k}"); mem = [(0x230064F0, bytes([r.randrange(256) for _ in range(4)]) + bytes([r.randrange(3)]) + r.randbytes(700)), (0x2300AA96, r.randbytes(8)), (0x2300B4E9, r.randbytes(0x830))]
                        g = [r.randrange(7)] if n == "radio_queue_init" else []
                        X, Y = A.run(a, k, g, mem), B.run(N.cf[a], k, g, mem)
                        ra, rb = bytearray(X["ram"]), bytearray(Y["ram"])
                        for z in (ra, rb): z[0xC58:0x5E68] = bytes(0x5E68 - 0xC58)
                        if X["fault"] or Y["fault"] or X["log"] != Y["log"] or ra != rb or X["regs"] != Y["regs"]: d += 1
                    if d: bad.append((case, n, d, X["fault"], Y["fault"], len(X["log"]), len(Y["log"])))
                    if not quiet: print(f"{case:6} {n:20} differences {d} of {trials}; instructions {X['steps']} -> {Y['steps']}")
    return bad


if __name__ == "__main__":
    for x in check(int(sys.argv[1]) if len(sys.argv) > 1 else 60, False): print(x)
