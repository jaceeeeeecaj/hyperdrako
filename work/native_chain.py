"""native_chain.py -- the user's mouse build from source (src/mouse_build.py) in the whole-chain simulator against the patched build of the same selection."""
import sys
sys.path[:0] = ["src", "out", "work", "."]
import mouse_build as sb, queue_build as qb, chain2, modbuild as mb, ko1_flash, tempfile
def run(m, us=100000):
    s = chain2.Sim2(m, None, seed=3, loss=.02, ack_loss=.02); s.run(us); r = s.result(0); return [x[3] for x in s.trace], r["sensed"] == r["delivered"], r["reports"], s.m.stray[:4], len(s.host)
def main():
    on, o = qb.YOURS; on = on + ["motion-queue"]; f = tempfile.mktemp(suffix=".hex")
    ko1_flash.write_hex(f, mb.IMAGE_BASE, bytes(mb.compose(mb.sp.load_image(mb.STOCK_PATH), on, dict(o, **{f"{m}.impl": "c" for m in sb.modules.IMPL_C if m in on}))[0]))
    ref = run(chain2.load("mouse", f)); out = []
    for pad, order in ((0, None), (6, 7)):
        a = run(sb.moved(on, o, True, pad, order, 0x100000, burst_first=False, spi_fast=False));   # (plan/39's read-path timing off: frame for frame the patched build's) out.append((pad, order, a[1:4], ref[2], a[0] == ref[0], sum(x == y for x, y in zip(a[0], ref[0])), len(ref[0]), len(a[0])))
    return out
if __name__ == "__main__":
    for x in main(): print("pad, order", x[:2], "conserved, reports, stray", x[2], "reference reports", x[3], "frames equal", x[4], x[5:])
