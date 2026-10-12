import sys; sys.path.insert(0,'/tmp/fwlibs')
import capstone
from collections import Counter
BASE=0x0E067000
BIN=open('/app/work/stock.bin','rb').read()
cs=capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB|capstone.CS_MODE_MCLASS)
FUNCS=[('startup',0x0E08335C,0x0E083952),('B',0x0E083952,0x0E083C50),('C',0x0E083C50,0x0E083F4E),
       ('D',0x0E083F4E,0x0E084324),('copy1',0x0E084324,0x0E08464C),('copy2',0x0E08464C,0x0E084978),
       ('copy3',0x0E084978,0x0E084CA4)]
allm=Counter()
for name,s,e in FUNCS:
    ins=list(cs.disasm(BIN[s-BASE:e-BASE], s))
    cov=sum(i.size for i in ins)
    m=Counter(i.mnemonic for i in ins)
    allm+=m
    print('%-8s 0x%08X-0x%08X  %5d bytes  %4d insns  coverage %d/%d %s' %
          (name,s,e,e-s,len(ins),cov,e-s,'OK' if cov==e-s else '*** GAP ***'))
    print('         mnemonics:', dict(sorted(m.items(), key=lambda kv:-kv[1])))
print()
print('ALL mnemonics across the 7 functions:')
for k,v in sorted(allm.items(), key=lambda kv:-kv[1]): print('   %-10s %d' % (k,v))
