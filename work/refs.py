import sys; sys.path.insert(0,'/tmp/fwlibs')
BASE=0x0E067000
BIN=open('/app/work/stock.bin','rb').read()
print('=== data words pointing into 0x0E07C600-0x0E07C7D0 (callback registration for cluster 1?) ===')
for off in range(0,len(BIN)-3,1):
    w=int.from_bytes(BIN[off:off+4],'little')
    if 0x0E07C600<=(w&~1)<0x0E07C7D0:
        print('   word 0x%08X at 0x%08X'%(w,BASE+off))
print()
print('=== any BL/B.W landing inside 0x0E07C6A8-0x0E07C7CC ===')
from callers import decode_branch
for off in range(0,len(BIN)-4,2):
    d=decode_branch(off)
    if d and 0x0E07C6A8<=d[1]<0x0E07C7CC:
        print('   %s 0x%08X from 0x%08X'%(d[0],d[1],BASE+off))
