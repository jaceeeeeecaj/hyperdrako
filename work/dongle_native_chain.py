"""dongle_native_chain.py -- the dongle from source (src/dongle.py) in the whole-chain simulator against the patched build of the same modules."""
import sys
sys.path[:0] = ["src", "out", "work", "."]
import chain2, dongle as sd_
import os
REF = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "patched_RXSOFSERVO_RAD_K_C_T_D_X.hex")
def run(d, us=100000, **kw):
    s = chain2.Sim2(None, d, seed=3, loss=.02, ack_loss=.02, **kw); s.run(us); r = s.result(0); return [x[3] for x in s.trace], r["sensed"] == r["delivered"], r["reports"], s.d.stray[:4], [x[1] for x in s.host]
def main():
    ref = run(chain2.load("dongle", REF)); out = []
    for pad, order in ((0, None), (6, 7)):
        a = run(sd_.moved(pad=pad, order=order, ramdelta=0x100000 if order else 0)); out.append((pad, order, a[1:4], ref[2], a[0] == ref[0], a[4] == ref[4]))
    return out
if __name__ == "__main__":
    for x in main(): print(x)
