"""queue_build.py -- a composed mouse build in the closed loop (out/chain.py) at 8 kHz: its own queue set-up, its own set-period, the direct path (module path) if it has it."""
import sys, struct
sys.path[:0] = ["out", "."]
import modbuild as mb

YOURS = (["fix-a", "fix-b", "lod", "sds", "ce-static", "debounce-fixed", "fps-fixed", "xtal", "path", "click-core", "anti-slam"],
         {"anti-slam.window": "40", "debounce-fixed.plock": "0", "debounce-fixed.post": "2", "debounce-fixed.relock": "10", "fps-fixed": "13.3k-b"})


class Im:
    def __init__(self, b): self.base, self.buf = mb.IMAGE_BASE, bytearray(b)
    def get(self, a, n):
        o = a - 0x23000C58 + 0x0E086AB4 - self.base
        return bytes(self.buf[o:o + n])


def run(on, opts, jitter=30, loss=.001, seed=5, speed=3, us=400000):
    import numpy as np, chain                            # (the simulator only: the selection above needs neither)
    st = mb.sp.load_image(mb.STOCK_PATH)
    im = Im(mb.compose(st, on, opts)[0]) if on else None
    s = chain.Sim(im, None, speed=speed, jitter=jitter, loss=loss, ack_loss=loss, seed=seed)
    m = s.m
    for q in range(7): m.call(0x0E0725C0, q)              # the image's own queue set-up
    cap = m.r8(0x2300B741)
    s.read = m.r8(0x0E06C24C)                             # and its 8 kHz read period (the immediate; the function itself is run by the module's check)
    if "path" in on:
        m.w32(0x2300A868, 0x0E0705F9); o = m.call
        m.call = lambda e, *a: 0 if e == 0x0E0705F8 else o(e, *a)      # (the decode runs the callback itself)
    s.run(us); r = s.result()
    k = [np.hypot(*struct.unpack_from("<hh", x, 2)) for t, x in s.host if 5e4 < t < us - 2e4]
    return dict(cap=cap, read=s.read, conserved=r["sensed"] == r["delivered"], age_p50=round(r["age_p50"]), age_p99=round(r["age_p99"]), aged=r["aged"], missing=round(100 * (1 - len(k) / ((us - 7e4) / 125)), 2))


if __name__ == "__main__":
    on, opts = YOURS
    for nm, a, o in (("stock", [], {}), ("your build", on, opts), ("+ motion-queue (2)", on + ["motion-queue"], opts), ("+ motion-queue 3", on + ["motion-queue"], dict(opts, **{"motion-queue": "3"})),
                     ("+ motion-queue 2, read 125", on + ["motion-queue"], dict(opts, **{"motion-queue.read": "125"}))):
        print(f"{nm:28}", run(a, o), flush=True)
