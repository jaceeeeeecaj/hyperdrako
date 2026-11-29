import sys; sys.path[:0] = ['/app/hyperdrako/work', '/app/hyperdrako/out']
import relink
dev, lo, hi = sys.argv[1], int(sys.argv[2], 16), int(sys.argv[3], 16)
s = relink.Split(dev).run()
for a in sorted(x for x in s.insn if lo <= x < hi):
    i = s.insn[a]; c = sorted(s.calls.get(a, ())); l = s.lits.get(a)
    print(f"{a:08x} {i.mnemonic} {i.op_str}" + (f"   -> {[hex(v) for v in c]}" if c and i.mnemonic.startswith('bl') else "") + (f"   ; ={s.w(l[0]):#x}" if l else ""))
