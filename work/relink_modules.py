"""relink_modules.py -- module builds as relocatable source: byte-identical, then shuffled with the RAM moved, in the simulator against the build itself."""
import sys
sys.path[:0] = ["out", "work", "."]
import chain2, relink, collections
B = "../hyperdrako-buildB/patched_ABLODSDSCESDBFFPSFXTLPATHEWCLKASLAMCIRQCRSH_378097_G128_Q4.hex"
import os
def run(m, d, us=100000):
    s = chain2.Sim2(m, d, seed=3, loss=.02, ack_loss=.02); s.run(us); r = s.result(0)
    return [x[1] for x in s.host], [x[3] for x in s.trace], r["sensed"] == r["delivered"], r["reports"], s
if __name__ == "__main__":
  for dev, h in (("mouse", "queue2.hex"), ("mouse", B), ("dongle", "patched_RXSOFSERVO_RAD_K_C_T_D_X_G128.hex")):
      s = relink.Split(dev, h).run(); b = relink.build(s)[0]; same = b[:len(s.img.buf)] == bytes(s.img.buf) and len(b) - len(s.img.buf) <= 1
      im = chain2.load(dev, h); ref = run(*((im, None) if dev == "mouse" else (None, im)))
      M = relink.Moved(dev, 6, 7, None, 0x100000, h); a = run(*((M, None) if dev == "mouse" else (None, M))); x = a[4].m if dev == "mouse" else a[4].d
      print(dev, h[-30:], "byte-identical", same, "| shuffled, RAM moved: frames equal", a[1] == ref[1], "reports", a[3], ref[3], "conserved", a[2], "stray", collections.Counter(x.stray).most_common(5))
      M = relink.Moved(dev, 0, None, relink.c_replacements(dev), 0x100000, h); a = run(*((M, None) if dev == "mouse" else (None, M))); x = a[4].m if dev == "mouse" else a[4].d
      print("   + our C in it:", len(M.cf), "functions; frames equal", a[1] == ref[1], "reports", a[3], "conserved", a[2], "stray", collections.Counter(x.stray).most_common(5))
