import sys; sys.path.insert(0,'/tmp/fwlibs')
from callers import decode_branch
BASE=0x0E067000
BIN=open('/app/work/stock.bin','rb').read()
LO,HI=0x0E07C400,0x0E07D300
tgts={}
for off in range(0,len(BIN)-4,2):
    d=decode_branch(off)
    if d and d[0]=='bl' and LO<=d[1]<HI:
        tgts.setdefault(d[1],[]).append(BASE+off)
print('BL targets (candidate function entries) in 0x%08X-0x%08X:'%(LO,HI))
for t in sorted(tgts):
    print('   0x%08X  <- %d caller(s): %s'%(t,len(tgts[t]),', '.join('0x%08X'%a for a in tgts[t][:6])))
